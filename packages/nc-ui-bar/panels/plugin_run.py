#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""NC-UI Centered Frameless Overlay — Quick Run One-Shot Shell (`panels/plugin_run.py`)."""

from __future__ import annotations

import json
import math
import os
import re
import shlex
import signal
import subprocess
import threading
import time
import cairo
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Pango", "1.0")
from gi.repository import Gdk, GLib, Gtk, Pango  # noqa: E402

from core import log, probe  # noqa: E402
from core.completion import _catalog_path_bins, _scan_path_matches  # noqa: E402
from core.config import THEME, get_cache_dir, get_quick_run_opts, hex_to_rgba_f  # noqa: E402
from core.i18n import t  # noqa: E402
from core.paths import atomic_write_text  # noqa: E402
from panels.base import BasePanel  # noqa: E402
from ui.canvas import (  # noqa: E402
    Canvas,
    draw_qr_text_cy,
    draw_quick_run_prompt,
    quick_run_font_desc,
    quick_run_scale_metrics,
    rounded_rect_path,
)
from ui.kit import get_semantic_palette  # noqa: E402
from ui.widgets import CustomWidgetCard  # noqa: E402

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_HISTORY_LIMIT = 60
_MAX_OUTPUT_LINES = 400
_MAX_OUTPUT_BYTES = 131072

_STAGE_W = 760
_PAD_X = 16.0
_PAD_Y = 14.0
_PROMPT_H = 60.0

_IC_STOP = "\uf04d"
_IC_COPY = "\uf0c5"
_IC_TERM = "\uf120"
_IC_CLEAR = "\uf00d"

_SHELL_META_RE = re.compile(r"[|&;<>`\n]|\$\(")
_SHELL_WRAPPERS = frozenset({"cd", "export", "sudo", "pkexec", "env", "nohup", "setsid", "exec", "command", "time"})
_DESKTOP_CACHE: dict = {"ts": 0.0, "gui": set(), "tui": set()}


def _extract_desktop_exec_bin(exec_line: str) -> str:
    try:
        toks = shlex.split(exec_line)
    except ValueError:
        toks = exec_line.split()
    for i, tok in enumerate(toks):
        if tok == "env" and i == 0:
            continue
        if "=" in tok and not tok.startswith(("/", "./", "-")):
            continue
        return os.path.basename(tok)
    return ""


def _desktop_app_kinds() -> tuple[set[str], set[str]]:
    now = time.monotonic()
    if now - float(_DESKTOP_CACHE["ts"]) < 60.0 and (_DESKTOP_CACHE["gui"] or _DESKTOP_CACHE["tui"]):
        return _DESKTOP_CACHE["gui"], _DESKTOP_CACHE["tui"]
    gui: set[str] = set()
    tui: set[str] = set()
    app_dirs = (
        "/usr/share/applications",
        "/usr/local/share/applications",
        os.path.expanduser("~/.local/share/applications"),
    )
    for d in app_dirs:
        if not os.path.isdir(d):
            continue
        try:
            entries = os.scandir(d)
        except OSError:
            continue
        with entries:
            for ent in entries:
                if not ent.name.endswith(".desktop") or not ent.is_file():
                    continue
                in_entry = False
                exec_val = ""
                term_val = False
                try:
                    with open(ent.path, "r", encoding="utf-8", errors="ignore") as f:
                        for raw_ln in f:
                            ln = raw_ln.strip()
                            if not ln or ln.startswith("#"):
                                continue
                            if ln.startswith("["):
                                if in_entry:
                                    break
                                in_entry = (ln == "[Desktop Entry]")
                                continue
                            if not in_entry or "=" not in ln:
                                continue
                            k, v = ln.split("=", 1)
                            k = k.strip()
                            if k == "Exec":
                                exec_val = v.strip()
                            elif k == "Terminal":
                                term_val = (v.strip().lower() == "true")
                except OSError:
                    continue
                exe = _extract_desktop_exec_bin(exec_val)
                if not exe:
                    continue
                if term_val:
                    tui.add(exe)
                else:
                    gui.add(exe)
    tui.difference_update(gui)
    _DESKTOP_CACHE.update({"ts": now, "gui": gui, "tui": tui})
    return gui, tui


def _classify_command(cmd: str) -> str:
    clean = str(cmd or "").strip()
    if not clean or _SHELL_META_RE.search(clean):
        return "cli"
    try:
        toks = shlex.split(clean)
    except ValueError:
        toks = clean.split()
    exe = ""
    for tok in toks:
        if "=" in tok and not tok.startswith(("/", "./", "-")):
            continue
        exe = os.path.basename(tok)
        break
    if not exe or exe in _SHELL_WRAPPERS:
        return "cli"
    gui, tui = _desktop_app_kinds()
    if exe in gui:
        return "gui"
    if exe in tui:
        return "tui"
    return "cli"


_SESSION_ENV_VARS = ("WAYLAND_DISPLAY", "DISPLAY", "NIRI_SOCKET", "XDG_CURRENT_DESKTOP", "XDG_SESSION_TYPE")


def _has_user_systemd_session() -> bool:
    if not probe.has_bin("systemd-run"):
        return False
    rt = os.environ.get("XDG_RUNTIME_DIR", "").strip()
    return bool(rt and os.path.exists(os.path.join(rt, "systemd", "private")))


def _with_exec(cmd: str) -> str:
    clean = str(cmd or "").strip()
    if not clean or _SHELL_META_RE.search(clean):
        return clean
    try:
        toks = shlex.split(clean)
    except ValueError:
        toks = clean.split()
    if toks and "=" in toks[0] and not toks[0].startswith(("/", "./", "-")):
        return clean
    return f"exec {clean}"


def _systemd_session_env_args() -> list[str]:
    args: list[str] = []
    for k in _SESSION_ENV_VARS:
        v = os.environ.get(k, "")
        if v:
            args.append(f"--setenv={k}={v}")
    return args


def _spawn_session_unit(argv: list[str], cwd: str) -> None:
    if _has_user_systemd_session():
        try:
            res = subprocess.run(
                [
                    "systemd-run",
                    "--user",
                    "--no-block",
                    "--collect",
                    "--quiet",
                    "--slice=app.slice",
                    "--property=PartOf=graphical-session.target",
                    "--property=ExitType=cgroup",
                    f"--working-directory={cwd}",
                    *_systemd_session_env_args(),
                    "--",
                    *argv,
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=3.0,
            )
            if res.returncode == 0:
                return
        except Exception as exc:
            log.debug(f"systemd-run fallback ({argv}): {exc}")
    proc = subprocess.Popen(
        argv,
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        close_fds=True,
    )
    threading.Thread(target=proc.wait, daemon=True, name="nc-run-reap").start()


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
            if cmd:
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


def _find_tab_completion(query: str, history: list[dict]) -> str | None:
    q = str(query or "")
    qs = q.strip()
    if not qs:
        return history[0]["cmd"] if history else None

    ql = qs.lower()
    for it in history:
        if it["cmd"].lower().startswith(ql) and len(it["cmd"]) > len(qs):
            return it["cmd"]

    parts = q.split()
    has_space = len(parts) > 1 or q.endswith(" ")
    last_tok = "" if q.endswith(" ") else (parts[-1] if parts else "")
    prefix_head = q[: len(q) - len(last_tok)] if last_tok else q

    if has_space or q.startswith(("/", "~/", "./", "../")):
        matches = _scan_path_matches(last_tok or q, mode="any")
        if matches:
            return f"{prefix_head}{matches[0]}" if has_space else matches[0]
        return None

    try:
        bins = _catalog_path_bins()
    except Exception:
        bins = []
    cands = []
    for b in bins:
        name = b[0] if isinstance(b, (tuple, list)) else str(b)
        if name.lower().startswith(ql) and len(name) >= len(qs):
            cands.append(name)
    if cands:
        cands.sort(key=lambda s: (len(s), s))
        return cands[0]
    return None


class _RunStageWidget(Gtk.Box):
    """Frameless Cairo Quick Run prompt stage + optional output drawer."""

    def __init__(self, panel: "Panel"):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.panel = panel
        self.set_size_request(_STAGE_W, -1)
        self.set_halign(Gtk.Align.CENTER)
        self.set_hexpand(False)

        self._hdr_hitboxes: list[tuple[float, float, float, float, str]] = []
        self._hdr_hover_id: str | None = None
        self._scroll_x: float = 0.0

        # Prompt canvas (bar + Morpheus cursor + outer dark-to-transparent gradient)
        _, init_ph, _ = quick_run_scale_metrics(get_quick_run_opts())
        self.prompt_da = Gtk.DrawingArea()
        self.prompt_da.set_size_request(_STAGE_W, int(round(init_ph + 2 * _PAD_Y)))
        self.prompt_da.set_hexpand(True)
        self.prompt_da.set_draw_func(self._draw_prompt)
        p_click = Gtk.GestureClick()
        p_click.connect("pressed", lambda *_a: self.panel.focus_native_entry())
        self.prompt_da.add_controller(p_click)
        self.append(self.prompt_da)

        # Output drawer (ONLY visible when command prints output, errors, runs >360ms, or Shift+Enter)
        self.drawer_ov = Gtk.Overlay()
        self.drawer_ov.set_size_request(_STAGE_W, -1)
        self.drawer_ov.set_visible(False)

        self.drawer_bg_da = Gtk.DrawingArea()
        self.drawer_bg_da.set_hexpand(True)
        self.drawer_bg_da.set_vexpand(True)
        self.drawer_bg_da.set_draw_func(self._draw_drawer_bg)
        self.drawer_ov.set_child(self.drawer_bg_da)

        drawer_fg = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        drawer_fg.set_margin_start(int(_PAD_X))
        drawer_fg.set_margin_end(int(_PAD_X))
        drawer_fg.set_margin_bottom(int(_PAD_Y))

        self.drawer_hdr_da = Gtk.DrawingArea()
        self.drawer_hdr_da.set_hexpand(True)
        self.drawer_hdr_da.set_size_request(-1, 34)
        self.drawer_hdr_da.set_draw_func(self._draw_drawer_header)
        hdr_mot = Gtk.EventControllerMotion()
        hdr_mot.connect("motion", self._on_hdr_motion)
        hdr_mot.connect("leave", self._on_hdr_leave)
        self.drawer_hdr_da.add_controller(hdr_mot)
        hdr_click = Gtk.GestureClick()
        hdr_click.connect("released", self._on_hdr_release)
        self.drawer_hdr_da.add_controller(hdr_click)
        drawer_fg.append(self.drawer_hdr_da)

        self.drawer_sw = Gtk.ScrolledWindow()
        self.drawer_sw.set_hexpand(True)
        self.drawer_sw.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        self.drawer_sw.set_overlay_scrolling(True)
        self.drawer_sw.set_margin_start(14)
        self.drawer_sw.set_margin_end(14)
        self.drawer_sw.set_margin_top(6)
        self.drawer_sw.set_margin_bottom(10)
        self.drawer_sw.set_size_request(-1, 88)

        self.out_view = Gtk.TextView()
        self.out_view.set_name("nc-run-output")
        self.out_view.set_editable(False)
        self.out_view.set_cursor_visible(False)
        self.out_view.set_monospace(True)
        self.out_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.out_buf = self.out_view.get_buffer()
        self.drawer_sw.set_child(self.out_view)
        drawer_fg.append(self.drawer_sw)

        self.drawer_ov.add_overlay(drawer_fg)
        self.drawer_ov.set_measure_overlay(drawer_fg, True)
        self.append(self.drawer_ov)

    def sync_view(self) -> None:
        st = self.panel
        show_out = bool(st.show_output)
        _, prompt_h, _ = quick_run_scale_metrics(get_quick_run_opts())
        # Tighten bottom padding of prompt strip when drawer sits seamlessly underneath
        self.prompt_da.set_size_request(_STAGE_W, int(round(prompt_h + _PAD_Y + (4.0 if show_out else _PAD_Y))))
        self.drawer_ov.set_visible(show_out)

        if show_out:
            txt = st.output_text
            if not txt and not st.running and st.last_rc == 0:
                disp = f"✓ {t('run.out_empty')}"
            else:
                disp = txt
            self.out_buf.set_text(disp)
            n_lines = max(2, len(disp.splitlines()) if disp else 2)
            well_h = max(78, min(250, n_lines * 21 + 16))
            self.drawer_sw.set_size_request(-1, well_h)
            vadj = self.drawer_sw.get_vadjustment()
            if vadj is not None and st.running:
                GLib.idle_add(lambda: (vadj.set_value(max(0.0, vadj.get_upper() - vadj.get_page_size())), False)[1])
            self.drawer_hdr_da.queue_draw()
            self.drawer_bg_da.queue_draw()

        self.prompt_da.queue_draw()
        st.request_shell_refit()

    def _draw_prompt(self, area, cr, width: int, height: int) -> None:
        st = self.panel
        opts = get_quick_run_opts()
        cmd = st.text
        has_cmd = bool(cmd.strip())
        kind = st.get_cmd_kind(cmd) if has_cmd else "cli"
        ghost = st.get_ghost_suffix(cmd) if (opts["ghost"] == "on" and cmd and st.cursor_pos == len(cmd)) else ""
        badge_lbl = t(f"run.hint_{kind}") if (opts["cmd_hint"] == "badge" and has_cmd) else ""
        self._scroll_x = draw_quick_run_prompt(
            cr,
            area.get_pango_context(),
            width,
            height,
            opts=opts,
            cmd=cmd,
            cursor_pos=st.cursor_pos,
            cur_alpha=st.get_cursor_alpha(),
            running=st.running,
            last_rc=st.last_rc,
            show_output=st.show_output,
            cmd_kind=kind,
            ghost=ghost,
            badge_lbl=badge_lbl,
            scroll_x=self._scroll_x,
            pad_x_outer=_PAD_X,
            pad_y=_PAD_Y,
            pal=get_semantic_palette(),
        )

    # ── Output Drawer Draw (matches active frame style + dark outer fade) ────
    def _draw_drawer_bg(self, _area, cr, width: int, height: int) -> None:
        w, h = float(width), float(height)
        if w < 200 or h < 40:
            return
        pal = get_semantic_palette()
        opts = get_quick_run_opts()
        frame_op = float(opts["opacity"])
        acc = pal["fault"] if (not self.panel.running and self.panel.last_rc not in (None, 0)) else pal["intent"]
        bx, by = _PAD_X, 2.0
        bw = w - 2.0 * _PAD_X
        bh = h - _PAD_Y - 2.0

        r = min(14.0, (_PROMPT_H * 0.5) * (float(opts.get("radius_pct", 45)) / 100.0)) if opts["style"] == "glass_capsule" else 6.0
        rounded_rect_path(cr, bx, by, bw, bh, r, outer=True)
        g = cairo.LinearGradient(0.0, by, 0.0, by + bh)
        g.add_color_stop_rgba(0.0, *hex_to_rgba_f(THEME["colors"].get("surface_bg", "#080b0a"), min(1.0, 0.94 * frame_op)))
        g.add_color_stop_rgba(1.0, *hex_to_rgba_f(THEME["colors"].get("surface_bg", "#080b0a"), min(1.0, 0.88 * frame_op)))
        cr.set_source(g)
        cr.fill()
        cr.set_source_rgba(*hex_to_rgba_f(acc if not self.panel.running else pal["structure"], 0.55))
        cr.set_line_width(1.1)
        cr.stroke()

    def _draw_drawer_header(self, area, cr, width: int, height: int) -> None:
        w, h = float(width), float(height)
        self._hdr_hitboxes.clear()
        if w < 160 or h < 20:
            return
        pal = get_semantic_palette()
        pctx = area.get_pango_context()
        st = self.panel

        cy = h * 0.5 + 1.0
        cr.set_source_rgba(*hex_to_rgba_f(pal["structure"], 0.45))
        cr.set_line_width(1.0)
        cr.move_to(10.0, h - 1.0)
        cr.line_to(w - 10.0, h - 1.0)
        cr.stroke()

        if st.running:
            dot_col = pal["attention"]
            badge_lbl = t("run.badge_running")
        elif st.last_rc == 0:
            dot_col = pal["vitality"]
            badge_lbl = t("run.badge_ok")
        else:
            dot_col = pal["fault"]
            badge_lbl = t("run.badge_err", p0=st.last_rc if st.last_rc is not None else "?")

        cr.new_sub_path()
        cr.arc(16.0, cy, 3.5, 0.0, math.tau)
        cr.set_source_rgba(*hex_to_rgba_f(dot_col, 0.96))
        cr.fill()

        fd_h = quick_run_font_desc(10.0, Pango.Weight.BOLD)
        draw_qr_text_cy(cr, pctx, f"{badge_lbl}  ·  {t('run.out_header')}", 27.0, cy, fd_h, pal["schema"], 0.92, max_w=max(120.0, w - 260.0))

        btns = (
            [("clear", _IC_CLEAR, pal["schema"]), ("stop", f"{_IC_STOP} {t('run.btn_stop')}", pal["interrupt"])]
            if st.running
            else [
                ("clear", _IC_CLEAR, pal["schema"]),
                ("ghostty", f"{_IC_TERM} {t('run.btn_ghostty')}", pal["attention"]),
                ("copy", f"{_IC_COPY} {t('run.btn_copy')}", pal["vitality"]),
            ]
        )
        fd_btn = quick_run_font_desc(10.0, Pango.Weight.SEMIBOLD)
        bx_right = w - 10.0
        bh = 22.0
        by = (h - bh) * 0.5
        for bid, blbl, bcol in btns:
            lay_b = Pango.Layout.new(pctx)
            lay_b.set_font_description(fd_btn)
            lay_b.set_text(blbl, -1)
            bw_t, _ = lay_b.get_pixel_size()
            bw_p = max(28.0, float(bw_t) + 16.0)
            bx = bx_right - bw_p
            hov = (self._hdr_hover_id == bid)
            rounded_rect_path(cr, bx, by, bw_p, bh, 5.0)
            cr.set_source_rgba(*hex_to_rgba_f(pal["intent_bg"] if hov else pal["structure_bg"], 0.85 if hov else 0.45))
            cr.fill()
            cr.set_source_rgba(*hex_to_rgba_f(pal["intent"] if hov else bcol, 0.85 if hov else 0.50))
            cr.set_line_width(1.0)
            cr.stroke()
            draw_qr_text_cy(cr, pctx, blbl, bx + bw_p * 0.5, cy, fd_btn, pal["focus"] if hov else bcol, 0.98, align="center")
            self._hdr_hitboxes.append((bx, by, bw_p, bh, bid))
            bx_right = bx - 8.0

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


class Panel(BasePanel):
    """NC-UI Quick Run frameless floating one-shot shell overlay."""

    id = "run"
    icon = "\uf120"
    centered_overlay = True
    frameless_overlay = True
    overlay_top_ratio = 0.22
    prefer_primary_monitor = False
    all_monitors = False
    embedded_entry_mode = True
    supports_expand = False
    hover_highlight = False
    refresh_ms = 0

    def __init__(self, shell=None):
        self.title = t("run.title") if shell is not None else self.id
        opts = get_quick_run_opts()
        self.overlay_top_ratio = {"top": 0.14, "optical": 0.22, "center": None}.get(opts["position"], 0.22)
        self.prefer_primary_monitor = (opts["monitor"] == "primary")
        super().__init__(shell)
        self.history: list[dict] = load_run_history()
        self.hist_browse_idx: int = -1
        self.hist_draft: str = ""
        self.text: str = ""
        self.cursor_pos: int = 0
        self.cursor_on: bool = True
        self._cursor_phase_t0: float = time.monotonic()
        self._cmd_kind_cache: tuple[str, str] = ("", "cli")
        self.show_output: bool = False
        self.output_text: str = ""
        self.running: bool = False
        self.run_pulse: float = 0.0
        self.last_cmd: str = ""
        self.last_rc: int | None = None
        self._proc: subprocess.Popen | None = None
        self._run_seq: int = 0
        self._blink_tid: int | None = None
        self._anim_tid: int | None = None
        self._autoclose_tid: int | None = None
        self._widget: _RunStageWidget | None = None
        self._start_blink()

    def get_cols(self, force_expanded: bool = False) -> int:
        return 76

    def get_max_height(self) -> int:
        return 520

    def get_bar_pill(self) -> dict:
        return {"text": "", "tooltip": "", "class": "module-nc"}

    def get_entry_text(self) -> str:
        return self.text

    def get_cursor_pos(self) -> int:
        return self.cursor_pos

    def _ensure_widget(self) -> _RunStageWidget:
        if self._widget is None:
            self._widget = _RunStageWidget(self)
        return self._widget

    def focus_native_entry(self) -> None:
        if self.shell is not None and hasattr(self.shell, "sync_inline_gtk_entry"):
            self.shell.sync_inline_gtk_entry(self.text, self.cursor_pos, grab_focus=True)

    def request_shell_refit(self) -> None:
        if (
            self.shell is not None
            and getattr(self.shell, "_layout_ready", False)
            and not getattr(self.shell, "_destroyed", False)
            and os.environ.get("NC_UI_OFFSCREEN") != "1"
        ):
            GLib.idle_add(lambda: (self.shell._adjust_scroll_height() if self.shell and not self.shell._destroyed else False, False)[1])

    def get_cmd_kind(self, cmd: str) -> str:
        clean = str(cmd or "").strip()
        if not clean:
            return "cli"
        if self._cmd_kind_cache[0] != clean:
            self._cmd_kind_cache = (clean, _classify_command(clean))
        return self._cmd_kind_cache[1]

    def get_cursor_alpha(self) -> float:
        anim = get_quick_run_opts()["cursor_anim"]
        if os.environ.get("NC_UI_OFFSCREEN") == "1" or anim == "solid":
            return 1.0
        if anim == "blink":
            return 1.0 if self.cursor_on else 0.0
        wave = 0.5 + 0.5 * math.cos((time.monotonic() - self._cursor_phase_t0) * math.tau / 1.06)
        return 0.24 + 0.76 * wave

    def _start_blink(self) -> None:
        if self._blink_tid is not None or os.environ.get("NC_UI_OFFSCREEN") == "1":
            return
        anim = get_quick_run_opts()["cursor_anim"]
        if anim == "solid":
            return
        if anim == "breathe":
            def _breathe() -> bool:
                if not self.running and self._widget is not None:
                    self._widget.prompt_da.queue_draw()
                return True

            self._blink_tid = GLib.timeout_add(33, _breathe)
            return

        def _toggle() -> bool:
            if not self.running:
                self.cursor_on = not self.cursor_on
                if self._widget is not None:
                    self._widget.prompt_da.queue_draw()
            return True

        # Exact 1.06s cycle -> 530ms half-period matching damiano.sarl @keyframes crt-blink
        self._blink_tid = GLib.timeout_add(530, _toggle)

    def _stop_blink(self) -> None:
        if self._blink_tid is not None:
            try:
                GLib.source_remove(self._blink_tid)
            except Exception:
                pass
            self._blink_tid = None

    def _reset_blink_on(self) -> None:
        self.cursor_on = True
        self._cursor_phase_t0 = time.monotonic()
        self._stop_blink()
        self._start_blink()

    def _start_run_anim(self) -> None:
        if self._anim_tid is not None or os.environ.get("NC_UI_OFFSCREEN") == "1":
            return

        def _tick() -> bool:
            if not self.running:
                self._anim_tid = None
                return False
            self.run_pulse = (self.run_pulse + 0.03) % 1.0
            if self._widget is not None:
                self._widget.prompt_da.queue_draw()
            return True

        self._anim_tid = GLib.timeout_add(33, _tick)

    def _stop_run_anim(self) -> None:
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

    def _set_text_both(self, text: str, pos: int = -1) -> None:
        self.text = str(text or "")
        self.cursor_pos = len(self.text) if pos < 0 else max(0, min(len(self.text), int(pos)))
        self._reset_blink_on()
        if self.shell is not None and hasattr(self.shell, "sync_inline_gtk_entry"):
            self.shell.sync_inline_gtk_entry(self.text, self.cursor_pos, grab_focus=True)
        self._ensure_widget().prompt_da.queue_draw()

    def on_entry_sync(self, text: str, cursor_pos: int) -> None:
        self._cancel_autoclose()
        clean = str(text or "")
        if clean != self.text:
            self.hist_browse_idx = -1
        self.text = clean
        self.cursor_pos = max(0, min(len(clean), int(cursor_pos)))
        self._reset_blink_on()
        if not self.running and self.show_output and not clean.strip():
            self.show_output = False
            self.output_text = ""
            self.last_rc = None
        self._ensure_widget().sync_view()

    def get_ghost_suffix(self, typed: str) -> str:
        comp = _find_tab_completion(typed, self.history)
        if comp and comp.lower().startswith(typed.lower()) and len(comp) > len(typed):
            return comp[len(typed) :]
        return ""

    def handle_drawer_action(self, action: str) -> None:
        if action == "stop":
            self.stop_running()
        elif action == "copy":
            disp = Gdk.Display.get_default()
            if disp is not None:
                disp.get_clipboard().set(self.output_text or "")
            if self.shell is not None:
                self.shell.show_toast(t("run.toast_copied"), severity="ok", duration_ms=1600)
        elif action == "ghostty":
            cmd = (self.text.strip() or self.last_cmd).strip()
            if cmd:
                self.launch_in_ghostty(cmd)
        elif action == "clear":
            self.show_output = False
            self.output_text = ""
            self.last_rc = None
            self._ensure_widget().sync_view()
            self.focus_native_entry()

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
        _spawn_session_unit(["ghostty", "-e", "bash", "-lc", term_script], os.path.expanduser("~"))
        if self.shell is not None:
            self.shell._quit_window(return_to_bar=False)

    def launch_detached(self, cmd: str) -> None:
        clean = str(cmd or "").strip()
        if not clean:
            return
        self.history = record_run_history(clean, 0, 0)
        _spawn_session_unit(["bash", "-lc", _with_exec(clean)], os.path.expanduser("~"))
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
        self.output_text = ""
        self.show_output = bool(keep_open)
        started_at = time.monotonic()
        self._start_run_anim()
        self._ensure_widget().sync_view()

        def _worker() -> None:
            chunks: list[str] = []
            n_bytes = 0
            truncated = False
            rc = 0
            try:
                home_dir = os.path.expanduser("~")
                if _has_user_systemd_session() and os.environ.get("NC_UI_OFFSCREEN") != "1":
                    argv = [
                        "systemd-run",
                        "--user",
                        "--scope",
                        "--slice=app.slice",
                        "--property=PartOf=graphical-session.target",
                        "--collect",
                        "--quiet",
                        f"--working-directory={home_dir}",
                        "--",
                        "bash",
                        "-lc",
                        clean,
                    ]
                else:
                    argv = ["bash", "-lc", clean]
                proc = subprocess.Popen(
                    argv,
                    cwd=home_dir,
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
                            continue
                        clean_ln = _ANSI_RE.sub("", raw_ln)
                        if not truncated:
                            bl = len(clean_ln.encode("utf-8", errors="ignore"))
                            if n_bytes + bl <= _MAX_OUTPUT_BYTES and len(chunks) < _MAX_OUTPUT_LINES:
                                chunks.append(clean_ln)
                                n_bytes += bl
                            else:
                                truncated = True
                                chunks.append("... [output truncated]\n")
                            cur_txt = "".join(chunks).rstrip("\n")
                            GLib.idle_add(lambda s=seq, tx=cur_txt: self._on_run_progress(s, tx))
                rc = proc.wait()
            except Exception as exc:
                rc = 127
                chunks.append(f"{exc}\n")
            finally:
                if seq == self._run_seq:
                    self._proc = None
            dur_ms = int((time.monotonic() - started_at) * 1000.0)
            final_txt = "".join(chunks).rstrip("\n")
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
        self.output_text = txt
        self._stop_run_anim()
        self._reset_blink_on()
        self.history = record_run_history(self.last_cmd, rc, dur_ms)

        if rc == 0 and not txt.strip() and not keep_open and os.environ.get("NC_UI_OFFSCREEN") != "1":
            if self._widget is not None:
                self._widget.sync_view()
            self._cancel_autoclose()
            self._autoclose_tid = GLib.timeout_add(
                180,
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

        if kv == Gdk.KEY_Escape:
            if self.show_output and not self.running:
                self.handle_drawer_action("clear")
                return True
            if self.shell is not None:
                self.shell._quit_window(return_to_bar=False)
            return True

        if kv in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            cmd = self.text.strip()
            if not cmd:
                return True
            if is_ctrl:
                self.launch_in_ghostty(cmd)
            elif is_shift:
                self.execute_command(cmd, keep_open=True)
            else:
                kind = _classify_command(cmd)
                if kind == "gui":
                    self.launch_detached(cmd)
                elif kind == "tui":
                    self.launch_in_ghostty(cmd)
                else:
                    self.execute_command(cmd, keep_open=False)
            return True

        if kv in (Gdk.KEY_Tab, Gdk.KEY_KP_Tab):
            comp = _find_tab_completion(self.text, self.history)
            if comp:
                self._set_text_both(comp, len(comp))
            return True

        if kv in (Gdk.KEY_Up, Gdk.KEY_KP_Up) and self.history:
            if self.hist_browse_idx == -1:
                self.hist_draft = self.text
            if self.hist_browse_idx + 1 < len(self.history):
                self.hist_browse_idx += 1
                self._set_text_both(self.history[self.hist_browse_idx]["cmd"], -1)
            return True

        if kv in (Gdk.KEY_Down, Gdk.KEY_KP_Down) and self.history:
            if self.hist_browse_idx > 0:
                self.hist_browse_idx -= 1
                self._set_text_both(self.history[self.hist_browse_idx]["cmd"], -1)
            elif self.hist_browse_idx == 0:
                self.hist_browse_idx = -1
                self._set_text_both(self.hist_draft, -1)
            return True

        if is_ctrl and kv in (Gdk.KEY_l, Gdk.KEY_L):
            self._set_text_both("", 0)
            self.handle_drawer_action("clear")
            return True

        if is_ctrl and kv in (Gdk.KEY_c, Gdk.KEY_C) and self.running:
            self.stop_running()
            return True

        return False

    def build_cards(self, canvas: Canvas, force_expanded: bool = False) -> list:
        canvas.set_cols(self.get_cols(force_expanded=force_expanded))
        return [CustomWidgetCard(self._ensure_widget(), margin_v=0)]

    def on_action(self, uri: str) -> bool:
        return False

    def on_destroy(self) -> None:
        self._run_seq += 1
        self._cancel_autoclose()
        self._stop_blink()
        self._stop_run_anim()
