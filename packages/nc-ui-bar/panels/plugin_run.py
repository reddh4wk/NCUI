#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""NC-UI Centered Overlay — Quick Run One-Shot Command Shell (`panels/plugin_run.py`)."""

from __future__ import annotations

import json
import math
import os
import re
import signal
import subprocess
import threading
import time
import cairo
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Graphene", "1.0")
gi.require_version("Pango", "1.0")
gi.require_version("PangoCairo", "1.0")
from gi.repository import Gdk, GLib, Graphene, Gtk, Pango, PangoCairo  # noqa: E402

from core import log, probe  # noqa: E402
from core.completion import _catalog_path_bins, _scan_path_matches  # noqa: E402
from core.config import THEME, get_cache_dir, hex_to_rgba_f  # noqa: E402
from core.i18n import t  # noqa: E402
from core.paths import atomic_write_text  # noqa: E402
from panels.base import BasePanel  # noqa: E402
from ui.canvas import Canvas, rounded_rect_path, stroke_styled_frame  # noqa: E402
from ui.kit import ActionBtn, Box, get_semantic_palette  # noqa: E402
from ui.widgets import AsciiCard  # noqa: E402

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_HISTORY_LIMIT = 60
_MAX_OUTPUT_LINES = 400
_MAX_OUTPUT_BYTES = 131072
_SUG_LIMIT = 5
_SUG_ROW_H = 29.0
_SUG_GAP_H = 3.0
_SUG_HDR_H = 22.0

_IC_HIST = "\uf1da"
_IC_BIN = "\uf120"
_IC_PATH = "\uf07b"
_IC_STOP = "\uf04d"
_IC_COPY = "\uf0c5"
_IC_RERUN = "\uf021"
_IC_TERM = "\uf120"
_IC_CLEAR = "\uf00d"


def _history_path() -> str:
    return os.path.join(get_cache_dir(), "run_history.json")


def load_run_history() -> list[dict]:
    path = _history_path()
    if not os.path.isfile(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if not isinstance(raw, list):
            return []
        out = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            cmd = str(item.get("cmd") or "").strip()
            if not cmd:
                continue
            out.append({
                "cmd": cmd,
                "ts": float(item.get("ts") or 0.0),
                "rc": item.get("rc"),
                "dur_ms": int(item.get("dur_ms") or 0),
            })
        return out[:_HISTORY_LIMIT]
    except Exception:
        return []


def record_run_history(cmd: str, rc: int | None, dur_ms: int) -> list[dict]:
    clean = str(cmd or "").strip()
    if not clean:
        return load_run_history()
    items = [it for it in load_run_history() if it["cmd"] != clean]
    items.insert(0, {
        "cmd": clean,
        "ts": time.time(),
        "rc": rc,
        "dur_ms": max(0, int(dur_ms)),
    })
    items = items[:_HISTORY_LIMIT]
    try:
        atomic_write_text(_history_path(), json.dumps(items, ensure_ascii=False, indent=2))
    except Exception as exc:
        log.debug(f"run history save warning: {exc}")
    return items


def _fmt_dur(dur_ms: int) -> str:
    ms = max(0, int(dur_ms))
    if ms < 1000:
        return f"{ms}ms"
    if ms < 60000:
        return f"{ms / 1000.0:.1f}s"
    mins, secs = divmod(ms // 1000, 60)
    return f"{mins}m{secs:02d}s"


def _score_cmd_match(candidate: str, query_l: str) -> int:
    cand_l = candidate.lower()
    if cand_l == query_l:
        return 0
    if cand_l.startswith(query_l):
        return 1
    if f" {query_l}" in cand_l or f"/{query_l}" in cand_l:
        return 2
    if query_l in cand_l:
        return 3
    return 99


def build_suggestions(query: str, history: list[dict]) -> list[dict]:
    q = str(query or "").strip()
    if not q:
        return [
            {
                "cmd": it["cmd"],
                "insert": it["cmd"],
                "source": "hist",
                "rc": it.get("rc"),
                "dur_ms": it.get("dur_ms", 0),
                "tag": t("run.tag_hist"),
            }
            for it in history[:_SUG_LIMIT]
        ]

    ql = q.lower()
    ranked: list[tuple[tuple[int, int, int], dict]] = []
    seen: set[str] = set()

    for idx, it in enumerate(history):
        c = it["cmd"]
        sc = _score_cmd_match(c, ql)
        if sc < 99 and c not in seen:
            seen.add(c)
            ranked.append(((sc, 0, idx), {
                "cmd": c,
                "insert": c,
                "source": "hist",
                "rc": it.get("rc"),
                "dur_ms": it.get("dur_ms", 0),
                "tag": t("run.tag_hist"),
            }))

    parts = q.split()
    has_space = len(parts) > 1 or q.endswith(" ")
    last_tok = "" if q.endswith(" ") else (parts[-1] if parts else "")
    prefix_head = q[: len(q) - len(last_tok)] if last_tok else q

    if has_space or q.startswith(("/", "~/", "./", "../")):
        path_matches = _scan_path_matches(last_tok or q, mode="any")
        for idx, pm in enumerate(path_matches[:8]):
            full = f"{prefix_head}{pm}" if has_space else pm
            if full in seen:
                continue
            seen.add(full)
            ranked.append(((1, 1, idx), {
                "cmd": pm,
                "insert": full,
                "source": "path",
                "rc": None,
                "dur_ms": 0,
                "tag": t("run.tag_path"),
            }))

    if not has_space and not q.startswith(("/", "~/", "./", "../")):
        try:
            bins = _catalog_path_bins()
        except Exception:
            bins = []
        for idx, b in enumerate(bins):
            name = b[0] if isinstance(b, (tuple, list)) else str(b)
            sc = _score_cmd_match(name, ql)
            if sc < 99 and name not in seen:
                seen.add(name)
                ranked.append(((sc, 2, len(name)), {
                    "cmd": name,
                    "insert": f"{name} ",
                    "source": "bin",
                    "rc": None,
                    "dur_ms": 0,
                    "tag": t("run.tag_bin"),
                }))
                if len(ranked) >= 32:
                    break

    ranked.sort(key=lambda pair: pair[0])
    return [pair[1] for pair in ranked[:_SUG_LIMIT]]


def _draw_text_cy(
    cr,
    pctx,
    text: str,
    x: float,
    cy: float,
    fd,
    color_hex: str,
    alpha: float = 1.0,
    *,
    max_w: float = 0.0,
    align: str = "left",
    markup: bool = False,
) -> tuple[float, float]:
    """Render Pango text optically centered by vertical ink extents around `cy`."""
    lay = Pango.Layout.new(pctx)
    lay.set_font_description(fd)
    if max_w > 0.0:
        lay.set_width(int(max_w * Pango.SCALE))
        lay.set_ellipsize(Pango.EllipsizeMode.END)
    if align == "right":
        lay.set_alignment(Pango.Alignment.RIGHT)
    elif align == "center":
        lay.set_alignment(Pango.Alignment.CENTER)
    if markup:
        lay.set_markup(str(text), -1)
    else:
        lay.set_text(str(text), -1)
    ink, log_r = lay.get_pixel_extents()
    pw, ph = lay.get_pixel_size()
    ink_cy = (float(ink.y) + float(ink.height) * 0.5) if ink.height > 0 else (float(log_r.height or ph) * 0.5)
    dx = x
    if align == "right":
        dx = (x - max_w) if max_w > 0.0 else (x - float(pw))
    elif align == "center":
        dx = (x - max_w * 0.5) if max_w > 0.0 else (x - float(pw) * 0.5)
    cr.set_source_rgba(*hex_to_rgba_f(color_hex, alpha))
    cr.move_to(dx, cy - ink_cy)
    PangoCairo.show_layout(cr, lay)
    return float(ink.width or pw), float(ink.height or ph)


class _RunStudioWidget(Gtk.Box):
    """Floating Cairo Command Deck + Native Entry + Interactive Suggestions + Output Drawer."""

    def __init__(self, panel: "Panel"):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.panel = panel
        self.set_hexpand(True)
        self.set_halign(Gtk.Align.FILL)
        self.set_margin_start(16)
        self.set_margin_end(16)
        self.set_margin_top(6)
        self.set_margin_bottom(4)
        self.set_size_request(520, -1)

        self._sug_hover_idx: int = -1
        self._sug_hitboxes: list[tuple[float, float, float, float, int]] = []
        self._hdr_hitboxes: list[tuple[float, float, float, float, str]] = []
        self._hdr_hover_id: str | None = None
        self._pulse_phase: float = 0.0
        self._syncing_text: bool = False

        # ── Zone 1: Command Capsule (Cairo frame + native Gtk.Entry) ──
        capsule_ov = Gtk.Overlay()
        capsule_ov.set_hexpand(True)
        capsule_ov.set_size_request(-1, 56)

        self.capsule_da = Gtk.DrawingArea()
        self.capsule_da.set_hexpand(True)
        self.capsule_da.set_size_request(-1, 56)
        self.capsule_da.set_draw_func(self._draw_capsule)
        capsule_ov.set_child(self.capsule_da)

        self.entry = Gtk.Entry()
        self.entry.set_name("nc-run-entry")
        self.entry.set_hexpand(True)
        self.entry.set_valign(Gtk.Align.CENTER)
        self.entry.set_has_frame(False)
        self.entry.set_margin_start(44)
        self.entry.set_margin_end(132)
        self.entry.set_placeholder_text(t("run.placeholder"))
        self.entry.connect("changed", self._on_entry_changed)
        self.entry.connect("realize", lambda _w: GLib.idle_add(self._focus_entry_once))
        self.entry.connect("map", lambda _w: GLib.idle_add(self._focus_entry_once))
        capsule_ov.add_overlay(self.entry)

        cap_click = Gtk.GestureClick()
        cap_click.connect("pressed", lambda *_a: self.focus_entry())
        self.capsule_da.add_controller(cap_click)
        self.append(capsule_ov)

        # ── Zone 2: Suggestions / History Drawer (shown when output closed) ──
        self.sug_da = Gtk.DrawingArea()
        self.sug_da.set_hexpand(True)
        self.sug_da.set_draw_func(self._draw_suggestions)
        sug_mot = Gtk.EventControllerMotion()
        sug_mot.connect("motion", self._on_sug_motion)
        sug_mot.connect("leave", self._on_sug_leave)
        self.sug_da.add_controller(sug_mot)
        sug_click = Gtk.GestureClick()
        sug_click.connect("released", self._on_sug_release)
        self.sug_da.add_controller(sug_click)
        self.append(self.sug_da)

        # ── Zone 3: Recessed Terminal Output Drawer ──
        self.drawer_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.drawer_box.set_hexpand(True)
        self.drawer_box.set_visible(False)

        self.drawer_hdr_da = Gtk.DrawingArea()
        self.drawer_hdr_da.set_hexpand(True)
        self.drawer_hdr_da.set_size_request(-1, 30)
        self.drawer_hdr_da.set_draw_func(self._draw_drawer_header)
        hdr_mot = Gtk.EventControllerMotion()
        hdr_mot.connect("motion", self._on_hdr_motion)
        hdr_mot.connect("leave", self._on_hdr_leave)
        self.drawer_hdr_da.add_controller(hdr_mot)
        hdr_click = Gtk.GestureClick()
        hdr_click.connect("released", self._on_hdr_release)
        self.drawer_hdr_da.add_controller(hdr_click)
        self.drawer_box.append(self.drawer_hdr_da)

        well_ov = Gtk.Overlay()
        well_ov.set_hexpand(True)
        self.well_da = Gtk.DrawingArea()
        self.well_da.set_hexpand(True)
        self.well_da.set_draw_func(self._draw_output_well)
        well_ov.set_child(self.well_da)

        self.drawer_sw = Gtk.ScrolledWindow()
        self.drawer_sw.set_hexpand(True)
        self.drawer_sw.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        self.drawer_sw.set_overlay_scrolling(True)
        self.drawer_sw.set_margin_start(10)
        self.drawer_sw.set_margin_end(10)
        self.drawer_sw.set_margin_top(7)
        self.drawer_sw.set_margin_bottom(8)
        self.drawer_sw.set_size_request(-1, 96)

        self.out_view = Gtk.TextView()
        self.out_view.set_name("nc-run-output")
        self.out_view.set_editable(False)
        self.out_view.set_cursor_visible(False)
        self.out_view.set_monospace(True)
        self.out_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.out_buf = self.out_view.get_buffer()
        self.drawer_sw.set_child(self.out_view)
        well_ov.add_overlay(self.drawer_sw)
        self.drawer_box.append(well_ov)
        self.append(self.drawer_box)

        # ── Zone 4: Minimal Cairo Keycap Footer ──
        self.footer_da = Gtk.DrawingArea()
        self.footer_da.set_hexpand(True)
        self.footer_da.set_size_request(-1, 26)
        self.footer_da.set_draw_func(self._draw_footer)
        self.append(self.footer_da)

        self.sync_view()

    def _font_desc(self, size_pt: float, weight: Pango.Weight = Pango.Weight.NORMAL):
        ff = THEME["typography"].get("font_family", "Courier")
        fd = Pango.FontDescription.from_string(
            f"{ff}, DejaVu Sans Mono, monospace, Symbols Nerd Font {size_pt:g}"
        )
        fd.set_weight(weight)
        return fd

    def _focus_entry_once(self) -> bool:
        if self.entry.get_mapped() and self.entry.get_can_focus():
            self.entry.grab_focus()
            self.entry.set_position(-1)
        return False

    def focus_entry(self) -> None:
        if self.entry.get_can_focus():
            self.entry.grab_focus()
            self.entry.set_position(-1)

    def get_text(self) -> str:
        return self.entry.get_text() or ""

    def set_text_programmatic(self, txt: str) -> None:
        self._syncing_text = True
        try:
            self.entry.set_text(txt)
            self.entry.set_position(-1)
        finally:
            self._syncing_text = False
        self.focus_entry()

    def _on_entry_changed(self, _entry) -> None:
        if self._syncing_text:
            return
        self.panel.on_query_changed(self.get_text())

    def set_border_color(self, _c: str) -> None:
        self.capsule_da.queue_draw()
        self.sug_da.queue_draw()
        self.drawer_hdr_da.queue_draw()
        self.well_da.queue_draw()
        self.footer_da.queue_draw()

    def sync_view(self) -> None:
        st = self.panel
        show_out = bool(st.show_output)
        sugs = st.suggestions

        self.sug_da.set_visible(not show_out)
        if not show_out:
            if sugs:
                n = len(sugs)
                sh = int(math.ceil(_SUG_HDR_H + n * _SUG_ROW_H + max(0, n - 1) * _SUG_GAP_H + 4))
            else:
                sh = 34
            self.sug_da.set_size_request(-1, sh)
            self.sug_da.queue_draw()

        self.drawer_box.set_visible(show_out)
        if show_out:
            txt = st.output_text
            if not txt and not st.running and st.last_rc == 0:
                disp = f"✓ {t('run.out_empty')}"
            else:
                disp = txt
            self.out_buf.set_text(disp)
            n_lines = max(2, len(disp.splitlines()) if disp else 2)
            line_px = 19
            well_h = max(72, min(230, n_lines * line_px + 18))
            self.drawer_sw.set_size_request(-1, well_h)
            self.well_da.set_size_request(-1, well_h)
            vadj = self.drawer_sw.get_vadjustment()
            if vadj is not None and st.running:
                GLib.idle_add(lambda: (vadj.set_value(max(0.0, vadj.get_upper() - vadj.get_page_size())), False)[1])
            self.drawer_hdr_da.queue_draw()
            self.well_da.queue_draw()

        self.capsule_da.queue_draw()
        self.footer_da.queue_draw()
        st.request_shell_refit()

    # ── Zone 1 Draw ──────────────────────────────────────────────────────────
    def _draw_capsule(self, area, cr, width: int, height: int) -> None:
        w, h = float(width), float(height)
        if w < 120 or h < 30:
            return
        pal = get_semantic_palette()
        pctx = area.get_pango_context()
        st = self.panel

        if st.running:
            acc_hex = pal["intent"]
            pill_dot = pal["attention"]
            pill_txt = _fmt_dur(int((time.monotonic() - st.run_started_at) * 1000.0))
            pill_fg = pal["attention"]
            pill_bg = pal["attention_bg"]
        elif st.last_rc is not None:
            ok = (st.last_rc == 0)
            acc_hex = pal["vitality"] if ok else pal["fault"]
            pill_dot = acc_hex
            pill_txt = f"{st.last_rc} · {_fmt_dur(st.last_dur_ms)}"
            pill_fg = acc_hex
            pill_bg = pal["vitality_bg"] if ok else pal["fault_bg"]
        else:
            acc_hex = pal["intent"]
            pill_dot = pal["vitality"]
            pill_txt = "~ · bash"
            pill_fg = pal["schema"]
            pill_bg = pal["structure_bg"]

        # Outer subtle halo when focused/active
        r = 10.0
        glow_a = 0.22 + 0.14 * math.sin(self._pulse_phase) if st.running else 0.14
        rounded_rect_path(cr, 0.5, 0.5, w - 1.0, h - 1.0, r)
        cr.set_source_rgba(*hex_to_rgba_f(acc_hex, glow_a))
        cr.set_line_width(3.0)
        cr.stroke()

        # Recessed obsidian surface gradient
        grad = cairo.LinearGradient(0.0, 0.0, 0.0, h)
        grad.add_color_stop_rgba(0.0, *hex_to_rgba_f(pal["structure_bg"], 0.92))
        grad.add_color_stop_rgba(1.0, *hex_to_rgba_f(THEME["colors"].get("bg_color", "#080b0a"), 0.88))
        rounded_rect_path(cr, 1.5, 1.5, w - 3.0, h - 3.0, r - 1.0)
        cr.set_source(grad)
        cr.fill()

        # Top glass hairline sheen
        cr.save()
        rounded_rect_path(cr, 1.5, 1.5, w - 3.0, h - 3.0, r - 1.0)
        cr.clip()
        cr.set_source_rgba(1.0, 1.0, 1.0, 0.06)
        cr.set_line_width(1.0)
        cr.move_to(r, 2.0)
        cr.line_to(w - r, 2.0)
        cr.stroke()

        # Animated running scan sweep along bottom bevel
        if st.running:
            scan_pos = (self._pulse_phase / math.tau) % 1.0
            span_w = max(80.0, w * 0.28)
            sx = -span_w + scan_pos * (w + span_w)
            sgrad = cairo.LinearGradient(sx, 0.0, sx + span_w, 0.0)
            sgrad.add_color_stop_rgba(0.0, *hex_to_rgba_f(pal["intent"], 0.0))
            sgrad.add_color_stop_rgba(0.5, *hex_to_rgba_f(pal["intent"], 0.95))
            sgrad.add_color_stop_rgba(1.0, *hex_to_rgba_f(pal["intent"], 0.0))
            cr.set_source(sgrad)
            cr.rectangle(max(2.0, sx), h - 3.2, span_w, 2.0)
            cr.fill()
        cr.restore()

        # Crisp capsule border
        rounded_rect_path(cr, 1.5, 1.5, w - 3.0, h - 3.0, r - 1.0)
        cr.set_source_rgba(*hex_to_rgba_f(acc_hex, 0.72 if not st.running else 0.92))
        cr.set_line_width(1.25)
        cr.stroke()

        cy = h * 0.5
        # Left vector chevron prompt emblem + small status orb
        cr.save()
        if st.running:
            a0 = self._pulse_phase
            cr.new_sub_path()
            cr.arc(21.0, cy, 6.2, a0, a0 + math.pi * 1.35)
            cr.set_source_rgba(*hex_to_rgba_f(pal["intent"], 0.95))
            cr.set_line_width(1.9)
            cr.set_line_cap(cairo.LINE_CAP_ROUND)
            cr.stroke()
        else:
            cr.set_source_rgba(*hex_to_rgba_f(acc_hex, 0.96))
            cr.set_line_width(2.2)
            cr.set_line_cap(cairo.LINE_CAP_ROUND)
            cr.set_line_join(cairo.LINE_JOIN_ROUND)
            cr.move_to(17.5, cy - 6.0)
            cr.line_to(24.5, cy)
            cr.line_to(17.5, cy + 6.0)
            cr.stroke()
            cr.new_sub_path()
            cr.arc(29.0, cy + 4.5, 2.1, 0.0, math.tau)
            cr.set_source_rgba(*hex_to_rgba_f(pill_dot, 0.85))
            cr.fill()
        cr.restore()

        # Right telemetry status pill
        fd_pill = self._font_desc(8.4, Pango.Weight.SEMIBOLD)
        lay_p = Pango.Layout.new(pctx)
        lay_p.set_font_description(fd_pill)
        lay_p.set_text(pill_txt, -1)
        pw_txt, _ = lay_p.get_pixel_size()
        pill_w = max(72.0, float(pw_txt) + 28.0)
        pill_h = 24.0
        pill_x = w - 12.0 - pill_w
        pill_y = (h - pill_h) * 0.5

        rounded_rect_path(cr, pill_x, pill_y, pill_w, pill_h, 6.0)
        cr.set_source_rgba(*hex_to_rgba_f(pill_bg, 0.72))
        cr.fill()
        cr.set_source_rgba(*hex_to_rgba_f(pill_dot, 0.48))
        cr.set_line_width(1.0)
        cr.stroke()

        cr.new_sub_path()
        cr.arc(pill_x + 11.0, cy, 2.8, 0.0, math.tau)
        cr.set_source_rgba(*hex_to_rgba_f(pill_dot, 0.96))
        cr.fill()
        _draw_text_cy(cr, pctx, pill_txt, pill_x + 19.0, cy, fd_pill, pill_fg, 0.96)

        # Inline ghost completion suffix aligned pixel-for-pixel via Gtk.Entry layout offsets
        typed = self.get_text()
        ghost = st.get_ghost_suffix(typed)
        if typed and ghost:
            fd_ent = self._font_desc(float(THEME["typography"].get("font_size", 12)), Pango.Weight.BOLD)
            el = self.entry.get_layout() if hasattr(self.entry, "get_layout") else None
            if el is not None:
                lox, _loy = self.entry.get_layout_offsets()
                ok_pt, out_pt = self.entry.compute_point(self.capsule_da, Graphene.Point.zero())
                ex0 = float(out_pt.x) if ok_pt else 44.0
                pos_r = el.index_to_pos(len(typed.encode("utf-8")))
                gx = ex0 + float(lox) + (float(pos_r.x) / float(Pango.SCALE)) + 1.0
            else:
                lay_t = Pango.Layout.new(pctx)
                lay_t.set_font_description(fd_ent)
                lay_t.set_text(typed, -1)
                tw, _ = lay_t.get_pixel_size()
                gx = 46.0 + float(tw)
            avail_gx = pill_x - 12.0 - gx
            if avail_gx > 28.0:
                _draw_text_cy(cr, pctx, ghost, gx, cy, fd_ent, pal["schema"], 0.36, max_w=avail_gx)

    # ── Zone 2 Draw & Hit-testing ────────────────────────────────────────────
    def _draw_suggestions(self, area, cr, width: int, height: int) -> None:
        w, h = float(width), float(height)
        self._sug_hitboxes.clear()
        if w < 120 or h < 20:
            return
        pal = get_semantic_palette()
        pctx = area.get_pango_context()
        st = self.panel
        sugs = st.suggestions
        typed = self.get_text().strip()

        if not sugs:
            fd_empty = self._font_desc(9.2, Pango.Weight.NORMAL)
            _draw_text_cy(cr, pctx, t("run.empty_hint"), 8.0, h * 0.5, fd_empty, pal["inactive"], 0.88, max_w=w - 16.0)
            return

        # Micro-header
        sec_lbl = t("run.sec_matches") if typed else t("run.sec_recent")
        fd_hdr = self._font_desc(7.9, Pango.Weight.BOLD)
        cr.new_sub_path()
        cr.arc(7.0, 10.5, 2.5, 0.0, math.tau)
        cr.set_source_rgba(*hex_to_rgba_f(pal["intent"], 0.9))
        cr.fill()
        _draw_text_cy(cr, pctx, sec_lbl, 16.0, 10.5, fd_hdr, pal["schema"], 0.88)

        fd_row = self._font_desc(9.6, Pango.Weight.SEMIBOLD)
        fd_ic = self._font_desc(9.4, Pango.Weight.NORMAL)
        fd_meta = self._font_desc(8.3, Pango.Weight.NORMAL)

        y = _SUG_HDR_H
        for idx, item in enumerate(sugs):
            rh = _SUG_ROW_H
            cy = y + rh * 0.5
            is_sel = (idx == st.sel_idx)
            is_hov = (idx == self._sug_hover_idx)

            if is_sel or is_hov:
                rounded_rect_path(cr, 0.5, y + 0.5, w - 1.0, rh - 1.0, 7.0)
                cr.set_source_rgba(*hex_to_rgba_f(pal["intent_bg"], 0.78 if is_sel else 0.42))
                cr.fill()
                cr.set_source_rgba(*hex_to_rgba_f(pal["intent"], 0.52 if is_sel else 0.25))
                cr.set_line_width(1.0)
                cr.stroke()
                if is_sel:
                    rounded_rect_path(cr, 2.5, y + 5.0, 3.0, rh - 10.0, 1.5)
                    cr.set_source_rgba(*hex_to_rgba_f(pal["intent"], 0.96))
                    cr.fill()

            src = item["source"]
            if src == "hist":
                ic_glyph = _IC_HIST
                ic_col = pal["intent"] if is_sel else pal["schema"]
            elif src == "bin":
                ic_glyph = _IC_BIN
                ic_col = pal["attention"]
            else:
                ic_glyph = _IC_PATH
                ic_col = pal["focus_val"]

            _draw_text_cy(cr, pctx, ic_glyph, 13.0, cy, fd_ic, ic_col, 0.92)

            # Right metadata readout
            meta_txt = item["tag"]
            meta_col = pal["schema"]
            rc = item.get("rc")
            if src == "hist" and rc is not None:
                dur_s = _fmt_dur(item.get("dur_ms", 0))
                meta_txt = f"{dur_s} · {item['tag']}"
                dot_c = pal["vitality"] if rc == 0 else pal["fault"]
                lay_m = Pango.Layout.new(pctx)
                lay_m.set_font_description(fd_meta)
                lay_m.set_text(meta_txt, -1)
                mw_px, _ = lay_m.get_pixel_size()
                cr.new_sub_path()
                cr.arc(w - 14.0 - float(mw_px) - 8.0, cy, 2.6, 0.0, math.tau)
                cr.set_source_rgba(*hex_to_rgba_f(dot_c, 0.95))
                cr.fill()
            _draw_text_cy(cr, pctx, meta_txt, w - 12.0, cy, fd_meta, meta_col, 0.78, align="right")

            # Command text with highlighted query match
            cmd_str = item["cmd"]
            max_cmd_w = max(120.0, w - 165.0)
            txt_col = pal["intent"] if is_sel else pal["focus_val"]
            if typed:
                pos = cmd_str.lower().find(typed.lower())
                if pos >= 0:
                    pre = GLib.markup_escape_text(cmd_str[:pos])
                    mid = GLib.markup_escape_text(cmd_str[pos : pos + len(typed)])
                    post = GLib.markup_escape_text(cmd_str[pos + len(typed) :])
                    mk = f"{pre}<span foreground='{pal['intent']}'><b>{mid}</b></span>{post}"
                    _draw_text_cy(cr, pctx, mk, 34.0, cy, fd_row, pal["focus_val"], 0.96, max_w=max_cmd_w, markup=True)
                else:
                    _draw_text_cy(cr, pctx, cmd_str, 34.0, cy, fd_row, txt_col, 0.96, max_w=max_cmd_w)
            else:
                _draw_text_cy(cr, pctx, cmd_str, 34.0, cy, fd_row, txt_col, 0.95, max_w=max_cmd_w)

            self._sug_hitboxes.append((0.0, y, w, rh, idx))
            y += rh + _SUG_GAP_H

    def _on_sug_motion(self, _ctrl, x: float, y: float) -> None:
        hit = -1
        for rx, ry, rw, rh, idx in self._sug_hitboxes:
            if rx <= x <= rx + rw and ry <= y <= ry + rh:
                hit = idx
                break
        if hit != self._sug_hover_idx:
            self._sug_hover_idx = hit
            self.sug_da.set_cursor_from_name("pointer" if hit >= 0 else None)
            self.sug_da.queue_draw()

    def _on_sug_leave(self, _ctrl) -> None:
        if self._sug_hover_idx != -1:
            self._sug_hover_idx = -1
            self.sug_da.set_cursor(None)
            self.sug_da.queue_draw()

    def _on_sug_release(self, _g, _n: int, x: float, y: float) -> None:
        for rx, ry, rw, rh, idx in self._sug_hitboxes:
            if rx <= x <= rx + rw and ry <= y <= ry + rh:
                self.panel.activate_suggestion(idx, run_if_hist=True)
                return

    # ── Zone 3 Draw & Hit-testing (Output Drawer) ────────────────────────────
    def _draw_drawer_header(self, area, cr, width: int, height: int) -> None:
        w, h = float(width), float(height)
        self._hdr_hitboxes.clear()
        if w < 120 or h < 20:
            return
        pal = get_semantic_palette()
        pctx = area.get_pango_context()
        st = self.panel

        # Top-rounded header bar flush with bottom-rounded terminal well
        r = 8.0
        cr.new_sub_path()
        cr.arc(0.5 + r, 0.5 + r, r, math.pi, 1.5 * math.pi)
        cr.arc(w - 0.5 - r, 0.5 + r, r, -0.5 * math.pi, 0.0)
        cr.line_to(w - 0.5, h)
        cr.line_to(0.5, h)
        cr.close_path()
        cr.set_source_rgba(*hex_to_rgba_f(pal["structure_bg"], 0.88))
        cr.fill_preserve()
        cr.set_source_rgba(*hex_to_rgba_f(pal["structure"], 0.65))
        cr.set_line_width(1.0)
        cr.stroke()

        cy = h * 0.5
        if st.running:
            dot_col = pal["attention"]
            badge_lbl = t("run.badge_running")
        elif st.last_rc == 0:
            dot_col = pal["vitality"]
            badge_lbl = t("run.badge_ok")
        else:
            dot_col = pal["fault"]
            badge_lbl = t("run.badge_err", p0=st.last_rc if st.last_rc is not None else "?")

        n_lines = len(st.output_text.splitlines()) if st.output_text else 0
        cr.new_sub_path()
        cr.arc(13.0, cy, 3.0, 0.0, math.tau)
        cr.set_source_rgba(*hex_to_rgba_f(dot_col, 0.96))
        cr.fill()

        fd_h = self._font_desc(8.0, Pango.Weight.BOLD)
        hdr_txt = f"{badge_lbl}  ·  {t('run.out_header')}  ·  {t('run.out_lines', p0=n_lines)}"
        _draw_text_cy(cr, pctx, hdr_txt, 22.0, cy, fd_h, pal["schema"], 0.90, max_w=max(100.0, w - 260.0))

        # Action pills on the right edge
        if st.running:
            btns = [("stop", f"{_IC_STOP} {t('run.btn_stop')}", pal["interrupt"])]
        else:
            btns = [
                ("clear", f"{_IC_CLEAR}", pal["schema"]),
                ("ghostty", f"{_IC_TERM} {t('run.btn_ghostty')}", pal["schema"]),
                ("rerun", f"{_IC_RERUN} {t('run.btn_rerun')}", pal["attention"]),
                ("copy", f"{_IC_COPY} {t('run.btn_copy')}", pal["vitality"]),
            ]

        fd_btn = self._font_desc(8.0, Pango.Weight.SEMIBOLD)
        bx_right = w - 8.0
        bh = 20.0
        by = (h - bh) * 0.5
        for bid, blbl, bcol in btns:
            lay_b = Pango.Layout.new(pctx)
            lay_b.set_font_description(fd_btn)
            lay_b.set_text(blbl, -1)
            bw_t, _ = lay_b.get_pixel_size()
            bw_p = max(24.0, float(bw_t) + 14.0)
            bx = bx_right - bw_p
            hov = (self._hdr_hover_id == bid)
            rounded_rect_path(cr, bx, by, bw_p, bh, 5.0)
            cr.set_source_rgba(*hex_to_rgba_f(pal["intent_bg"] if hov else pal["structure_bg"], 0.85 if hov else 0.45))
            cr.fill()
            cr.set_source_rgba(*hex_to_rgba_f(pal["intent"] if hov else bcol, 0.82 if hov else 0.48))
            cr.set_line_width(1.0)
            cr.stroke()
            _draw_text_cy(cr, pctx, blbl, bx + bw_p * 0.5, cy, fd_btn, pal["focus"] if hov else bcol, 0.96, align="center")
            self._hdr_hitboxes.append((bx, by, bw_p, bh, bid))
            bx_right = bx - 6.0

    def _on_hdr_motion(self, _ctrl, x: float, y: float) -> None:
        hit = None
        for rx, ry, rw, rh, bid in self._hdr_hitboxes:
            if rx <= x <= rx + rw and ry <= y <= ry + rh:
                hit = bid
                break
        if hit != self._hdr_hover_id:
            self._hdr_hover_id = hit
            self.drawer_hdr_da.set_cursor_from_name("pointer" if hit else None)
            self.drawer_hdr_da.queue_draw()

    def _on_hdr_leave(self, _ctrl) -> None:
        if self._hdr_hover_id is not None:
            self._hdr_hover_id = None
            self.drawer_hdr_da.set_cursor(None)
            self.drawer_hdr_da.queue_draw()

    def _on_hdr_release(self, _g, _n: int, x: float, y: float) -> None:
        for rx, ry, rw, rh, bid in self._hdr_hitboxes:
            if rx <= x <= rx + rw and ry <= y <= ry + rh:
                self.panel.handle_drawer_action(bid)
                return

    def _draw_output_well(self, _area, cr, width: int, height: int) -> None:
        w, h = float(width), float(height)
        if w < 120 or h < 30:
            return
        pal = get_semantic_palette()
        r = 8.0
        cr.new_sub_path()
        cr.move_to(0.5, 0.0)
        cr.line_to(w - 0.5, 0.0)
        cr.arc(w - 0.5 - r, h - 0.5 - r, r, 0.0, 0.5 * math.pi)
        cr.arc(0.5 + r, h - 0.5 - r, r, 0.5 * math.pi, math.pi)
        cr.close_path()
        cr.set_source_rgba(*hex_to_rgba_f(THEME["colors"].get("bg_color", "#080b0a"), 0.86))
        cr.fill_preserve()
        border_c = pal["fault"] if (not self.panel.running and self.panel.last_rc not in (None, 0)) else pal["structure"]
        cr.set_source_rgba(*hex_to_rgba_f(border_c, 0.65))
        cr.set_line_width(1.0)
        cr.stroke()

    # ── Zone 4 Draw (Keycap Hint Footer) ─────────────────────────────────────
    def _draw_footer(self, area, cr, width: int, height: int) -> None:
        w, h = float(width), float(height)
        if w < 180 or h < 18:
            return
        pal = get_semantic_palette()
        pctx = area.get_pango_context()
        cy = h * 0.5

        cr.set_source_rgba(*hex_to_rgba_f(pal["structure"], 0.42))
        cr.set_line_width(1.0)
        cr.move_to(2.0, 1.0)
        cr.line_to(w - 2.0, 1.0)
        cr.stroke()

        items = [
            ("Enter", t("run.hint_run"), pal["intent"]),
            ("Ctrl+Enter", t("run.hint_ghostty"), pal["attention"]),
            ("Tab", t("run.hint_tab"), pal["schema"]),
            ("↑↓", t("run.hint_hist"), pal["schema"]),
            ("Esc", t("run.hint_close"), pal["inactive"]),
        ]
        fd_k = self._font_desc(7.9, Pango.Weight.BOLD)
        fd_l = self._font_desc(8.0, Pango.Weight.NORMAL)

        x = 2.0
        for key_txt, lbl_txt, kcol in items:
            lay_k = Pango.Layout.new(pctx)
            lay_k.set_font_description(fd_k)
            lay_k.set_text(key_txt, -1)
            kw_px, _ = lay_k.get_pixel_size()
            cap_w = max(24.0, float(kw_px) + 12.0)
            cap_h = 18.0
            rounded_rect_path(cr, x, cy - cap_h * 0.5 + 1.0, cap_w, cap_h, 4.0)
            cr.set_source_rgba(*hex_to_rgba_f(pal["structure_bg"], 0.72))
            cr.fill()
            cr.set_source_rgba(*hex_to_rgba_f(kcol, 0.48))
            cr.set_line_width(0.9)
            cr.stroke()
            _draw_text_cy(cr, pctx, key_txt, x + cap_w * 0.5, cy + 1.0, fd_k, kcol, 0.96, align="center")
            x += cap_w + 6.0
            lw, _ = _draw_text_cy(cr, pctx, lbl_txt, x, cy + 1.0, fd_l, pal["schema"], 0.80)
            x += lw + 14.0
            if x > w - 40.0:
                break


class Panel(BasePanel):
    """NC-UI Quick Run floating one-shot shell overlay."""

    id = "run"
    icon = "\uf120"
    centered_overlay = True
    overlay_top_ratio = 0.22
    prefer_primary_monitor = True
    all_monitors = False
    embedded_entry_mode = True
    supports_expand = False
    hover_highlight = False
    refresh_ms = 0

    def __init__(self, shell=None):
        self.title = t("run.title") if shell is not None else self.id
        super().__init__(shell)
        self.history: list[dict] = load_run_history()
        self.suggestions: list[dict] = build_suggestions("", self.history)
        self.sel_idx: int = 0 if self.suggestions else -1
        self.show_output: bool = False
        self.output_text: str = ""
        self.running: bool = False
        self.last_cmd: str = ""
        self.last_rc: int | None = None
        self.last_dur_ms: int = 0
        self.run_started_at: float = 0.0
        self._proc: subprocess.Popen | None = None
        self._run_seq: int = 0
        self._anim_tid: int | None = None
        self._autoclose_tid: int | None = None
        self._widget: _RunStudioWidget | None = None

    def get_cols(self, force_expanded: bool = False) -> int:
        return 76

    def get_max_height(self) -> int:
        return 660

    def get_bar_pill(self) -> dict:
        return {"text": "", "tooltip": "", "class": "module-nc"}

    def _ensure_widget(self) -> _RunStudioWidget:
        if self._widget is None:
            self._widget = _RunStudioWidget(self)
        return self._widget

    def request_shell_refit(self) -> None:
        if (
            self.shell is not None
            and getattr(self.shell, "_layout_ready", False)
            and not getattr(self.shell, "_destroyed", False)
            and os.environ.get("NC_UI_OFFSCREEN") != "1"
        ):
            GLib.idle_add(lambda: (self.shell._adjust_scroll_height() if self.shell and not self.shell._destroyed else False, False)[1])

    def _preview_selection(self) -> None:
        if 0 <= self.sel_idx < len(self.suggestions):
            w = self._ensure_widget()
            w.set_text_programmatic(self.suggestions[self.sel_idx]["cmd"])
            w.sug_da.queue_draw()
            w.capsule_da.queue_draw()

    def get_ghost_suffix(self, typed: str) -> str:
        if not typed or self.sel_idx < 0 or self.sel_idx >= len(self.suggestions):
            return ""
        cand = self.suggestions[self.sel_idx]["cmd"]
        if cand.lower().startswith(typed.lower()) and len(cand) > len(typed):
            return cand[len(typed) :]
        return ""

    def on_query_changed(self, text: str) -> None:
        self._cancel_autoclose()
        if not self.running and self.show_output and not text.strip():
            self.show_output = False
            self.output_text = ""
            self.last_rc = None
        self.suggestions = build_suggestions(text, self.history)
        self.sel_idx = 0 if self.suggestions else -1
        self._ensure_widget().sync_view()

    def activate_suggestion(self, idx: int, *, run_if_hist: bool = False) -> None:
        if idx < 0 or idx >= len(self.suggestions):
            return
        self.sel_idx = idx
        item = self.suggestions[idx]
        w = self._ensure_widget()
        if run_if_hist and item["source"] == "hist":
            w.set_text_programmatic(item["cmd"])
            self.execute_command(item["cmd"])
        else:
            ins = item["insert"]
            w.set_text_programmatic(ins)
            self.on_query_changed(ins)

    def handle_drawer_action(self, action: str) -> None:
        if action == "stop":
            self.stop_running()
        elif action == "copy":
            disp = Gdk.Display.get_default()
            if disp is not None:
                cb = disp.get_clipboard()
                cb.set(self.output_text or "")
            if self.shell is not None:
                self.shell.show_toast(t("run.toast_copied"), severity="ok", duration_ms=1600)
        elif action == "rerun":
            cmd = (self._ensure_widget().get_text().strip() or self.last_cmd).strip()
            if cmd:
                self.execute_command(cmd, keep_open=True)
        elif action == "ghostty":
            cmd = (self._ensure_widget().get_text().strip() or self.last_cmd).strip()
            if cmd:
                self.launch_in_ghostty(cmd)
        elif action == "clear":
            self.show_output = False
            self.output_text = ""
            self.last_rc = None
            self._ensure_widget().sync_view()
            self._ensure_widget().focus_entry()

    def launch_in_ghostty(self, cmd: str) -> None:
        clean = str(cmd or "").strip()
        if not clean:
            return
        self.history = record_run_history(clean, 0, 0)
        term_script = (
            f"{clean}; rc=$?; echo ''; "
            f"echo '── exit '$rc' ── {t('run.ghostty_press_key')}'; "
            "read -r _"
        )
        probe.spawn_bg(["ghostty", "-e", "bash", "-lc", term_script], cwd=os.path.expanduser("~"))
        if self.shell is not None:
            self.shell._quit_window(return_to_bar=False)

    def stop_running(self) -> None:
        proc = self._proc
        if proc is not None and proc.poll() is None:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
            except Exception:
                try:
                    proc.terminate()
                except Exception:
                    pass
            if self.shell is not None:
                self.shell.show_toast(t("run.toast_killed"), severity="warn", duration_ms=1600)

    def _start_anim(self) -> None:
        if self._anim_tid is not None or os.environ.get("NC_UI_OFFSCREEN") == "1":
            return

        def _tick() -> bool:
            if not self.running or self._widget is None:
                self._anim_tid = None
                return False
            self._widget._pulse_phase = (self._widget._pulse_phase + 0.16) % math.tau
            self._widget.capsule_da.queue_draw()
            return True

        self._anim_tid = GLib.timeout_add(33, _tick)

    def _stop_anim(self) -> None:
        if self._anim_tid is not None:
            try:
                GLib.source_remove(self._anim_tid)
            except Exception:
                pass
            self._anim_tid = None

    def _cancel_autoclose(self) -> None:
        if self._autoclose_tid is not None:
            try:
                GLib.source_remove(self._autoclose_tid)
            except Exception:
                pass
            self._autoclose_tid = None

    def execute_command(self, cmd: str, *, keep_open: bool = False) -> None:
        clean = str(cmd or "").strip()
        if not clean:
            return
        self._cancel_autoclose()
        if self.running:
            self.stop_running()

        self._run_seq += 1
        seq = self._run_seq
        self.last_cmd = clean
        self.running = True
        self.last_rc = None
        self.last_dur_ms = 0
        self.run_started_at = time.monotonic()
        self.output_text = ""
        self.show_output = bool(keep_open)
        self._start_anim()
        self._ensure_widget().sync_view()

        def _show_delayed_drawer() -> bool:
            if seq == self._run_seq and self.running and not self.show_output:
                self.show_output = True
                if self._widget is not None:
                    self._widget.sync_view()
            return False

        if os.environ.get("NC_UI_OFFSCREEN") != "1" and not keep_open:
            GLib.timeout_add(360, _show_delayed_drawer)

        def _worker() -> None:
            buf_chunks: list[str] = []
            buf_bytes = 0
            truncated = False
            rc = 0
            try:
                proc = subprocess.Popen(
                    ["bash", "-lc", clean],
                    cwd=os.path.expanduser("~"),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    stdin=subprocess.DEVNULL,
                    text=True,
                    errors="replace",
                    bufsize=1,
                    start_new_session=True,
                )
                self._proc = proc
                if proc.stdout is not None:
                    for raw_ln in proc.stdout:
                        if seq != self._run_seq:
                            break
                        clean_ln = _ANSI_RE.sub("", raw_ln)
                        if not truncated:
                            b_len = len(clean_ln.encode("utf-8", errors="ignore"))
                            if buf_bytes + b_len <= _MAX_OUTPUT_BYTES and len(buf_chunks) < _MAX_OUTPUT_LINES:
                                buf_chunks.append(clean_ln)
                                buf_bytes += b_len
                            else:
                                truncated = True
                                buf_chunks.append("... [output truncated]\n")
                            cur_txt = "".join(buf_chunks).rstrip("\n")
                            GLib.idle_add(lambda s=seq, tx=cur_txt: self._on_run_progress(s, tx))
                rc = proc.wait()
            except Exception as exc:
                rc = 127
                buf_chunks.append(f"{exc}\n")
            finally:
                if seq == self._run_seq:
                    self._proc = None
            dur_ms = int((time.monotonic() - self.run_started_at) * 1000.0)
            final_txt = "".join(buf_chunks).rstrip("\n")
            GLib.idle_add(lambda s=seq, r=rc, d=dur_ms, tx=final_txt, ko=keep_open: self._on_run_finished(s, r, d, tx, ko))

        threading.Thread(target=_worker, daemon=True, name="nc-run-exec").start()

    def _on_run_progress(self, seq: int, txt: str) -> bool:
        if seq != self._run_seq:
            return False
        self.output_text = txt
        if txt and not self.show_output:
            self.show_output = True
        if self._widget is not None:
            self._widget.sync_view()
        return False

    def _on_run_finished(self, seq: int, rc: int, dur_ms: int, txt: str, keep_open: bool) -> bool:
        if seq != self._run_seq:
            return False
        self.running = False
        self.last_rc = rc
        self.last_dur_ms = dur_ms
        self.output_text = txt
        self._stop_anim()
        self.history = record_run_history(self.last_cmd, rc, dur_ms)
        self.suggestions = build_suggestions(self._ensure_widget().get_text(), self.history)

        has_out = bool(txt.strip())
        if rc == 0 and not has_out and not keep_open and dur_ms < 500 and os.environ.get("NC_UI_OFFSCREEN") != "1":
            if self._widget is not None:
                self._widget.sync_view()
            self._cancel_autoclose()
            self._autoclose_tid = GLib.timeout_add(
                220,
                lambda: (self.shell._quit_window(return_to_bar=False) if self.shell else None, False)[1],
            )
            return False

        self.show_output = True
        if self._widget is not None:
            self._widget.sync_view()
        return False

    def on_key_press(self, event) -> bool:
        kv = event.keyval
        st = event.state
        is_ctrl = bool(st & Gdk.ModifierType.CONTROL_MASK)
        is_shift = bool(st & Gdk.ModifierType.SHIFT_MASK)
        w = self._ensure_widget()
        typed = w.get_text()

        if kv == Gdk.KEY_Escape:
            if self.show_output and not self.running:
                self.handle_drawer_action("clear")
                return True
            if self.running:
                self.stop_running()
                return True
            if self.shell is not None:
                self.shell._quit_window(return_to_bar=False)
            return True

        if kv in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            cmd = typed.strip()
            if not cmd and self.suggestions and 0 <= self.sel_idx < len(self.suggestions):
                cmd = self.suggestions[self.sel_idx]["cmd"]
                w.set_text_programmatic(cmd)
            if not cmd:
                return True
            if is_ctrl:
                self.launch_in_ghostty(cmd)
            else:
                self.execute_command(cmd, keep_open=is_shift)
            return True

        if kv in (Gdk.KEY_Tab, Gdk.KEY_KP_Tab, Gdk.KEY_ISO_Left_Tab):
            if self.suggestions:
                if is_shift or kv == Gdk.KEY_ISO_Left_Tab:
                    self.sel_idx = (self.sel_idx - 1) % len(self.suggestions)
                    w.sug_da.queue_draw()
                    w.capsule_da.queue_draw()
                else:
                    idx = self.sel_idx if 0 <= self.sel_idx < len(self.suggestions) else 0
                    self.activate_suggestion(idx, run_if_hist=False)
            return True

        if kv in (Gdk.KEY_Up, Gdk.KEY_KP_Up) and not self.show_output:
            if self.suggestions:
                self.sel_idx = (self.sel_idx - 1) % len(self.suggestions)
                self._preview_selection()
            return True

        if kv in (Gdk.KEY_Down, Gdk.KEY_KP_Down) and not self.show_output:
            if self.suggestions:
                self.sel_idx = (self.sel_idx + 1) % len(self.suggestions)
                self._preview_selection()
            return True

        if is_ctrl and kv in (Gdk.KEY_l, Gdk.KEY_L):
            w.set_text_programmatic("")
            self.on_query_changed("")
            self.handle_drawer_action("clear")
            return True

        if is_ctrl and kv in (Gdk.KEY_c, Gdk.KEY_C) and self.running:
            self.stop_running()
            return True

        return False

    def build_cards(self, canvas: Canvas, force_expanded: bool = False) -> list:
        target_cols = self.get_cols(force_expanded=force_expanded)
        canvas.set_cols(target_cols)

        hdr = Box(
            t("run.title"),
            icon=self.icon,
            actions=[ActionBtn("x", "ui:close", tone="danger_soft")],
            highlighted=True,
            open_bottom=True,
            fixed_width=True,
            min_cols=target_cols,
            max_cols=target_cols,
        )
        foot = Box(
            "",
            highlighted=True,
            open_top=True,
            fixed_width=True,
            min_cols=target_cols,
            max_cols=target_cols,
        )
        return [AsciiCard(hdr, canvas, embedded_widget=self._ensure_widget(), footer_box_model=foot)]

    def on_action(self, uri: str) -> bool:
        return False

    def on_destroy(self) -> None:
        self._cancel_autoclose()
        self._stop_anim()
        self.stop_running()
