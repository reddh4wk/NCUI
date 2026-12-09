#!/usr/bin/env python3
"""NC-AI GTK4 + Cairo + Gtk4LayerShell UI: Chat Window (Popup/Column), Gemini Capsule Composer & Retractable Tmux Wing/Drawer."""

from __future__ import annotations

import html
import json
import math
import os
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import cairo
import gi

from ui.gtk4_helpers import (  # noqa: E402
    clear_children,
    drain_events,
    init_gtk4_layer_shell,
    iter_children,
    pixbuf_to_texture,
    render_widget_to_png,
    spawn_broadway,
    stop_broadway,
    wait_main_loop,
)

HAS_LAYER_SHELL = init_gtk4_layer_shell()
gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("Graphene", "1.0")
gi.require_version("Pango", "1.0")
from gi.repository import Gdk, GdkPixbuf, GLib, Graphene, Gtk, Pango  # noqa: E402

if HAS_LAYER_SHELL:
    from gi.repository import Gtk4LayerShell  # noqa: E402
else:
    Gtk4LayerShell = None

from core import probe  # noqa: E402
from core.ai_config import (  # noqa: E402
    AI_WORKER_SOCK,
    RUNTIME_DIR,
    ensure_runtime_dir,
    get_bar_icon_glyph,
    get_effective_model_prefs,
    get_provider_cfg,
    get_provider_tool_default,
    load_ai_cfg,
    save_ai_cfg,
    short_model_name,
)
from core.ai_providers import discover_providers, get_provider_optional  # noqa: E402
from core.ai_tmux import get_tmux_broker  # noqa: E402
from core.ai_worker import ensure_worker_running, worker_request  # noqa: E402
from core.config import (  # noqa: E402
    THEME,
    get_box_opacity,
    get_concentric_inner_radius,
    get_config_dir,
    get_effective_font_size_pt,
    get_effective_layout_margins,
    get_effective_ui_scale,
    get_effective_window_bg,
    get_effective_window_radius,
    get_layout_margins,
    get_surface_bg_rgb,
    get_tiled_push_niri,
    hex_to_rgba_f,
    reload_theme_in_place,
    update_active_display_metrics,
)
from core.i18n import get_active_language, t  # noqa: E402
from core.paths import find_bin  # noqa: E402
from panels.cc_engine_resources import close_embedded_tui, get_or_start_tui_session  # noqa: E402
from ui.canvas import rounded_rect_path  # noqa: E402
from ui.embedded_tui import EmbeddedTuiWidget  # noqa: E402
from ui.kit import get_semantic_palette  # noqa: E402

UI_IPC_SOCK = RUNTIME_DIR / "ui.sock"
UI_PID_FILE = RUNTIME_DIR / "ui.pid"
_CODE_FENCE_RE = re.compile(r"```([a-zA-Z0-9_+-]*)\n(.*?)```", re.DOTALL)
_DEEPLINK_RE = re.compile(r"\[([^\]]+)\]\((ncui:open_cc:[a-z0-9_]+:[a-z0-9_]+)\)")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^\s)]+)\)")
_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
_BOLD_RE = re.compile(r"\*\*([^*\n]+)\*\*")
_ITALIC_RE = re.compile(r"(?<!\*)\*([^*\n]+)\*(?!\*)")


def _resolve_focused_output_info() -> tuple[Any, int, int, str]:
    """Resolve currently focused Niri output to (Gdk.Monitor, logical_w, logical_h, output_name)."""
    disp = Gdk.Display.get_default()
    n_x = n_y = None
    n_w = n_h = 0
    n_name = ""
    if os.environ.get("NIRI_SOCKET") and shutil.which("niri"):
        ok, out = probe.run_cmd(["niri", "msg", "-j", "focused-output"], timeout=0.6)
        if ok and out.strip():
            try:
                data = json.loads(out) or {}
                n_name = str(data.get("name") or "")
                log = data.get("logical") or {}
                if log.get("width") and log.get("height"):
                    n_w, n_h = int(log["width"]), int(log["height"])
                    n_x, n_y = log.get("x"), log.get("y")
            except Exception:
                pass
    mons = disp.get_monitors() if disp is not None else None
    n_mon = mons.get_n_items() if mons is not None else 0
    if mons is not None and n_mon > 0:
        if n_x is not None and n_y is not None:
            for i in range(n_mon):
                mon = mons.get_item(i)
                if mon is not None:
                    g = mon.get_geometry()
                    if g.x == int(n_x) and g.y == int(n_y):
                        return mon, (n_w or int(g.width)), (n_h or int(g.height)), n_name
        mon = mons.get_item(0)
        if mon is not None:
            g = mon.get_geometry()
            return mon, (n_w or int(g.width)), (n_h or int(g.height)), n_name
    return None, (n_w or 1920), (n_h or 1080), n_name


def _resolve_focused_monitor() -> tuple[Any, int, int]:
    """Resolve currently focused Niri output to Gdk.Monitor + logical (width, height)."""
    mon, w, h, _ = _resolve_focused_output_info()
    return mon, w, h


def _font_family() -> str:
    return str(THEME.get("typography", {}).get("font_family") or "JetBrainsMono Nerd Font")


def _ascii_cfg() -> dict[str, Any]:
    return THEME.get("ascii") or {}


def _box_style() -> str:
    return str(_ascii_cfg().get("box_style", "rounded") or "rounded").strip().lower()


def _title_wrap(text: str) -> str:
    tb = _ascii_cfg().get("title_brackets") or ["[ ", " ]"]
    l_br = str(tb[0]) if len(tb) >= 2 else "[ "
    r_br = str(tb[1]) if len(tb) >= 2 else " ]"
    return f"{l_br}{text}{r_br}"


def _button_brackets() -> tuple[str, str]:
    bb = _ascii_cfg().get("button_brackets") or ["[", "]"]
    if len(bb) >= 2:
        return str(bb[0]), str(bb[1])
    return "[", "]"


def _pill_dots() -> tuple[str, str]:
    pd = _ascii_cfg().get("pill_dots") or ["◆", "◇"]
    return (str(pd[0]), str(pd[1])) if len(pd) >= 2 else ("◆", "◇")


def _collapse_glyph(expanded: bool) -> str:
    ci = _ascii_cfg().get("collapsible_icons") or ["▼", "▶"]
    if len(ci) >= 2:
        return str(ci[0] if expanded else ci[1])
    return "▼" if expanded else "▶"


_AI_ALNUM_RE = re.compile(r"[A-Za-z0-9\u00C0-\u024F]")
_AI_PUA_LEAD_RE = re.compile(r"^([\ue000-\uf8ff\U000f0000-\U0010ffff])\s+(.+)$")


class _AiOpticalLabel(Gtk.Label):
    """Gtk.Label subclass that centers glyphs optically by cap-height (text) or ink rect (icons/symbols)."""

    _cap_cache: dict[tuple[str, int], float] = {}

    def __init__(self, text: str = "", *, markup: str = "", xalign: float = 0.5) -> None:
        super().__init__()
        self.set_single_line_mode(True)
        self.set_xalign(xalign)
        self.set_valign(Gtk.Align.FILL)
        if markup:
            self.set_markup(markup)
        elif text:
            self.set_text(text)

    @classmethod
    def _cap_half_height(cls, pango_ctx: Pango.Context, font_desc: Pango.FontDescription) -> float:
        key = (font_desc.to_string(), int(pango_ctx.get_serial()))
        cached = cls._cap_cache.get(key)
        if cached is not None:
            return cached
        ref = Pango.Layout.new(pango_ctx)
        ref.set_font_description(font_desc)
        ref.set_text("H0", -1)
        ink, _log = ref.get_extents()
        base = ref.get_baseline() / Pango.SCALE
        if ink.height > 0:
            cap_mid = base - (ink.y + ink.height / 2.0) / Pango.SCALE
        else:
            cap_mid = base * 0.5
        cls._cap_cache[key] = cap_mid
        return cap_mid

    def do_snapshot(self, snapshot: Gtk.Snapshot) -> None:
        w, h = self.get_width(), self.get_height()
        if w <= 0 or h <= 0:
            return
        layout = self.get_layout()
        if layout is None:
            return

        parent = self.get_parent()
        if isinstance(parent, Gtk.Button):
            target_mid = h / 2.0
        elif isinstance(parent, Gtk.Box) and isinstance(parent.get_parent(), Gtk.Button):
            ok, pt = self.compute_point(parent, Graphene.Point().init(0.0, 0.0))
            target_mid = (parent.get_height() / 2.0) - (float(pt.y) if ok else 0.0)
        else:
            target_mid = h / 2.0

        ink, log = layout.get_extents()
        plain = layout.get_text() or ""
        if _AI_ALNUM_RE.search(plain):
            base = layout.get_baseline() / Pango.SCALE
            optical_mid = base - self._cap_half_height(layout.get_context(), self._resolved_font_desc(layout))
        elif ink.height > 0:
            optical_mid = (ink.y + ink.height / 2.0) / Pango.SCALE
        else:
            optical_mid = (log.y + log.height / 2.0) / Pango.SCALE

        ly = math.floor(target_mid - optical_mid + 0.5)
        if abs(self.get_xalign() - 0.5) < 0.05 and ink.width > 0 and "\n" not in plain:
            lx = math.floor((w - ink.width / Pango.SCALE) / 2.0 - (ink.x / Pango.SCALE) + 0.5)
        else:
            ox, _oy = self.get_layout_offsets()
            lx = float(ox)
        snapshot.save()
        snapshot.translate(Graphene.Point().init(float(lx), float(ly)))
        snapshot.append_layout(layout, self.get_color())
        snapshot.restore()

    @staticmethod
    def _resolved_font_desc(layout: Pango.Layout) -> Pango.FontDescription:
        return layout.get_font_description() or layout.get_context().get_font_description()


def _set_ai_btn_content(btn: Gtk.Button, raw_label: str, *, bracketed: bool = True) -> None:
    """Replace button child with optically aligned `_AiOpticalLabel` segments & `structure` brackets."""
    btn.set_child(None)
    s = str(raw_label or "").strip()
    if s.startswith("[") and s.endswith("]") and len(s) >= 2:
        s = s[1:-1].strip()
    if not s:
        return

    b_l, b_r = _button_brackets() if bracketed else ("", "")
    has_brk = bool(b_l or b_r)

    def _mk_brk(txt: str) -> _AiOpticalLabel:
        lb = _AiOpticalLabel(txt)
        lb.add_css_class("nc-ai-bracket")
        return lb

    hb = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
    hb.set_halign(Gtk.Align.CENTER)
    hb.set_valign(Gtk.Align.FILL)
    if has_brk and b_l:
        hb.append(_mk_brk(b_l))

    m_lead = _AI_PUA_LEAD_RE.match(s)
    if m_lead:
        ic = _AiOpticalLabel(m_lead.group(1))
        ic.set_margin_end(5)
        if has_brk and b_l:
            ic.set_margin_start(1)
        hb.append(ic)
        tx = _AiOpticalLabel(m_lead.group(2), xalign=0.0)
        hb.append(tx)
    elif has_brk and len(s) == 1 and ord(s) >= 0xE000:
        ic = _AiOpticalLabel(s)
        ic.set_margin_start(1)
        ic.set_margin_end(1)
        hb.append(ic)
    else:
        tx = _AiOpticalLabel(s, xalign=0.5)
        hb.append(tx)

    if has_brk and b_r:
        rb = _mk_brk(b_r)
        if m_lead:
            rb.set_margin_start(1)
        hb.append(rb)

    btn.set_child(hb)


def _make_ai_btn(label: str, cb, extra_cls: str = "", *, bracketed: bool = True) -> Gtk.Button:
    b = Gtk.Button()
    b.add_css_class("nc-ai-btn")
    if extra_cls:
        b.add_css_class(extra_cls)
    _set_ai_btn_content(b, label, bracketed=bracketed)
    b.connect("clicked", cb)
    return b


def _parse_rgba(color_str: str, alpha_override: float | None = None) -> tuple[float, float, float, float]:
    s = str(color_str or "#3b4252").strip()
    if s.startswith("rgba(") and s.endswith(")"):
        parts = [p.strip() for p in s[5:-1].split(",")]
        if len(parts) == 4:
            r, g, b, a = float(parts[0]) / 255.0, float(parts[1]) / 255.0, float(parts[2]) / 255.0, float(parts[3])
            return r, g, b, (alpha_override if alpha_override is not None else a)
    if s.startswith("rgb(") and s.endswith(")"):
        parts = [p.strip() for p in s[4:-1].split(",")]
        if len(parts) == 3:
            return float(parts[0]) / 255.0, float(parts[1]) / 255.0, float(parts[2]) / 255.0, (1.0 if alpha_override is None else alpha_override)
    hx = s.lstrip("#")
    if len(hx) >= 6:
        r = int(hx[0:2], 16) / 255.0
        g = int(hx[2:4], 16) / 255.0
        b = int(hx[4:6], 16) / 255.0
        a = (int(hx[6:8], 16) / 255.0) if len(hx) == 8 else 1.0
        return r, g, b, (alpha_override if alpha_override is not None else a)
    return 0.35, 0.4, 0.45, (1.0 if alpha_override is None else alpha_override)


def _trace_rect(cr: cairo.Context, x: float, y: float, w: float, h: float, r: float) -> None:
    if w > 0.5 and h > 0.5:
        rounded_rect_path(cr, x, y, w, h, r, outer=True)


def _child_cutout_spans(container: Gtk.Widget, row: Gtk.Widget, pad: float = 4.0) -> list[tuple[float, float]]:
    spans: list[tuple[float, float]] = []
    for ch in iter_children(row):
        if not ch.get_visible() or getattr(ch, "_nc_is_spacer", False):
            continue
        cw = ch.get_width()
        if cw <= 1:
            continue
        ok, pt = ch.compute_point(container, Graphene.Point().init(0.0, 0.0))
        if not ok:
            continue
        cx = float(pt.x)
        spans.append((cx - pad, cx + float(cw) + pad))
    if not spans:
        return []
    spans.sort()
    merged: list[tuple[float, float]] = [spans[0]]
    for s0, s1 in spans[1:]:
        if s0 <= merged[-1][1] + 2.0:
            merged[-1] = (merged[-1][0], max(merged[-1][1], s1))
        else:
            merged.append((s0, s1))
    return merged


class _AiRuleBar(Gtk.Box):
    """NC-UI Cairo hairline divider with EVEN_ODD cutouts around its left/right widgets."""

    def __init__(self, *, color_key: str = "structure", spacing: int = 4) -> None:
        super().__init__(orientation=Gtk.Orientation.HORIZONTAL, spacing=spacing)
        self._color_key = color_key

    def do_snapshot(self, snapshot: Gtk.Snapshot) -> None:
        w = float(self.get_width())
        h = float(self.get_height())
        if w > 4.0 and h > 2.0:
            pal = get_semantic_palette()
            r, g, b, a = _parse_rgba(pal.get(self._color_key, pal["structure"]))
            bs = _box_style()
            y_mid = math.floor(h * 0.5) + 0.5
            spans = _child_cutout_spans(self, self, pad=4.0)

            cr = snapshot.append_cairo(Graphene.Rect().init(0.0, 0.0, w, h))
            cr.save()
            cr.set_fill_rule(cairo.FillRule.EVEN_ODD)
            cr.rectangle(0.0, 0.0, w, h)
            for sx0, sx1 in spans:
                cr.rectangle(max(0.0, sx0), 0.0, max(0.0, sx1 - sx0), h)
            cr.clip()

            cr.set_source_rgba(r, g, b, a)
            cr.set_line_width(1.0)
            if bs == "dashed":
                cr.set_dash([4.0, 2.5])
            if bs == "double":
                cr.move_to(0.5, y_mid - 1.5)
                cr.line_to(w - 0.5, y_mid - 1.5)
                cr.move_to(0.5, y_mid + 1.5)
                cr.line_to(w - 0.5, y_mid + 1.5)
            else:
                cr.move_to(0.5, y_mid)
                cr.line_to(w - 0.5, y_mid)
            cr.stroke()
            cr.restore()
        Gtk.Box.do_snapshot(self, snapshot)


class _AiCairoBox(Gtk.Box):
    """NC-UI Cairo framed card with live `THEME` palette/surface/opacity/radius resolution."""

    def __init__(
        self,
        *,
        border_color_key: str = "structure",
        surface: str = "none",
        bg_alpha_scale: float = 1.0,
        header_row: Gtk.Box | None = None,
        left_accent_only: bool = False,
        spacing: int = 4,
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=spacing)
        self._border_color_key = border_color_key
        self._surface = surface
        self._bg_alpha_scale = float(bg_alpha_scale)
        self._header_row = header_row
        self._left_accent_only = left_accent_only

    def set_border_color_key(self, key: str) -> None:
        if self._border_color_key != key:
            self._border_color_key = key
            self.queue_draw()

    def _resolve_bg_rgba(self, pal: dict[str, str]) -> tuple[float, float, float, float] | None:
        if self._surface == "none":
            return None
        if self._surface == "box":
            sr, sg, sb = get_surface_bg_rgb()
            a = max(0.35, min(0.92, float(get_box_opacity()) * self._bg_alpha_scale))
            return sr / 255.0, sg / 255.0, sb / 255.0, a
        if self._surface == "intent_tint":
            r, g, b, _ = _parse_rgba(pal["intent"])
            return r, g, b, 0.06 * self._bg_alpha_scale
        if self._surface == "attention_tint":
            r, g, b, _ = _parse_rgba(pal["attention"])
            return r, g, b, 0.07 * self._bg_alpha_scale
        if self._surface == "fault_tint":
            r, g, b, _ = _parse_rgba(pal["fault"])
            return r, g, b, 0.10 * self._bg_alpha_scale
        return None

    def do_snapshot(self, snapshot: Gtk.Snapshot) -> None:
        w = float(self.get_width())
        h = float(self.get_height())
        if w > 4.0 and h > 4.0:
            pal = get_semantic_palette()
            br, bg_c, bb, ba = _parse_rgba(pal.get(self._border_color_key, pal["structure"]))
            bs = _box_style()
            rad = min(6.0, float(get_concentric_inner_radius())) if bs in ("rounded", "dashed") else 0.0
            bg_rgba = self._resolve_bg_rgba(pal)
            cr = snapshot.append_cairo(Graphene.Rect().init(0.0, 0.0, w, h))

            if self._left_accent_only:
                cr.save()
                if bg_rgba and bg_rgba[3] > 0.001:
                    cr.set_source_rgba(*bg_rgba)
                    _trace_rect(cr, 0.0, 0.0, w, h, min(4.0, rad))
                    cr.fill()
                cr.set_source_rgba(br, bg_c, bb, 0.92)
                cr.rectangle(0.0, 2.0, 2.5, max(2.0, h - 4.0))
                cr.fill()
                cr.restore()
            else:
                x0 = 0.5
                x1 = w - 0.5
                y_bot = h - 0.5
                cutouts: list[tuple[float, float]] = []
                cut_h = 0.0
                if self._header_row is not None and self._header_row.get_visible():
                    ok, pt = self._header_row.compute_point(self, Graphene.Point().init(0.0, 0.0))
                    hy = float(pt.y) if ok else 0.0
                    hh = max(12.0, float(self._header_row.get_height()))
                    y_top = math.floor(hy + hh * 0.5) + 0.5
                    cut_h = hy + hh + 2.0
                    cutouts = _child_cutout_spans(self, self._header_row, pad=4.0)
                else:
                    y_top = 0.5

                bw = max(2.0, x1 - x0)
                bh = max(2.0, y_bot - y_top)

                cr.save()
                if bg_rgba and bg_rgba[3] > 0.001:
                    cr.set_source_rgba(*bg_rgba)
                    _trace_rect(cr, x0, y_top, bw, bh, rad)
                    cr.fill()

                if cutouts and cut_h > 0.0:
                    cr.set_fill_rule(cairo.FillRule.EVEN_ODD)
                    cr.rectangle(0.0, 0.0, w, h)
                    for sx0, sx1 in cutouts:
                        cr.rectangle(max(0.0, sx0), 0.0, max(0.0, sx1 - sx0), cut_h)
                    cr.clip()

                cr.set_source_rgba(br, bg_c, bb, ba)
                cr.set_line_width(1.0)
                if bs == "dashed":
                    cr.set_dash([4.0, 2.5])
                _trace_rect(cr, x0, y_top, bw, bh, rad)
                cr.stroke()
                if bs == "double" and bw > 8.0 and bh > 8.0:
                    _trace_rect(cr, x0 + 2.5, y_top + 2.5, bw - 5.0, bh - 5.0, 0.0)
                    cr.stroke()
                cr.restore()
        Gtk.Box.do_snapshot(self, snapshot)


def _make_spacer() -> Gtk.Box:
    sp = Gtk.Box()
    sp.set_hexpand(True)
    sp._nc_is_spacer = True
    return sp


def _hex_to_css_rgba(hex_c: str, alpha: float) -> str:
    r, g, b, _ = hex_to_rgba_f(hex_c, fallback=(13 / 255.0, 15 / 255.0, 20 / 255.0))
    return f"rgba({round(r * 255)},{round(g * 255)},{round(b * 255)},{alpha:.3f})"


def _build_ai_css() -> str:
    p = get_semantic_palette()
    typo = THEME.get("typography") or {}
    geom = THEME.get("geometry") or {}
    cols = THEME.get("colors") or {}
    ff = _font_family()
    fpt = get_effective_font_size_pt()
    fw = str(typo.get("font_weight") or "bold").strip() or "normal"
    win_bg = get_effective_window_bg()
    rad = int(round(get_effective_window_radius()))
    bw = int(geom.get("window_border_width", 1))
    bc = str(cols.get("window_border") or p["structure"])
    sr, sg, sb = get_surface_bg_rgb()
    box_a = max(0.70, min(0.98, float(get_box_opacity())))
    pop_bg = f"rgba({sr},{sg},{sb},{max(0.96, box_a):.3f})"
    bs = _box_style()
    inner_rad = max(0, int(round(get_concentric_inner_radius()))) if bs in ("rounded", "dashed") else 0

    return f"""
    window.nc-ai-win {{
        background-color: transparent;
        font-family: '{ff}', 'Font Awesome 6 Free', 'Font Awesome 6 Brands', 'Symbols Nerd Font', monospace;
        font-size: {fpt}pt;
        font-weight: {fw};
        font-feature-settings: "liga" 0, "clig" 0, "dlig" 0, "hlig" 0;
        color: {p['focus_val']};
    }}
    window.nc-ai-win, window.nc-ai-win *,
    window.nc-ai-win button, window.nc-ai-win button:hover,
    window.nc-ai-win button:active, window.nc-ai-win button:focus,
    window.nc-ai-win button:backdrop, window.nc-ai-win button:disabled,
    window.nc-ai-win label {{
        text-shadow: none;
        outline: none;
    }}
    .nc-ai-frame, .nc-ai-wing-frame {{
        background-color: {win_bg};
        border: {bw}px solid {bc};
        border-radius: {rad}px;
    }}
    scrolledwindow, viewport {{
        background: transparent;
        background-color: transparent;
        border: none;
    }}
    .nc-ai-title {{
        color: {p['focus']};
    }}
    .nc-ai-muted {{
        color: {p['schema']};
        font-size: 0.92em;
    }}
    /* Golden Standard Channel 1-3: resting brackets=structure, zero resting fill on ActionBtn */
    .nc-ai-btn, .nc-ai-btn label {{
        background-image: none;
        background-color: transparent;
        border: none;
        border-radius: {inner_rad}px;
        padding: 4px 6px;
        color: {p['schema']};
        font-weight: {fw};
        min-height: 24px;
        min-width: 0;
        box-shadow: none;
        text-shadow: none;
    }}
    .nc-ai-btn label {{
        padding: 0;
        min-height: 0;
        color: inherit;
    }}
    .nc-ai-btn label.nc-ai-bracket {{
        color: {p['structure']};
    }}
    .nc-ai-btn:hover {{
        color: {p['focus']};
        background-color: {p['structure_bg']};
    }}
    .nc-ai-btn:hover label.nc-ai-bracket {{
        color: {p['focus']};
    }}
    .nc-ai-btn-active {{
        color: {p['intent']};
        background-color: {p['intent_bg']};
    }}
    .nc-ai-btn-active label.nc-ai-bracket {{
        color: {p['intent']};
    }}
    .nc-ai-btn-apply {{
        color: {p['vitality']};
    }}
    .nc-ai-btn-apply:hover {{
        background-color: {p['vitality_bg']};
    }}
    .nc-ai-btn-warn {{
        color: {p['attention']};
    }}
    .nc-ai-btn-warn:hover {{
        background-color: {p['attention_bg']};
    }}
    .nc-ai-btn-danger {{
        color: {p['interrupt_rest']};
    }}
    .nc-ai-btn-danger:hover {{
        color: {p['interrupt']};
        background-color: {p['interrupt_bg']};
    }}
    .nc-ai-entry {{
        background-image: none;
        background-color: rgba({sr},{sg},{sb},0.78);
        color: {p['focus']};
        caret-color: {p['intent']};
        border: 1px solid {p['structure']};
        border-radius: {inner_rad}px;
        padding: 4px 8px;
        font-family: '{ff}', 'Symbols Nerd Font', monospace;
        box-shadow: none;
    }}
    .nc-ai-entry:focus {{
        border-color: {p['intent']};
        background-color: {p['intent_bg']};
    }}
    .nc-ai-chip {{
        background-image: none;
        background-color: {p['intent_bg']};
        border: none;
        border-radius: {inner_rad}px;
        padding: 3px 8px;
        color: {p['intent']};
        font-size: 0.90em;
        min-height: 22px;
        box-shadow: none;
        text-shadow: none;
    }}
    .nc-ai-chip:hover {{
        color: {p['focus']};
    }}
    .nc-ai-chip-att {{
        background-color: {p['structure_bg']};
        color: {p['focus_val']};
    }}
    .nc-ai-composer-text, .nc-ai-composer-text text {{
        background-color: transparent;
        color: {p['focus']};
        caret-color: {p['intent']};
        font-family: '{ff}', 'Symbols Nerd Font', monospace;
    }}
    /* Golden Law §3.2: Send ActionBtn has zero resting fill; live Stop/Mic-Live hold state fill */
    .nc-ai-icon-send {{
        color: {p['vitality']};
        background-color: transparent;
    }}
    .nc-ai-icon-send:hover {{
        color: {p['vitality']};
        background-color: {p['vitality_bg']};
    }}
    .nc-ai-icon-mic-live {{
        color: {p['fault']};
        background-color: {p['fault_bg']};
    }}
    .nc-ai-icon-mic-live:hover {{
        color: {p['fault']};
        background-color: {_hex_to_css_rgba(p['fault'], 0.24)};
    }}
    .nc-ai-icon-stop {{
        color: {p['interrupt']};
        background-color: {p['interrupt_bg']};
    }}
    .nc-ai-icon-stop:hover {{
        color: {p['interrupt']};
        background-color: {_hex_to_css_rgba(p['interrupt'], 0.24)};
    }}
    /* Floating Popovers (Overlay treatment §5.2: focus border, opaque >= 0.96, concentric radius) */
    .nc-ai-popover {{
        background-color: {pop_bg};
        border: {bw}px solid {p['focus']};
        border-radius: {inner_rad}px;
        padding: 6px;
        box-shadow: 0 6px 20px rgba(0, 0, 0, 0.72);
    }}
    .nc-ai-menu-item {{
        background-image: none;
        background-color: transparent;
        border: none;
        border-radius: {inner_rad}px;
        padding: 6px 10px;
        color: {p['focus_val']};
        min-height: 28px;
        box-shadow: none;
        text-shadow: none;
    }}
    .nc-ai-menu-item:hover {{
        background-color: {p['structure_bg']};
        color: {p['focus']};
    }}
    .nc-ai-menu-item-on {{
        background-color: {p['intent_bg']};
        color: {p['intent']};
    }}
    .nc-ai-sep {{
        background-color: {p['structure']};
        min-height: 1px;
        margin: 4px 4px;
    }}
    .nc-ai-handle {{
        background-color: transparent;
        min-width: 6px;
    }}
    .nc-ai-handle:hover {{
        background-color: {p['intent_bg']};
    }}
    scrollbar, scrollbar contents, scrollbar trough {{
        background: transparent;
        min-width: 4px;
        min-height: 0px;
        margin: 0px;
        padding: 0px;
        border: none;
    }}
    scrollbar slider, scrollbar.overlay-indicator slider {{
        background-color: {_hex_to_css_rgba(p['schema'], 0.35)};
        border-radius: 4px;
        min-width: 4px;
        min-height: 24px;
        margin: 0px;
        padding: 0px;
        border: none;
    }}
    scrollbar slider:hover, scrollbar slider:active {{
        background-color: {p['intent']};
    }}
    """


def _copy_clipboard(text: str) -> None:
    if probe.has_bin("wl-copy"):
        probe.copy_clipboard(text)
        return
    disp = Gdk.Display.get_default()
    if disp is not None:
        disp.get_clipboard().set(text)


_CLIP_IMAGE_MIMES: tuple[tuple[str, str], ...] = (
    ("image/png", ".png"),
    ("image/jpeg", ".jpg"),
    ("image/webp", ".webp"),
)


def _read_wayland_clipboard() -> dict[str, Any] | None:
    """Read image (`png`/`jpeg`/`webp`) or text from Wayland clipboard (`wl-paste`)."""
    if shutil.which("wl-paste"):
        ok_t, types_raw = probe.run_cmd(["wl-paste", "--list-types"], timeout=1.5)
        types = set((types_raw or "").splitlines()) if ok_t else set()
        for mime, ext in _CLIP_IMAGE_MIMES:
            if mime not in types:
                continue
            try:
                raw = subprocess.check_output(["wl-paste", "--type", mime], timeout=2.5)
                if raw:
                    ensure_runtime_dir()
                    p = RUNTIME_DIR / f"clip_{secrets.token_hex(4)}{ext}"
                    p.write_bytes(raw)
                    return {"kind": "file", "path": str(p), "name": p.name, "mime": mime}
            except Exception:
                pass
        ok_txt, txt = probe.run_cmd(["wl-paste", "--no-newline"], timeout=1.5)
        if ok_txt and txt:
            return {"kind": "text_snippet", "name": f"clipboard ({len(txt)}c)", "text": txt[:120_000]}
    return None


def _open_in_editor(content: str, suffix: str = ".md") -> None:
    ensure_runtime_dir()
    p = RUNTIME_DIR / f"scratch_{time.strftime('%H%M%S')}_{secrets.token_hex(2)}{suffix}"
    p.write_text(content, encoding="utf-8")
    ok, _ = probe.open_in_editor(str(p))
    if not ok:
        probe.spawn_bg(["xdg-open", str(p)])


def _md_inline_to_pango(text: str, pal: dict[str, str]) -> str:
    esc = html.escape(text)
    esc = _DEEPLINK_RE.sub(
        lambda m: f"<a href='{html.escape(m.group(2))}'><span color='{pal['intent']}'>↗ {m.group(1)}</span></a>",
        esc,
    )
    esc = _MD_LINK_RE.sub(
        lambda m: f"<a href='{html.escape(m.group(2))}'><span color='{pal['intent']}'><u>{m.group(1)}</u></span></a>",
        esc,
    )
    esc = _INLINE_CODE_RE.sub(
        lambda m: f"<span background='{pal['structure_bg']}' color='{pal['focus']}'> {m.group(1)} </span>",
        esc,
    )
    esc = _BOLD_RE.sub(lambda m: f"<span color='{pal['focus']}'>{m.group(1)}</span>", esc)
    esc = _ITALIC_RE.sub(lambda m: f"<i>{m.group(1)}</i>", esc)
    return esc


# ---------------------------------------------------------------------------
# Reusable Multi-Lane Observable Tmux Rack Widget (hosted in Wing OR Bar Drawer)
# ---------------------------------------------------------------------------

class TmuxRackWidget(Gtk.Box):
    """Displays live `tmux -S ncui-ai` lanes via NC-UI's `EmbeddedTuiWidget` (Split Live or Tabs)."""

    def __init__(
        self,
        *,
        on_close,
        on_switch_mode,
        on_resize_step,
        is_bar_drawer: bool = False,
        offscreen_mock: bool = False,
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.add_css_class("nc-ai-wing-frame")
        self._on_close = on_close
        self._on_switch_mode = on_switch_mode
        self._on_resize_step = on_resize_step
        self._is_bar_drawer = is_bar_drawer
        self._offscreen_mock = offscreen_mock
        self._active_tab_lane = ""
        self._maximized_lane = ""
        self._lanes_cache: list[dict[str, Any]] = []
        self._tui_widgets: dict[str, EmbeddedTuiWidget] = {}

        # Header (NC-UI Cairo rule bar) — ellipsizable title + compact icon controls so wing never overflows allocated width
        self._hdr = _AiRuleBar(spacing=4)
        self._hdr.set_margin_start(10)
        self._hdr.set_margin_end(10)
        self._hdr.set_margin_top(8)
        self._hdr.set_margin_bottom(4)
        self._title_lbl = Gtk.Label()
        self._title_lbl.add_css_class("nc-ai-title")
        self._title_lbl.set_xalign(0.0)
        self._title_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        self._title_lbl.set_width_chars(6)
        self._title_lbl.set_max_width_chars(24)
        self._title_lbl.set_hexpand(True)
        self._hdr.append(self._title_lbl)

        self._btn_layout = self._mk_btn("", self._toggle_layout)
        self._btn_mode = self._mk_btn(
            "\uf0db" if is_bar_drawer else "\uf2d2",
            lambda *_: self._on_switch_mode(),
        )
        self._btn_mode.set_tooltip_text(t("cc_ai.chat_drawer_lateral") if is_bar_drawer else t("cc_ai.chat_drawer_bar"))
        self._btn_w_minus = self._mk_btn("-W", lambda *_: self._on_resize_step(-80, 0))
        self._btn_w_plus = self._mk_btn("+W", lambda *_: self._on_resize_step(+80, 0))
        self._btn_stop_all = self._mk_btn("\uf04d", self._stop_all, "nc-ai-btn-warn")
        self._btn_stop_all.set_tooltip_text(t("cc_ai.btn_stop_lanes"))
        self._btn_kill_all = self._mk_btn("\uf1f8", self._kill_all, "nc-ai-btn-danger")
        self._btn_kill_all.set_tooltip_text(t("cc_ai.btn_kill_lanes"))
        self._btn_close = self._mk_btn("\uf00d", lambda *_: self._on_close(), "nc-ai-btn-danger")
        self._btn_close.set_tooltip_text(t("common.close"))

        for b in (self._btn_layout, self._btn_mode, self._btn_w_minus, self._btn_w_plus, self._btn_stop_all, self._btn_kill_all, self._btn_close):
            self._hdr.append(b)
        self.append(self._hdr)

        # Tab strip (visible when layout == 'tabs' or >3 lanes)
        self._tab_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self._tab_bar.set_margin_start(10)
        self._tab_bar.set_margin_end(10)
        self._tab_bar.set_margin_top(2)
        self._tab_bar.set_margin_bottom(2)
        self.append(self._tab_bar)

        # Lanes host container
        self._lanes_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self._lanes_box.set_margin_start(10)
        self._lanes_box.set_margin_end(10)
        self._lanes_box.set_margin_top(4)
        self._lanes_box.set_margin_bottom(10)
        self._lanes_box.set_vexpand(True)
        self.append(self._lanes_box)

        self.refresh_lanes()

    @staticmethod
    def _mk_btn(label: str, cb, extra_cls: str = "") -> Gtk.Button:
        return _make_ai_btn(label, cb, extra_cls)

    def _toggle_layout(self, *_a) -> None:
        cfg = load_ai_cfg()
        cur = cfg["tmux_drawer"].get("layout", "split")
        cfg["tmux_drawer"]["layout"] = "tabs" if cur == "split" else "split"
        save_ai_cfg(cfg)
        self._maximized_lane = ""
        self.refresh_lanes()

    def _stop_all(self, *_a) -> None:
        worker_request({"cmd": "tmux_interrupt_all"}, timeout=2.0, auto_start=False)
        get_tmux_broker().interrupt_all()
        self.refresh_lanes()

    def _kill_all(self, *_a) -> None:
        for tid in list(self._tui_widgets.keys()):
            close_embedded_tui(tid)
        self._tui_widgets.clear()
        get_tmux_broker().kill_all_lanes()
        worker_request({"cmd": "tmux_kill_all"}, timeout=2.0, auto_start=False)
        self.refresh_lanes()

    def _pop_out_lane(self, lane_id: str) -> None:
        probe.open_terminal(get_tmux_broker().attach_argv(lane_id))

    def refresh_lanes(self, lanes: list[dict[str, Any]] | None = None) -> None:
        cfg = load_ai_cfg()
        td = cfg["tmux_drawer"]
        layout_mode = str(td.get("layout") or "split")
        _set_ai_btn_content(self._btn_layout, "\uf0db" if layout_mode == "split" else "\uf0c9")
        self._btn_layout.set_tooltip_text(t("cc_ai.tlay_split") if layout_mode == "split" else t("cc_ai.tlay_tabs"))

        if self._offscreen_mock:
            lanes_list = [
                {"id": "ai_lane_1", "target": "local", "sandbox": "bwrap-ro+devpts+cgroup", "busy": True, "pids": 2, "last_cmd": "journalctl -p 3 -b -n 20"},
                {"id": "ai_lane_2", "target": "ssh:nasus", "sandbox": "bwrap+devpts+cgroup", "busy": False, "pids": 1, "last_cmd": "docker ps --format 'table {{.Names}}\\t{{.Status}}'"},
            ]
        else:
            lanes_list = list(lanes) if lanes is not None else get_tmux_broker().list_lanes()
        self._lanes_cache = lanes_list
        full_title = f"\uf120 {t('cc_ai.chat_drawer_title')} ({len(lanes_list)})"
        self._title_lbl.set_text(_title_wrap(full_title))
        self._title_lbl.set_tooltip_text(full_title)

        # Clean previous children
        clear_children(self._tab_bar)
        clear_children(self._lanes_box)

        if not lanes_list:
            self._tab_bar.set_visible(False)
            empty = Gtk.Label(label=t("cc_ai.chat_drawer_empty"))
            empty.add_css_class("nc-ai-muted")
            empty.set_wrap(True)
            empty.set_valign(Gtk.Align.CENTER)
            empty.set_halign(Gtk.Align.CENTER)
            empty.set_vexpand(True)
            empty.set_margin_top(20)
            empty.set_margin_bottom(20)
            self._lanes_box.append(empty)
            return

        ids = [ln["id"] for ln in lanes_list]
        if self._active_tab_lane not in ids:
            self._active_tab_lane = ids[0]
        if self._maximized_lane and self._maximized_lane not in ids:
            self._maximized_lane = ""

        use_tabs = (layout_mode == "tabs") or (len(lanes_list) > 3) or bool(self._maximized_lane)
        if use_tabs:
            self._tab_bar.set_visible(True)
            sel_id = self._maximized_lane or self._active_tab_lane
            for ln in lanes_list:
                lid = ln["id"]
                dot = "●" if ln.get("busy") else "○"
                b = self._mk_btn(
                    f"{dot} {lid} ({ln.get('target', 'local')})",
                    lambda _w, x=lid: self._select_tab(x),
                    "nc-ai-btn-active" if lid == sel_id else "",
                )
                self._tab_bar.append(b)
            visible_lanes = [ln for ln in lanes_list if ln["id"] == sel_id]
        else:
            self._tab_bar.set_visible(False)
            visible_lanes = lanes_list

        w_px = max(380, int(td.get("width_px", 660)) - 22)
        per_h = max(180, 560 // max(1, len(visible_lanes)))
        font_pt = float(td.get("font_size_pt", 9.0))
        broker = get_tmux_broker()

        dot_on, dot_off = _pill_dots()
        for ln in visible_lanes:
            lid = ln["id"]
            lh = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
            lh.set_margin_start(10)
            lh.set_margin_end(10)
            st_dot = dot_on if ln.get("busy") else dot_off
            lane_info = f"{st_dot} {lid} · {ln.get('target', 'local')} · {ln.get('pids', 0)} PID"
            info_lbl = Gtk.Label(label=_title_wrap(lane_info))
            info_lbl.set_xalign(0.0)
            info_lbl.set_ellipsize(Pango.EllipsizeMode.END)
            info_lbl.set_width_chars(6)
            info_lbl.set_tooltip_text(lane_info)
            info_lbl.add_css_class("nc-ai-muted")
            info_lbl.set_hexpand(True)
            lh.append(info_lbl)

            if len(lanes_list) > 1:
                mx_lbl = "⤡" if self._maximized_lane == lid else "⤢"
                lh.append(self._mk_btn(mx_lbl, lambda _w, x=lid: self._toggle_max(x)))
            b_pop = self._mk_btn("\uf08e", lambda _w, x=lid: self._pop_out_lane(x))
            b_pop.set_tooltip_text(t("cc_ai.chat_drawer_popout"))
            b_stp = self._mk_btn("\uf04d", lambda _w, x=lid: (broker.interrupt_lane(x), self.refresh_lanes()), "nc-ai-btn-warn")
            b_stp.set_tooltip_text(t("cc_ai.btn_stop"))
            b_kil = self._mk_btn("\uf1f8", lambda _w, x=lid: self._kill_one(x), "nc-ai-btn-danger")
            b_kil.set_tooltip_text(t("cc_ai.btn_kill"))
            lh.append(b_pop)
            lh.append(b_stp)
            lh.append(b_kil)

            card = _AiCairoBox(border_color_key="structure", surface="box", bg_alpha_scale=0.85, header_row=lh, spacing=4)
            card.append(lh)

            if self._offscreen_mock:
                mock_term = Gtk.Label()
                mock_term.set_xalign(0.0)
                mock_term.set_yalign(0.0)
                mock_term.set_wrap(True)
                mock_term.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
                mock_term.set_selectable(False)
                mock_term.set_margin_start(10)
                mock_term.set_margin_end(10)
                mock_term.set_margin_top(8)
                mock_term.set_margin_bottom(8)
                pal = get_semantic_palette()
                cmd_s = html.escape(ln.get("last_cmd", ""))
                sample_out = (
                    "Dec 03 03:38:11 nightcity kernel: nvme0n1: healthy (34°C)\n"
                    "Dec 03 03:38:12 nightcity systemd[1]: All units nominal."
                    if lid == "ai_lane_1"
                    else "NAMES              STATUS\nnasus-bot          Up 4 days (healthy)\njellyfin           Up 12 days"
                )
                mock_term.set_markup(
                    f"<span color='{pal['intent']}'><b>── [03:42:10] {html.escape(ln['target'])} $ {cmd_s} ──</b></span>\n"
                    f"<span color='{pal['focus_val']}'>{html.escape(sample_out)}</span>\n"
                    f"<span color='{pal['schema']}'>── exit=0 · /dev/pts isolated (0 host PTYs visible) ──</span>"
                )
                mock_term.set_vexpand(True)
                card.append(mock_term)
            else:
                tui_id = f"ai_{lid}"
                rows = max(10, per_h // 16)
                cols = max(72, (w_px - 24) // 8)
                sess = get_or_start_tui_session(tui_id, broker.attach_argv(lid), rows=rows, cols=cols)
                w = EmbeddedTuiWidget(
                    tui_id=tui_id,
                    session=sess,
                    map_width=w_px,
                    char_w=8.0,
                    target_height_px=per_h,
                    mouse_reporting=False,
                    show_cursor=True,
                    font_size_pt=font_pt,
                    flush=True,
                )
                self._tui_widgets[tui_id] = w
                w.set_vexpand(True)
                card.append(w)

            card.set_vexpand(True)
            self._lanes_box.append(card)

    def _select_tab(self, lane_id: str) -> None:
        self._active_tab_lane = lane_id
        if self._maximized_lane:
            self._maximized_lane = lane_id
        self.refresh_lanes(self._lanes_cache)

    def _toggle_max(self, lane_id: str) -> None:
        self._maximized_lane = "" if self._maximized_lane == lane_id else lane_id
        self.refresh_lanes(self._lanes_cache)

    def _kill_one(self, lane_id: str) -> None:
        close_embedded_tui(f"ai_{lane_id}")
        self._tui_widgets.pop(f"ai_{lane_id}", None)
        get_tmux_broker().kill_lane(lane_id)
        worker_request({"cmd": "tmux_kill_lane", "lane_id": lane_id}, timeout=2.0, auto_start=False)
        self.refresh_lanes()


# ---------------------------------------------------------------------------
# Standalone Bar/Corner Tmux Drawer Window (works even when Chat is closed!)
# ---------------------------------------------------------------------------

class AiTmuxDrawerWindow(Gtk.Window):
    def __init__(
        self,
        *,
        anchor_x: int | None = None,
        on_switch_to_lateral=None,
        offscreen_mock: bool = False,
    ) -> None:
        super().__init__(title="NC-AI Tmux Drawer")
        self.add_css_class("nc-ai-win")
        self.set_decorated(False)

        self._anchor_x = anchor_x
        self._on_switch_to_lateral = on_switch_to_lateral
        self._offscreen_mock = offscreen_mock

        self.rack = TmuxRackWidget(
            on_close=lambda: self.set_visible(False),
            on_switch_mode=self._switch_mode,
            on_resize_step=self._resize_step,
            is_bar_drawer=True,
            offscreen_mock=offscreen_mock,
        )
        self.set_child(self.rack)
        self._apply_geometry()
        kc = Gtk.EventControllerKey.new()
        kc.connect("key-pressed", self._on_key)
        self.add_controller(kc)

    def _on_key(self, _ctrl, keyval: int, _keycode: int, _state: Gdk.ModifierType) -> bool:
        if keyval == Gdk.KEY_Escape:
            self.set_visible(False)
            return True
        return False

    def _switch_mode(self) -> None:
        cfg = load_ai_cfg()
        cfg["tmux_drawer"]["mode"] = "lateral"
        save_ai_cfg(cfg)
        self.set_visible(False)
        if callable(self._on_switch_to_lateral):
            self._on_switch_to_lateral()

    def _resize_step(self, dw: int, dh: int) -> None:
        cfg = load_ai_cfg()
        td = cfg["tmux_drawer"]
        if dw:
            td["width_px"] = max(420, min(1380, int(td["width_px"]) + dw))
        if dh:
            td["height_pct"] = max(30, min(95, int(td["height_pct"]) + dh))
        save_ai_cfg(cfg)
        self._apply_geometry()
        self.rack.refresh_lanes()

    def _apply_geometry(self) -> None:
        cfg = load_ai_cfg()
        td = cfg["tmux_drawer"]
        mon, mon_w, mon_h = _resolve_focused_monitor()
        _, outer_m = get_layout_margins()
        w = max(340, min(max(340, mon_w - 2 * outer_m - 20), int(td.get("width_px", 660))))
        h = max(240, min(max(240, mon_h - 2 * outer_m - 52), int(mon_h * int(td.get("height_pct", 55)) / 100)))
        self.set_size_request(w, h)
        self.set_default_size(w, h)

        if not HAS_LAYER_SHELL or Gtk4LayerShell is None or os.environ.get("NC_UI_OFFSCREEN") == "1":
            return
        if not Gtk4LayerShell.is_layer_window(self):
            Gtk4LayerShell.init_for_window(self)
            Gtk4LayerShell.set_namespace(self, "nc-ai-tmux")
            Gtk4LayerShell.set_layer(self, Gtk4LayerShell.Layer.TOP)
            Gtk4LayerShell.set_keyboard_mode(self, Gtk4LayerShell.KeyboardMode.ON_DEMAND)
        Gtk4LayerShell.set_exclusive_zone(self, 0)
        if mon is not None and not self.get_visible():
            Gtk4LayerShell.set_monitor(self, mon)

        anc = str(td.get("anchor") or "under_icon")
        for edge in (Gtk4LayerShell.Edge.TOP, Gtk4LayerShell.Edge.BOTTOM, Gtk4LayerShell.Edge.LEFT, Gtk4LayerShell.Edge.RIGHT):
            Gtk4LayerShell.set_anchor(self, edge, False)
            Gtk4LayerShell.set_margin(self, edge, 0)

        if anc.startswith("bottom_"):
            Gtk4LayerShell.set_anchor(self, Gtk4LayerShell.Edge.BOTTOM, True)
            Gtk4LayerShell.set_margin(self, Gtk4LayerShell.Edge.BOTTOM, outer_m)
            if anc == "bottom_left":
                Gtk4LayerShell.set_anchor(self, Gtk4LayerShell.Edge.LEFT, True)
                Gtk4LayerShell.set_margin(self, Gtk4LayerShell.Edge.LEFT, outer_m)
            else:
                Gtk4LayerShell.set_anchor(self, Gtk4LayerShell.Edge.RIGHT, True)
                Gtk4LayerShell.set_margin(self, Gtk4LayerShell.Edge.RIGHT, outer_m)
        else:
            Gtk4LayerShell.set_anchor(self, Gtk4LayerShell.Edge.TOP, True)
            Gtk4LayerShell.set_margin(self, Gtk4LayerShell.Edge.TOP, outer_m)
            if anc == "top_left":
                Gtk4LayerShell.set_anchor(self, Gtk4LayerShell.Edge.LEFT, True)
                Gtk4LayerShell.set_margin(self, Gtk4LayerShell.Edge.LEFT, outer_m)
            elif anc == "top_right":
                Gtk4LayerShell.set_anchor(self, Gtk4LayerShell.Edge.RIGHT, True)
                Gtk4LayerShell.set_margin(self, Gtk4LayerShell.Edge.RIGHT, outer_m)
            elif anc == "top_center":
                pass  # Centered horizontally when only TOP anchored
            else:
                # under_icon
                Gtk4LayerShell.set_anchor(self, Gtk4LayerShell.Edge.LEFT, True)
                cx = self._anchor_x if self._anchor_x is not None else (mon_w - w // 2 - outer_m)
                left_m = max(outer_m, min(mon_w - w - outer_m, int(cx - w // 2)))
                Gtk4LayerShell.set_margin(self, Gtk4LayerShell.Edge.LEFT, left_m)


# ---------------------------------------------------------------------------
# Main NC-AI Chat Window (Popup / Side Column + Lateral Tmux Wing + Gemini Capsule)
# ---------------------------------------------------------------------------

class AiChatWindow(Gtk.Window):
    def __init__(
        self,
        *,
        anchor_x: int | None = None,
        force_mode: str = "",
        offscreen_mode: str = "",
    ) -> None:
        super().__init__(title="NC-AI Assistant")
        self.add_css_class("nc-ai-win")
        self.set_decorated(False)

        self._anchor_x = anchor_x
        self._offscreen_mode = offscreen_mode
        self._cfg = load_ai_cfg()
        if force_mode in ("column", "popup"):
            self._cfg["ui"]["window_mode"] = force_mode
            save_ai_cfg(self._cfg)

        self._theme_mtime = self._read_theme_mtime()
        prefs_prov = get_provider_optional(str(self._cfg["provider"].get("active") or ""))
        self._provider_id = prefs_prov.id if prefs_prov else str(self._cfg["provider"].get("active") or "gemini")
        p_cfg = get_provider_cfg(self._cfg, self._provider_id)
        prefs = get_effective_model_prefs(self._cfg, self._provider_id)
        self._model = str(prefs.get("default_model") or "")
        self._thinking_level = str(p_cfg.get("thinking_level") or "medium")
        self._active_mode = "chat"
        self._tools = self._init_tools_for_provider(prefs_prov)
        self._attachments: list[dict[str, Any]] = []
        self._streaming = False
        self._queued_msgs: list[dict[str, Any]] = []
        self._queue_expanded = True
        self._editing_queue_id = ""
        self._session: dict[str, Any] = {"id": "", "title": "New Chat", "ephemeral": False, "messages": []}
        self._streaming_msg: dict[str, Any] | None = None
        self._pending_confirms: list[dict[str, Any]] = []
        self._lanes: list[dict[str, Any]] = []
        self._usage = {"in_tokens": 0, "out_tokens": 0, "thought_tokens": 0}
        self._thought_expanded: dict[str, bool] = {}

        # Voice recording state (Gemini Web style dictation into composer)
        self._rec_proc: subprocess.Popen | None = None
        self._rec_wav_path: Path | None = None
        self._transcribing = False

        # Resize drag & LayerShell window-state tracking
        self._drag_kind: str = ""
        self._drag_timer_id: int = 0
        self._drag_excl_timer_id: int = 0
        self._packed_side: str = ""
        self._last_alloc_w: int = 0
        self._last_anchor_sig: tuple[Any, ...] | None = None
        self._last_excl_zone: int = -1
        self._target_excl_zone: int = 0
        self._last_monitor: Any = None
        self._last_output_name: str = ""
        self._prev_niri_win_id: int | None = None
        self._realign_seq: int = 0
        self._tiled_push: bool = get_tiled_push_niri(fresh=True)

        # Active popover state ("plus" | "model" | "chats" | "")
        self._open_popover = ""
        self._wing_visible = (offscreen_mode == "wing")

        # Optional standalone Bar-Docked Tmux Drawer
        self._bar_drawer = AiTmuxDrawerWindow(
            anchor_x=anchor_x,
            on_switch_to_lateral=lambda: self.set_tmux_visible(True),
            offscreen_mock=bool(offscreen_mode),
        )

        # Build Root Layout (zero spacing so exact total_w matches handles + panels)
        self._root_hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        self.set_child(self._root_hbox)

        self._wing_widget = TmuxRackWidget(
            on_close=lambda: self.set_tmux_visible(False),
            on_switch_mode=self._switch_tmux_to_bar,
            on_resize_step=self._resize_wing_step,
            is_bar_drawer=False,
            offscreen_mock=bool(offscreen_mode),
        )
        self._wing_widget.set_visible(False)

        self._split_handle = self._make_drag_handle("wing")
        self._split_handle.set_visible(False)
        self._chat_handle = self._make_drag_handle("chat")
        self._chat_handle.set_visible(False)

        # Main Chat Frame (Gtk.Overlay so +, Model and Chats popovers float cleanly above composer)
        self._chat_overlay = Gtk.Overlay()
        self._chat_overlay.set_hexpand(True)
        self._chat_frame = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self._chat_frame.add_css_class("nc-ai-frame")
        self._chat_overlay.set_child(self._chat_frame)

        self._build_header()
        self._build_message_stream()
        self._build_composer()
        self._build_popover_layer()

        self._pack_horizontal_layout()
        self._apply_window_geometry(for_show=False)
        win_kc = Gtk.EventControllerKey.new()
        win_kc.connect("key-pressed", self._on_key_press)
        self.add_controller(win_kc)
        self.connect("unmap", lambda *_: self._on_window_unmap())
        self.connect("close-request", lambda *_: (self.hide_chat(), True)[1])
        self.connect("destroy", lambda *_: self._clear_exclusive_zone())

        if offscreen_mode:
            self._populate_offscreen_demo()
        else:
            self._start_worker_subscription()

    def _make_drag_handle(self, kind: str) -> Gtk.Box:
        eb = Gtk.Box()
        eb.add_css_class("nc-ai-handle")
        eb.set_size_request(6, -1)
        eb.set_cursor_from_name("ew-resize")
        drag = Gtk.GestureDrag.new()
        drag.set_button(1)
        drag.connect("drag-begin", self._on_handle_press, kind)
        drag.connect("drag-update", self._on_handle_motion, kind)
        drag.connect("drag-end", self._on_handle_release)
        drag.connect("cancel", self._on_handle_release)
        eb.add_controller(drag)
        return eb

    def _on_handle_press(self, _gesture, _start_x: float, _start_y: float, kind: str) -> None:
        self._drag_kind = kind

    def _on_handle_motion(self, _gesture, offset_x: float, _offset_y: float, kind: str) -> None:
        if self._drag_kind != kind:
            return
        dx = int(round(float(offset_x)))
        if dx == 0:
            return
        side = str(self._cfg["ui"].get("column_side") or "right")
        is_right = (side == "right")
        delta = -dx if is_right else dx
        _mon, mon_w, _mon_h = _resolve_focused_monitor()
        _, outer_m = get_layout_margins()
        max_total = max(420, mon_w - 2 * outer_m - 120)
        if kind == "wing":
            chat_w = int(self._cfg["ui"].get("column_width_px", 540))
            max_w = max(420, min(1380, max_total - chat_w - 12))
            self._cfg["tmux_drawer"]["width_px"] = max(420, min(max_w, int(self._cfg["tmux_drawer"].get("width_px", 660)) + delta))
        else:
            self._cfg["ui"]["column_width_px"] = max(380, min(min(1100, max_total), int(self._cfg["ui"].get("column_width_px", 540)) + delta))
        if not self._drag_timer_id:
            self._drag_timer_id = GLib.timeout_add(30, self._flush_drag_resize)
        if self._drag_excl_timer_id:
            GLib.source_remove(self._drag_excl_timer_id)
        self._drag_excl_timer_id = GLib.timeout_add(70, self._flush_drag_excl)

    def _flush_drag_resize(self) -> bool:
        self._drag_timer_id = 0
        self._apply_window_geometry(defer_excl=True)
        return False

    def _flush_drag_excl(self) -> bool:
        self._drag_excl_timer_id = 0
        self._apply_window_geometry(defer_excl=False)
        return False

    def _cancel_drag(self, save_if_active: bool = False) -> None:
        was_drag = bool(self._drag_kind)
        self._drag_kind = ""
        if self._drag_timer_id:
            try:
                GLib.source_remove(self._drag_timer_id)
            except Exception:
                pass
            self._drag_timer_id = 0
        if self._drag_excl_timer_id:
            try:
                GLib.source_remove(self._drag_excl_timer_id)
            except Exception:
                pass
            self._drag_excl_timer_id = 0
        if was_drag and save_if_active:
            self._apply_window_geometry(defer_excl=False)
            save_ai_cfg(self._cfg)

    def _on_handle_release(self, *_args) -> None:
        was_drag = bool(self._drag_kind)
        self._cancel_drag(save_if_active=True)
        if was_drag and self._is_niri_push_active():
            self._schedule_niri_realign(opened=True, refocus_ai=False)

    def _pack_horizontal_layout(self, force: bool = False) -> None:
        side = str(self._cfg["ui"].get("column_side") or "right").strip().lower()
        if side not in ("left", "right"):
            side = "right"
        if not force and side == self._packed_side:
            return
        self._packed_side = side
        clear_children(self._root_hbox)
        if side == "right":
            # [split_handle] [wing_widget] [chat_handle] [chat_overlay]
            self._root_hbox.append(self._split_handle)
            self._root_hbox.append(self._wing_widget)
            self._root_hbox.append(self._chat_handle)
            self._root_hbox.append(self._chat_overlay)
        else:
            # [chat_overlay] [chat_handle] [wing_widget] [split_handle]
            self._root_hbox.append(self._chat_overlay)
            self._root_hbox.append(self._chat_handle)
            self._root_hbox.append(self._wing_widget)
            self._root_hbox.append(self._split_handle)

    def _mk_btn(self, label: str, cb, extra_cls: str = "") -> Gtk.Button:
        return _make_ai_btn(label, cb, extra_cls)

    def _build_header(self) -> None:
        hdr = _AiRuleBar(spacing=4)
        hdr.set_margin_start(10)
        hdr.set_margin_end(10)
        hdr.set_margin_top(8)
        hdr.set_margin_bottom(4)

        self._btn_chats = self._mk_btn("\uf0c9", lambda *_: self._toggle_popover("chats"))
        self._btn_chats.set_tooltip_text(t("cc_ai.chat_history"))
        self._btn_new = self._mk_btn("+", lambda *_: self._new_chat())
        self._btn_new.set_tooltip_text(t("cc_ai.chat_new"))
        hdr.append(self._btn_chats)
        hdr.append(self._btn_new)

        hdr.append(_make_spacer())

        self._btn_tmux = self._mk_btn("\uf120 0", lambda *_: self.toggle_tmux_drawer())
        self._btn_tmux.set_tooltip_text(t("cc_ai.chat_tmux"))
        self._btn_mode = self._mk_btn("", lambda *_: self._toggle_window_mode())
        self._btn_cc = self._mk_btn("\uf013", lambda *_: self._open_cc_ai())
        self._btn_cc.set_tooltip_text(t("cc_ai.chat_settings"))
        self._btn_close = self._mk_btn("\uf00d", lambda *_: self.hide_chat(), "nc-ai-btn-danger")

        for b in (self._btn_tmux, self._btn_mode, self._btn_cc, self._btn_close):
            hdr.append(b)
        self._chat_frame.append(hdr)

    def _build_message_stream(self) -> None:
        self._scroll = Gtk.ScrolledWindow()
        self._scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self._scroll.set_vexpand(True)
        self._msg_vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self._msg_vbox.set_margin_start(12)
        self._msg_vbox.set_margin_end(12)
        self._msg_vbox.set_margin_top(6)
        self._msg_vbox.set_margin_bottom(8)
        self._scroll.set_child(self._msg_vbox)
        self._chat_frame.append(self._scroll)

    def _build_composer(self) -> None:
        wrap = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self._composer_wrap = wrap
        wrap.set_margin_start(10)
        wrap.set_margin_end(10)
        wrap.set_margin_top(4)
        wrap.set_margin_bottom(10)

        # Active chips row (attachments + active Gemini modes/tools + voice status)
        self._chips_box = Gtk.FlowBox()
        self._chips_box.set_selection_mode(Gtk.SelectionMode.NONE)
        self._chips_box.set_row_spacing(4)
        self._chips_box.set_column_spacing(6)
        self._chips_box.set_visible(False)
        wrap.append(self._chips_box)

        # Antigravity-style Queued Messages Cairo Card (visible only when messages are queued)
        self._queue_holder = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self._queue_holder.set_visible(False)
        wrap.append(self._queue_holder)

        # NC-UI Cairo TUI 2-Row Composer (Row 1: full-width TextView, Row 2: [+] ... [Model · Level ⌄] [🎤/↑])
        self._composer_frame = _AiCairoBox(border_color_key="structure", surface="box", bg_alpha_scale=0.88, spacing=2)
        self._last_composer_h = 0
        self._composer_needs_scroll = False
        self._composer_sync_queued = False

        # Row 1: Full-width multi-line composer with exact pixel-height tracking (zero premature line clipping)
        tv_overlay = Gtk.Overlay()
        tv_overlay.set_margin_start(6)
        tv_overlay.set_margin_end(6)
        tv_overlay.set_margin_top(4)
        self._tv_scroll = Gtk.ScrolledWindow()
        self._tv_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.NEVER)
        self._tv_scroll.set_propagate_natural_height(False)
        self._tv_scroll.set_size_request(-1, 30)

        self._textview = Gtk.TextView()
        self._textview.add_css_class("nc-ai-composer-text")
        self._textview.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self._textview.set_top_margin(5)
        self._textview.set_bottom_margin(4)
        self._textview.set_left_margin(4)
        self._textview.set_right_margin(4)
        self._textbuf = self._textview.get_buffer()
        self._textbuf.connect("changed", self._on_composer_changed)
        tv_kc = Gtk.EventControllerKey.new()
        tv_kc.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        tv_kc.connect("key-pressed", self._on_composer_key)
        self._textview.add_controller(tv_kc)
        tv_fc = Gtk.EventControllerFocus.new()
        tv_fc.connect("enter", self._on_composer_focus_in)
        tv_fc.connect("leave", lambda *_: self._composer_frame.set_border_color_key("structure"))
        self._textview.add_controller(tv_fc)
        self._tv_scroll.set_child(self._textview)
        tv_overlay.set_child(self._tv_scroll)

        prov = get_provider_optional(str(self._cfg["provider"].get("active") or ""))
        ph_txt = t("cc_ai.chat_placeholder_prov", p0=prov.short_name) if prov else t("cc_ai.chat_placeholder")
        self._placeholder_lbl = Gtk.Label(label=f"› {ph_txt}")
        self._placeholder_lbl.add_css_class("nc-ai-muted")
        self._placeholder_lbl.set_halign(Gtk.Align.START)
        self._placeholder_lbl.set_valign(Gtk.Align.START)
        self._placeholder_lbl.set_margin_start(5)
        self._placeholder_lbl.set_margin_top(5)
        self._placeholder_lbl.set_can_target(False)
        tv_overlay.add_overlay(self._placeholder_lbl)

        self._composer_frame.append(tv_overlay)

        # Row 2: Action toolbar ([+] left ... [Model · Level ⌄] [🎤/↑] right)
        self._pill_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self._pill_box.set_margin_start(6)
        self._pill_box.set_margin_end(6)
        self._pill_box.set_margin_top(0)
        self._pill_box.set_margin_bottom(5)
        self._composer_frame.append(self._pill_box)

        self._btn_plus = self._mk_btn("+", lambda *_: self._toggle_popover("plus"))
        self._btn_plus.set_valign(Gtk.Align.CENTER)
        self._pill_box.append(self._btn_plus)

        self._pill_box.append(_make_spacer())

        # Combined NC-UI bracket `[Model · Level ⌄]` trigger
        self._btn_model = Gtk.Button()
        self._btn_model.add_css_class("nc-ai-btn")
        self._btn_model.set_valign(Gtk.Align.CENTER)
        self._model_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        self._model_box.set_halign(Gtk.Align.CENTER)
        self._model_box.set_valign(Gtk.Align.FILL)
        self._btn_model.set_child(self._model_box)
        self._btn_model.connect("clicked", lambda *_: self._toggle_popover("model"))
        self._pill_box.append(self._btn_model)

        # Far-right Mic (empty) / Send (has text) / Stop (streaming) button
        self._btn_right = Gtk.Button()
        self._btn_right.add_css_class("nc-ai-btn")
        self._btn_right.set_valign(Gtk.Align.CENTER)
        self._btn_right.connect("clicked", self._on_right_btn_clicked)
        self._pill_box.append(self._btn_right)

        wrap.append(self._composer_frame)
        self._chat_frame.append(wrap)

        self._refresh_composer_controls()

    def _build_popover_layer(self) -> None:
        self._pop_holder = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self._pop_holder.set_visible(False)
        self._chat_overlay.add_overlay(self._pop_holder)

    def _close_popover(self) -> None:
        self._open_popover = ""
        clear_children(self._pop_holder)
        self._pop_holder.set_visible(False)
        _set_ai_btn_content(self._btn_plus, "+")

    def _toggle_popover(self, kind: str) -> None:
        if self._open_popover == kind:
            self._close_popover()
            return
        self._close_popover()
        self._open_popover = kind
        if kind == "plus":
            _set_ai_btn_content(self._btn_plus, "×")
            self._build_plus_popover()
        elif kind == "model":
            self._build_model_popover()
        elif kind == "chats":
            self._build_chats_popover()

    def _mk_menu_row(self, icon: str, text: str, cb, active: bool = False) -> Gtk.Button:
        b = Gtk.Button()
        b.add_css_class("nc-ai-menu-item")
        if active:
            b.add_css_class("nc-ai-menu-item-on")
        hb = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        hb.set_valign(Gtk.Align.FILL)
        ic = _AiOpticalLabel(icon, xalign=0.5)
        ic.set_size_request(18, -1)
        lb = _AiOpticalLabel(text, xalign=0.0)
        lb.set_hexpand(True)
        hb.append(ic)
        hb.append(lb)
        if active:
            dot_on, _ = _pill_dots()
            chk = _AiOpticalLabel(dot_on, xalign=0.5)
            chk.set_size_request(14, -1)
            chk.set_margin_start(6)
            hb.append(chk)
        b.set_child(hb)
        b.connect("clicked", lambda *_: cb())
        return b

    def _active_provider(self):
        return get_provider_optional(self._provider_id)

    def _init_tools_for_provider(self, prov) -> dict[str, bool]:
        tools_map: dict[str, bool] = {
            "guided_learning": bool(self._cfg.get("tools", {}).get("default_guided_learning", False)),
        }
        if prov is not None:
            for item in prov.get_native_tools():
                if item.get("kind") == "toggle":
                    tid = str(item.get("id") or "")
                    if tid:
                        tools_map[tid] = get_provider_tool_default(self._cfg, prov, tid)
        return tools_map

    def _switch_chat_provider(self, pid: str) -> None:
        provs = discover_providers()
        if pid not in provs or pid == self._provider_id:
            return
        self._provider_id = pid
        self._cfg = load_ai_cfg()
        self._cfg["provider"]["active"] = pid
        save_ai_cfg(self._cfg)
        prov = provs[pid]
        p_cfg = get_provider_cfg(self._cfg, pid)
        prefs = get_effective_model_prefs(self._cfg, pid)
        self._model = str(prefs.get("default_model") or "")
        self._thinking_level = str(p_cfg.get("thinking_level") or "medium")
        self._active_mode = "chat"
        self._tools = self._init_tools_for_provider(prov)
        self._refresh_chips()
        if not (self._session.get("messages") or []):
            self._rebuild_messages()
        self._close_popover()
        self._toggle_popover("model")

    @staticmethod
    def _read_theme_mtime() -> float:
        tp = os.path.join(get_config_dir(), "theme.toml")
        try:
            return os.path.getmtime(tp)
        except OSError:
            return 0.0

    def reload_theme_live(self) -> None:
        reload_theme_in_place()
        self._theme_mtime = self._read_theme_mtime()
        get_semantic_palette()
        _install_css()
        sp = max(8, int((THEME.get("geometry") or {}).get("card_spacing", 6)) * 2)
        self._msg_vbox.set_spacing(sp)
        _set_ai_btn_content(self._btn_chats, "\uf0c9")
        _set_ai_btn_content(self._btn_new, "+")
        _set_ai_btn_content(self._btn_cc, "\uf013")
        _set_ai_btn_content(self._btn_close, "\uf00d")
        _set_ai_btn_content(self._btn_plus, "+")
        self._rebuild_messages()
        self._refresh_queue_card()
        self._refresh_chips()
        self._refresh_composer_controls()
        if self._open_popover:
            cur_pop = self._open_popover
            self._close_popover()
            self._toggle_popover(cur_pop)
        self._wing_widget.refresh_lanes(self._lanes)
        self._bar_drawer.rack.refresh_lanes(self._lanes)
        if self.get_visible():
            self._apply_window_geometry(for_show=True)
            self.queue_draw()
        if self._bar_drawer.get_visible():
            self._bar_drawer._apply_geometry()
            self._bar_drawer.queue_draw()

    def _build_plus_popover(self) -> None:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        box.add_css_class("nc-ai-popover")
        box.set_size_request(255, -1)

        box.append(self._mk_menu_row("\uf0c6", t("cc_ai.chat_menu_upload"), self._act_upload_file))
        box.append(self._mk_menu_row("\uf0f1", t("cc_ai.chat_menu_sysbrief"), self._act_attach_sysbrief))

        sep = Gtk.Box()
        sep.add_css_class("nc-ai-sep")
        sep.set_margin_top(2)
        sep.set_margin_bottom(2)
        box.append(sep)

        prov = self._active_provider()
        if prov is not None:
            for item in prov.get_native_tools():
                tid = str(item.get("id") or "")
                if not tid:
                    continue
                mk = str(item.get("menu_label_key") or item.get("label_key") or "")
                lbl = t(mk) if mk else str(item.get("label") or tid)
                ic = str(item.get("icon") or "\uf013")
                if item.get("kind") == "mode":
                    box.append(
                        self._mk_menu_row(ic, lbl, lambda m=tid: self._toggle_special_mode(m), active=(self._active_mode == tid))
                    )
                else:
                    box.append(
                        self._mk_menu_row(ic, lbl, lambda k=tid: self._toggle_tool(k), active=bool(self._tools.get(tid, False)))
                    )
        box.append(
            self._mk_menu_row("\uf02d", t("cc_ai.chat_menu_guided"), lambda: self._toggle_tool("guided_learning"), active=bool(self._tools.get("guided_learning", False)))
        )

        self._pop_holder.set_halign(Gtk.Align.START)
        self._pop_holder.set_valign(Gtk.Align.END)
        self._pop_holder.set_margin_start(14)
        self._pop_holder.set_margin_end(0)
        self._pop_holder.set_margin_top(0)
        self._pop_holder.set_margin_bottom(max(78, self._composer_wrap.get_height() + 14))
        self._pop_holder.append(box)
        self._pop_holder.set_visible(True)

    def _build_model_popover(self) -> None:
        self._cfg = load_ai_cfg()
        if not self._offscreen_mode:
            threading.Thread(
                target=lambda: worker_request({"cmd": "ensure_models_fresh", "provider_id": self._provider_id}, timeout=2.0, auto_start=False),
                daemon=True,
            ).start()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        box.add_css_class("nc-ai-popover")
        box.set_size_request(265, -1)

        provs = discover_providers()
        prov = provs.get(self._provider_id) or self._active_provider()
        if prov is not None:
            self._provider_id = prov.id

        if len(provs) > 1:
            dot_on, dot_off = _pill_dots()
            prow = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
            for m_fn in ("set_margin_start", "set_margin_end", "set_margin_top", "set_margin_bottom"):
                getattr(prow, m_fn)(2)
            for pid, pspec in provs.items():
                sel = (pid == self._provider_id)
                pb = self._mk_btn(
                    f"{dot_on if sel else dot_off} {pspec.short_name}",
                    lambda _w, x=pid: self._switch_chat_provider(x),
                    "nc-ai-btn-active" if sel else "",
                )
                pb.set_hexpand(True)
                prow.append(pb)
            box.append(prow)
            psep = Gtk.Box()
            psep.add_css_class("nc-ai-sep")
            psep.set_margin_top(2)
            psep.set_margin_bottom(2)
            box.append(psep)

        prefs = get_effective_model_prefs(self._cfg, self._provider_id)
        pinned = list(prefs.get("pinned_models") or [])
        if self._model and self._model not in pinned:
            pinned.insert(0, self._model)
        for mid in pinned:
            box.append(
                self._mk_menu_row(
                    get_bar_icon_glyph(self._cfg),
                    f"{short_model_name(mid, self._cfg, provider_id=self._provider_id)}  ({mid})",
                    lambda m=mid: self._pick_model(m),
                    active=(mid == self._model),
                )
            )

        t_levels = prov.get_thinking_levels() if prov is not None else ()
        if t_levels:
            sep = Gtk.Box()
            sep.add_css_class("nc-ai-sep")
            sep.set_margin_top(3)
            sep.set_margin_bottom(3)
            box.append(sep)

            lvl_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
            for m_fn in ("set_margin_start", "set_margin_end", "set_margin_top", "set_margin_bottom"):
                getattr(lvl_row, m_fn)(4)
            for lv in t_levels:
                b = self._mk_btn(
                    t(f"cc_ai.think_{lv}"),
                    lambda _w, x=lv: self._pick_thinking(x),
                    "nc-ai-btn-active" if lv == self._thinking_level else "",
                )
                b.set_hexpand(True)
                lvl_row.append(b)
            box.append(lvl_row)

        self._pop_holder.set_halign(Gtk.Align.END)
        self._pop_holder.set_valign(Gtk.Align.END)
        self._pop_holder.set_margin_start(0)
        self._pop_holder.set_margin_end(14)
        self._pop_holder.set_margin_top(0)
        self._pop_holder.set_margin_bottom(max(78, self._composer_wrap.get_height() + 14))
        self._pop_holder.append(box)
        self._pop_holder.set_visible(True)

    def _build_chats_popover(self) -> None:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        box.add_css_class("nc-ai-popover")
        box.set_size_request(280, -1)

        ep_active = bool(self._session.get("ephemeral", False))
        box.append(
            self._mk_menu_row("\uf21b", f"{t('cc_ai.chat_new')} ({t('cc_ai.chat_incognito')})", lambda: self._new_chat(ephemeral=True), active=ep_active)
        )
        sep = Gtk.Box()
        sep.add_css_class("nc-ai-sep")
        sep.set_margin_top(2)
        sep.set_margin_bottom(2)
        box.append(sep)

        res = worker_request({"cmd": "list_sessions"}, timeout=2.0) if not self._offscreen_mode else {"sessions": []}
        for s in (res.get("sessions") or [])[:12]:
            sid = s["id"]
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
            btn = self._mk_menu_row("\uf086", s["title"][:28], lambda x=sid: self._load_chat(x), active=(sid == self._session.get("id")))
            btn.set_hexpand(True)
            rm = self._mk_btn("\uf00d", lambda _w, x=sid: self._delete_chat(x), "nc-ai-btn-danger")
            row.append(btn)
            row.append(rm)
            box.append(row)

        self._pop_holder.set_halign(Gtk.Align.START)
        self._pop_holder.set_valign(Gtk.Align.START)
        self._pop_holder.set_margin_start(10)
        self._pop_holder.set_margin_end(0)
        self._pop_holder.set_margin_top(44)
        self._pop_holder.set_margin_bottom(0)
        self._pop_holder.append(box)
        self._pop_holder.set_visible(True)

    def _pick_model(self, mid: str) -> None:
        self._model = mid
        self._refresh_composer_controls()
        self._close_popover()

    def _pick_thinking(self, lvl: str) -> None:
        self._thinking_level = lvl
        self._refresh_composer_controls()
        self._close_popover()

    def _toggle_tool(self, key: str) -> None:
        self._tools[key] = not self._tools.get(key, False)
        self._refresh_chips()
        self._close_popover()

    def _toggle_special_mode(self, mode: str) -> None:
        self._active_mode = "chat" if self._active_mode == mode else mode
        self._refresh_chips()
        self._close_popover()

    def _act_upload_file(self) -> None:
        self._close_popover()
        dlg = Gtk.FileDialog.new()
        dlg.set_title(t("cc_ai.chat_menu_upload"))

        def _on_done(d: Gtk.FileDialog, res) -> None:
            try:
                gf = d.open_finish(res)
            except GLib.Error:
                return
            fpath = gf.get_path() if gf is not None else None
            if fpath and os.path.isfile(fpath):
                self._attachments.append({"kind": "file", "path": fpath, "name": os.path.basename(fpath)})
                self._refresh_chips()

        dlg.open(self, None, _on_done)

    def _act_attach_sysbrief(self) -> None:
        self._close_popover()

        def _bg() -> None:
            res = worker_request({"cmd": "system_brief"}, timeout=16.0)
            brief_txt = str(res.get("text") or "").strip() if res.get("ok") else ""
            if not brief_txt:
                try:
                    from core.ai_worker import _collect_safe_python_brief
                    brief_txt = str(_collect_safe_python_brief() or "").strip()
                except Exception:
                    brief_txt = ""
            if not brief_txt:
                return

            def _apply() -> bool:
                self._attachments = [
                    a for a in self._attachments
                    if not (a.get("kind") == "text_snippet" and a.get("name") == "System Brief")
                ]
                self._attachments.append({"kind": "text_snippet", "name": "System Brief", "text": brief_txt})
                self._refresh_chips()
                return False

            GLib.idle_add(_apply)

        threading.Thread(target=_bg, daemon=True).start()

    def _refresh_chips(self) -> None:
        clear_children(self._chips_box)

        def _add_chip(label: str, on_rm, tooltip: str = "", cls: str = "nc-ai-chip") -> None:
            b = Gtk.Button()
            b.add_css_class("nc-ai-chip")
            if cls != "nc-ai-chip":
                b.add_css_class(cls)
            hb = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
            hb.set_valign(Gtk.Align.FILL)
            m_lead = _AI_PUA_LEAD_RE.match(label)
            if m_lead:
                hb.append(_AiOpticalLabel(m_lead.group(1)))
                hb.append(_AiOpticalLabel(m_lead.group(2), xalign=0.0))
            else:
                hb.append(_AiOpticalLabel(label, xalign=0.0))
            hb.append(_AiOpticalLabel("×"))
            b.set_child(hb)
            if tooltip:
                b.set_tooltip_text(tooltip)
            b.connect("clicked", lambda *_: on_rm())
            self._chips_box.append(b)

        if self._rec_proc is not None:
            lbl = _AiOpticalLabel(f"● {t('cc_ai.chat_listening')}", xalign=0.5)
            lbl.add_css_class("nc-ai-chip")
            self._chips_box.append(lbl)
        elif self._transcribing:
            lbl = _AiOpticalLabel(f"◌ {t('cc_ai.chat_transcribing')}", xalign=0.5)
            lbl.add_css_class("nc-ai-chip")
            self._chips_box.append(lbl)

        prov = self._active_provider()
        if prov is not None:
            for item in prov.get_native_tools():
                tid = str(item.get("id") or "")
                ic = str(item.get("icon") or "\uf013")
                lk = str(item.get("label_key") or item.get("menu_label_key") or "")
                lbl = t(lk) if lk else str(item.get("label") or tid)
                if item.get("kind") == "mode":
                    if self._active_mode == tid:
                        _add_chip(f"{ic} {lbl}", lambda m=tid: self._toggle_special_mode(m))
                elif tid != "url_context" and self._tools.get(tid):
                    _add_chip(f"{ic} {lbl}", lambda k=tid: self._toggle_tool(k))
        if self._tools.get("guided_learning"):
            _add_chip(f"\uf02d {t('cc_ai.tool_guided')}", lambda: self._toggle_tool("guided_learning"))

        for idx, att in enumerate(list(self._attachments)):
            tip = (
                str(att.get("text") or "")[:280].strip()
                if att.get("kind") == "text_snippet"
                else str(att.get("path") or "")
            )
            _add_chip(
                f"\uf0c6 {att.get('name', 'file')}",
                lambda i=idx: self._remove_attachment(i),
                tooltip=tip,
                cls="nc-ai-chip-att",
            )

        self._chips_box.set_visible(bool(iter_children(self._chips_box)))
        self._refresh_composer_controls()

    def _remove_attachment(self, idx: int) -> None:
        if 0 <= idx < len(self._attachments):
            self._attachments.pop(idx)
            self._refresh_chips()

    def _get_composer_text(self) -> str:
        s, e = self._textbuf.get_bounds()
        return self._textbuf.get_text(s, e, True)

    def _on_composer_focus_in(self, *_a) -> None:
        self._cfg = load_ai_cfg()
        self._composer_frame.set_border_color_key("intent")
        self._schedule_composer_height()

    def _schedule_composer_height(self) -> None:
        if not self._composer_sync_queued:
            self._composer_sync_queued = True
            GLib.idle_add(self._sync_composer_height)

    def _sync_composer_height(self) -> bool:
        self._composer_sync_queued = False
        max_h = max(80, min(480, int(self._cfg.get("ui", {}).get("composer_max_height_px", 220))))
        min_h = 30
        txt = self._get_composer_text()
        if not txt:
            content_h = min_h
        else:
            end_it = self._textbuf.get_end_iter()
            loc = self._textview.get_iter_location(end_it)
            if loc.height > 0:
                content_h = loc.y + loc.height + self._textview.get_top_margin() + self._textview.get_bottom_margin() + 4
            else:
                content_h = min_h
        needs_scroll = content_h > max_h
        target_h = max(min_h, min(max_h, content_h))

        if needs_scroll != self._composer_needs_scroll:
            self._composer_needs_scroll = needs_scroll
            self._tv_scroll.set_policy(
                Gtk.PolicyType.NEVER,
                Gtk.PolicyType.AUTOMATIC if needs_scroll else Gtk.PolicyType.NEVER,
            )
        if not needs_scroll:
            vadj = self._tv_scroll.get_vadjustment()
            if vadj is not None and vadj.get_value() != 0.0:
                vadj.set_value(0.0)
        if target_h != self._last_composer_h:
            self._last_composer_h = target_h
            self._tv_scroll.set_size_request(-1, target_h)
        if needs_scroll:
            self._textview.scroll_mark_onscreen(self._textbuf.get_insert())
        return False

    def _on_composer_changed(self, *_a) -> None:
        txt = self._get_composer_text()
        self._placeholder_lbl.set_visible(not bool(txt))
        self._refresh_composer_controls()
        self._schedule_composer_height()

    def _on_composer_key(self, _ctrl, keyval: int, _keycode: int, state: Gdk.ModifierType) -> bool:
        if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            if not (state & Gdk.ModifierType.SHIFT_MASK):
                self._send_current_prompt()
                return True
        if (state & Gdk.ModifierType.CONTROL_MASK) and keyval in (Gdk.KEY_v, Gdk.KEY_V):
            # Smart-paste image if clipboard holds PNG/JPEG/WebP
            if shutil.which("wl-paste"):
                ok_t, types_raw = probe.run_cmd(["wl-paste", "--list-types"], timeout=0.6)
                clip_types = set((types_raw or "").splitlines()) if ok_t else set()
                if any(mime in clip_types for mime, _ext in _CLIP_IMAGE_MIMES):
                    item = _read_wayland_clipboard()
                    if item:
                        self._attachments.append(item)
                        self._refresh_chips()
                        return True
        return False

    def _refresh_composer_controls(self) -> None:
        pal = get_semantic_palette()
        prov = self._active_provider()
        short_m = html.escape(short_model_name(self._model, self._cfg, provider_id=self._provider_id))
        b_l, b_r = _button_brackets()
        clear_children(self._model_box)
        segs: list[str] = []
        if b_l:
            segs.append(f"<span color='{pal['structure']}'>{html.escape(b_l)}</span>")
        segs.append(f"<span color='{pal['focus']}'>{short_m}</span>")
        if prov is not None and prov.has_cap("thinking"):
            lvl_s = html.escape(t(f"cc_ai.think_{self._thinking_level}"))
            segs.append(f"<span color='{pal['schema']}'> · {lvl_s} </span>")
        else:
            segs.append(f"<span color='{pal['schema']}'> </span>")
        segs.append(f"<span color='{pal['schema']}'>\uf078</span>")
        if b_r:
            segs.append(f"<span color='{pal['structure']}'>{html.escape(b_r)}</span>")
        for seg_m in segs:
            self._model_box.append(_AiOpticalLabel(markup=seg_m, xalign=0.5))

        # Update far-right button (Stop | Live Mic | Send | Mic)
        for cls in ("nc-ai-icon-send", "nc-ai-icon-mic-live", "nc-ai-icon-stop"):
            self._btn_right.remove_css_class(cls)

        has_text = bool(self._get_composer_text().strip() or self._attachments)
        prov_stt = bool(prov and prov.has_cap("voice_stt"))
        voice_en = prov_stt and bool(self._cfg["tools"].get("voice_enabled", True)) and bool(shutil.which("pw-record"))

        if self._streaming:
            _set_ai_btn_content(self._btn_right, "\uf04d")
            self._btn_right.add_css_class("nc-ai-icon-stop")
        elif self._rec_proc is not None:
            _set_ai_btn_content(self._btn_right, "\uf04d")
            self._btn_right.add_css_class("nc-ai-icon-mic-live")
        elif has_text or not voice_en:
            _set_ai_btn_content(self._btn_right, "\uf062")
            if has_text:
                self._btn_right.add_css_class("nc-ai-icon-send")
        else:
            _set_ai_btn_content(self._btn_right, "\uf130")

        # Update header mode button & tmux counter
        wm = self._cfg["ui"].get("window_mode", "column")
        _set_ai_btn_content(self._btn_mode, f"\uf2d2 {t('cc_ai.chat_popup')}" if wm == "column" else f"\uf0db {t('cc_ai.chat_dock')}")
        busy = sum(1 for ln in self._lanes if ln.get("busy"))
        dot_on, _ = _pill_dots()
        _set_ai_btn_content(self._btn_tmux, f"\uf120 {len(self._lanes)}" + (f" {dot_on}" if busy else ""))
        self._btn_tmux.remove_css_class("nc-ai-btn-active")
        self._btn_tmux.remove_css_class("nc-ai-btn-warn")
        if self._pending_confirms:
            self._btn_tmux.add_css_class("nc-ai-btn-warn")
        elif self._wing_visible or self._bar_drawer.get_visible() or busy:
            self._btn_tmux.add_css_class("nc-ai-btn-active")

    def _refresh_queue_card(self) -> None:
        clear_children(self._queue_holder)

        if not self._queued_msgs:
            self._editing_queue_id = ""
            self._queue_holder.set_visible(False)
            return

        if self._editing_queue_id and not any(it.get("id") == self._editing_queue_id for it in self._queued_msgs):
            self._editing_queue_id = ""

        pal = get_semantic_palette()
        is_held = bool(self._editing_queue_id)
        qh = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        qh.set_margin_start(10)
        qh.set_margin_end(10)
        title_s = _title_wrap(t("cc_ai.chat_queue_title", p0=len(self._queued_msgs)))
        hint_s = t("cc_ai.chat_queue_held") if is_held else t("cc_ai.chat_queue_hint")
        hint_col = pal["attention"] if is_held else pal["schema"]
        qlbl = Gtk.Label()
        qlbl.set_xalign(0.0)
        qlbl.set_markup(
            f"<span color='{pal['focus']}'>{html.escape(title_s)}</span>  "
            f"<span color='{hint_col}'>{html.escape(hint_s)}</span>"
        )
        qh.append(qlbl)
        qh.append(_make_spacer())

        tog_btn = Gtk.Button()
        tog_btn.add_css_class("nc-ai-btn")
        b_l, b_r = _button_brackets()
        tog_lbl = _AiOpticalLabel(
            markup=(
                f"<span color='{pal['structure']}'>{html.escape(b_l)}</span>"
                f"<span color='{pal['attention']}'>{html.escape(_collapse_glyph(self._queue_expanded))}</span> "
                f"<span color='{pal['schema']}'>{html.escape(t('ui.collapse') if self._queue_expanded else t('ui.expand'))}</span>"
                f"<span color='{pal['structure']}'>{html.escape(b_r)}</span>"
            ),
            xalign=0.5,
        )
        tog_btn.set_child(tog_lbl)
        tog_btn.connect("clicked", lambda *_: (setattr(self, "_queue_expanded", not self._queue_expanded), self._refresh_queue_card()))
        qh.append(tog_btn)

        card = _AiCairoBox(
            border_color_key=("attention" if is_held else "structure"),
            surface="box",
            bg_alpha_scale=0.85,
            header_row=qh,
            spacing=4,
        )
        card.append(qh)

        if self._queue_expanded:
            body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            body.set_margin_start(10)
            body.set_margin_end(10)
            body.set_margin_top(2)
            body.set_margin_bottom(7)
            n_q = len(self._queued_msgs)
            for idx, it in enumerate(self._queued_msgs):
                qid = str(it.get("id") or "")
                qtxt = str(it.get("text") or "")
                qatts = it.get("attachments") or []
                row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
                if self._editing_queue_id == qid:
                    ent = Gtk.Entry()
                    ent.add_css_class("nc-ai-entry")
                    ent.set_hexpand(True)
                    ent.set_text(qtxt)

                    def _save_edit(_w=None, x=qid, e=ent) -> None:
                        self._save_queue_edit(x, e.get_text())

                    def _on_edit_key(_ctrl, keyval: int, _keycode: int, _state: Gdk.ModifierType) -> bool:
                        if keyval == Gdk.KEY_Escape:
                            self._cancel_queue_edit()
                            return True
                        return False

                    ent.connect("activate", _save_edit)
                    ekc = Gtk.EventControllerKey.new()
                    ekc.connect("key-pressed", _on_edit_key)
                    ent.add_controller(ekc)
                    row.append(ent)
                    row.append(self._mk_btn("\uf00c", _save_edit, "nc-ai-btn-apply"))
                    row.append(self._mk_btn("\uf00d", lambda *_: self._cancel_queue_edit(), "nc-ai-btn-danger"))
                    GLib.idle_add(lambda e=ent: (e.grab_focus(), e.set_position(-1), False)[2])
                else:
                    img_path = ""
                    for att in qatts:
                        ap = str(att.get("path") or "")
                        am = str(att.get("mime") or "")
                        if ap and os.path.isfile(ap) and (am.startswith("image/") or ap.lower().endswith((".png", ".jpg", ".jpeg", ".webp"))):
                            img_path = ap
                            break
                    if img_path:
                        try:
                            tpb = GdkPixbuf.Pixbuf.new_from_file_at_scale(img_path, 20, 20, True)
                            timg = Gtk.Image.new_from_paintable(pixbuf_to_texture(tpb))
                            timg.set_pixel_size(20)
                            timg.set_valign(Gtk.Align.CENTER)
                            row.append(timg)
                        except Exception:
                            pass

                    disp_txt = " ".join(qtxt.splitlines()).strip()
                    if qatts:
                        att_tag = f"  \uf0c6 {len(qatts)}"
                        disp_txt = (disp_txt + att_tag).strip()
                    ml = Gtk.Label(label=disp_txt)
                    ml.set_xalign(0.0)
                    ml.set_yalign(0.5)
                    ml.set_wrap(True)
                    ml.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
                    ml.set_lines(2)
                    ml.set_ellipsize(Pango.EllipsizeMode.END)
                    ml.set_tooltip_text(qtxt)
                    ml.set_hexpand(True)
                    row.append(ml)

                    if n_q > 1:
                        if idx > 0:
                            b_up = self._mk_btn("\uf062", lambda _w, x=qid: self._queue_move(x, -1))
                            b_up.set_valign(Gtk.Align.CENTER)
                            b_up.set_tooltip_text(t("cc_ai.chat_queue_up"))
                            row.append(b_up)
                        if idx < n_q - 1:
                            b_dn = self._mk_btn("\uf063", lambda _w, x=qid: self._queue_move(x, +1))
                            b_dn.set_valign(Gtk.Align.CENTER)
                            b_dn.set_tooltip_text(t("cc_ai.chat_queue_down"))
                            row.append(b_dn)

                    b_now = self._mk_btn("\uf061", lambda _w, x=qid: self._queue_send_now(x), "nc-ai-btn-apply")
                    b_now.set_valign(Gtk.Align.CENTER)
                    b_now.set_tooltip_text(t("cc_ai.chat_queue_send_now"))
                    b_ed = self._mk_btn("\uf044", lambda _w, x=qid: self._start_queue_edit(x))
                    b_ed.set_valign(Gtk.Align.CENTER)
                    b_ed.set_tooltip_text(t("cc_ai.chat_queue_edit"))
                    b_rm = self._mk_btn("\uf1f8", lambda _w, x=qid: self._queue_remove(x), "nc-ai-btn-danger")
                    b_rm.set_valign(Gtk.Align.CENTER)
                    b_rm.set_tooltip_text(t("cc_ai.chat_queue_remove"))
                    row.append(b_now)
                    row.append(b_ed)
                    row.append(b_rm)
                body.append(row)
            card.append(body)
        else:
            sp = Gtk.Box()
            sp.set_size_request(-1, 6)
            card.append(sp)

        self._queue_holder.append(card)
        self._queue_holder.set_visible(True)

    def _start_queue_edit(self, qid: str) -> None:
        self._editing_queue_id = qid
        self._queue_expanded = True
        self._refresh_queue_card()
        if not self._offscreen_mode:
            threading.Thread(
                target=lambda: worker_request({"cmd": "queue_hold", "id": qid}, timeout=3.0, auto_start=False),
                daemon=True,
            ).start()

    def _cancel_queue_edit(self) -> None:
        self._editing_queue_id = ""
        self._refresh_queue_card()
        if not self._offscreen_mode:
            threading.Thread(
                target=lambda: worker_request({"cmd": "queue_hold", "id": ""}, timeout=3.0, auto_start=False),
                daemon=True,
            ).start()

    def _queue_move(self, qid: str, delta: int) -> None:
        for idx, it in enumerate(self._queued_msgs):
            if it.get("id") == qid:
                dst = idx + (-1 if delta < 0 else (1 if delta > 0 else 0))
                if 0 <= dst < len(self._queued_msgs) and dst != idx:
                    self._queued_msgs[idx], self._queued_msgs[dst] = self._queued_msgs[dst], self._queued_msgs[idx]
                break
        self._refresh_queue_card()
        if not self._offscreen_mode:
            threading.Thread(
                target=lambda: worker_request({"cmd": "queue_move", "id": qid, "delta": delta}, timeout=4.0, auto_start=False),
                daemon=True,
            ).start()

    def _save_queue_edit(self, qid: str, new_text: str) -> None:
        self._editing_queue_id = ""
        clean = str(new_text or "").strip()
        for idx, it in enumerate(self._queued_msgs):
            if it.get("id") == qid:
                if clean or it.get("attachments"):
                    it["text"] = clean
                else:
                    self._queued_msgs.pop(idx)
                break
        self._refresh_queue_card()
        if not self._offscreen_mode:
            threading.Thread(
                target=lambda: worker_request({"cmd": "queue_edit", "id": qid, "text": clean}, timeout=4.0, auto_start=False),
                daemon=True,
            ).start()

    def _queue_remove(self, qid: str) -> None:
        if self._editing_queue_id == qid:
            self._editing_queue_id = ""
        self._queued_msgs = [it for it in self._queued_msgs if it.get("id") != qid]
        self._refresh_queue_card()
        if not self._offscreen_mode:
            threading.Thread(
                target=lambda: worker_request({"cmd": "queue_remove", "id": qid}, timeout=4.0, auto_start=False),
                daemon=True,
            ).start()

    def _queue_send_now(self, qid: str) -> None:
        if self._editing_queue_id == qid:
            self._editing_queue_id = ""
        self._queued_msgs = [it for it in self._queued_msgs if it.get("id") != qid]
        self._refresh_queue_card()
        if not self._offscreen_mode:
            threading.Thread(
                target=lambda: worker_request(
                    {
                        "cmd": "queue_send_now",
                        "id": qid,
                        "model": self._model,
                        "thinking_level": self._thinking_level,
                        "tools": dict(self._tools),
                    },
                    timeout=5.0,
                    auto_start=False,
                ),
                daemon=True,
            ).start()

    def _on_right_btn_clicked(self, *_a) -> None:
        if self._streaming:
            threading.Thread(
                target=lambda: worker_request({"cmd": "stop"}, timeout=2.0, auto_start=False),
                daemon=True,
            ).start()
            return

        if self._rec_proc is not None:
            self._stop_voice_and_transcribe()
            return
        has_text = bool(self._get_composer_text().strip() or self._attachments)
        if has_text:
            self._send_current_prompt()
            return
        if self._cfg["tools"].get("voice_enabled", True) and shutil.which("pw-record"):
            self._start_voice_recording()

    def _start_voice_recording(self) -> None:
        ensure_runtime_dir()
        wav = RUNTIME_DIR / f"voice_{secrets.token_hex(4)}.wav"
        try:
            self._rec_proc = subprocess.Popen(
                ["pw-record", "--format=s16", "--rate=16000", "--channels=1", str(wav)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            self._rec_wav_path = wav
        except Exception:
            self._rec_proc = None
            self._rec_wav_path = None
        self._refresh_composer_controls()
        self._refresh_chips()

    def _stop_voice_and_transcribe(self) -> None:
        proc = self._rec_proc
        wav = self._rec_wav_path
        self._rec_proc = None
        self._rec_wav_path = None
        if proc is not None:
            try:
                proc.send_signal(signal.SIGINT)
                proc.wait(timeout=2.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        if not wav or not wav.is_file() or wav.stat().st_size < 512:
            self._refresh_composer_controls()
            self._refresh_chips()
            return
        self._transcribing = True
        self._refresh_composer_controls()
        self._refresh_chips()

        def _bg_stt() -> None:
            res = worker_request(
                {"cmd": "transcribe_voice", "provider_id": self._provider_id, "wav_path": str(wav), "lang_hint": get_active_language()},
                timeout=45.0,
            )
            try:
                wav.unlink(missing_ok=True)
            except OSError:
                pass

            def _apply() -> bool:
                self._transcribing = False
                if res.get("ok") and res.get("text"):
                    cur = self._get_composer_text()
                    sep = " " if (cur and not cur.endswith((" ", "\n"))) else ""
                    self._textbuf.insert_at_cursor(sep + str(res["text"]).strip())
                    self._textview.grab_focus()
                self._refresh_composer_controls()
                self._refresh_chips()
                return False

            GLib.idle_add(_apply)

        threading.Thread(target=_bg_stt, daemon=True).start()

    def _send_current_prompt(self, override_text: str | None = None, extra_attachments: list[dict[str, Any]] | None = None) -> None:
        txt = (override_text if override_text is not None else self._get_composer_text()).strip()
        atts = list(self._attachments) + list(extra_attachments or [])
        if not txt and not atts:
            return
        if override_text is None:
            self._textbuf.set_text("")
        self._attachments.clear()
        mode_to_send = self._active_mode
        if mode_to_send in ("image", "deep_research"):
            self._active_mode = "chat"
        self._refresh_chips()
        self._close_popover()

        if self._streaming:
            q_payload = {
                "cmd": "queue_add",
                "text": txt,
                "provider_id": self._provider_id,
                "model": self._model,
                "thinking_level": self._thinking_level,
                "tools": dict(self._tools),
                "attachments": atts,
                "mode": mode_to_send,
            }
            threading.Thread(target=lambda: worker_request(q_payload, timeout=5.0), daemon=True).start()
            return

        payload = {
            "cmd": "send",
            "text": txt,
            "provider_id": self._provider_id,
            "model": self._model,
            "thinking_level": self._thinking_level,
            "tools": dict(self._tools),
            "attachments": atts,
            "mode": mode_to_send,
        }
        threading.Thread(target=lambda: worker_request(payload, timeout=10.0), daemon=True).start()

    def _new_chat(self, ephemeral: bool | None = None) -> None:
        self._close_popover()
        ep = bool(self._cfg["ui"].get("ephemeral_default", False)) if ephemeral is None else bool(ephemeral)
        threading.Thread(target=lambda: worker_request({"cmd": "new_session", "ephemeral": ep}, timeout=5.0), daemon=True).start()

    def _load_chat(self, sid: str) -> None:
        self._close_popover()
        threading.Thread(target=lambda: worker_request({"cmd": "load_session", "session_id": sid}, timeout=5.0), daemon=True).start()

    def _delete_chat(self, sid: str) -> None:
        self._close_popover()
        threading.Thread(target=lambda: worker_request({"cmd": "delete_session", "session_id": sid}, timeout=5.0), daemon=True).start()

    def _open_cc_ai(self) -> None:
        nc_ctl = find_bin("nc-ctl")
        if nc_ctl:
            probe.spawn_bg([nc_ctl, "settings", "windows", "ai"])

    def _tiled_push_enabled(self, *, fresh: bool = False) -> bool:
        if fresh:
            self._tiled_push = get_tiled_push_niri(fresh=True)
        return bool(self._tiled_push)

    def _toggle_window_mode(self) -> None:
        self._cfg = load_ai_cfg()
        cur = self._cfg["ui"].get("window_mode", "column")
        new_mode = "popup" if cur == "column" else "column"
        wid = probe.get_niri_active_window_id(self._last_output_name or None)
        if wid is not None:
            self._prev_niri_win_id = wid
        push_en = self._tiled_push_enabled(fresh=True)
        if push_en and new_mode == "column":
            side = str((self._cfg.get("ui") or {}).get("column_side") or "right").strip().lower()
            probe.prepare_niri_viewport_for_push(side=side, output_name=self._last_output_name or None)
        self._cfg["ui"]["window_mode"] = new_mode
        save_ai_cfg(self._cfg)
        self._apply_window_geometry()
        self._refresh_composer_controls()
        if push_en and new_mode == "popup":
            self._schedule_niri_realign(opened=False, refocus_ai=True)

    def _switch_tmux_to_bar(self) -> None:
        self._cfg = load_ai_cfg()
        was_wing = self._wing_visible
        self._cfg["tmux_drawer"]["mode"] = "bar"
        save_ai_cfg(self._cfg)
        self._wing_visible = False
        self._apply_window_geometry()
        self._bar_drawer._apply_geometry()
        self._bar_drawer.rack.refresh_lanes(self._lanes)
        self._bar_drawer.present()
        self._refresh_composer_controls()
        if was_wing and self._is_niri_push_active():
            self._schedule_niri_realign(opened=False, refocus_ai=True)

    def _resize_wing_step(self, dw: int, _dh: int) -> None:
        self._cfg = load_ai_cfg()
        self._cfg["tmux_drawer"]["width_px"] = max(420, min(1380, int(self._cfg["tmux_drawer"]["width_px"]) + dw))
        save_ai_cfg(self._cfg)
        self._apply_window_geometry()
        self._wing_widget.refresh_lanes(self._lanes)
        if dw < 0 and self._is_niri_push_active():
            self._schedule_niri_realign(opened=False, refocus_ai=True)

    def set_tmux_visible(self, visible: bool, anchor_x: int | None = None) -> None:
        self._cfg = load_ai_cfg()
        self._tiled_push_enabled(fresh=True)
        if anchor_x is not None:
            self._bar_drawer._anchor_x = anchor_x
        tmode = self._cfg["tmux_drawer"].get("mode", "lateral")
        # If chat window itself is hidden, always use independent Bar-Docked Tmux Drawer!
        if tmode == "bar" or not self.get_visible():
            self._wing_visible = False
            if visible:
                self._bar_drawer._apply_geometry()
                self._bar_drawer.rack.refresh_lanes(self._lanes)
                self._bar_drawer.present()
            else:
                self._bar_drawer.set_visible(False)
        else:
            prev_wing = self._wing_visible
            self._bar_drawer.set_visible(False)
            self._wing_visible = bool(visible)
            if self._wing_visible:
                self._wing_widget.refresh_lanes(self._lanes)
            self._apply_window_geometry()
            if prev_wing and not self._wing_visible and self._is_niri_push_active():
                self._schedule_niri_realign(opened=False, refocus_ai=True)
        self._refresh_composer_controls()

    def toggle_tmux_drawer(self, anchor_x: int | None = None) -> None:
        currently_open = self._wing_visible or self._bar_drawer.get_visible()
        self.set_tmux_visible(not currently_open, anchor_x=anchor_x)

    def _is_niri_push_active(self) -> bool:
        ui = self._cfg.get("ui") or {}
        return self.get_visible() and (ui.get("window_mode") == "column") and self._tiled_push_enabled()

    def _restore_ai_focus(self, seq: int) -> bool:
        if seq == self._realign_seq and self.get_visible():
            self._textview.grab_focus()
        return False

    def _schedule_niri_realign(self, *, opened: bool, refocus_ai: bool = True, delay_s: float = 0.09) -> None:
        if os.environ.get("NC_UI_OFFSCREEN") == "1" or not os.environ.get("NIRI_SOCKET"):
            return
        self._realign_seq += 1
        seq = self._realign_seq
        side = str((self._cfg.get("ui") or {}).get("column_side") or "right").strip().lower()
        out_name = self._last_output_name or None
        prev_id = self._prev_niri_win_id

        def _worker() -> None:
            if delay_s > 0:
                time.sleep(delay_s)
            if seq != self._realign_seq:
                return
            did_focus = probe.realign_niri_viewport_after_push(
                opened=opened,
                side=side,
                prev_win_id=prev_id,
                output_name=out_name,
                delay_s=0.0,
            )
            if seq == self._realign_seq and refocus_ai and did_focus and self.get_visible():
                GLib.idle_add(self._restore_ai_focus, seq)

        threading.Thread(target=_worker, daemon=True).start()

    def _clear_exclusive_zone(self) -> None:
        self._target_excl_zone = 0
        if HAS_LAYER_SHELL and Gtk4LayerShell is not None and os.environ.get("NC_UI_OFFSCREEN") != "1" and Gtk4LayerShell.is_layer_window(self):
            if self._last_excl_zone != 0:
                Gtk4LayerShell.set_exclusive_zone(self, 0)
            self._last_excl_zone = -1
            self._last_anchor_sig = None

    def _on_window_unmap(self) -> None:
        self._cancel_drag(save_if_active=False)
        self._clear_exclusive_zone()

    def do_size_allocate(self, width: int, height: int, baseline: int) -> None:
        Gtk.Window.do_size_allocate(self, width, height, baseline)
        if width != self._last_alloc_w:
            self._last_alloc_w = width
            self._schedule_composer_height()
        self._on_size_allocated(width)

    def _on_size_allocated(self, width: int | None = None) -> None:
        if (
            not self.get_visible()
            or self._drag_kind
            or not HAS_LAYER_SHELL
            or Gtk4LayerShell is None
            or os.environ.get("NC_UI_OFFSCREEN") == "1"
            or not Gtk4LayerShell.is_layer_window(self)
        ):
            return
        ui = self._cfg["ui"]
        if str(ui.get("window_mode") or "column") != "column" or not self._tiled_push_enabled():
            return
        alloc_w = int(width) if width is not None else int(self.get_width())
        if alloc_w <= 60:
            return
        real_zone = max(360, alloc_w)
        self._target_excl_zone = real_zone
        if real_zone != self._last_excl_zone:
            Gtk4LayerShell.set_exclusive_zone(self, real_zone)
            self._last_excl_zone = real_zone

    def _sync_exclusive_zone_after_map(self) -> bool:
        if self.get_visible():
            self._apply_window_geometry(for_show=True, defer_excl=False)
            self._on_size_allocated()
        return False

    def _show_wing_widgets(self) -> None:
        self._wing_widget._hdr.set_visible(True)
        self._wing_widget._lanes_box.set_visible(True)
        self._wing_widget.set_visible(True)
        self._split_handle.set_visible(True)

    def present_chat(self) -> None:
        was_visible = self.get_visible()
        mon, _, _, out_name = _resolve_focused_output_info()
        if out_name:
            self._last_output_name = out_name
        if self._read_theme_mtime() != self._theme_mtime:
            reload_theme_in_place()
            self._theme_mtime = self._read_theme_mtime()
        _install_css()
        self._cfg = load_ai_cfg()
        push_en = self._tiled_push_enabled(fresh=True)
        if (
            not was_visible
            and str(self._cfg["ui"].get("window_mode") or "column") == "column"
            and push_en
        ):
            wid = probe.get_niri_active_window_id(self._last_output_name or None)
            if wid is not None:
                self._prev_niri_win_id = wid
            side = str((self._cfg.get("ui") or {}).get("column_side") or "right").strip().lower()
            probe.prepare_niri_viewport_for_push(side=side, output_name=self._last_output_name or None)
        if (
            HAS_LAYER_SHELL
            and Gtk4LayerShell is not None
            and os.environ.get("NC_UI_OFFSCREEN") != "1"
            and Gtk4LayerShell.is_layer_window(self)
            and not was_visible
            and mon is not None
        ):
            Gtk4LayerShell.set_monitor(self, mon)
            self._last_monitor = mon
            self._last_anchor_sig = None
            self._last_excl_zone = -1
        self._pack_horizontal_layout()
        self._apply_window_geometry(for_show=True)
        self._root_hbox.set_visible(True)
        self._chat_overlay.set_visible(True)
        if self._wing_visible:
            self._show_wing_widgets()
        else:
            self._wing_widget.set_visible(False)
            self._split_handle.set_visible(False)
        self.present()
        self._refresh_queue_card()
        self._refresh_chips()
        self._refresh_composer_controls()
        self._schedule_composer_height()
        self._textview.grab_focus()
        GLib.idle_add(self._sync_exclusive_zone_after_map)

    def hide_chat(self, hide_bar_drawer: bool = False) -> None:
        was_pushing = self._is_niri_push_active()
        if was_pushing:
            wid = probe.get_niri_active_window_id(self._last_output_name or None)
            if wid is not None:
                self._prev_niri_win_id = wid
        self._cancel_drag(save_if_active=False)
        self._close_popover()
        self._clear_exclusive_zone()
        self.set_visible(False)
        if hide_bar_drawer:
            self._bar_drawer.set_visible(False)
        if was_pushing:
            self._schedule_niri_realign(opened=False, refocus_ai=False)

    def _apply_window_geometry(self, *, for_show: bool | None = None, defer_excl: bool = False) -> None:
        ui = self._cfg["ui"]
        td = self._cfg["tmux_drawer"]
        mon, mon_w, mon_h, out_name = _resolve_focused_output_info()
        w_mm = int(mon.get_width_mm() or 0) if (mon is not None and hasattr(mon, "get_width_mm")) else 0
        h_mm = int(mon.get_height_mm() or 0) if (mon is not None and hasattr(mon, "get_height_mm")) else 0
        if os.environ.get("NC_UI_OFFSCREEN") != "1":
            update_active_display_metrics(mon_w, mon_h, w_mm, h_mm)
        sc = get_effective_ui_scale()
        if out_name and not self.get_visible():
            self._last_output_name = out_name
        _, outer_m = get_effective_layout_margins()
        wm = str(ui.get("window_mode") or "column")
        side = str(ui.get("column_side") or "right").strip().lower()
        if side not in ("left", "right"):
            side = "right"
        is_vis = self.get_visible() if for_show is None else bool(for_show)

        side_reserve = 64 if mon_w < 1100 else 120
        max_total_w = max(340, mon_w - (2 * outer_m) - side_reserve)
        raw_chat_w = int(round(float(ui["column_width_px"] if wm == "column" else ui["popup_width_px"]) * sc))
        chat_w = max(340, min(raw_chat_w, max_total_w))

        if wm != "column":
            self._wing_visible = False

        if self._wing_visible:
            max_wing_w = max(380, max_total_w - chat_w - 12)
            wing_w = max(380, min(int(round(float(td.get("width_px", 660)) * sc)), max_wing_w))
            self._wing_widget.set_size_request(wing_w, -1)
            self._show_wing_widgets()
            self._chat_handle.set_visible(True)
            total_w = chat_w + wing_w + 12
        else:
            self._wing_widget.set_size_request(0, -1)
            self._wing_widget.set_visible(False)
            self._split_handle.set_visible(False)
            if wm == "column":
                self._chat_handle.set_visible(True)
                total_w = chat_w + 6
            else:
                self._chat_handle.set_visible(False)
                total_w = chat_w

        self._chat_overlay.set_size_request(chat_w, -1)

        is_offscreen = (os.environ.get("NC_UI_OFFSCREEN") == "1")
        scaled_pop_h = int(round(float(ui.get("popup_height_px", 680)) * sc))
        pop_h = max(300, min(scaled_pop_h, max(300, mon_h - (2 * outer_m) - 44)))
        if HAS_LAYER_SHELL and not is_offscreen:
            if wm == "column":
                self.set_size_request(total_w, -1)
                self.set_default_size(total_w, -1)
            else:
                self.set_size_request(total_w, pop_h)
                self.set_default_size(total_w, pop_h)
        else:
            off_h = 820 if wm == "column" else pop_h
            self.set_size_request(total_w, off_h)
            self.set_default_size(total_w, off_h)

        if not HAS_LAYER_SHELL or Gtk4LayerShell is None or is_offscreen:
            return
        if not Gtk4LayerShell.is_layer_window(self):
            Gtk4LayerShell.init_for_window(self)
            Gtk4LayerShell.set_namespace(self, "nc-ai")
            Gtk4LayerShell.set_layer(self, Gtk4LayerShell.Layer.TOP)
            Gtk4LayerShell.set_keyboard_mode(self, Gtk4LayerShell.KeyboardMode.ON_DEMAND)
        if mon is not None and not self.get_visible():
            Gtk4LayerShell.set_monitor(self, mon)
            self._last_monitor = mon

        left_m = 0
        if wm != "column":
            cx = self._anchor_x if self._anchor_x is not None else (mon_w - chat_w // 2 - outer_m)
            left_m = max(outer_m, min(mon_w - total_w - outer_m, int(cx - total_w // 2)))

        anchor_sig = (wm, side if wm == "column" else "", outer_m, left_m)
        if anchor_sig != self._last_anchor_sig:
            for edge in (Gtk4LayerShell.Edge.TOP, Gtk4LayerShell.Edge.BOTTOM, Gtk4LayerShell.Edge.LEFT, Gtk4LayerShell.Edge.RIGHT):
                Gtk4LayerShell.set_anchor(self, edge, False)
                Gtk4LayerShell.set_margin(self, edge, 0)
            if wm == "column":
                is_left = (side == "left")
                Gtk4LayerShell.set_anchor(self, Gtk4LayerShell.Edge.TOP, True)
                Gtk4LayerShell.set_anchor(self, Gtk4LayerShell.Edge.BOTTOM, True)
                Gtk4LayerShell.set_anchor(self, Gtk4LayerShell.Edge.LEFT, is_left)
                Gtk4LayerShell.set_anchor(self, Gtk4LayerShell.Edge.RIGHT, not is_left)
                Gtk4LayerShell.set_margin(self, Gtk4LayerShell.Edge.TOP, outer_m)
                Gtk4LayerShell.set_margin(self, Gtk4LayerShell.Edge.BOTTOM, outer_m)
                Gtk4LayerShell.set_margin(self, Gtk4LayerShell.Edge.LEFT if is_left else Gtk4LayerShell.Edge.RIGHT, outer_m)
            else:
                Gtk4LayerShell.set_anchor(self, Gtk4LayerShell.Edge.TOP, True)
                Gtk4LayerShell.set_anchor(self, Gtk4LayerShell.Edge.LEFT, True)
                Gtk4LayerShell.set_margin(self, Gtk4LayerShell.Edge.TOP, outer_m)
                Gtk4LayerShell.set_margin(self, Gtk4LayerShell.Edge.LEFT, left_m)
            self._last_anchor_sig = anchor_sig

        if not is_vis or wm != "column" or not self._tiled_push_enabled():
            zone = 0
        else:
            zone = total_w
        self._target_excl_zone = zone
        if not defer_excl and zone != self._last_excl_zone:
            Gtk4LayerShell.set_exclusive_zone(self, zone)
            self._last_excl_zone = zone
        if self.get_visible():
            self.queue_resize()

    def _on_key_press(self, _ctrl, keyval: int, _keycode: int, _state: Gdk.ModifierType) -> bool:
        if keyval == Gdk.KEY_Escape:
            if self._open_popover:
                self._close_popover()
                return True
            self.hide_chat()
            return True
        return False

    # -----------------------------------------------------------------------
    # Message Rendering
    # -----------------------------------------------------------------------

    def _rebuild_messages(self) -> None:
        pal = get_semantic_palette()
        clear_children(self._msg_vbox)

        msgs = list(self._session.get("messages") or [])
        if self._streaming_msg is not None:
            msgs.append(self._streaming_msg)

        if not msgs:
            welcome = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            welcome.set_valign(Gtk.Align.CENTER)
            welcome.set_vexpand(True)
            welcome.set_margin_top(60)
            ic = Gtk.Label(label=get_bar_icon_glyph(self._cfg))
            ic.set_markup(f"<span size='26000' color='{pal['intent']}'>{get_bar_icon_glyph(self._cfg)}</span>")
            h1 = Gtk.Label()
            h1.set_markup(f"<span size='15000' color='{pal['focus']}'>NC-AI · {html.escape(short_model_name(self._model, self._cfg))}</span>")
            h2 = Gtk.Label(label=t("cc_ai.chat_placeholder"))
            h2.add_css_class("nc-ai-muted")
            welcome.append(ic)
            welcome.append(h1)
            welcome.append(h2)
            self._msg_vbox.append(welcome)

        tvis = str(self._cfg["ui"].get("thinking_visibility") or "collapsed")

        for m in msgs:
            if m.get("ui_hidden"):
                continue
            role = str(m.get("role") or "user")
            if role == "user":
                self._msg_vbox.append(self._render_user_card(m, pal))
            elif role == "assistant":
                self._msg_vbox.append(self._render_assistant_card(m, pal, tvis))
            elif role == "tool_result":
                self._msg_vbox.append(self._render_tool_result_card(m, pal))
            elif role == "error":
                self._msg_vbox.append(self._render_error_card(m, pal))

        for req in self._pending_confirms:
            self._msg_vbox.append(self._render_confirm_card(req, pal))

        GLib.idle_add(self._scroll_to_bottom)

    def _scroll_to_bottom(self) -> bool:
        if self._offscreen_mode:  # ponytail: GTK 4.24 WidgetPaintable returns None on scrolled GtkViewport
            return False
        adj = self._scroll.get_vadjustment()
        if adj:
            adj.set_value(max(0.0, adj.get_upper() - adj.get_page_size()))
        return False

    def _render_user_card(self, m: dict[str, Any], pal: dict[str, str]) -> Gtk.Widget:
        box = _AiCairoBox(
            border_color_key="intent",
            surface="intent_tint",
            bg_alpha_scale=1.0,
            left_accent_only=True,
            spacing=3,
        )
        inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        inner.set_margin_start(11)
        inner.set_margin_end(8)
        inner.set_margin_top(6)
        inner.set_margin_bottom(6)
        atts = m.get("attachments") or []
        if atts:
            al = Gtk.Label(label="  ".join(f"\uf0c6 {a.get('name', 'file')}" for a in atts))
            al.set_xalign(0.0)
            al.add_css_class("nc-ai-muted")
            inner.append(al)
        lbl = Gtk.Label()
        lbl.set_xalign(0.0)
        lbl.set_wrap(True)
        lbl.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        lbl.set_selectable(True)
        lbl.set_markup(f"<span color='{pal['focus']}'>{html.escape(str(m.get('text') or ''))}</span>")
        inner.append(lbl)
        box.append(inner)
        return box

    def _render_assistant_card(self, m: dict[str, Any], pal: dict[str, str], tvis: str) -> Gtk.Widget:
        # Bubble-free NC-UI TUI stream: Cairo rule header + prose directly on translucent surface
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)

        # Turn header rule: ──[ ✦ Model ]──────────[Copy] [Open in Editor]──
        top = _AiRuleBar(color_key="structure", spacing=4)
        m_name = short_model_name(str(m.get("model") or self._model), self._cfg)
        hdr_txt = f"{get_bar_icon_glyph(self._cfg)}  {m_name}"
        if m.get("research_status"):
            hdr_txt += f" · Deep Research ({m['research_status']})"
        ml = Gtk.Label()
        ml.set_xalign(0.0)
        ml.set_markup(f"<span color='{pal['focus']}'>{html.escape(_title_wrap(hdr_txt))}</span>")
        top.append(ml)
        top.append(_make_spacer())

        full_text = str(m.get("text") or "")
        if full_text:
            top.append(self._mk_btn(t("cc_ai.chat_btn_copy"), lambda _w, tx=full_text: _copy_clipboard(tx)))
            top.append(self._mk_btn(t("cc_ai.chat_btn_editor"), lambda _w, tx=full_text: _open_in_editor(tx, ".md")))
        if m.get("saved_report_path"):
            rp = str(m["saved_report_path"])
            top.append(self._mk_btn(t("cc_ai.chat_btn_open"), lambda _w, p=rp: probe.spawn_bg(["xdg-open", p]), "nc-ai-btn-apply"))
        box.append(top)

        # Collapsible Reasoning block (1-line rule when collapsed, Cairo framed box when expanded)
        thought = str(m.get("thought") or "").strip()
        if thought and tvis != "hidden":
            mid = str(m.get("id") or "")
            is_exp = self._thought_expanded.get(mid, tvis == "expanded")
            dur = f" · {m.get('thought_s', 0)}s" if m.get("thought_s") else ""
            glyph = _collapse_glyph(is_exp)
            tbtn = Gtk.Button()
            tbtn.add_css_class("nc-ai-btn")
            b_l, b_r = _button_brackets()
            tlbl = _AiOpticalLabel(
                markup=(
                    f"<span color='{pal['structure']}'>{html.escape(b_l)}</span>"
                    f"<span color='{pal['attention']}'>{html.escape(glyph)}</span> "
                    f"<span color='{pal['schema']}'>{html.escape(t('cc_ai.chat_thought_hdr'))}{html.escape(dur)}</span>"
                    f"<span color='{pal['structure']}'>{html.escape(b_r)}</span>"
                ),
                xalign=0.0,
            )
            tbtn.set_child(tlbl)
            tbtn.connect("clicked", lambda _w, x=mid, cur=is_exp: (self._thought_expanded.__setitem__(x, not cur), self._rebuild_messages()))
            if is_exp:
                th = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
                th.set_margin_start(10)
                th.set_margin_end(10)
                th.append(tbtn)
                th.append(_make_spacer())
                tbox = _AiCairoBox(
                    border_color_key="structure",
                    surface="attention_tint",
                    bg_alpha_scale=0.5,
                    header_row=th,
                    spacing=4,
                )
                tbox.append(th)
                tbody = Gtk.Label(label=thought)
                tbody.set_xalign(0.0)
                tbody.set_wrap(True)
                tbody.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
                tbody.set_selectable(True)
                tbody.set_margin_start(12)
                tbody.set_margin_end(12)
                tbody.set_margin_top(2)
                tbody.set_margin_bottom(8)
                tbody.add_css_class("nc-ai-muted")
                tbox.append(tbody)
                box.append(tbox)
            else:
                trow = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
                trow.append(tbtn)
                box.append(trow)

        # Body text split cleanly by fenced code blocks
        if full_text:
            pos = 0
            for match in _CODE_FENCE_RE.finditer(full_text):
                pre = full_text[pos:match.start()].strip()
                if pre:
                    box.append(self._render_rich_text(pre, pal))
                box.append(self._render_code_card(match.group(1) or "text", match.group(2).rstrip()))
                pos = match.end()
            tail = full_text[pos:].strip()
            if tail:
                box.append(self._render_rich_text(tail, pal))
        elif (
            self._streaming
            and self._streaming_msg is not None
            and m.get("id") == self._streaming_msg.get("id")
            and not thought
            and not (m.get("code_blocks") or m.get("images") or m.get("tool_calls"))
        ):
            wlbl = Gtk.Label(label=f"◌ {t('cc_ai.chat_working')}")
            wlbl.set_xalign(0.0)
            wlbl.add_css_class("nc-ai-muted")
            box.append(wlbl)

        # Gemini remote code_execution blocks
        for cb in m.get("code_blocks") or []:
            lbl_lang = cb.get("lang", "python") if cb.get("kind") == "code" else f"output ({cb.get('outcome', 'OK')})"
            box.append(self._render_code_card(lbl_lang, str(cb.get("text") or "")))

        # Generated images (Save / Copy / Open — NO Set Wallpaper button)
        for img_path in m.get("images") or []:
            if os.path.isfile(img_path):
                box.append(self._render_image_card(img_path))

        # Grounding / Deep Research Sources
        srcs = m.get("sources") or []
        if srcs:
            sflow = Gtk.FlowBox()
            sflow.set_selection_mode(Gtk.SelectionMode.NONE)
            sflow.set_column_spacing(6)
            sflow.set_row_spacing(4)
            for s in srcs[:8]:
                sb = self._mk_btn(f"↗ {str(s.get('title') or s.get('uri'))[:30]}", lambda _w, u=s["uri"]: probe.spawn_bg(["xdg-open", u]))
                sflow.append(sb)
            box.append(sflow)

        return box

    def _render_rich_text(self, text: str, pal: dict[str, str]) -> Gtk.Widget:
        lbl = Gtk.Label()
        lbl.set_xalign(0.0)
        lbl.set_wrap(True)
        lbl.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        lbl.set_selectable(True)
        lbl.set_markup(_md_inline_to_pango(text, pal))
        lbl.connect("activate-link", self._on_activate_link)
        return lbl

    def _on_activate_link(self, _lbl, uri: str) -> bool:
        if uri.startswith("ncui:open_cc:"):
            parts = uri.split(":")
            if len(parts) >= 4:
                nc_ctl = find_bin("nc-ctl")
                if nc_ctl:
                    probe.spawn_bg([nc_ctl, "settings", parts[2], parts[3]])
            return True
        if uri.startswith(("http://", "https://")):
            probe.spawn_bg(["xdg-open", uri])
            return True
        return False

    def _render_code_card(self, lang: str, code: str) -> Gtk.Widget:
        ch = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        ch.set_margin_start(10)
        ch.set_margin_end(10)
        ll = Gtk.Label(label=_title_wrap(lang))
        ll.set_xalign(0.0)
        ll.add_css_class("nc-ai-muted")
        ch.append(ll)
        ch.append(_make_spacer())
        ch.append(self._mk_btn(t("cc_ai.chat_btn_copy"), lambda _w, c=code: _copy_clipboard(c)))
        ch.append(self._mk_btn(t("cc_ai.chat_btn_editor"), lambda _w, c=code, lg=lang: _open_in_editor(c, f".{lg or 'txt'}")))

        cbox = _AiCairoBox(
            border_color_key="structure",
            surface="box",
            bg_alpha_scale=0.85,
            header_row=ch,
            spacing=4,
        )
        cbox.append(ch)

        cl = Gtk.Label(label=code)
        cl.set_xalign(0.0)
        cl.set_wrap(True)
        cl.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        cl.set_selectable(True)
        cl.set_margin_start(12)
        cl.set_margin_end(12)
        cl.set_margin_top(2)
        cl.set_margin_bottom(8)
        cbox.append(cl)
        return cbox

    def _render_image_card(self, path: str) -> Gtk.Widget:
        act_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        act_row.set_margin_start(10)
        act_row.set_margin_end(10)
        nm = Gtk.Label(label=_title_wrap(os.path.basename(path)))
        nm.set_xalign(0.0)
        nm.add_css_class("nc-ai-muted")
        act_row.append(nm)
        act_row.append(_make_spacer())
        act_row.append(self._mk_btn(t("cc_ai.chat_btn_open"), lambda _w, p=path: probe.spawn_bg(["xdg-open", p]), "nc-ai-btn-apply"))
        act_row.append(self._mk_btn(t("cc_ai.chat_btn_copy"), lambda _w, p=path: self._copy_image(p)))

        ibox = _AiCairoBox(
            border_color_key="structure",
            surface="box",
            bg_alpha_scale=0.82,
            header_row=act_row,
            spacing=6,
        )
        ibox.append(act_row)
        try:
            pb = GdkPixbuf.Pixbuf.new_from_file_at_scale(path, 420, 320, True)
            img = Gtk.Picture.new_for_paintable(pixbuf_to_texture(pb))
            img.set_can_shrink(True)
            img.set_size_request(pb.get_width(), pb.get_height())
            img.set_halign(Gtk.Align.CENTER)
            img.set_margin_start(10)
            img.set_margin_end(10)
            img.set_margin_bottom(8)
            ibox.append(img)
        except Exception:
            pass
        return ibox

    def _copy_image(self, path: str) -> None:
        if shutil.which("wl-copy") and os.path.isfile(path):
            try:
                p = subprocess.Popen(["wl-copy", "--type", "image/png"], stdin=subprocess.PIPE)
                p.communicate(Path(path).read_bytes(), timeout=2.0)
            except Exception:
                pass

    def _render_tool_result_card(self, m: dict[str, Any], pal: dict[str, str]) -> Gtk.Widget:
        dot_on, _ = _pill_dots()
        th = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        th.set_margin_start(10)
        th.set_margin_end(10)
        tl = Gtk.Label()
        tmux_hdr = _title_wrap(f"\uf120  {t('cc_ai.chat_tmux')}")
        tl.set_markup(f"<span color='{pal['schema']}'>{html.escape(tmux_hdr)}</span>")
        th.append(tl)
        th.append(_make_spacer())
        th.append(self._mk_btn(f"\uf120 {t('cc_ai.chat_tmux')}", lambda *_: self.set_tmux_visible(True)))

        box = _AiCairoBox(
            border_color_key="structure",
            surface="box",
            bg_alpha_scale=0.72,
            header_row=th,
            spacing=3,
        )
        box.append(th)
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        body.set_margin_start(12)
        body.set_margin_end(12)
        body.set_margin_top(2)
        body.set_margin_bottom(7)
        for tr in m.get("tool_results") or []:
            rc = int(tr.get("exit_code", 0))
            col = pal["fault"] if tr.get("denied") else (pal["vitality"] if rc == 0 else pal["attention"])
            lbl = Gtk.Label()
            lbl.set_xalign(0.0)
            lbl.set_markup(
                f"<span color='{col}'>{html.escape(dot_on)}</span> "
                f"<span color='{pal['focus']}'>{html.escape(str(tr.get('lane') or 'blocked'))}</span> "
                f"<span color='{pal['schema']}'>({html.escape(str(tr.get('target', 'local')))} · exit={rc})</span>"
            )
            body.append(lbl)
        box.append(body)
        return box

    def _render_confirm_card(self, req: dict[str, Any], pal: dict[str, str]) -> Gtk.Widget:
        ch = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        ch.set_margin_start(10)
        ch.set_margin_end(10)
        hdr = Gtk.Label()
        hdr.set_xalign(0.0)
        risk_tags = list(req.get("risk_tags") or [])
        risk_s = (
            f"  <span color='{pal['fault']}'>{html.escape(t('cc_ai.chat_risk_badge', p0=', '.join(risk_tags[:3])))}</span>"
            if risk_tags
            else ""
        )
        title_inner = f"\uf071  {t('cc_ai.chat_confirm_title')} · {req.get('target', 'local')}"
        hdr.set_markup(
            f"<span color='{pal['attention']}'>{html.escape(_title_wrap(title_inner))}</span>{risk_s}"
        )
        ch.append(hdr)
        ch.append(_make_spacer())

        box = _AiCairoBox(
            border_color_key="attention",
            surface="attention_tint",
            bg_alpha_scale=1.15,
            header_row=ch,
            spacing=6,
        )
        box.append(ch)

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        body.set_margin_start(12)
        body.set_margin_end(12)
        body.set_margin_top(2)
        body.set_margin_bottom(8)
        if req.get("reason"):
            rl = Gtk.Label(label=str(req["reason"]))
            rl.set_xalign(0.0)
            rl.set_wrap(True)
            rl.add_css_class("nc-ai-muted")
            body.append(rl)

        entry = Gtk.Entry()
        entry.add_css_class("nc-ai-entry")
        entry.set_width_chars(20)
        entry.set_text(str(req.get("command") or ""))
        body.append(entry)

        guide_entry = Gtk.Entry()
        guide_entry.add_css_class("nc-ai-entry")
        guide_entry.set_width_chars(20)
        guide_entry.set_placeholder_text(t("cc_ai.chat_guide_ph"))
        body.append(guide_entry)

        acts = Gtk.FlowBox()
        acts.set_selection_mode(Gtk.SelectionMode.NONE)
        acts.set_homogeneous(False)
        acts.set_column_spacing(6)
        acts.set_row_spacing(4)
        acts.set_max_children_per_line(4)
        cid = str(req["id"])
        acts.append(
            self._mk_btn(
                f"\uf04b {t('cc_ai.chat_btn_run')}",
                lambda _w, x=cid, e=entry: self._answer_confirm(x, "run", e.get_text()),
                "nc-ai-btn-apply",
            )
        )
        save_prefix = str(req.get("save_prefix") or "").strip()
        if save_prefix and not risk_tags:
            acts.append(
                self._mk_btn(
                    f"\uf005 {t('cc_ai.chat_btn_always', p0=save_prefix)}",
                    lambda _w, x=cid, e=entry: self._answer_confirm(x, "allow_always", e.get_text()),
                    "nc-ai-btn-active",
                )
            )

        def _on_guide(_w, x: str = cid, ge: Gtk.Entry = guide_entry) -> None:
            fb = ge.get_text().strip()
            if not fb:
                ge.grab_focus()
                return
            self._answer_confirm(x, "deny", "", feedback=fb)

        acts.append(self._mk_btn(f"\uf044 {t('cc_ai.chat_btn_guide')}", _on_guide, "nc-ai-btn-warn"))
        acts.append(self._mk_btn(f"\uf00d {t('cc_ai.chat_btn_deny')}", lambda _w, x=cid: self._answer_confirm(x, "deny", ""), "nc-ai-btn-danger"))
        body.append(acts)
        box.append(body)
        return box

    def _answer_confirm(self, call_id: str, decision: str, edited: str, feedback: str = "") -> None:
        self._pending_confirms = [r for r in self._pending_confirms if r.get("id") != call_id]
        self._rebuild_messages()
        self._refresh_composer_controls()
        if decision in ("run", "allow_always") and self._cfg["tmux_drawer"].get("auto_open_on_exec", True):
            self.set_tmux_visible(True)
        threading.Thread(
            target=lambda: worker_request(
                {"cmd": "confirm_tool", "call_id": call_id, "decision": decision, "edited_command": edited, "feedback": feedback},
                timeout=5.0,
            ),
            daemon=True,
        ).start()

    def _render_error_card(self, m: dict[str, Any], pal: dict[str, str]) -> Gtk.Widget:
        box = _AiCairoBox(border_color_key="fault", surface="fault_tint", bg_alpha_scale=1.0, spacing=4)
        lbl = Gtk.Label()
        lbl.set_xalign(0.0)
        lbl.set_wrap(True)
        lbl.set_selectable(True)
        lbl.set_margin_start(10)
        lbl.set_margin_end(10)
        lbl.set_margin_top(6)
        lbl.set_margin_bottom(6)
        lbl.set_markup(f"<span color='{pal['fault']}'>\uf071  {html.escape(str(m.get('text', '')))}</span>")
        box.append(lbl)
        return box

    # -----------------------------------------------------------------------
    # Worker Live Subscription
    # -----------------------------------------------------------------------

    def _start_worker_subscription(self) -> None:
        def _sub_loop() -> None:
            while True:
                ensure_worker_running()
                try:
                    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                        s.connect(str(AI_WORKER_SOCK))
                        s.sendall(b'{"cmd": "subscribe"}\n')
                        f = s.makefile("r", encoding="utf-8", errors="replace")
                        for line in f:
                            line = line.strip()
                            if not line:
                                continue
                            try:
                                ev = json.loads(line)
                            except json.JSONDecodeError:
                                continue
                            GLib.idle_add(self._handle_worker_event, ev)
                except Exception:
                    time.sleep(1.0)

        threading.Thread(target=_sub_loop, daemon=True).start()

    def _handle_worker_event(self, ev: dict[str, Any]) -> bool:
        etype = ev.get("event")
        if etype == "snapshot":
            self._session = ev.get("session") or self._session
            self._streaming = bool(ev.get("streaming", False))
            self._streaming_msg = ev.get("streaming_msg")
            self._queued_msgs = list(ev.get("queued_messages") or [])
            self._editing_queue_id = str(ev.get("queue_editing_id") or "")
            self._pending_confirms = list(ev.get("pending_confirms") or [])
            self._lanes = list(ev.get("lanes") or [])
            self._usage = dict(ev.get("usage") or self._usage)
            self._rebuild_messages()
            self._refresh_queue_card()
            self._refresh_composer_controls()
        elif etype == "session_changed":
            self._session = ev.get("session") or self._session
            self._usage = dict(ev.get("usage") or self._usage)
            self._streaming_msg = None
            self._rebuild_messages()
            self._refresh_queue_card()
            self._refresh_composer_controls()
        elif etype == "session_titled":
            if ev.get("session_id") == self._session.get("id") and ev.get("title"):
                self._session["title"] = str(ev["title"])
        elif etype == "message_added":
            msg_a = ev["message"]
            self._session.setdefault("messages", []).append(msg_a)
            if ev.get("session_title"):
                self._session["title"] = ev["session_title"]
            self._rebuild_messages()
        elif etype == "queue_updated":
            self._queued_msgs = list(ev.get("queued_messages") or [])
            if self._editing_queue_id and not any(it.get("id") == self._editing_queue_id for it in self._queued_msgs):
                self._editing_queue_id = ""
            self._refresh_queue_card()
        elif etype == "ui_action":
            if ev.get("action") == "toggle_tmux":
                self.toggle_tmux_drawer()
        elif etype == "models_updated":
            self._cfg = load_ai_cfg()
            prefs = get_effective_model_prefs(self._cfg)
            if not self._model or self._model not in (prefs.get("pinned_models") or []):
                if prefs.get("default_model"):
                    self._model = str(prefs["default_model"])
            self._refresh_composer_controls()
            if self._open_popover == "model":
                self._close_popover()
                self._toggle_popover("model")
        elif etype == "stream_start":
            self._streaming = True
            self._streaming_msg = dict(ev["message"])
            self._rebuild_messages()
            self._refresh_composer_controls()
        elif etype == "delta_thought" and self._streaming_msg:
            self._streaming_msg["thought"] = self._streaming_msg.get("thought", "") + ev.get("text", "")
            self._streaming_msg["thought_s"] = ev.get("thought_s", 0.0)
            self._rebuild_messages()
        elif etype == "delta_text" and self._streaming_msg:
            self._streaming_msg["text"] = self._streaming_msg.get("text", "") + ev.get("text", "")
            self._rebuild_messages()
        elif etype == "delta_code" and self._streaming_msg:
            self._streaming_msg.setdefault("code_blocks", []).append(ev["block"])
            self._rebuild_messages()
        elif etype == "delta_image" and self._streaming_msg:
            self._streaming_msg.setdefault("images", []).append(ev["path"])
            self._rebuild_messages()
        elif etype == "delta_sources" and self._streaming_msg:
            self._streaming_msg["sources"] = ev.get("sources") or []
            self._rebuild_messages()
        elif etype == "message_done":
            self._streaming_msg = None
            self._session.setdefault("messages", []).append(ev["message"])
            self._rebuild_messages()
        elif etype == "message_updated":
            um = ev["message"]
            for i, old in enumerate(self._session.get("messages") or []):
                if old.get("id") == um.get("id"):
                    self._session["messages"][i] = um
                    break
            self._rebuild_messages()
        elif etype == "tool_confirm":
            self._pending_confirms.append(ev["request"])
            self._rebuild_messages()
            self._refresh_composer_controls()
        elif etype == "lane_starting":
            if self._cfg["tmux_drawer"].get("auto_open_on_exec", True):
                self.set_tmux_visible(True)
        elif etype == "lane_update":
            self._lanes = list(ev.get("lanes") or [])
            if self._wing_visible:
                self._wing_widget.refresh_lanes(self._lanes)
            if self._bar_drawer.get_visible():
                self._bar_drawer.rack.refresh_lanes(self._lanes)
            self._refresh_composer_controls()
        elif etype == "usage":
            self._usage = dict(ev.get("usage") or self._usage)
        elif etype == "error":
            self._streaming_msg = None
            if ev.get("message"):
                self._session.setdefault("messages", []).append(ev["message"])
            self._rebuild_messages()
        elif etype == "turn_done":
            self._streaming = False
            self._streaming_msg = None
            self._usage = dict(ev.get("usage") or self._usage)
            self._rebuild_messages()
            self._refresh_chips()
            self._refresh_queue_card()
            self._refresh_composer_controls()
        return False

    # -----------------------------------------------------------------------
    # Offscreen QA Demo Data
    # -----------------------------------------------------------------------

    def _populate_offscreen_demo(self) -> None:
        self._model = "gemini-2.5-pro"
        self._thinking_level = "high"
        self._lanes = [
            {"id": "ai_lane_1", "target": "local", "busy": True},
            {"id": "ai_lane_2", "target": "ssh:nasus", "busy": False},
        ]
        self._usage = {"in_tokens": 1420, "out_tokens": 380, "thought_tokens": 210}
        self._session = {
            "id": "demo",
            "title": "Nightcity & NASUS Diagnostics",
            "ephemeral": False,
            "messages": [
                {
                    "id": "m1",
                    "role": "user",
                    "text": "Controlla gli errori recenti su nightcity e lo stato dei container su NASUS.",
                    "attachments": [{"kind": "text_snippet", "name": "System Brief"}],
                },
                {
                    "id": "m2",
                    "role": "tool_result",
                    "tool_results": [
                        {"lane": "ai_lane_1", "target": "local", "exit_code": 0, "denied": False},
                        {"lane": "ai_lane_2", "target": "ssh:nasus", "exit_code": 0, "denied": False},
                    ],
                },
                {
                    "id": "m3",
                    "role": "assistant",
                    "model": "gemini-2.5-pro",
                    "thought": "Checking local journalctl errors in bwrap read-only lane-1 and docker status on NASUS in parallel lane-2.",
                    "thought_s": 1.8,
                    "text": (
                        "Entrambi i sistemi risultano operativi.\n\n"
                        "**Nightcity (locale):** zero unit systemd fallite, NVMe a 34°C.\n"
                        "**NASUS (SSH):** `nasus-bot` e `jellyfin` sono `Up (healthy)`.\n\n"
                        "```bash\n"
                        "systemctl --failed --no-pager\n"
                        "ssh nasus 'docker ps --format \"table {{.Names}}\\t{{.Status}}\"'\n"
                        "```\n\n"
                        "Puoi verificare gli snapshot LVM in [Open Snapshots](ncui:open_cc:telemetry:snapshots)."
                    ),
                    "sources": [],
                    "images": [],
                    "code_blocks": [],
                },
            ],
        }
        if self._offscreen_mode == "confirm":
            self._pending_confirms = [
                {
                    "id": "demo_c1",
                    "target": "local",
                    "command": "systemctl status nftables",
                    "reason": "Inspect firewall service health inside observable tmux lane.",
                    "risk_tags": [],
                    "save_prefix": "systemctl status *",
                },
                {
                    "id": "demo_c2",
                    "target": "ssh:nasus",
                    "command": "sudo lvcreate -s -n pre_upd /dev/vg/root",
                    "reason": "Create pre-update LVM snapshot (elevated privileges).",
                    "risk_tags": ["priv_esc"],
                    "save_prefix": None,
                },
            ]
        if self._offscreen_mode in ("queue", "queue_edit"):
            self._streaming = True
            self._streaming_msg = {
                "id": "m_stream",
                "role": "assistant",
                "model": "gemini-4-neon",
                "thought": "",
                "text": "",
                "sources": [],
                "images": [],
                "code_blocks": [],
            }
            self._queued_msgs = [
                {
                    "id": "q_1",
                    "text": "Verifica anche lo stato dell'UPS EcoFlow via NUT e confrontalo con l'ultimo snapshot LVM su nightcity prima di riavviare",
                    "attachments": [],
                    "ts": 1,
                },
                {"id": "q_2", "text": "Poi riepiloga gli aggiornamenti pacman pendenti", "attachments": [{"name": "log.txt"}], "ts": 2},
                {"id": "q_3", "text": "Infine invia un riepilogo sintetico", "attachments": [], "ts": 3},
            ]
            if self._offscreen_mode == "queue_edit":
                self._editing_queue_id = "q_1"
        self._rebuild_messages()
        self._refresh_queue_card()
        self._refresh_composer_controls()
        if self._offscreen_mode == "plus":
            self._toggle_popover("plus")
        elif self._offscreen_mode == "model":
            self._toggle_popover("model")


# ---------------------------------------------------------------------------
# Single-Instance App Host + IPC + Offscreen QA Renderer
# ---------------------------------------------------------------------------

_AI_CSS_PROVIDER: Gtk.CssProvider | None = None


def _install_css() -> None:
    global _AI_CSS_PROVIDER
    if _AI_CSS_PROVIDER is None:
        _AI_CSS_PROVIDER = Gtk.CssProvider()
        disp = Gdk.Display.get_default()
        if disp is not None:
            Gtk.StyleContext.add_provider_for_display(disp, _AI_CSS_PROVIDER, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    _AI_CSS_PROVIDER.load_from_string(_build_ai_css())


def _send_ui_ipc(payload: dict[str, Any]) -> bool:
    if not UI_IPC_SOCK.exists():
        return False
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(1.2)
            s.connect(str(UI_IPC_SOCK))
            s.sendall((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))
            resp = s.recv(1024)
            return bool(resp)
    except OSError:
        return False


def launch_or_ipc(
    *,
    action: str = "toggle",
    anchor_x: int | None = None,
    force_mode: str = "",
    prompt: str = "",
    piped_text: str = "",
) -> int:
    ensure_runtime_dir()
    payload = {
        "action": action,
        "anchor_x": anchor_x,
        "force_mode": force_mode,
        "prompt": prompt,
        "piped_text": piped_text,
    }
    if _send_ui_ipc(payload):
        return 0
    if action == "close":
        return 0

    # NEVER os.fork() after GTK/Wayland has been imported — corrupts wl_display & GLib mainloop.
    # Detachment happens via subprocess.Popen in bin/nc-ai BEFORE importing GTK.
    _install_css()
    win = AiChatWindow(anchor_x=anchor_x, force_mode=force_mode)

    def _apply_ipc(msg: dict[str, Any]) -> bool:
        act = msg.get("action", "toggle")
        ax = msg.get("anchor_x")
        if ax is not None:
            win._anchor_x = ax
        fm = msg.get("force_mode", "")
        if fm in ("column", "popup"):
            was_push = win._is_niri_push_active()
            win._cfg = load_ai_cfg()
            push_en = win._tiled_push_enabled(fresh=True)
            if win.get_visible() and fm == "column" and push_en and not was_push:
                side = str((win._cfg.get("ui") or {}).get("column_side") or "right").strip().lower()
                probe.prepare_niri_viewport_for_push(side=side, output_name=win._last_output_name or None)
            if win._cfg["ui"].get("window_mode") != fm:
                win._cfg["ui"]["window_mode"] = fm
                save_ai_cfg(win._cfg)
            win._apply_window_geometry()
            win._refresh_composer_controls()
            is_push = win._is_niri_push_active()
            if win.get_visible() and was_push and not is_push:
                win._schedule_niri_realign(opened=False, refocus_ai=True)
        if act == "close":
            win.hide_chat(hide_bar_drawer=True)
        elif act == "reload_theme":
            win.reload_theme_live()
        elif act == "reload_layout":
            reload_theme_in_place()
            win._theme_mtime = win._read_theme_mtime()
            _install_css()
            was_push = win._is_niri_push_active()
            win._cfg = load_ai_cfg()
            new_pid = str(win._cfg["provider"].get("active") or "")
            if new_pid and new_pid != win._provider_id:
                win._provider_id = new_pid
                p_cfg = get_provider_cfg(win._cfg, new_pid)
                prefs = get_effective_model_prefs(win._cfg, new_pid)
                win._model = str(prefs.get("default_model") or "")
                win._thinking_level = str(p_cfg.get("thinking_level") or "medium")
                win._tools = win._init_tools_for_provider(win._active_provider())
            push_en = win._tiled_push_enabled(fresh=True)
            if win.get_visible():
                wm = str(win._cfg["ui"].get("window_mode") or "column")
                is_push = (wm == "column") and push_en
                if is_push and not was_push:
                    side = str((win._cfg.get("ui") or {}).get("column_side") or "right").strip().lower()
                    probe.prepare_niri_viewport_for_push(side=side, output_name=win._last_output_name or None)
                win._pack_horizontal_layout()
                win._apply_window_geometry(for_show=True)
                win._rebuild_messages()
                win._refresh_chips()
                win._refresh_composer_controls()
                win._schedule_composer_height()
                if was_push and not is_push:
                    win._schedule_niri_realign(opened=False, refocus_ai=False)
            win._wing_widget.refresh_lanes(win._lanes)
            if win._bar_drawer.get_visible():
                win._bar_drawer._apply_geometry()
                win._bar_drawer.rack.refresh_lanes(win._lanes)
        elif act == "tmux":
            win.toggle_tmux_drawer(anchor_x=ax)
        elif act == "ask":
            win.present_chat()
            extra = []
            if msg.get("piped_text"):
                pt = str(msg["piped_text"])
                extra.append({"kind": "text_snippet", "name": f"stdin ({len(pt)}c)", "text": pt})
            win._send_current_prompt(override_text=str(msg.get("prompt") or ""), extra_attachments=extra)
        elif act == "open":
            win.present_chat()
        else:  # toggle
            if win.get_visible():
                win.hide_chat()
            else:
                win.present_chat()
        return False

    # Start IPC listener thread
    if UI_IPC_SOCK.exists():
        try:
            UI_IPC_SOCK.unlink()
        except OSError:
            pass
    try:
        UI_PID_FILE.write_text(str(os.getpid()), encoding="utf-8")
        os.chmod(UI_PID_FILE, 0o600)
    except OSError:
        pass
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(str(UI_IPC_SOCK))
    os.chmod(UI_IPC_SOCK, 0o600)
    srv.listen(16)

    def _ipc_loop() -> None:
        while True:
            try:
                conn, _ = srv.accept()
                with conn:
                    raw = conn.recv(262144).decode("utf-8", errors="replace").strip()
                    if not raw:
                        conn.sendall(b'{"ok":false}\n')
                        continue
                    msg = json.loads(raw)
                    done = threading.Event()

                    def _run_on_main(m=msg, ev=done) -> bool:
                        try:
                            _apply_ipc(m)
                        finally:
                            ev.set()
                        return False

                    GLib.idle_add(_run_on_main)
                    if done.wait(timeout=1.5):
                        conn.sendall(b'{"ok":true}\n')
                    else:
                        conn.sendall(b'{"ok":false,"error":"ui_frozen"}\n')
            except OSError:
                break
            except Exception:
                continue

    threading.Thread(target=_ipc_loop, daemon=True).start()
    GLib.idle_add(_apply_ipc, payload)
    loop = GLib.MainLoop()
    try:
        from gi.repository import GLibUnix
        _unix_sig_add = GLibUnix.signal_add
    except (ImportError, AttributeError):
        _unix_sig_add = getattr(GLib, "unix_signal_add", None)
    if callable(_unix_sig_add):
        _unix_sig_add(GLib.PRIORITY_HIGH, signal.SIGTERM, lambda *_: (loop.quit(), False)[1])
        _unix_sig_add(GLib.PRIORITY_HIGH, signal.SIGINT, lambda *_: (loop.quit(), False)[1])
    else:
        signal.signal(signal.SIGTERM, lambda *_: GLib.idle_add(loop.quit))
        signal.signal(signal.SIGINT, lambda *_: GLib.idle_add(loop.quit))
    try:
        loop.run()
    finally:
        try:
            srv.close()
            UI_IPC_SOCK.unlink(missing_ok=True)
            UI_PID_FILE.unlink(missing_ok=True)
        except OSError:
            pass
    return 0


def render_offscreen_shot(mode: str = "column", out_path: str = "/tmp/nc_ai_shot.png") -> int:
    """Render an offscreen Cairo PNG of the Chat Window (column|popup|wing|plus|model|drawer) for visual QA."""
    os.environ["NC_UI_OFFSCREEN"] = "1"
    bw_proc = None
    if os.environ.get("GDK_BACKEND") != "broadway" or Gdk.Display.get_default() is None:
        bw_proc, bw_disp = spawn_broadway()
        if bw_proc is not None and bw_disp:
            os.environ["GDK_BACKEND"] = "broadway"
            os.environ["BROADWAY_DISPLAY"] = bw_disp
            try:
                Gdk.set_allowed_backends("broadway")
                disp = Gdk.Display.open(bw_disp)
                if disp is not None:
                    Gdk.DisplayManager.get().set_default_display(disp)
            except Exception:
                pass
    try:
        global _AI_CSS_PROVIDER
        _AI_CSS_PROVIDER = None
        _install_css()
        if mode == "drawer":
            w = AiTmuxDrawerWindow(offscreen_mock=True)
            w_req, h_req = 720, 440
            w.set_size_request(w_req, h_req)
            w.set_default_size(w_req, h_req)
            target: Gtk.Window = w
        else:
            win = AiChatWindow(force_mode=("popup" if mode == "popup" else "column"), offscreen_mode=mode)
            if mode == "wing":
                w_cur, _ = win.get_size_request()
                w_req, h_req = max(1220, int(w_cur)), 820
            elif mode == "popup":
                w_req, h_req = 560, 680
            else:
                w_cur, _ = win.get_size_request()
                w_req, h_req = max(560, int(w_cur)), 820
            win.set_size_request(w_req, h_req)
            win.set_default_size(w_req, h_req)
            target = win

        if isinstance(target, AiChatWindow):
            target._root_hbox.set_visible(True)
            target._chat_overlay.set_visible(True)
            if mode == "wing":
                target._show_wing_widgets()
            else:
                target._wing_widget.set_visible(False)
                target._split_handle.set_visible(False)
            target._chat_handle.set_visible(mode != "popup")
            if mode not in ("plus", "model"):
                target._pop_holder.set_visible(False)
            target._refresh_queue_card()
            target._refresh_chips()
            if mode == "confirm":
                chat_w_est = max(240, w_req - 40)
                _, nat_msg_h, _, _ = target._msg_vbox.measure(Gtk.Orientation.VERTICAL, chat_w_est)
                h_req = max(h_req, int(nat_msg_h) + 180)

        child = target.get_child()
        if child is not None:
            for m_fn in ("set_margin_start", "set_margin_end", "set_margin_top", "set_margin_bottom"):
                getattr(child, m_fn)(12)
            child.set_size_request(w_req, h_req)
        total_w, total_h = w_req + 24, h_req + 24
        target.set_size_request(total_w, total_h)
        target.set_default_size(total_w, total_h)

        target.present()
        wait_main_loop(80)
        target.allocate(total_w, total_h, -1, None)
        drain_events(120)

        def _draw_backdrop(cr: cairo.Context, _w: int, _h: int) -> None:
            cr.set_source_rgb(0.05, 0.05, 0.07)
            cr.paint()

        render_widget_to_png(target, out_path, total_w, total_h, bg_draw_cb=_draw_backdrop)
        target.destroy()
        print(f"Saved {out_path} ({w_req}x{h_req}px)")
        return 0
    finally:
        stop_broadway(bw_proc)
