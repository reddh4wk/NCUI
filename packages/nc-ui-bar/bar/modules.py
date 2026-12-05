#!/usr/bin/env python3
"""Bar widgets, Waybar `custom/*` drop-in compatibility, and in-process NC-UI modules."""

import datetime
import html
import json
import math
import os
import re
import shlex
import subprocess
import sys
import tempfile
import threading
import time

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GLib", "2.0")
gi.require_version("Pango", "1.0")
gi.require_version("PangoCairo", "1.0")
from gi.repository import Gdk, GLib, Gtk, Pango, PangoCairo

from core import probe
from core.compositors.base import WorkspaceInfo
from core.paths import safe_home_cwd
from core.config import (
    THEME,
    estimate_bar_free_chars_budget,
    get_bar_icon_size_pct,
    get_bar_pill_style,
    get_bar_workspace_count,
    get_bar_workspace_icon_style,
    get_bar_workspace_style,
    get_waybar_compat_enabled,
    hex_to_rgba_f,
)
from core.disk_sync import (
    collect_disk_sync_state,
    format_eta,
    get_disk_sync_bar_mode,
    get_disk_sync_bar_width,
    get_disk_sync_btn_width,
    get_disk_sync_show_text,
)
from core.paths import CORE_ROOT, find_bin
from panels.base import load_panel
from ui.disk_sync_widget import draw_vector_sync_bar
from ui.kit import get_semantic_palette
from ui.markup import format_bytes_short

_AGENT_CMD_RE = re.compile(r"(?:^|\s|/)nc-bar-agent\s+([a-zA-Z0-9_-]+)\b")
_ALNUM_RE = re.compile(r"[A-Za-z0-9\u00C0-\u024F]")
_MARKUP_VSHIFT_RE = re.compile(r"""\s+(?:rise|baseline_shift)\s*=\s*(?:"[^"]*"|'[^']*')""", re.IGNORECASE)
_PILL_CACHE_LOCK = threading.Lock()
PILL_CACHE_FILE = "/tmp/nc_bar_pills.json"


def _save_pill_cache_inproc(panel_id: str, text: str) -> None:
    with _PILL_CACHE_LOCK:
        data = {}
        if os.path.exists(PILL_CACHE_FILE):
            try:
                with open(PILL_CACHE_FILE, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                    if isinstance(loaded, dict):
                        data = loaded
            except Exception:
                pass
        data[panel_id] = text
        try:
            fd, tmp_path = tempfile.mkstemp(dir="/tmp", prefix="nc_pills_", suffix=".tmp")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f)
            os.replace(tmp_path, PILL_CACHE_FILE)
        except Exception:
            pass


def parse_custom_output(raw_out: str, return_type: str = "", escape: bool = False) -> dict:
    """Parse Waybar `custom/*` stdout payload (JSON or 3-line plain text)."""
    out_s = str(raw_out or "")
    lines = [ln for ln in out_s.splitlines() if ln.strip() or return_type != "json"]
    if not lines:
        return {"text": "", "alt": "", "tooltip": "", "classes": [], "percentage": 0}

    first_ln = lines[0]
    if str(return_type or "").lower() == "json":
        try:
            parsed = json.loads(first_ln)
        except Exception:
            parsed = {}
        if not isinstance(parsed, dict):
            parsed = {}
        txt = str(parsed.get("text") or "")
        alt = str(parsed.get("alt") or "")
        tip = str(parsed.get("tooltip") or "")
        if escape:
            txt = html.escape(txt)
            alt = html.escape(alt)
            tip = html.escape(tip)
        raw_cls = parsed.get("class")
        if isinstance(raw_cls, str):
            classes = [c for c in raw_cls.split() if c]
        elif isinstance(raw_cls, list):
            classes = [str(c).strip() for c in raw_cls if str(c).strip()]
        else:
            classes = []
        try:
            pct = int(round(float(parsed.get("percentage") or 0)))
        except Exception:
            pct = 0
        return {"text": txt, "alt": alt, "tooltip": tip, "classes": classes, "percentage": pct}

    txt = lines[0] if len(lines) >= 1 else ""
    tip = lines[1] if len(lines) >= 2 else txt
    cls_line = lines[2] if len(lines) >= 3 else ""
    if escape:
        txt = html.escape(txt)
        tip = html.escape(tip)
    classes = [c for c in cls_line.split() if c]
    return {"text": txt, "alt": "", "tooltip": tip, "classes": classes, "percentage": 0}


def pick_format_icon(format_icons, percentage: int = 0, alt: str = "") -> str:
    """Resolve Waybar `format-icons` (dict by `alt`, list by percentage, or scalar string)."""
    if not format_icons:
        return ""
    if isinstance(format_icons, str):
        return format_icons
    if isinstance(format_icons, dict):
        if alt and alt in format_icons:
            return str(format_icons[alt])
        return str(format_icons.get("default") or "")
    if isinstance(format_icons, list) and format_icons:
        clamped = max(0, min(100, int(percentage or 0)))
        idx = min(len(format_icons) - 1, int(clamped * len(format_icons) / 101))
        return str(format_icons[idx])
    return ""


def format_custom_text(fmt: str, parsed: dict, format_icons=None) -> str:
    """Format Waybar `format` template with `{text}`, `{alt}`, `{icon}`, `{percentage}`."""
    tpl = str(fmt or "{text}").replace("{}", "{text}")
    icon = pick_format_icon(format_icons, parsed.get("percentage", 0), parsed.get("alt", ""))
    vals = {
        "text": parsed.get("text", ""),
        "alt": parsed.get("alt", ""),
        "tooltip": parsed.get("tooltip", ""),
        "icon": icon,
        "percentage": parsed.get("percentage", 0),
    }
    try:
        return tpl.format(**vals)
    except Exception:
        return str(parsed.get("text") or "")


def widget_css_name(mod_id: str) -> str:
    if mod_id.startswith("custom/"):
        return "custom-" + mod_id.split("/", 1)[1]
    if mod_id in ("niri/workspaces", "hyprland/workspaces", "sway/workspaces", "i3/workspaces", "river/tags"):
        return "workspaces"
    if mod_id in ("niri/window", "hyprland/window", "sway/window", "i3/window", "river/window"):
        return "window"
    return mod_id.replace("/", "-")


def _widget_anchor_x(widget: Gtk.Widget) -> int | None:
    try:
        top = widget.get_toplevel()
        if top is None or not isinstance(top, Gtk.Window):
            return None
        alloc = widget.get_allocation()
        if alloc.width <= 0:
            return None
        coords = widget.translate_coordinates(top, max(0, alloc.width // 2), 0)
        if coords is None:
            return None
        if isinstance(coords, tuple) and len(coords) >= 3:
            ok, tx, _ty = coords
            return int(tx) if ok else None
        if isinstance(coords, tuple) and len(coords) == 2:
            return int(coords[0])
    except Exception:
        pass
    return None


def _run_bar_command(cmd_str: str, widget: Gtk.Widget, via_kbd: bool = False) -> None:
    raw = str(cmd_str or "").strip()
    if not raw:
        return
    try:
        tokens = shlex.split(raw)
    except Exception:
        tokens = []

    if tokens and os.path.basename(tokens[0]) == "nc-ctl":
        nc_ctl = find_bin("nc-ctl") or os.path.join(CORE_ROOT, "bin", "nc-ctl")
        args = [sys.executable, nc_ctl] + tokens[1:]
        sub = tokens[1] if len(tokens) > 1 else ""
        if sub in ("popup", "settings", "ai"):
            if "--x" not in tokens:
                cx = _widget_anchor_x(widget)
                if cx is not None and cx > 0:
                    args.extend(["--x", str(cx)])
            if via_kbd and "--kbd" not in tokens:
                args.append("--kbd")
        probe.spawn_bg(args)
        return

    try:
        subprocess.Popen(
            ["/bin/sh", "-c", raw],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            cwd=safe_home_cwd(),
            start_new_session=True,
        )
    except Exception:
        pass


def _is_pua_icon_cp(cp: int) -> bool:
    return (0xE000 <= cp <= 0xF8FF) or (0xF0000 <= cp <= 0x10FFFF)


def _apply_pua_scale_attrs(plain: str, base_attrs, scale: float):
    if abs(scale - 1.0) <= 0.01 or not plain:
        return base_attrs
    has_pua = False
    spans: list[tuple[int, int]] = []
    byte_pos = 0
    run_start: int | None = None
    for ch in plain:
        b_len = len(ch.encode("utf-8"))
        if _is_pua_icon_cp(ord(ch)):
            has_pua = True
            if run_start is None:
                run_start = byte_pos
        else:
            if run_start is not None:
                spans.append((run_start, byte_pos))
                run_start = None
        byte_pos += b_len
    if run_start is not None:
        spans.append((run_start, byte_pos))
    if not has_pua:
        return base_attrs
    attrs = base_attrs.copy() if base_attrs is not None else Pango.AttrList()
    for s_idx, e_idx in spans:
        a = Pango.attr_scale_new(float(scale))
        a.start_index = s_idx
        a.end_index = e_idx
        attrs.insert(a)
    return attrs


class BarPillLabel(Gtk.Label):
    """Single-line bar label enforcing optical vertical centering across all fonts and plugins."""

    _cap_cache: dict[str, float] = {}

    def __init__(self, text: str = "") -> None:
        super().__init__(label="")
        self._raw_content: str = ""
        self._is_markup: bool = False
        self.set_single_line_mode(True)
        self.set_yalign(0.5)
        if text:
            self.set_text(text)

    def set_text(self, text: str) -> None:
        clean = str(text or "").replace("\r\n", " ").replace("\r", " ").replace("\n", " ")
        self._raw_content = clean
        self._is_markup = False
        scale = get_bar_icon_size_pct() / 100.0
        super().set_text(clean)
        self.set_attributes(_apply_pua_scale_attrs(clean, None, scale))

    def set_markup(self, markup: str) -> None:
        clean = str(markup or "").replace("\r\n", " ").replace("\r", " ").replace("\n", " ")
        clean = _MARKUP_VSHIFT_RE.sub("", clean)
        self._raw_content = clean
        self._is_markup = True
        scale = get_bar_icon_size_pct() / 100.0
        if abs(scale - 1.0) <= 0.01:
            self.set_attributes(None)
            super().set_markup(clean)
            return
        try:
            ok, attrs, plain, _accel = Pango.parse_markup(clean, -1, "\x00")
        except Exception:
            ok = False
            attrs, plain = None, clean
        if ok:
            super().set_text(plain)
            self.set_attributes(_apply_pua_scale_attrs(plain, attrs, scale))
        else:
            self.set_attributes(None)
            super().set_markup(clean)

    def refresh_icon_scale(self) -> None:
        if self._is_markup:
            self.set_markup(self._raw_content)
        else:
            self.set_text(self._raw_content)
        self.queue_resize()
        self.queue_draw()

    def _cap_half_height(self, pango_ctx: Pango.Context) -> float:
        fd = pango_ctx.get_font_description()
        key = fd.to_string() if fd is not None else ""
        cached = self._cap_cache.get(key)
        if cached is not None:
            return cached
        ref = Pango.Layout.new(pango_ctx)
        ref.set_text("H0", -1)
        ink, _log = ref.get_extents()
        base = ref.get_baseline() / Pango.SCALE
        if ink.height > 0:
            cap_mid_above_base = base - (ink.y + ink.height / 2.0) / Pango.SCALE
        else:
            cap_mid_above_base = base * 0.5
        self._cap_cache[key] = cap_mid_above_base
        return cap_mid_above_base

    def do_draw(self, cr) -> bool:
        ctx = self.get_style_context()
        state = ctx.get_state()
        alloc = self.get_allocation()
        w, h = alloc.width, alloc.height
        if w <= 0 or h <= 0:
            return False

        m = ctx.get_margin(state)
        bx, by = m.left, m.top
        bw = max(0, w - m.left - m.right)
        bh = max(0, h - m.top - m.bottom)
        if bw > 0 and bh > 0:
            Gtk.render_background(ctx, cr, bx, by, bw, bh)
            Gtk.render_frame(ctx, cr, bx, by, bw, bh)

        layout = self.get_layout()
        if layout is None:
            return False

        ox, _oy = self.get_layout_offsets()
        lx = ox - alloc.x

        parent = self.get_parent()
        if isinstance(parent, Gtk.Button):
            p_alloc = parent.get_allocation()
            p_ctx = parent.get_style_context()
            p_m = p_ctx.get_margin(p_ctx.get_state())
            p_bh = max(0, p_alloc.height - p_m.top - p_m.bottom)
            target_mid = (p_alloc.y + p_m.top + p_bh / 2.0) - alloc.y
        else:
            target_mid = by + bh / 2.0

        ink, log = layout.get_extents()
        plain = layout.get_text() or ""
        if _ALNUM_RE.search(plain):
            base = layout.get_baseline() / Pango.SCALE
            optical_mid = base - self._cap_half_height(layout.get_context())
        elif ink.height > 0:
            optical_mid = (ink.y + ink.height / 2.0) / Pango.SCALE
        else:
            optical_mid = (log.y + log.height / 2.0) / Pango.SCALE

        ly = int(math.floor(target_mid - optical_mid + 0.5))
        Gtk.render_layout(ctx, cr, lx, ly, layout)
        return True


class BarModuleWidget(Gtk.EventBox):
    """Base interactive module container enforcing canonical NC-Bar pill classes and hover."""

    default_pill_class: str = "module-nc"
    above_child_input: bool = True

    def __init__(self, mod_id: str, cfg: dict, output_name: str = "") -> None:
        super().__init__()
        self.module_id = mod_id
        self.cfg = dict(cfg or {})
        self.output_name = str(output_name or "")
        self._base_classes: set[str] = set()
        self._dynamic_classes: list[str] = []
        self._destroyed = False
        self._hovered = False

        self.set_visible_window(False)
        self.set_above_child(self.above_child_input)
        self.set_no_show_all(True)
        self.hide()
        self.add_events(
            Gdk.EventMask.BUTTON_PRESS_MASK
            | Gdk.EventMask.SCROLL_MASK
            | Gdk.EventMask.SMOOTH_SCROLL_MASK
            | Gdk.EventMask.ENTER_NOTIFY_MASK
            | Gdk.EventMask.LEAVE_NOTIFY_MASK
        )
        self.connect("button-press-event", self._on_button_press)
        self.connect("scroll-event", self._on_scroll)
        self.connect("enter-notify-event", self._on_hover_enter)
        self.connect("leave-notify-event", self._on_hover_leave)
        self.connect("destroy", self._on_destroy)

    def _on_destroy(self, *_args) -> None:
        self._destroyed = True

    def style_target(self) -> Gtk.Widget:
        return self

    def _sync_hover_state(self) -> None:
        target = self.style_target()
        if target is None:
            return
        ctx = target.get_style_context()
        if self._hovered and self.is_interactive():
            ctx.add_class("nc-hover")
            target.set_state_flags(Gtk.StateFlags.PRELIGHT, False)
        else:
            ctx.remove_class("nc-hover")
            target.unset_state_flags(Gtk.StateFlags.PRELIGHT)
        target.queue_draw()

    def _on_hover_enter(self, _w, ev) -> bool:
        if getattr(ev, "detail", None) == Gdk.NotifyType.INFERIOR or not self.is_interactive():
            return False
        self._hovered = True
        self._sync_hover_state()
        return False

    def _on_hover_leave(self, _w, ev) -> bool:
        if getattr(ev, "detail", None) == Gdk.NotifyType.INFERIOR:
            return False
        self.clear_hover()
        return False

    def clear_hover(self) -> None:
        """Clear sticky hover/prelight state on this module's style target."""
        self._hovered = False
        self._sync_hover_state()

    def reveal(self) -> None:
        """Reveal this module and all child widgets while preserving `no-show-all`."""
        for ch in self.get_children():
            ch.show_all()
        self.show()

    def is_interactive(self) -> bool:
        return bool(
            self.cfg.get("on-click")
            or self.cfg.get("on-click-right")
            or self.cfg.get("on-click-middle")
            or self.cfg.get("on-scroll-up")
            or self.cfg.get("on-scroll-down")
        )

    def has_scroll_action(self) -> bool:
        return bool(self.cfg.get("on-scroll-up") or self.cfg.get("on-scroll-down"))

    def get_focus_items(self) -> list[tuple[str, Gtk.Widget, object]]:
        """Return `(item_id, css_widget, controller)` entries for keyboard focus traversal."""
        if not self.get_visible() or not self.is_interactive():
            return []
        return [(self.module_id, self.style_target(), self)]

    def _resolve_pill_class(self) -> str:
        return self.default_pill_class

    def apply_base_classes(self, widget: Gtk.Widget) -> None:
        ctx = widget.get_style_context()
        base = ["module"]
        pill_cls = self._resolve_pill_class()
        if pill_cls:
            base.append(pill_cls)
        raw_cls = self.cfg.get("class")
        if isinstance(raw_cls, str):
            base.extend(c for c in raw_cls.split() if c)
        elif isinstance(raw_cls, list):
            base.extend(str(c).strip() for c in raw_cls if str(c).strip())
        for c in base:
            self._base_classes.add(c)
            ctx.add_class(c)

    def update_dynamic_classes(self, classes: list[str]) -> None:
        w = self.style_target()
        ctx = w.get_style_context()
        clean = [c for c in classes if c and c not in self._base_classes]
        for old in self._dynamic_classes:
            if old not in clean and old not in self._base_classes:
                ctx.remove_class(old)
        for new_c in clean:
            if new_c not in self._dynamic_classes:
                ctx.add_class(new_c)
        self._dynamic_classes = clean

    def trigger_primary(self, via_kbd: bool = False) -> None:
        cmd = str(self.cfg.get("on-click") or "").strip()
        if cmd:
            _run_bar_command(cmd, self.style_target(), via_kbd=via_kbd)
        self.on_after_event()

    def trigger_secondary(self, via_kbd: bool = False) -> None:
        cmd = str(self.cfg.get("on-click-right") or "").strip()
        if cmd:
            _run_bar_command(cmd, self.style_target(), via_kbd=via_kbd)
        self.on_after_event()

    def trigger_middle(self, via_kbd: bool = False) -> None:
        cmd = str(self.cfg.get("on-click-middle") or "").strip()
        if cmd:
            _run_bar_command(cmd, self.style_target(), via_kbd=via_kbd)
        self.on_after_event()

    def trigger_scroll(self, direction: str) -> None:
        key = "on-scroll-up" if direction == "up" else "on-scroll-down"
        cmd = str(self.cfg.get(key) or "").strip()
        if cmd:
            _run_bar_command(cmd, self.style_target(), via_kbd=False)
        self.on_after_event()

    def on_after_event(self) -> None:
        return

    def trigger_signal(self, _sig_num: int) -> None:
        return

    def reload_style_state(self) -> None:
        return

    def refresh_now(self) -> None:
        return

    def _on_button_press(self, _w, ev) -> bool:
        if ev.button == 1:
            self.trigger_primary(via_kbd=False)
            return bool(self.cfg.get("on-click"))
        if ev.button == 2:
            self.trigger_middle(via_kbd=False)
            return bool(self.cfg.get("on-click-middle"))
        if ev.button == 3:
            self.trigger_secondary(via_kbd=False)
            return bool(self.cfg.get("on-click-right"))
        return False

    def _on_scroll(self, _w, ev) -> bool:
        direction = ""
        if ev.direction == Gdk.ScrollDirection.UP:
            direction = "up"
        elif ev.direction == Gdk.ScrollDirection.DOWN:
            direction = "down"
        elif ev.direction == Gdk.ScrollDirection.SMOOTH:
            _ok, _dx, dy = ev.get_scroll_deltas()
            if dy < -0.1:
                direction = "up"
            elif dy > 0.1:
                direction = "down"
        if not direction:
            return False
        if self.cfg.get("on-scroll-up" if direction == "up" else "on-scroll-down"):
            self.trigger_scroll(direction)
            return True
        return False


class CustomTextModule(BarModuleWidget):
    """Supports both Waybar `custom/*` scripts/streams and static `format` buttons."""

    def _resolve_pill_class(self) -> str:
        if self.module_id == "custom/media" or str(self.cfg.get("panel") or "").strip() == "media":
            return "module-nc-media"
        return "module-nc"

    def __init__(self, mod_id: str, cfg: dict, output_name: str = "", mon_w: int = 1920) -> None:
        super().__init__(mod_id, cfg, output_name=output_name)
        self._mon_w = max(320, int(mon_w or 1920))
        self.label = BarPillLabel()
        self.label.set_name(widget_css_name(mod_id))
        self.apply_base_classes(self.label)
        self.label.set_single_line_mode(True)
        if isinstance(self.cfg.get("max-length"), int) and self.cfg["max-length"] > 0:
            self.label.set_max_width_chars(int(self.cfg["max-length"]))
            self.label.set_ellipsize(Pango.EllipsizeMode.END)
        self.add(self.label)

        self._wake = threading.Event()
        self._proc: subprocess.Popen | None = None
        self._exec_cmd = str(self.cfg.get("exec") or "").strip()
        self._exec_if = str(self.cfg.get("exec-if") or "").strip()
        self._ret_type = str(self.cfg.get("return-type") or "").strip().lower()
        self._fmt = str(self.cfg.get("format") or "{}")
        self._fmt_icons = self.cfg.get("format-icons")
        self._hide_empty = bool(self.cfg.get("hide-empty-text", False))
        self._escape = bool(self.cfg.get("escape", False))
        self._tooltip_en = bool(self.cfg.get("tooltip", False))
        self._tooltip_fmt = self.cfg.get("tooltip-format")
        self._signal_num = self.cfg.get("signal") if isinstance(self.cfg.get("signal"), int) else None
        self._agent_panel = str(self.cfg.get("panel") or "").strip()
        if not self._agent_panel and get_waybar_compat_enabled():
            m_agent = _AGENT_CMD_RE.search(self._exec_cmd)
            if m_agent:
                self._agent_panel = m_agent.group(1)
        if self._agent_panel == "media" or mod_id == "custom/media":
            med_c = int(estimate_bar_free_chars_budget(mon_w=self._mon_w).get("media_chars", 28))
            self.label.set_max_width_chars(max(8, med_c))
            self.label.set_ellipsize(Pango.EllipsizeMode.END)

        if self._agent_panel or self._exec_cmd or self._exec_if:
            self._start_worker()
        else:
            self.label.set_markup(format_custom_text(self._fmt, {"text": ""}, self._fmt_icons))
            self.reveal()

    def style_target(self) -> Gtk.Widget:
        return self.label

    def _on_destroy(self, *_args) -> None:
        super()._on_destroy()
        self._wake.set()
        if self._proc is not None:
            try:
                self._proc.terminate()
            except Exception:
                pass

    def _apply_rendered(self, parsed: dict | None) -> None:
        if self._destroyed:
            return
        if parsed is None:
            self.hide()
            return
        txt = str(parsed.get("text") or "")
        rendered = format_custom_text(self._fmt, parsed, self._fmt_icons)
        if (self._hide_empty and not txt) or not rendered:
            self.hide()
            return
        try:
            self.label.set_markup(rendered)
        except Exception:
            self.label.set_text(txt or rendered)

        self.update_dynamic_classes(list(parsed.get("classes") or []))
        if self._tooltip_en:
            tip = str(parsed.get("tooltip") or "")
            if isinstance(self._tooltip_fmt, str) and self._tooltip_fmt:
                tip = format_custom_text(self._tooltip_fmt, parsed, self._fmt_icons)
            self.label.set_tooltip_markup(tip) if tip else self.label.set_has_tooltip(False)
        else:
            self.label.set_has_tooltip(False)
        self.reveal()
        if self._hovered:
            self._sync_hover_state()

    def _poll_once(self) -> None:
        if self._agent_panel:
            try:
                if self._agent_panel == "media":
                    med_c = int(estimate_bar_free_chars_budget(mon_w=self._mon_w).get("media_chars", 28))
                    GLib.idle_add(self.label.set_max_width_chars, max(8, med_c))
                panel = load_panel(self._agent_panel)
                pill = panel.get_bar_pill()
                txt = str(pill.get("text") or "")
                _save_pill_cache_inproc(self._agent_panel, txt)
                raw_cls = pill.get("class")
                if isinstance(raw_cls, str):
                    classes = [c for c in raw_cls.split() if c]
                elif isinstance(raw_cls, list):
                    classes = [str(c).strip() for c in raw_cls if str(c).strip()]
                else:
                    classes = ["module-nc-empty" if not txt else "module-nc"]
                parsed = {
                    "text": txt,
                    "alt": "",
                    "tooltip": str(pill.get("tooltip") or ""),
                    "classes": classes,
                    "percentage": 0,
                }
                GLib.idle_add(self._apply_rendered, parsed)
            except Exception as e:
                err_parsed = {
                    "text": f"\uf071 {self._agent_panel}",
                    "alt": "",
                    "tooltip": f"{type(e).__name__}: {e}",
                    "classes": ["module-nc", "module-nc-error"],
                    "percentage": 0,
                }
                GLib.idle_add(self._apply_rendered, err_parsed)
            return

        if self._exec_if:
            try:
                r_if = subprocess.run(["/bin/sh", "-c", self._exec_if], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5.0, cwd=safe_home_cwd())
                if r_if.returncode != 0:
                    GLib.idle_add(self._apply_rendered, None)
                    return
            except Exception:
                GLib.idle_add(self._apply_rendered, None)
                return

        if not self._exec_cmd:
            return
        try:
            env = os.environ.copy()
            if self.output_name:
                env["NC_BAR_OUTPUT_NAME"] = self.output_name
                if get_waybar_compat_enabled():
                    env["WAYBAR_OUTPUT_NAME"] = self.output_name
            r = subprocess.run(["/bin/sh", "-c", self._exec_cmd], capture_output=True, text=True, timeout=8.0, env=env, cwd=safe_home_cwd())
            if r.returncode != 0 or not (r.stdout or "").strip():
                GLib.idle_add(self._apply_rendered, None)
                return
            parsed = parse_custom_output(r.stdout, return_type=self._ret_type, escape=self._escape)
            GLib.idle_add(self._apply_rendered, parsed)
        except Exception:
            GLib.idle_add(self._apply_rendered, None)

    def _start_worker(self) -> None:
        raw_iv = self.cfg.get("interval")
        is_once = (str(raw_iv).lower() == "once")
        try:
            iv_sec = float(raw_iv) if raw_iv is not None and not is_once else 0.0
        except Exception:
            iv_sec = 0.0

        def _loop():
            if is_once:
                self._poll_once()
                return
            if self._signal_num is not None and iv_sec <= 0 and not self._agent_panel:
                while not self._destroyed:
                    self._poll_once()
                    self._wake.clear()
                    self._wake.wait()
                return
            if iv_sec > 0 or self._agent_panel:
                period = max(0.25, iv_sec if iv_sec > 0 else 2.0)
                while not self._destroyed:
                    self._poll_once()
                    self._wake.clear()
                    self._wake.wait(period)
                return
            restart_iv = self.cfg.get("restart-interval")
            while not self._destroyed:
                try:
                    env = os.environ.copy()
                    if self.output_name:
                        env["NC_BAR_OUTPUT_NAME"] = self.output_name
                        if get_waybar_compat_enabled():
                            env["WAYBAR_OUTPUT_NAME"] = self.output_name
                    proc = subprocess.Popen(
                        ["/bin/sh", "-c", self._exec_cmd],
                        stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL,
                        text=True,
                        bufsize=1,
                        env=env,
                        cwd=safe_home_cwd(),
                    )
                    self._proc = proc
                    if proc.stdout is not None:
                        for ln in proc.stdout:
                            if self._destroyed:
                                break
                            parsed = parse_custom_output(ln, return_type=self._ret_type, escape=self._escape)
                            GLib.idle_add(self._apply_rendered, parsed)
                    proc.wait()
                except Exception:
                    GLib.idle_add(self._apply_rendered, None)
                finally:
                    self._proc = None
                if self._destroyed or not restart_iv or float(restart_iv) <= 0:
                    break
                time.sleep(max(0.1, float(restart_iv)))

        threading.Thread(target=_loop, daemon=True).start()

    def on_after_event(self) -> None:
        if bool(self.cfg.get("exec-on-event", True)) and (self._exec_cmd or self._exec_if):
            self._wake.set()

    def trigger_signal(self, sig_num: int) -> None:
        if self._signal_num is not None and int(sig_num) == int(self._signal_num):
            self._wake.set()

    def refresh_now(self) -> None:
        self._wake.set()


class WorkspacesModule(BarModuleWidget):
    """Multi-compositor workspaces pill container (`#workspaces` + `button` children)."""

    default_pill_class: str = ""
    above_child_input: bool = False

    def __init__(self, mod_id: str, cfg: dict, backend, output_name: str = "", on_change=None) -> None:
        super().__init__(mod_id, cfg, output_name=output_name)
        self.backend = backend
        self._on_change = on_change
        self.box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        self.box.set_name("workspaces")
        self.apply_base_classes(self.box)
        self.add(self.box)
        self._ws_buttons: list[tuple[str, Gtk.Button, object]] = []

        self.backend.subscribe(self._on_backend_event)
        self.refresh_workspaces()

    def is_interactive(self) -> bool:
        return True

    def style_target(self) -> Gtk.Widget:
        return self.box

    def get_focus_items(self) -> list[tuple[str, Gtk.Widget, object]]:
        if not self.get_visible():
            return []
        return [(f"{self.module_id}:{ws_id}", btn, ctrl) for ws_id, btn, ctrl in self._ws_buttons if btn.get_visible()]

    def _on_backend_event(self, cat: str) -> None:
        if self._destroyed or cat not in ("workspaces", "outputs"):
            return
        GLib.idle_add(self.refresh_workspaces)

    def _ws_label(self, ws) -> str:
        icon_style = get_bar_workspace_icon_style()
        if icon_style == "numbers":
            return str(ws.idx)
        if icon_style == "bars":
            return "\u2501\u2501" if (ws.active or ws.focused) else "\u2500"
        icons = self.cfg.get("format-icons")
        if isinstance(icons, dict):
            if ws.name in icons:
                ic = str(icons[ws.name])
            elif str(ws.idx) in icons:
                ic = str(icons[str(ws.idx)])
            elif ws.focused and "focused" in icons:
                ic = str(icons["focused"])
            elif ws.active and "active" in icons:
                ic = str(icons["active"])
            elif "default" in icons:
                ic = str(icons["default"])
            else:
                ic = ws.name
        else:
            ic = ws.name
        fmt = str(self.cfg.get("format") or "{name}")
        try:
            return fmt.format(icon=ic, name=ws.name, index=ws.idx, output=ws.output)
        except Exception:
            return ic

    def _build_workspace_slots(self) -> tuple[list[WorkspaceInfo], int, bool]:
        ws_count = get_bar_workspace_count()
        all_out = bool(self.cfg.get("all-outputs", False))
        out_filter = None if all_out else (self.output_name or None)
        live = self.backend.get_workspaces(output=out_filter)
        by_idx: dict[int, WorkspaceInfo] = {}
        for lw in live:
            if lw.idx >= 1 and lw.idx not in by_idx:
                by_idx[lw.idx] = lw
            elif lw.name.isdigit() and int(lw.name) not in by_idx:
                by_idx[int(lw.name)] = lw

        slots: list[WorkspaceInfo] = []
        active_pos = -1
        for i in range(1, ws_count + 1):
            lw = by_idx.get(i)
            if lw is not None:
                ws_obj = lw
            else:
                ws_obj = WorkspaceInfo(
                    id="",
                    idx=i,
                    name=str(i),
                    output=self.output_name,
                    active=False,
                    focused=False,
                    urgent=False,
                    windows=0,
                )
            if active_pos < 0 and (ws_obj.focused or ws_obj.active):
                active_pos = i - 1
            slots.append(ws_obj)

        if not live and slots:
            slots[0] = WorkspaceInfo(
                id="",
                idx=1,
                name="1",
                output=self.output_name,
                active=True,
                focused=True,
                urgent=False,
                windows=0,
            )
            active_pos = 0
        elif active_pos < 0:
            lw_act = next((w for w in live if w.focused or w.active), None)
            if lw_act is not None and lw_act.idx >= 1:
                active_pos = max(0, min(len(slots) - 1, lw_act.idx - 1))
            else:
                active_pos = 0
        return slots, active_pos, bool(live)

    def _focus_slot(self, ws: WorkspaceInfo) -> None:
        if ws.id:
            self.backend.focus_workspace(ws)
        else:
            self.backend.focus_workspace(ws.idx)

    def _step_workspace(self, delta: int) -> None:
        slots, active_pos, _has_live = self._build_workspace_slots()
        if not slots:
            return
        nxt = slots[(active_pos + delta) % len(slots)]
        self._focus_slot(nxt)

    def refresh_workspaces(self) -> bool:
        if self._destroyed:
            return False
        slots, active_pos, _has_live = self._build_workspace_slots()
        for ch in list(self.box.get_children()):
            self.box.remove(ch)
            try:
                ch.destroy()
            except Exception:
                pass
        self._ws_buttons.clear()

        if len(slots) <= 1:
            self.hide()
            if callable(self._on_change):
                self._on_change()
            return False

        ws_style = get_bar_workspace_style()
        ws_box_ctx = self.box.get_style_context()
        if ws_style == "single":
            ws_box_ctx.add_class("ws-single-mode")
        else:
            ws_box_ctx.remove_class("ws-single-mode")
        mod_ref = self
        if ws_style == "single":
            cur_ws = slots[active_pos]
            icons = self.cfg.get("format-icons")
            if isinstance(icons, dict):
                ic = str(icons.get("focused") or icons.get("active") or icons.get("default") or "\uf111")
            else:
                ic = "\uf111"
            btn = Gtk.Button()
            btn.add(BarPillLabel(f"{ic} {cur_ws.idx}/{len(slots)}"))
            btn.set_relief(Gtk.ReliefStyle.NONE)
            btn.set_can_focus(False)
            btn.add_events(Gdk.EventMask.BUTTON_PRESS_MASK)
            ctx = btn.get_style_context()
            ctx.add_class("ws-single")
            if cur_ws.active or active_pos >= 0:
                ctx.add_class("active")
            if cur_ws.focused:
                ctx.add_class("focused")
            if cur_ws.urgent:
                ctx.add_class("urgent")

            def _on_single_press(_w, ev) -> bool:
                if ev.button == 1:
                    mod_ref._step_workspace(1)
                    return True
                if ev.button == 3:
                    mod_ref._step_workspace(-1)
                    return True
                return False

            btn.connect("button-press-event", _on_single_press)
            self.box.pack_start(btn, False, False, 0)

            class _WsSingleCtrl:
                def has_scroll_action(self) -> bool:
                    return True

                def trigger_primary(self, via_kbd: bool = False):
                    mod_ref._step_workspace(1)

                def trigger_secondary(self, via_kbd: bool = False):
                    mod_ref._step_workspace(-1)

                def trigger_scroll(self, direction: str):
                    mod_ref._step_workspace(1 if direction == "down" else -1)

            self._ws_buttons.append((cur_ws.id or str(cur_ws.idx), btn, _WsSingleCtrl()))
        else:
            for ws in slots:
                btn = Gtk.Button()
                btn.add(BarPillLabel(self._ws_label(ws)))
                btn.set_relief(Gtk.ReliefStyle.NONE)
                btn.set_can_focus(False)
                ctx = btn.get_style_context()
                if ws.active:
                    ctx.add_class("active")
                if ws.focused:
                    ctx.add_class("focused")
                if ws.urgent:
                    ctx.add_class("urgent")
                if ws.windows == 0 and not ws.active and not ws.focused:
                    ctx.add_class("empty")
                btn.connect("clicked", lambda _b, w=ws: mod_ref._focus_slot(w))
                self.box.pack_start(btn, False, False, 0)

                class _WsCtrl:
                    def __init__(self, target_ws):
                        self._ws = target_ws

                    def has_scroll_action(self) -> bool:
                        return True

                    def trigger_primary(self, via_kbd: bool = False):
                        mod_ref._focus_slot(self._ws)

                    def trigger_secondary(self, via_kbd: bool = False):
                        mod_ref._focus_slot(self._ws)

                    def trigger_scroll(self, direction: str):
                        mod_ref._step_workspace(1 if direction == "down" else -1)

                self._ws_buttons.append((ws.id or str(ws.idx), btn, _WsCtrl(ws)))

        self.reveal()
        if callable(self._on_change):
            self._on_change()
        return False

    def trigger_scroll(self, direction: str) -> None:
        self._step_workspace(1 if direction == "down" else -1)

    def refresh_now(self) -> None:
        if not self._destroyed:
            GLib.idle_add(self.refresh_workspaces)


class WindowTitleModule(BarModuleWidget):
    """Multi-compositor focused window title label (`#window`)."""

    default_pill_class: str = ""

    def __init__(self, mod_id: str, cfg: dict, backend, output_name: str = "", mon_w: int = 1920) -> None:
        super().__init__(mod_id, cfg, output_name=output_name)
        self.backend = backend
        self._mon_w = max(320, int(mon_w or 1920))
        self.label = BarPillLabel()
        self.label.set_name("window")
        self.apply_base_classes(self.label)
        self.label.set_single_line_mode(True)
        max_len = int(self.cfg.get("max-length") or 120)
        win_budget = int(estimate_bar_free_chars_budget(mon_w=self._mon_w).get("window_chars", 40))
        self.label.set_max_width_chars(max(8, min(max_len, win_budget)))
        self.label.set_ellipsize(Pango.EllipsizeMode.END)
        self.add(self.label)
        self.backend.subscribe(self._on_backend_event)
        self.refresh_window()

    def style_target(self) -> Gtk.Widget:
        return self.label

    def _on_backend_event(self, cat: str) -> None:
        if not self._destroyed and cat in ("window", "workspaces", "outputs"):
            GLib.idle_add(self.refresh_window)

    def refresh_window(self) -> bool:
        if self._destroyed:
            return False
        win = self.backend.get_active_window(output=self.output_name or None)
        title = str(win.title if win else "").strip()
        if not title:
            self.hide()
            return False
        fmt = str(self.cfg.get("format") or "{title}")
        try:
            rendered = fmt.format(title=title, app_id=(win.app_id if win else ""))
        except Exception:
            rendered = title
        self.label.set_text(rendered)
        self.reveal()
        return False

    def refresh_now(self) -> None:
        if not self._destroyed:
            GLib.idle_add(self.refresh_window)


class ClockAliasModule(BarModuleWidget):
    """Lightweight Waybar `clock` compatibility module."""

    def __init__(self, mod_id: str, cfg: dict, output_name: str = "") -> None:
        super().__init__(mod_id, cfg, output_name=output_name)
        self.label = BarPillLabel()
        self.label.set_name("clock")
        self.apply_base_classes(self.label)
        self.label.set_single_line_mode(True)
        self.add(self.label)
        self._tick()
        GLib.timeout_add_seconds(1, self._tick)

    def style_target(self) -> Gtk.Widget:
        return self.label

    def _tick(self) -> bool:
        if self._destroyed:
            return False
        fmt = str(self.cfg.get("format") or "{:%H:%M}")
        now = datetime.datetime.now()
        try:
            txt = fmt.format(now)
        except Exception:
            txt = now.strftime("%H:%M")
        self.label.set_text(txt)
        self.reveal()
        return True

    def refresh_now(self) -> None:
        if not self._destroyed:
            GLib.idle_add(lambda: (self._tick() and False))


class GroupModule(Gtk.Box):
    """Container supporting Waybar `group/*` composite modules."""

    def __init__(self, mod_id: str, cfg: dict, full_cfg: dict, backend, output_name: str, on_change=None, mon_w: int = 1920) -> None:
        super().__init__(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.module_id = mod_id
        self.set_name(widget_css_name(mod_id))
        self.children_mods: list[object] = []
        for child_id in (cfg.get("modules") or []):
            w = build_module_widget(child_id, full_cfg, backend, output_name, on_change=on_change, mon_w=mon_w)
            if w is not None:
                self.children_mods.append(w)
                self.pack_start(w, False, False, 0)

    def get_focus_items(self) -> list[tuple[str, Gtk.Widget, object]]:
        items = []
        for ch in self.children_mods:
            if hasattr(ch, "get_focus_items"):
                items.extend(ch.get_focus_items())
        return items

    def trigger_signal(self, sig_num: int) -> None:
        for ch in self.children_mods:
            if hasattr(ch, "trigger_signal"):
                ch.trigger_signal(sig_num)

    def refresh_now(self) -> None:
        for ch in self.children_mods:
            if hasattr(ch, "refresh_now"):
                ch.refresh_now()


class DiskSyncBarModule(BarModuleWidget):
    """Height-adaptive Cairo vector bar pill for kernel writeback & disk sync queues."""

    def __init__(self, mod_id: str, cfg: dict, output_name: str = "") -> None:
        super().__init__(mod_id, cfg, output_name=output_name)
        self.canvas = Gtk.DrawingArea()
        self.canvas.set_name(widget_css_name(mod_id))
        self.apply_base_classes(self.canvas)
        self.canvas.set_app_paintable(True)
        self.add(self.canvas)

        self._wake = threading.Event()
        self._state: dict = {"active": False}
        self._btn_w = get_disk_sync_btn_width()
        self._bar_w = get_disk_sync_bar_width()
        self._bar_mode = get_disk_sync_bar_mode()
        self._show_text = get_disk_sync_show_text()
        self._phase = 0.0
        self._anim_id: int | None = None
        self._tooltip_en = bool(self.cfg.get("tooltip", True))

        self.canvas.set_size_request(self._btn_w, -1)
        self.canvas.connect("draw", self._on_draw)

        self._start_poller()

    def style_target(self) -> Gtk.Widget:
        return self.canvas

    def _stop_anim(self) -> None:
        if self._anim_id is not None:
            GLib.source_remove(self._anim_id)
            self._anim_id = None

    def _ensure_anim(self, running: bool) -> None:
        if running and self._anim_id is None and not self._destroyed:
            self._anim_id = GLib.timeout_add(65, self._tick_anim)
        elif not running:
            self._stop_anim()

    def _tick_anim(self) -> bool:
        if self._destroyed or not (self._state.get("active") and self._state.get("indeterminate")):
            self._anim_id = None
            return False
        self._phase = (self._phase + 0.045) % 1.0
        self.canvas.queue_draw()
        return True

    def _on_destroy(self, *_args) -> None:
        super()._on_destroy()
        self._wake.set()
        self._stop_anim()

    def _apply_state(self, st: dict) -> None:
        if self._destroyed:
            return
        self._state = st
        self._bar_mode = get_disk_sync_bar_mode()
        self._btn_w = get_disk_sync_btn_width()
        self._bar_w = get_disk_sync_bar_width()
        self._show_text = get_disk_sync_show_text()

        active = bool(st.get("active"))
        if self._bar_mode == "auto" and not active:
            self._stop_anim()
            self.hide()
            return

        self.canvas.set_size_request(self._btn_w, -1)
        if active:
            cls = ["flushing"]
            if st.get("has_sync_waiter"):
                cls.append("sync-wait")
        else:
            cls = ["idle"]
        self.update_dynamic_classes(cls)

        if self._tooltip_en:
            if active:
                pend_h = format_bytes_short(st.get("pending_bytes") or 0)
                rate_s = f"{float(st.get('rate_mb_s') or 0.0):.1f} MB/s"
                eta_s = format_eta(st.get("eta_sec"))
                devs = ", ".join(d["name"] for d in (st.get("devices") or ())[:2]) or "-"
                pct_s = "--" if st.get("indeterminate") else f"{float(st.get('progress_pct') or 0.0):.0f}%"
                self.canvas.set_tooltip_text(f"{devs}: {pend_h} ({pct_s}) · {rate_s} · ETA {eta_s}")
            else:
                self.canvas.set_tooltip_text("Writeback clean")
        else:
            self.canvas.set_has_tooltip(False)

        self._ensure_anim(bool(active and st.get("indeterminate")))
        self.reveal()
        if self._hovered:
            self._sync_hover_state()
        self.canvas.queue_draw()

    def _start_poller(self) -> None:
        def _loop():
            while not self._destroyed:
                try:
                    st = collect_disk_sync_state()
                except Exception:
                    st = {"active": False}
                GLib.idle_add(self._apply_state, st)
                period = 1.0 if st.get("active") else 2.0
                self._wake.clear()
                self._wake.wait(period)

        threading.Thread(target=_loop, daemon=True).start()

    def refresh_now(self) -> None:
        self._wake.set()

    def _on_draw(self, widget: Gtk.Widget, cr) -> bool:
        ctx = widget.get_style_context()
        state = ctx.get_state()
        alloc = widget.get_allocation()
        w, h = float(alloc.width), float(alloc.height)
        if w <= 4.0 or h <= 4.0:
            return False

        m = ctx.get_margin(state)
        bx = float(m.left)
        by = float(m.top)
        bw = max(0.0, w - float(m.left + m.right))
        bh = max(0.0, h - float(m.top + m.bottom))
        if bw <= 4.0 or bh <= 4.0:
            return False

        Gtk.render_background(ctx, cr, bx, by, bw, bh)
        Gtk.render_frame(ctx, cr, bx, by, bw, bh)

        pal = get_semantic_palette()
        typo = THEME.get("typography", {})
        ff = str(typo.get("font_family") or "Courier")
        active = bool(self._state.get("active"))
        fg = ctx.get_color(state)
        cy = by + bh * 0.5

        side_pad = max(8.0, min(14.0, bw * 0.08))
        inner_w = max(8.0, bw - 2.0 * side_pad)

        def _ink_box(layout: Pango.Layout) -> tuple[float, float, float, float]:
            ink, log = layout.get_extents()
            rect = ink if (ink.width > 0 and ink.height > 0) else log
            return (
                float(rect.x) / Pango.SCALE,
                float(rect.y) / Pango.SCALE,
                float(rect.width) / Pango.SCALE,
                float(rect.height) / Pango.SCALE,
            )

        pctx = widget.get_pango_context()
        icon_char = "\uf287" if (active and self._state.get("primary_usb")) else "\uf0a0"
        base_fd = ctx.get_font(state)
        icon_scale = get_bar_icon_size_pct() / 100.0
        if base_fd is not None and base_fd.get_size() > 0:
            icon_fd = base_fd.copy()
            if abs(icon_scale - 1.0) > 0.01:
                if icon_fd.get_size_is_absolute():
                    icon_fd.set_absolute_size(max(8.0 * Pango.SCALE, icon_fd.get_size() * icon_scale))
                else:
                    icon_fd.set_size(max(6 * Pango.SCALE, int(round(icon_fd.get_size() * icon_scale))))
        else:
            icon_pt = max(8.0, min(20.0, bh * 0.44 * icon_scale))
            icon_fd = Pango.FontDescription(f"{ff}, Symbols Nerd Font {icon_pt:.1f}")
        icon_lay = Pango.Layout.new(pctx)
        icon_lay.set_font_description(icon_fd)
        icon_lay.set_text(icon_char, -1)
        ic_x_off, ic_y_off, ic_w, ic_h = _ink_box(icon_lay)

        gap = 6.0
        txt_lay = None
        t_x_off, t_y_off, t_w, t_h = 0.0, 0.0, 0.0, 0.0
        txt_opt_mid = 0.0
        if self._show_text:
            base_fd = ctx.get_font(state)
            txt_fd = base_fd.copy() if base_fd is not None else Pango.FontDescription(f"{ff} Bold 10")
            if base_fd is None or base_fd.get_size() <= 0:
                txt_fd.set_size(int(max(8.5, min(11.5, bh * 0.36)) * Pango.SCALE))
            txt_fd.set_weight(Pango.Weight.BOLD)
            lay = Pango.Layout.new(pctx)
            lay.set_font_description(txt_fd)
            if active:
                pend_s = format_bytes_short(self._state.get("pending_bytes") or 0).replace("iB", "").replace(" ", "")
                if self._state.get("indeterminate"):
                    cands = [pend_s]
                else:
                    pct_s = f"{float(self._state.get('progress_pct') or 0.0):.0f}%"
                    cands = [f"{pct_s} {pend_s}", pct_s, pend_s]
            else:
                cands = ["OK"]
            min_bar = max(16.0, min(float(self._bar_w), inner_w - ic_w - gap))
            max_txt_w = max(0.0, inner_w - ic_w - gap - min_bar - gap)
            for cand in cands:
                lay.set_text(cand, -1)
                cx_off, cy_off, cw, ch = _ink_box(lay)
                if cw <= max_txt_w:
                    txt_lay = lay
                    t_x_off, t_y_off, t_w, t_h = cx_off, cy_off, cw, ch
                    if _ALNUM_RE.search(cand):
                        ref = Pango.Layout.new(pctx)
                        ref.set_font_description(txt_fd)
                        ref.set_text("H0", -1)
                        ref_ink, _ref_log = ref.get_extents()
                        ref_base = ref.get_baseline() / Pango.SCALE
                        cap_half = (
                            ref_base - (ref_ink.y + ref_ink.height * 0.5) / Pango.SCALE
                            if ref_ink.height > 0
                            else ref_base * 0.5
                        )
                        txt_opt_mid = (lay.get_baseline() / Pango.SCALE) - cap_half
                    else:
                        txt_opt_mid = cy_off + ch * 0.5
                    break

        avail_for_bar = inner_w - ic_w - gap - ((t_w + gap) if txt_lay is not None else 0.0)
        bar_len = max(14.0, min(float(self._bar_w), max(14.0, avail_for_bar)))
        bar_h = max(6.0, min(bh - 8.0, round(bh * 0.42)))
        total_w = ic_w + gap + bar_len + ((gap + t_w) if txt_lay is not None else 0.0)

        is_kbd_foc = ctx.has_class("nc-kbd-focus")
        use_css_ink = bool(not active or self._hovered or is_kbd_foc)

        start_x = bx + (bw - total_w) * 0.5
        ic_draw_x = start_x - ic_x_off
        ic_draw_y = cy - (ic_y_off + ic_h * 0.5)
        if use_css_ink:
            Gtk.render_layout(ctx, cr, ic_draw_x, ic_draw_y, icon_lay)
        else:
            ir, ig, ib, _ = hex_to_rgba_f(pal["attention"])
            cr.set_source_rgba(ir, ig, ib, 0.98)
            cr.move_to(ic_draw_x, ic_draw_y)
            PangoCairo.show_layout(cr, icon_lay)

        bar_x = start_x + ic_w + gap
        bar_y = cy - bar_h * 0.5
        draw_vector_sync_bar(
            cr,
            bar_x,
            bar_y,
            bar_len,
            bar_h,
            float(self._state.get("progress_pct") or 0.0),
            active=active,
            indeterminate=bool(self._state.get("indeterminate")),
            phase=self._phase,
            pal=pal,
            pill_style=get_bar_pill_style(),
            hovered=bool(self._hovered),
        )

        if txt_lay is not None:
            tx = bar_x + bar_len + gap - t_x_off
            ty = cy - txt_opt_mid
            if use_css_ink:
                Gtk.render_layout(ctx, cr, tx, ty, txt_lay)
            else:
                tr, tg, tb, _ = hex_to_rgba_f(pal["focus_val"])
                cr.set_source_rgba(tr, tg, tb, 0.98)
                cr.move_to(tx, ty)
                PangoCairo.show_layout(cr, txt_lay)

        return True


def build_module_widget(
    mod_id: str,
    full_cfg: dict,
    backend,
    output_name: str = "",
    on_change=None,
    mon_w: int = 1920,
):
    """Construct an interactive NC-UI / Waybar module widget for `mod_id`."""
    if not mod_id or mod_id.startswith("custom/nc-spacer-") or mod_id == "tray":
        return None
    mcfg = dict(full_cfg.get(mod_id) or {})

    if mod_id == "custom/disk_sync" or mcfg.get("panel") == "disk_sync":
        return DiskSyncBarModule(mod_id, mcfg, output_name=output_name)
    if mod_id.startswith("group/"):
        return GroupModule(mod_id, mcfg, full_cfg, backend, output_name, on_change=on_change, mon_w=mon_w)
    if mod_id in ("niri/workspaces", "hyprland/workspaces", "sway/workspaces", "i3/workspaces", "river/tags"):
        return WorkspacesModule(mod_id, mcfg, backend, output_name=output_name, on_change=on_change)
    if mod_id in ("niri/window", "hyprland/window", "sway/window", "i3/window", "river/window"):
        return WindowTitleModule(mod_id, mcfg, backend, output_name=output_name, mon_w=mon_w)
    if mod_id == "clock":
        return ClockAliasModule(mod_id, mcfg, output_name=output_name)
    return CustomTextModule(mod_id, mcfg, output_name=output_name, mon_w=mon_w)
