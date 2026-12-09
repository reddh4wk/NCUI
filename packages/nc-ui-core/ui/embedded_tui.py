#!/usr/bin/env python3
"""Reusable Cairo + libvterm Embedded Terminal Widget for NC-UI (`ui/embedded_tui.py`)."""

import math
import os
import re
import shlex
import shutil
import subprocess
import time
from types import SimpleNamespace
import cairo
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Graphene", "1.0")
gi.require_version("Pango", "1.0")
gi.require_version("PangoCairo", "1.0")
from gi.repository import Gdk, GLib, Graphene, Gtk, Pango, PangoCairo  # noqa: E402
from core import probe  # noqa: E402
from core.config import (  # noqa: E402
    THEME,
    get_effective_card_spacing,
    get_effective_font_size_pt,
    get_effective_ui_scale,
)
from core.i18n import t  # noqa: E402
from ui.canvas import Canvas  # noqa: E402
from ui.gtk4_helpers import iter_children, scroll_is_mouse_wheel  # noqa: E402
from ui.kit import ActionBtn, Badge, Box, Divider, FoldIconBtn, StateBadge, Txt, get_active_inline_entry, get_semantic_palette, hex_to_rgba_f, rounded_rect_path as _rounded_rect  # noqa: E402
from ui.widgets import AsciiCard, _extract_and_strip_bg_spans  # noqa: E402
from panels.cc_engine_resources import (  # noqa: E402
    _tui_copy_text,
    _tui_read_clipboard,
    close_embedded_tui,
    get_active_tui,
    get_or_start_tui_session,
    get_tui_session,
    handle_cc_resources_key_press,
    set_active_tui,
    start_tui_session,
)

TUI_VERT_CHROME_PX = 22
TUI_FLUSH_VERT_CHROME_PX = 14
PANEL_TERM_ID = "panel_term"
TMUX_SOCKET = "ncui"
PANEL_TERM_MIN_ROWS = 18
PANEL_TERM_MAX_ROWS = 50
PANEL_TERM_COMPACT_ROWS = 6
_PANEL_TERM_META: dict = {}
_PANEL_TERM_CONFIRM_KILL: set[str] = set()
_PANEL_TERM_ON_EXIT: dict[str, object] = {}
_PANEL_TERM_WATCHERS: dict[str, int] = {}
_PANEL_TERM_POPOUT_TS: dict[str, float] = {}
_PANEL_TERM_AUTO_REATTACHED: set[str] = set()


def _hex_to_rgb_f(hex_str: str, fallback: tuple = (0.0, 0.94, 1.0)) -> tuple:
    return hex_to_rgba_f(hex_str, 1.0, fallback)[:3]


def _compute_tui_grid_metrics(target_w: int, char_w: float, font_size_pt: float = 9.0, flush: bool = False):
    typo = THEME["typography"]
    ff = str(typo.get("font_family", "Courier") or "Courier")
    pt = max(7.0, float(font_size_pt or 9.0))
    no_liga = Pango.AttrList()
    no_liga.insert(Pango.AttrFontFeatures.new("liga=0, clig=0, dlig=0, hlig=0"))
    surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, 1, 1)
    cr = cairo.Context(surf)
    lay = PangoCairo.create_layout(cr)
    lay.set_attributes(no_liga)
    desc_reg = Pango.FontDescription.from_string(
        f"{ff}, DejaVu Sans Mono, Liberation Mono, monospace, Symbols Nerd Font {pt:.1f}"
    )
    desc_bold = Pango.FontDescription.from_string(
        f"{ff}, DejaVu Sans Mono, Liberation Mono, monospace, Symbols Nerd Font bold {pt:.1f}"
    )
    lay.set_font_description(desc_reg)
    lay.set_text("0" * 40, -1)
    _, log_r = lay.get_pixel_extents()
    cw = max(5.0, float(log_r.width) / 40.0)
    ch = max(11.0, float(log_r.height))
    if flush:
        inset_each = (char_w * 0.5) + max(10.0, char_w * 1.25)
    else:
        inset_each = (char_w * 2.0) + max(6.0, char_w * 0.95)
    avail_w = max(240.0, float(target_w) - 2.0 * inset_each)
    min_cols = 72 if pt >= 10.5 else 84
    cols = max(min_cols, int(avail_w // cw))
    return cols, cw, ch, desc_reg, desc_bold


class EmbeddedTuiWidget(Gtk.Box):
    def __init__(
        self,
        tui_id: str,
        session,
        map_width: int,
        char_w: float,
        target_height_px: int = 0,
        mouse_reporting: bool = True,
        show_cursor: bool = False,
        font_size_pt: float = 9.0,
        flush: bool = False,
        bot_inset_px: int = 0,
    ):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.tui_id = str(tui_id)
        self.session = session
        self.map_width = max(380, int(map_width))
        self.char_w = max(5.0, float(char_w))
        self.mouse_reporting = bool(mouse_reporting)
        self.show_cursor = bool(show_cursor)
        self.font_size_pt = max(7.0, float(font_size_pt or 9.0))
        self.flush = bool(flush)
        self._bot_inset_px = max(0, int(bot_inset_px or 0)) if self.flush else 0
        self._kbd_selected = False
        self._last_pointer_xy = (0.0, 0.0)
        self._drag_origin = (0.0, 0.0)
        self._no_liga_attrs = Pango.AttrList()
        self._no_liga_attrs.insert(Pango.AttrFontFeatures.new("liga=0, clig=0, dlig=0, hlig=0"))
        self._metrics_sig = None
        self._cw = 7.0
        self._ch = 13.0
        self._desc_reg = None
        self._desc_bold = None
        self._target_height_px = int(target_height_px or 0)
        self._update_metrics(self.map_width)
        vert_chrome = (TUI_FLUSH_VERT_CHROME_PX + self._bot_inset_px) if self.flush else TUI_VERT_CHROME_PX
        self._ch_draw = (
            max(float(self._ch), (float(target_height_px) - vert_chrome) / float(max(1, self.session.rows)))
            if target_height_px > 0
            else float(self._ch)
        )
        self._last_geom = (
            (self.char_w * 0.5 + max(10.0, self.char_w * 1.25)) if self.flush else (self.char_w * 2.0 + max(6.0, self.char_w * 0.95)),
            7.0 if self.flush else 10.5,
            self._cw,
            self._ch_draw,
        )

        total_h = max(int(round(vert_chrome + self.session.rows * self._ch)), int(target_height_px))
        self.da = Gtk.DrawingArea()
        self.da.set_hexpand(True)
        self.da.set_vexpand(True)
        self.da.set_size_request(self.map_width, total_h)
        self.da.set_draw_func(self._on_draw)
        self.set_size_request(self.map_width, total_h)
        self.append(self.da)

        self.set_can_focus(True)
        self.set_focusable(True)
        self.connect("map", self._on_map)

        focus_ctrl = Gtk.EventControllerFocus()
        focus_ctrl.connect("leave", self._on_focus_out)
        self.add_controller(focus_ctrl)

        key_ctrl = Gtk.EventControllerKey()
        key_ctrl.connect("key-pressed", self._on_key_pressed)
        self.add_controller(key_ctrl)

        mot_ctrl = Gtk.EventControllerMotion()
        mot_ctrl.connect("enter", self._on_enter)
        mot_ctrl.connect("leave", self._on_leave)
        mot_ctrl.connect("motion", self._on_motion)
        self.add_controller(mot_ctrl)

        click_ctrl = Gtk.GestureClick()
        click_ctrl.set_button(0)
        click_ctrl.connect("pressed", self._on_button_pressed)
        click_ctrl.connect("released", self._on_button_released)
        self.add_controller(click_ctrl)

        drag_ctrl = Gtk.GestureDrag()
        drag_ctrl.set_button(1)
        drag_ctrl.connect("drag-begin", self._on_drag_begin)
        drag_ctrl.connect("drag-update", self._on_drag_update)
        self.add_controller(drag_ctrl)

        scroll_ctrl = Gtk.EventControllerScroll.new(Gtk.EventControllerScrollFlags.VERTICAL)
        scroll_ctrl.connect("scroll", self._on_scroll)
        self.add_controller(scroll_ctrl)

        self._redraw_cb = lambda: self.da.queue_draw()
        self.session.on_redraw = self._redraw_cb
        self.connect("unrealize", self._on_destroy)
        self.connect("destroy", self._on_destroy)

    def set_kbd_selected(self, selected: bool) -> None:
        sel = bool(selected)
        if getattr(self, "_kbd_selected", False) != sel:
            self._kbd_selected = sel
            if getattr(self, "da", None) is not None:
                self.da.queue_draw()

    def _on_map(self, *_args) -> None:
        if self.session is not None and getattr(self.session, "on_redraw", None) is None:
            self.session.on_redraw = self._redraw_cb
        if get_active_tui() != self.tui_id:
            return

        def _claim() -> bool:
            if get_active_tui() == self.tui_id and self.get_mapped():
                self.grab_focus()
            return False

        GLib.idle_add(_claim)

    def _on_focus_out(self, *_args) -> None:
        if get_active_tui() == self.tui_id:
            set_active_tui("")

    def _on_key_pressed(self, ctrl, keyval: int, keycode: int, state) -> bool:
        if get_active_tui() != self.tui_id or get_active_inline_entry():
            return False
        root = self.get_root()
        pb = getattr(root, "prompt_bar", None) if root is not None else None
        if pb is not None and pb.get_visible():
            return False
        cur_ev = ctrl.get_current_event()
        grp = int(cur_ev.get_layout()) if (cur_ev is not None and hasattr(cur_ev, "get_layout")) else 0
        ev = SimpleNamespace(
            keyval=int(keyval),
            keycode=int(keycode),
            hardware_keycode=int(keycode),
            state=state,
            group=grp,
            layout=grp,
        )
        panel = getattr(root, "panel", None) if root is not None else None
        if panel is not None and hasattr(panel, "on_key_press"):
            return bool(panel.on_key_press(ev))
        return bool(handle_cc_resources_key_press(SimpleNamespace(shell=root), ev))

    def sync_from(self, other: "EmbeddedTuiWidget") -> None:
        old_sess = self.session
        new_sess = other.session
        if old_sess is not new_sess and old_sess is not None:
            if getattr(old_sess, "on_redraw", None) is self._redraw_cb:
                old_sess.on_redraw = None
        self.tui_id = other.tui_id
        self.session = new_sess
        self.mouse_reporting = other.mouse_reporting
        self.show_cursor = other.show_cursor
        self.font_size_pt = other.font_size_pt
        self.flush = other.flush
        self._bot_inset_px = other._bot_inset_px
        self.map_width = other.map_width
        self.char_w = other.char_w
        self._ch_draw = other._ch_draw
        self._target_height_px = other._target_height_px
        self._metrics_sig = None
        self._update_metrics(self.map_width)
        vert_chrome = (TUI_FLUSH_VERT_CHROME_PX + self._bot_inset_px) if self.flush else TUI_VERT_CHROME_PX
        total_h = max(
            int(round(vert_chrome + self.session.rows * self._ch)),
            int(self._target_height_px),
        )
        if self.get_size_request() != (self.map_width, total_h):
            self.da.set_size_request(self.map_width, total_h)
            self.set_size_request(self.map_width, total_h)
        if self.session is not None:
            self.session.on_redraw = self._redraw_cb
        if get_active_tui() == self.tui_id and self.get_mapped():
            self.grab_focus()
        self.da.queue_draw()

    def _resolve_box_rails(self, alloc_w: float) -> tuple[float, float]:
        ref_lbl = getattr(self, "_ref_label", None)
        layout = ref_lbl.get_layout() if ref_lbl is not None else None
        if layout is not None:
            text = layout.get_text() or ""
            first_nl = text.find("\n")
            line0_str = text[:first_nl] if first_nl >= 0 else text
            if len(line0_str) >= 2:
                p_first = layout.index_to_pos(0)
                b_last = len(line0_str[:-1].encode("utf-8"))
                p_last = layout.index_to_pos(b_last)
                x_left = (p_first.x + p_first.width * 0.5) / Pango.SCALE
                x_right = max(x_left + 2.0, (p_last.x + p_last.width * 0.5) / Pango.SCALE)
                return x_left, x_right
        x_left = self.char_w * 0.5
        x_right = max(x_left + 2.0, alloc_w - self.char_w * 0.5)
        return x_left, x_right

    def _update_metrics(self, target_w: int) -> None:
        typo = THEME["typography"]
        ff = str(typo.get("font_family", "Courier") or "Courier")
        sig = (ff, int(target_w), round(self.font_size_pt, 2), bool(self.flush))
        if self._metrics_sig == sig and self._desc_reg is not None:
            return
        self._metrics_sig = sig
        cols, cw, ch, desc_reg, desc_bold = _compute_tui_grid_metrics(
            target_w, self.char_w, font_size_pt=self.font_size_pt, flush=self.flush
        )
        self._cw = cw
        self._ch = ch
        self._desc_reg = desc_reg
        self._desc_bold = desc_bold
        if self.session.cols != cols:
            self.session.resize(self.session.rows, cols)

    def _on_destroy(self, *_args) -> None:
        if getattr(self.session, "on_redraw", None) is self._redraw_cb:
            self.session.on_redraw = None

    def _xy_to_cell(self, ex: float, ey: float):
        x0, y0, cw, ch = self._last_geom
        cols, rows = self.session.cols, self.session.rows
        if x0 <= ex <= (x0 + cols * cw) and y0 <= ey <= (y0 + rows * ch):
            c = max(1, min(cols, int((ex - x0) / cw) + 1))
            r = max(1, min(rows, int((ey - y0) / ch) + 1))
            return c, r
        return None

    def _xy_to_view_rc(self, ex: float, ey: float) -> tuple[int, int]:
        x0, y0, cw, ch = self._last_geom
        cols = max(1, int(self.session.cols))
        rows = max(1, int(self.session.rows))
        vc = max(0, min(cols - 1, int((ex - x0) / max(1.0, cw))))
        vr = max(0, min(rows - 1, int((ey - y0) / max(1.0, ch))))
        return vr, vc

    def _on_enter(self, _ctrl, x: float, y: float) -> None:
        self._last_pointer_xy = (float(x), float(y))
        if not self.mouse_reporting:
            self.set_cursor_from_name("text")

    def _on_leave(self, _ctrl) -> None:
        if not self.mouse_reporting:
            self.set_cursor(None)

    def _shell_root(self):
        root = self.get_root()
        return root if (root is not None and hasattr(root, "set_key_capture_grab")) else None

    def _on_button_pressed(self, gesture, n_press: int, x: float, y: float) -> None:
        self._last_pointer_xy = (float(x), float(y))
        btn = int(gesture.get_current_button() or 0)
        state = gesture.get_current_event_state()
        shell = self._shell_root()
        sel_mode = (not self.mouse_reporting) or bool(state & Gdk.ModifierType.SHIFT_MASK)

        if btn == 1:
            set_active_tui(self.tui_id, shell=shell)
            self.grab_focus()
            self.da.queue_draw()
            if sel_mode:
                vr, vc = self._xy_to_view_rc(x, y)
                if n_press == 1:
                    self.session.begin_selection(vr, vc)
                elif n_press == 2:
                    self.session.select_word_at(vr, vc)
                    txt = self.session.get_selected_text()
                    if txt:
                        _tui_copy_text(txt, primary=True)
                elif n_press >= 3:
                    self.session.select_line_at(vr)
                    txt = self.session.get_selected_text()
                    if txt:
                        _tui_copy_text(txt, primary=True)
                self.da.queue_draw()
                return

        if sel_mode:
            if btn == 2:
                set_active_tui(self.tui_id, shell=shell)
                self.grab_focus()
                if self.session.alive:
                    clip = _tui_read_clipboard(primary=True) or _tui_read_clipboard(primary=False)
                    if clip:
                        self.session.paste_text(clip)
                self.da.queue_draw()
                gesture.set_state(Gtk.EventSequenceState.CLAIMED)
                return
            if btn == 3:
                set_active_tui(self.tui_id, shell=shell)
                self.grab_focus()
                if self.session.has_selection():
                    txt = self.session.get_selected_text()
                    if txt:
                        _tui_copy_text(txt, primary=False)
                    self.session.clear_selection()
                elif self.session.alive:
                    clip = _tui_read_clipboard(primary=False)
                    if clip:
                        self.session.paste_text(clip)
                self.da.queue_draw()
                gesture.set_state(Gtk.EventSequenceState.CLAIMED)
                return

        if not self.mouse_reporting:
            return
        cell = self._xy_to_cell(x, y)
        if cell is not None and btn in (1, 2, 3):
            sgr_btn = {1: 0, 2: 1, 3: 2}[btn]
            self.session.send_bytes(f"\x1b[<{sgr_btn};{cell[0]};{cell[1]}M".encode("ascii"))

    def _on_button_released(self, gesture, _n_press: int, x: float, y: float) -> None:
        self._last_pointer_xy = (float(x), float(y))
        btn = int(gesture.get_current_button() or 0)
        state = gesture.get_current_event_state()
        sel_mode = (not self.mouse_reporting) or bool(state & Gdk.ModifierType.SHIFT_MASK)

        if btn == 1 and (sel_mode or self.session.sel_active):
            self.session.end_selection()
            txt = self.session.get_selected_text()
            if txt:
                _tui_copy_text(txt, primary=True)
            self.da.queue_draw()
            return

        if not self.mouse_reporting:
            return
        cell = self._xy_to_cell(x, y)
        if cell is not None and btn in (1, 2, 3):
            sgr_btn = {1: 0, 2: 1, 3: 2}[btn]
            self.session.send_bytes(f"\x1b[<{sgr_btn};{cell[0]};{cell[1]}m".encode("ascii"))

    def _update_sel_xy(self, ex: float, ey: float) -> None:
        if not self.session.sel_active:
            return
        _x0, y0, _cw, ch = self._last_geom
        rows = max(1, int(self.session.rows))
        if ey < y0:
            self.session.scroll_by(1)
        elif ey > (y0 + rows * ch):
            self.session.scroll_by(-1)
        vr, vc = self._xy_to_view_rc(ex, ey)
        self.session.update_selection(vr, vc)
        self.da.queue_draw()

    def _on_drag_begin(self, _gesture, sx: float, sy: float) -> None:
        self._drag_origin = (float(sx), float(sy))

    def _on_drag_update(self, _gesture, ox: float, oy: float) -> None:
        ex, ey = self._drag_origin[0] + float(ox), self._drag_origin[1] + float(oy)
        self._last_pointer_xy = (ex, ey)
        self._update_sel_xy(ex, ey)

    def _on_motion(self, _ctrl, x: float, y: float) -> None:
        self._last_pointer_xy = (float(x), float(y))
        self._update_sel_xy(float(x), float(y))

    def _on_scroll(self, ctrl, _dx: float, dy: float) -> bool:
        thresh = 0.0 if scroll_is_mouse_wheel(ctrl) else 0.05
        if abs(float(dy)) <= thresh:
            return False
        state = ctrl.get_current_event_state()
        sel_mode = (not self.mouse_reporting) or bool(state & Gdk.ModifierType.SHIFT_MASK)
        if sel_mode:
            step = 3 if dy < 0 else -3
            _, _, _, _, cur_off, sb_len, _ = self.session.get_viewport_snapshot()
            if (step > 0 and cur_off >= sb_len) or (step < 0 and cur_off <= 0):
                return False
            self.session.scroll_by(step)
            self.da.queue_draw()
            return True
        if get_active_tui() != self.tui_id or not self.mouse_reporting:
            return False
        ex, ey = self._last_pointer_xy
        cell = self._xy_to_cell(ex, ey)
        if cell is None:
            return False
        btn = 64 if dy < 0 else 65
        self.session.send_bytes(f"\x1b[<{btn};{cell[0]};{cell[1]}M".encode("ascii"))
        return True

    def _on_draw(self, da, cr, width: int = 0, height: int = 0) -> None:
        da_w = int(width or da.get_width())
        da_h = int(height or da.get_height())
        ref_lbl = getattr(self, "_ref_label", None)
        ref_lay = ref_lbl.get_layout() if ref_lbl is not None else None
        box_w = ref_lay.get_pixel_size()[0] if ref_lay is not None else 0
        alloc_w = float(box_w if box_w > 0 else max(self.map_width, da_w))
        if abs(int(round(alloc_w)) - self.map_width) > 2:
            self.map_width = int(round(alloc_w))
            self._update_metrics(self.map_width)

        rows, cols, grid_snap, (cur_r, cur_c), scroll_offset, sb_len, sel_bounds = self.session.get_viewport_snapshot()

        cw = self._cw
        ch = self._ch_draw
        term_w = cols * cw
        term_h = rows * ch
        x_left, x_right = self._resolve_box_rails(alloc_w)
        p = get_semantic_palette()
        is_active = get_active_tui() == self.tui_id
        def_fg = _hex_to_rgb_f(p["focus_val"], (0.89, 0.92, 0.99))
        def_bg = _hex_to_rgb_f(p["structure_bg"], (0.10, 0.11, 0.14))

        if self.flush:
            toplevel = self.get_root()
            bot_inset = (
                float(toplevel.get_cairo_bottom_inset_px())
                if hasattr(toplevel, "get_cairo_bottom_inset_px")
                else float(self._bot_inset_px)
            )
            pad_x = max(10.0, self.char_w * 1.25)
            pad_y = 6.5
            vx0 = math.floor(x_left) + 0.5
            vx1 = math.floor(x_right) + 0.5
            fw = max(40.0, vx1 - vx0)
            fy0 = 0.5
            y_bot = max(
                20.0,
                math.floor(max(float(da_h), term_h + TUI_FLUSH_VERT_CHROME_PX + bot_inset)) - 0.5 - bot_inset,
            )
            fh = max(20.0, y_bot - fy0)
            bs = str(THEME.get("ascii", {}).get("box_style", "rounded"))
            rad = (
                min(self.char_w * 0.65, self._ch * 0.45, fw * 0.25, fh * 0.25)
                if bs in ("rounded", "dashed")
                else 0.0
            )
            x0 = vx0 + max(pad_x, (fw - term_w) * 0.5)
            y0 = fy0 + pad_y
            self._last_geom = (x0, y0, cw, ch)

            cr.save()
            _rounded_rect(cr, vx0, fy0, fw, fh, rad)
            cr.set_source_rgba(def_bg[0], def_bg[1], def_bg[2], 0.55)
            cr.fill_preserve()
            cr.clip()
        else:
            pad_x = max(6.0, self.char_w * 0.95)
            pad_y = 6.0
            fx0 = math.floor(x_left + self.char_w * 1.5) + 0.5
            fx1 = math.floor(x_right - self.char_w * 1.5) + 0.5
            fw = max(40.0, fx1 - fx0)
            fy0 = 4.5
            fy1 = max(fy0 + 20.0, math.floor(max(float(da_h), term_h + TUI_VERT_CHROME_PX) - 6.0) + 0.5)
            fh = fy1 - fy0

            x0 = fx0 + max(pad_x, (fw - term_w) * 0.5)
            y0 = fy0 + pad_y
            self._last_geom = (x0, y0, cw, ch)

            cr.save()
            _rounded_rect(cr, fx0, fy0, fw, fh, 4.0)
            cr.set_source_rgba(def_bg[0], def_bg[1], def_bg[2], 0.50)
            cr.fill_preserve()
            cr.clip()

        layout = PangoCairo.create_layout(cr)
        layout.set_attributes(self._no_liga_attrs)

        sel_rgb = _hex_to_rgb_f(p["intent"], (0.0, 0.94, 1.0))
        view_base_abs = max(0, sb_len - scroll_offset)
        for r, row in enumerate(grid_snap):
            ry = y0 + r * ch
            c = 0
            while c < cols:
                txt, fg, bg, bold, rev = row[c]
                eff_bg = (fg or def_fg) if rev else bg
                if eff_bg is not None:
                    c2 = c + 1
                    while c2 < cols:
                        t2 = row[c2]
                        eb2 = (t2[1] or def_fg) if t2[4] else t2[2]
                        if eb2 != eff_bg:
                            break
                        c2 += 1
                    cr.set_source_rgb(*eff_bg)
                    cr.rectangle(x0 + c * cw, ry, (c2 - c) * cw + 0.5, ch + 0.5)
                    cr.fill()
                    c = c2
                else:
                    c += 1
            if sel_bounds is not None:
                sr, sc, er, ec = sel_bounds
                abs_r = view_base_abs + r
                if sr <= abs_r <= er:
                    c0 = sc if abs_r == sr else 0
                    c1 = min(cols - 1, ec) if abs_r == er else (cols - 1)
                    if c0 <= c1:
                        cr.set_source_rgba(sel_rgb[0], sel_rgb[1], sel_rgb[2], 0.28)
                        cr.rectangle(x0 + c0 * cw, ry, (c1 - c0 + 1) * cw, ch)
                        cr.fill()

        for r, row in enumerate(grid_snap):
            ry = y0 + r * ch
            c = 0
            while c < cols:
                txt, fg, bg, bold, rev = row[c]
                if not txt or txt == " ":
                    c += 1
                    continue
                eff_fg = (bg or def_bg) if rev else (fg or def_fg)
                layout.set_font_description(self._desc_bold if bold else self._desc_reg)
                cr.set_source_rgb(*eff_fg)
                if len(txt) == 1 and 32 < ord(txt) < 127:
                    run = [txt]
                    c2 = c + 1
                    while c2 < cols:
                        t2 = row[c2]
                        ef2 = (t2[2] or def_bg) if t2[4] else (t2[1] or def_fg)
                        if not t2[0] or len(t2[0]) != 1 or not (32 <= ord(t2[0]) < 127) or ef2 != eff_fg or t2[3] != bold:
                            break
                        run.append(t2[0])
                        c2 += 1
                    layout.set_text("".join(run), -1)
                    cr.move_to(x0 + c * cw, ry)
                    PangoCairo.show_layout(cr, layout)
                    c = c2
                else:
                    layout.set_text(txt, -1)
                    cr.move_to(x0 + c * cw, ry)
                    PangoCairo.show_layout(cr, layout)
                    c += 1

        if self.show_cursor and is_active and self.session.alive and scroll_offset == 0 and 0 <= cur_r < rows and 0 <= cur_c < cols:
            cr_rgb = _hex_to_rgb_f(p["intent"], (0.0, 0.94, 1.0))
            cr.set_source_rgba(*cr_rgb, 0.85)
            cr.rectangle(x0 + cur_c * cw, y0 + cur_r * ch + 1.0, max(2.0, min(2.5, cw * 0.3)), max(8.0, ch - 2.0))
            cr.fill()
        if sb_len > 0 and scroll_offset > 0:
            sb_right = (vx1 if self.flush else fx1) - 5.5
            sb_top = (fy0 + 4.0) if self.flush else (fy0 + 4.0)
            sb_h = max(12.0, (fh - 8.0))
            total_lines = sb_len + rows
            thumb_h = max(18.0, sb_h * (rows / float(max(1, total_lines))))
            frac = 1.0 - (scroll_offset / float(max(1, sb_len)))
            thumb_y = sb_top + frac * max(0.0, sb_h - thumb_h)
            cr.set_source_rgba(sel_rgb[0], sel_rgb[1], sel_rgb[2], 0.55)
            _rounded_rect(cr, sb_right, thumb_y, 3.0, thumb_h, 1.5)
            cr.fill()
        cr.restore()

        if self.flush:
            _rounded_rect(cr, vx0, fy0, fw, fh, rad)
            if is_active:
                br, bg_c, bb = _hex_to_rgb_f(p["intent"], (0.0, 0.94, 1.0))
                cr.set_source_rgba(br, bg_c, bb, 0.95)
                cr.set_line_width(1.6)
            elif getattr(self, "_kbd_selected", False):
                br, bg_c, bb = _hex_to_rgb_f(p["intent"], (0.0, 0.94, 1.0))
                cr.set_source_rgba(br, bg_c, bb, 0.65)
                cr.set_line_width(1.4)
            else:
                br, bg_c, bb = _hex_to_rgb_f(p["structure"], (0.26, 0.29, 0.36))
                cr.set_source_rgba(br, bg_c, bb, 1.0)
                cr.set_line_width(1.0)
            cr.stroke()
            return

        _rounded_rect(cr, fx0, fy0, fw, fh, 4.0)
        if is_active:
            br, bg_c, bb = _hex_to_rgb_f(p["intent"], (0.0, 0.94, 1.0))
            cr.set_source_rgba(br, bg_c, bb, 0.95)
            cr.set_line_width(1.6)
        elif getattr(self, "_kbd_selected", False):
            br, bg_c, bb = _hex_to_rgb_f(p["intent"], (0.0, 0.94, 1.0))
            cr.set_source_rgba(br, bg_c, bb, 0.65)
            cr.set_line_width(1.4)
        else:
            br, bg_c, bb = _hex_to_rgb_f(p["structure"], (0.26, 0.29, 0.36))
            cr.set_source_rgba(br, bg_c, bb, 0.75)
            cr.set_line_width(1.0)
        cr.stroke()


def _build_tui_ncbox(
    cc_panel,
    canvas: Canvas,
    tui_id: str,
    cmd: list[str],
    rows: int,
    cols: int,
    target_height_px: int,
    title: str,
    icon: str,
    open_key: str,
    desc_key: str,
):
    is_open = bool(cc_panel.get_state(open_key, True))
    acts = [
        ActionBtn(t("cc_system.restart_tui"), f"cc_sys:tui_restart:{tui_id}", tone="neutral"),
        ActionBtn(t("cc_system.open_window"), f"cc_sys:{tui_id}", tone="neutral"),
        FoldIconBtn(is_open, f"ui:state:{open_key}:{'false' if is_open else 'true'}"),
    ]
    box = Box(title, icon=icon, actions=acts, highlighted=False)
    if not is_open:
        close_embedded_tui(tui_id)
        box.add_row(" ")
        box.add_row(f"  {Txt(t(desc_key), role='inactive')}")
        box.add_row(" ")
        return box

    sess = get_or_start_tui_session(tui_id, cmd, rows=rows, cols=cols, cc_panel=cc_panel)
    if sess.rows != rows or sess.cols != cols:
        sess.resize(rows, cols)
    shell = getattr(cc_panel, "shell", None)
    bot_inset = shell.get_cairo_bottom_inset_px() if (shell is not None and hasattr(shell, "get_cairo_bottom_inset_px")) else 0
    tui_pt = round(max(8.0, min(14.0, 9.0 * get_effective_ui_scale())) * 2.0) / 2.0
    w = EmbeddedTuiWidget(
        tui_id,
        sess,
        map_width=int(round(canvas.total_px)),
        char_w=canvas.char_w,
        target_height_px=target_height_px,
        mouse_reporting=True,
        show_cursor=False,
        font_size_pt=tui_pt,
        flush=True,
        bot_inset_px=bot_inset,
    )
    box.open_bottom = True
    box.cairo_close_bottom = True
    return AsciiCard(box, canvas, embedded_widget=w, footer_box_model=None)


def _measure_box_gtk_px(shell, item) -> int:
    bm = item.box_model if hasattr(item, "box_model") else item
    if not isinstance(bm, (Box, Divider)):
        return 0
    try:
        c = shell.content_canvas
        rendered = bm.render(c, forced_cols=c.total_cols)
        sanitized = Canvas.sanitize_markup(rendered)
        stripped, _ = _extract_and_strip_bg_spans(sanitized)
        fdesc = c.layout.get_font_description().to_string()
        lbl = Gtk.Label()
        lbl.set_xalign(0.0)
        lbl.set_wrap(False)
        lbl.set_markup(
            f"<span font_desc='{fdesc}' font_features='liga=0, clig=0, dlig=0, hlig=0'>{stripped}</span>"
            if stripped
            else ""
        )
        h_px = int(lbl.measure(Gtk.Orientation.VERTICAL, -1)[1])
        if h_px > 0:
            return h_px
    except Exception:
        pass
    return int(shell._measure_cc_box_px(item))


def _compute_single_tui_size(
    cc_panel,
    canvas: Canvas,
    cards_above: list,
    title: str,
    icon: str,
    min_rows: int = 16,
    font_size_pt: float = 9.0,
    flush: bool = False,
    actions: list | None = None,
    has_footer: bool = True,
) -> tuple[int, int, int]:
    shell = getattr(cc_panel, "shell", None)
    bot_inset = (
        shell.get_cairo_bottom_inset_px()
        if (flush and shell is not None and hasattr(shell, "get_cairo_bottom_inset_px"))
        else 0
    )
    vert_chrome = (TUI_FLUSH_VERT_CHROME_PX + bot_inset) if flush else TUI_VERT_CHROME_PX
    eff_pt = (
        round(max(8.0, min(14.0, 9.0 * get_effective_ui_scale())) * 2.0) / 2.0
        if abs(float(font_size_pt or 9.0) - 9.0) < 0.05
        else float(font_size_pt)
    )
    cols, _cw, ch, _dr, _db = _compute_tui_grid_metrics(
        int(round(canvas.total_px)), canvas.char_w, font_size_pt=eff_pt, flush=flush
    )
    if shell is not None and hasattr(shell, "_get_cc_target_height_px"):
        _ml, _mr, m_top, m_bot, _gap = shell._get_inner_box_margins()
        bw = int(shell.geom.get("window_border_width", 1))
        avail_total_h = shell._get_cc_target_height_px() - m_top - m_bot - (2 * bw)
        spacing = get_effective_card_spacing()
        hdr_box = getattr(cc_panel, "_current_hdr_box", None)
        live_hdrs = iter_children(getattr(shell, "header_listbox", None))
        live_body = iter_children(getattr(shell, "listbox", None))
        used_h = 0
        if hdr_box is not None:
            if live_hdrs and isinstance(live_hdrs[0], AsciiCard):
                used_h += int(live_hdrs[0].lbl.measure(Gtk.Orientation.VERTICAL, -1)[1]) + spacing
            else:
                used_h += _measure_box_gtk_px(shell, hdr_box) + spacing
        body_idx = 0
        for it in cards_above:
            if getattr(it, "_toast_meta", None):
                continue
            live_row = live_body[body_idx] if body_idx < len(live_body) else None
            body_idx += 1
            if (
                live_row is not None
                and isinstance(live_row, AsciiCard)
                and live_row.embedded_widget is None
                and getattr(live_row.box_model, "is_divider", False) == getattr((it.box_model if hasattr(it, "box_model") else it), "is_divider", False)
            ):
                item_h = int(live_row.lbl.measure(Gtk.Orientation.VERTICAL, -1)[1])
            else:
                item_h = _measure_box_gtk_px(shell, it)
                if isinstance(it, AsciiCard):
                    emb = getattr(it, "embedded_widget", None)
                    if emb is not None:
                        ew_h = emb.get_size_request()[1]
                        if ew_h > 0:
                            item_h += ew_h
                    foot_bm = getattr(it, "footer_box_model", None)
                    if foot_bm is not None:
                        item_h += _measure_box_gtk_px(shell, foot_bm)
            used_h += item_h + spacing
        probe_acts = (
            list(actions)
            if actions is not None
            else [
                ActionBtn(t("cc_system.restart_tui"), "x", tone="neutral"),
                ActionBtn(t("cc_system.open_window"), "y", tone="neutral"),
                FoldIconBtn(True, "z"),
            ]
        )
        hdr_probe = Box(
            title,
            icon=icon,
            actions=probe_acts,
            highlighted=False,
            open_bottom=True,
        )
        chrome_px = _measure_box_gtk_px(shell, hdr_probe)
        if has_footer:
            foot_probe = Box("", highlighted=False, open_top=True)
            chrome_px += _measure_box_gtk_px(shell, foot_probe)
        max_bottom_h = avail_total_h
        per_card_px = max_bottom_h - used_h
        target_widget_h = max(int(round(min_rows * ch + vert_chrome)), int(per_card_px - chrome_px))
        rows = max(min_rows, int((target_widget_h - vert_chrome) // ch))
        return cols, rows, target_widget_h
    rows = max(min_rows, 26)
    return cols, rows, int(round(rows * ch + vert_chrome))


def has_tmux() -> bool:
    """Return True when `tmux` is installed and we are not in offscreen screenshot mode."""
    return bool(shutil.which("tmux")) and os.environ.get("NC_UI_OFFSCREEN") != "1"


def tmux_session_name(scope: tuple[str, str]) -> str:
    """Build deterministic `ncui_<section>_<subtab>` session ID for a Control Center scope."""
    sec = re.sub(r"[^a-z0-9]+", "_", str(scope[0] if len(scope) > 0 else "main").lower()).strip("_") or "main"
    sub = re.sub(r"[^a-z0-9]+", "_", str(scope[1] if len(scope) > 1 else "main").lower()).strip("_") or "main"
    return f"ncui_{sec}_{sub}"


def _run_tmux(args: list[str], *, socket: str = TMUX_SOCKET, timeout: float = 1.5) -> subprocess.CompletedProcess | None:
    try:
        return subprocess.run(
            ["tmux", "-L", socket, *args],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except Exception:
        return None


def tmux_query_session(sess_name: str, *, socket: str = TMUX_SOCKET) -> dict | None:
    """Query live metadata & pane state for `sess_name` on the dedicated `ncui` tmux socket."""
    fmt = "#{session_name}\t#{pane_dead}\t#{pane_dead_status}\t#{session_attached}\t#{@ncui_title}\t#{@ncui_icon}\t#{@ncui_anchor}\t#{@ncui_compact}\t#{@ncui_popout}\t#{@ncui_cmd}"
    res = _run_tmux(["list-panes", "-t", f"={sess_name}", "-F", fmt], socket=socket)
    if res is None or res.returncode != 0:
        return None
    first_line = (res.stdout.splitlines() or [""])[0].rstrip("\r\n")
    if not first_line:
        return None
    parts = first_line.split("\t")
    if parts[0] != sess_name:
        return None
    while len(parts) < 10:
        parts.append("")
    dead = parts[1] == "1"
    exit_code = int(parts[2]) if (dead and parts[2].lstrip("-").isdigit()) else None
    attached = int(parts[3]) if parts[3].isdigit() else 0
    return {
        "name": sess_name,
        "dead": dead,
        "exit_code": exit_code,
        "attached": attached,
        "title": parts[4],
        "icon": parts[5] or "\uf120",
        "anchor": parts[6],
        "compact": parts[7] == "1",
        "popout": parts[8] == "1",
        "cmd_str": parts[9],
    }


def tmux_set_opt(sess_name: str, key: str, val: str, *, socket: str = TMUX_SOCKET) -> bool:
    """Set a tmux option on `sess_name`."""
    res = _run_tmux(["set-option", "-t", f"={sess_name}", key, str(val)], socket=socket)
    return bool(res is not None and res.returncode == 0)


def tmux_attach_cmd(sess_name: str, *, socket: str = TMUX_SOCKET) -> list[str]:
    """Return command vector attaching cleanly (detaching conflicting clients) to `sess_name`."""
    return ["tmux", "-L", socket, "attach-session", "-d", "-t", f"={sess_name}"]


def tmux_start_session(
    sess_name: str,
    cmd: list[str],
    *,
    cols: int,
    rows: int,
    title: str,
    icon: str,
    scope: tuple[str, str],
    anchor: str = "",
    remain_on_exit: bool = True,
    socket: str = TMUX_SOCKET,
) -> bool:
    """Start or reattach a persistent `tmux -L ncui` session with `@ncui_*` metadata."""
    cmd_str = shlex.join(list(cmd))
    existing = tmux_query_session(sess_name, socket=socket)
    if existing is not None and not existing["dead"] and existing["cmd_str"] == cmd_str:
        tmux_set_opt(sess_name, "@ncui_popout", "0", socket=socket)
        if anchor:
            tmux_set_opt(sess_name, "@ncui_anchor", anchor, socket=socket)
        _PANEL_TERM_POPOUT_TS.pop(sess_name, None)
        return True
    if existing is not None:
        _run_tmux(["kill-session", "-t", f"={sess_name}"], socket=socket)

    res = _run_tmux(
        ["-f", "/dev/null", "new-session", "-d", "-s", sess_name, "-x", str(max(20, int(cols))), "-y", str(max(6, int(rows))), "--", *list(cmd)],
        socket=socket,
        timeout=2.5,
    )
    if res is None or res.returncode != 0:
        return False

    scope_str = f"{scope[0]}:{scope[1]}" if len(scope) >= 2 else str(scope)
    exact_t = f"={sess_name}"
    opts = [
        ("set-option", "-g", "status", "off"),
        ("set-option", "-g", "mouse", "off"),
        ("set-option", "-g", "escape-time", "10"),
        ("set-option", "-g", "history-limit", "10000"),
        ("set-option", "-g", "window-size", "latest"),
        ("set-option", "-g", "default-terminal", "xterm-256color"),
        ("set-option", "-g", "alternate-screen", "off"),
        ("set-option", "-g", "terminal-overrides", ",xterm*:smcup@:rmcup@"),
        ("set-option", "-t", exact_t, "remain-on-exit", "on" if remain_on_exit else "off"),
        ("set-option", "-t", exact_t, "@ncui_title", str(title)),
        ("set-option", "-t", exact_t, "@ncui_icon", str(icon or "\uf120")),
        ("set-option", "-t", exact_t, "@ncui_scope", scope_str),
        ("set-option", "-t", exact_t, "@ncui_anchor", str(anchor or "")),
        ("set-option", "-t", exact_t, "@ncui_compact", "0"),
        ("set-option", "-t", exact_t, "@ncui_popout", "0"),
        ("set-option", "-t", exact_t, "@ncui_cmd", cmd_str),
    ]
    batch: list[str] = []
    for i, item in enumerate(opts):
        if i > 0:
            batch.append(";")
        batch.extend(item)
    _run_tmux(batch, socket=socket, timeout=2.0)
    return tmux_query_session(sess_name, socket=socket) is not None


def _stop_tmux_watcher(sess_name: str) -> None:
    wid = _PANEL_TERM_WATCHERS.pop(sess_name, 0)
    if wid:
        try:
            GLib.source_remove(wid)
        except Exception:
            pass


def _ensure_tmux_watcher(
    cc_panel,
    sess_name: str,
    initial_dead: bool,
    initial_popout: bool,
    initial_attached: int,
    *,
    socket: str = TMUX_SOCKET,
) -> None:
    if sess_name in _PANEL_TERM_WATCHERS:
        return
    state = {"dead": initial_dead, "popout": initial_popout, "attached": initial_attached}

    def _tick() -> bool:
        shell = getattr(cc_panel, "shell", None) if cc_panel is not None else None
        if shell is None or not shell.get_visible():
            # Keep watching dead transitions only while shell exists; if destroyed, stop.
            if shell is None:
                _PANEL_TERM_WATCHERS.pop(sess_name, None)
                return False
        info = tmux_query_session(sess_name, socket=socket)
        if info is None:
            _PANEL_TERM_WATCHERS.pop(sess_name, None)
            if shell is not None:
                shell.refresh_view()
            return False
        changed = (
            info["dead"] != state["dead"]
            or info["popout"] != state["popout"]
            or info["attached"] != state["attached"]
        )
        became_dead = (not state["dead"]) and info["dead"]
        state["dead"] = info["dead"]
        state["popout"] = info["popout"]
        state["attached"] = info["attached"]
        if became_dead:
            cb = _PANEL_TERM_ON_EXIT.pop(sess_name, None)
            if callable(cb):
                try:
                    cb()
                except Exception:
                    pass
        if changed and shell is not None:
            shell.refresh_view()
        if info["dead"] and not info["popout"]:
            _PANEL_TERM_WATCHERS.pop(sess_name, None)
            return False
        return True

    _PANEL_TERM_WATCHERS[sess_name] = GLib.timeout_add(1200, _tick)


def tmux_kill_session(sess_name: str, *, socket: str = TMUX_SOCKET) -> None:
    """Terminate a persistent `tmux -L ncui` session and clean up client/watcher state."""
    _stop_tmux_watcher(sess_name)
    _PANEL_TERM_CONFIRM_KILL.discard(sess_name)
    _PANEL_TERM_ON_EXIT.pop(sess_name, None)
    _PANEL_TERM_POPOUT_TS.pop(sess_name, None)
    _PANEL_TERM_AUTO_REATTACHED.discard(sess_name)
    close_embedded_tui(sess_name)
    _run_tmux(["kill-session", "-t", f"={sess_name}"], socket=socket)


def tmux_popout_session(cc_panel, sess_name: str, *, socket: str = TMUX_SOCKET) -> bool:
    """Cleanly detach embedded client and pop `sess_name` out into an external terminal window."""
    close_embedded_tui(sess_name)
    tmux_set_opt(sess_name, "@ncui_popout", "1", socket=socket)
    _PANEL_TERM_POPOUT_TS[sess_name] = time.monotonic()
    if not probe.open_terminal(tmux_attach_cmd(sess_name, socket=socket)):
        tmux_set_opt(sess_name, "@ncui_popout", "0", socket=socket)
        _PANEL_TERM_POPOUT_TS.pop(sess_name, None)
        shell = getattr(cc_panel, "shell", None) if cc_panel is not None else None
        if shell is not None and hasattr(shell, "show_toast"):
            shell.show_toast(t("common.term_popout_err"), level="err")
        if shell is not None:
            shell.refresh_view()
        return False
    info = tmux_query_session(sess_name, socket=socket)
    if info is not None:
        _ensure_tmux_watcher(cc_panel, sess_name, info["dead"], True, info["attached"], socket=socket)
    shell = getattr(cc_panel, "shell", None) if cc_panel is not None else None
    if shell is not None:
        shell.refresh_view()
    return True


def tmux_reattach_session(cc_panel, sess_name: str, *, socket: str = TMUX_SOCKET) -> None:
    """Re-attach a popped-out or detached `tmux -L ncui` session back inside Control Center."""
    tmux_set_opt(sess_name, "@ncui_popout", "0", socket=socket)
    _PANEL_TERM_POPOUT_TS.pop(sess_name, None)
    close_embedded_tui(sess_name)
    shell = getattr(cc_panel, "shell", None) if cc_panel is not None else None
    if shell is not None:
        shell.refresh_view()


def _should_auto_reattach(info: dict) -> bool:
    """Auto-reattach a popped-out session on fresh Control Center launch if no external client remains."""
    sess_name = info["name"]
    if not info.get("popout") or info.get("attached", 0) > 0:
        return False
    if sess_name in _PANEL_TERM_POPOUT_TS or sess_name in _PANEL_TERM_AUTO_REATTACHED:
        return False
    _PANEL_TERM_AUTO_REATTACHED.add(sess_name)
    return True


def _compute_panel_terminal_size(
    cc_panel,
    canvas: Canvas,
    other_cards: list,
    title: str,
    icon: str,
    *,
    font_size_pt: float = 11.0,
    actions: list | None = None,
    compact: bool = False,
) -> tuple[int, int, int]:
    """Size contextual panel terminals: 6 rows compact, or max(50% CC height, remaining) clamped 18..50 rows."""
    cols, _cw, ch, _dr, _db = _compute_tui_grid_metrics(
        int(round(canvas.total_px)), canvas.char_w, font_size_pt=font_size_pt, flush=True
    )
    shell = getattr(cc_panel, "shell", None)
    bot_inset = (
        shell.get_cairo_bottom_inset_px()
        if (shell is not None and hasattr(shell, "get_cairo_bottom_inset_px"))
        else 0
    )
    vert_chrome = TUI_FLUSH_VERT_CHROME_PX + bot_inset
    if compact:
        rows = PANEL_TERM_COMPACT_ROWS
        return cols, rows, int(round(rows * ch + vert_chrome))

    if shell is not None and hasattr(shell, "_get_cc_target_height_px"):
        _ml, _mr, m_top, m_bot, _gap = shell._get_inner_box_margins()
        bw = int(shell.geom.get("window_border_width", 1))
        avail_total_h = shell._get_cc_target_height_px() - m_top - m_bot - (2 * bw)
        spacing = int(shell.geom.get("card_spacing", 4))
        hdr_box = getattr(cc_panel, "_current_hdr_box", None)
        hdr_h = (_measure_box_gtk_px(shell, hdr_box) + spacing) if hdr_box is not None else 0
        avail_body_h = max(240, avail_total_h - hdr_h)
        half_px = int(round(avail_body_h * 0.50))

        used_other_h = 0
        for it in other_cards:
            if getattr(it, "_toast_meta", None):
                continue
            item_h = _measure_box_gtk_px(shell, it)
            if isinstance(it, AsciiCard):
                emb = getattr(it, "embedded_widget", None)
                if emb is not None:
                    ew_h = emb.get_size_request()[1]
                    if ew_h > 0:
                        item_h += ew_h
                foot_bm = getattr(it, "footer_box_model", None)
                if foot_bm is not None:
                    item_h += _measure_box_gtk_px(shell, foot_bm)
            used_other_h += item_h + spacing

        rem_px = max(0, avail_body_h - used_other_h)
        hdr_probe = Box(title, icon=icon, actions=list(actions or []), highlighted=False, open_bottom=True)
        chrome_px = _measure_box_gtk_px(shell, hdr_probe)
        desired_widget_h = max(half_px - chrome_px, rem_px - chrome_px)
        raw_rows = int((desired_widget_h - vert_chrome) // ch)
        rows = max(PANEL_TERM_MIN_ROWS, min(PANEL_TERM_MAX_ROWS, raw_rows))
        return cols, rows, int(round(rows * ch + vert_chrome))

    rows = 24
    return cols, rows, int(round(rows * ch + vert_chrome))


def _box_contains_uri(bm, uri: str) -> bool:
    if bm is None or not uri:
        return False
    needles = (f"href='{uri}'", f'href="{uri}"')

    def _has_needle(obj) -> bool:
        if isinstance(obj, str):
            return any(n in obj for n in needles)
        if isinstance(obj, (list, tuple)):
            return any(_has_needle(x) for x in obj)
        return False

    for attr in ("actions", "bottom_actions", "bottom_right_actions", "_ops"):
        if _has_needle(getattr(bm, attr, None)):
            return True
    return False


def _find_anchor_insert_idx(body_cards: list, anchor_uri: str) -> int:
    """Return index immediately after the card owning `anchor_uri`, or `len(body_cards)`."""
    if not anchor_uri:
        return len(body_cards)
    for idx, card in enumerate(body_cards):
        if isinstance(card, AsciiCard):
            if _box_contains_uri(card.box_model, anchor_uri) or _box_contains_uri(getattr(card, "footer_box_model", None), anchor_uri):
                return idx + 1
        elif _box_contains_uri(card, anchor_uri):
            return idx + 1
    return len(body_cards)


def _scroll_panel_term_into_view(cc_panel, shell) -> None:
    sw = getattr(shell, "scrolled_window", None)
    if sw is None:
        return

    def _scroll_to_term() -> bool:
        try:
            vadj = sw.get_vadjustment()
            lb = getattr(shell, "listbox", None)
            if vadj is not None and lb is not None:
                children = iter_children(lb)
                idx = getattr(cc_panel, "_last_panel_term_idx", -1)
                if 0 <= idx < len(children):
                    row = children[idx]
                    ok_pt, pt = row.compute_point(lb, Graphene.Point().init(0.0, 0.0))
                    page_h = float(vadj.get_page_size())
                    cur_v = float(vadj.get_value())
                    row_top = float(pt.y) if ok_pt else 0.0
                    row_bot = row_top + float(row.get_height())
                    if row_bot > cur_v + page_h or row_top < cur_v:
                        target = max(0.0, min(row_top, float(vadj.get_upper()) - page_h))
                        vadj.set_value(target)
                    return False
                target = max(0.0, float(vadj.get_upper()) - float(vadj.get_page_size()))
                if target > float(vadj.get_value()) + 2.0:
                    vadj.set_value(target)
        except Exception:
            pass
        return False

    GLib.idle_add(_scroll_to_term)


def start_panel_terminal(
    cc_panel,
    title: str,
    cmd: list[str],
    *,
    icon: str = "\uf120",
    scope: tuple[str, str] | None = None,
    anchor_uri: str | None = None,
    on_exit=None,
) -> None:
    """Launch an interactive command in a persistent `tmux -L ncui` slot anchored below its source card."""
    global _PANEL_TERM_META
    shell = getattr(cc_panel, "shell", None) if cc_panel is not None else None
    sec = getattr(cc_panel, "section", "") if cc_panel is not None else ""
    sub = cc_panel.get_subtab() if (cc_panel is not None and hasattr(cc_panel, "get_subtab")) else "main"
    target_scope = tuple(scope) if scope else (sec, sub)
    anchor = str(anchor_uri or (getattr(cc_panel, "_last_link_uri", "") if cc_panel is not None else "") or "")

    term_pt = float((THEME.get("typography") or {}).get("font_size", 11) or 11)
    cols = 88
    canvas = getattr(shell, "content_canvas", None)
    if canvas is not None:
        try:
            cols = _compute_tui_grid_metrics(
                int(round(canvas.total_px)), canvas.char_w, font_size_pt=term_pt, flush=True
            )[0]
        except Exception:
            pass

    if has_tmux():
        sess_name = tmux_session_name(target_scope)
        _PANEL_TERM_CONFIRM_KILL.discard(sess_name)
        if callable(on_exit):
            _PANEL_TERM_ON_EXIT[sess_name] = on_exit
        else:
            _PANEL_TERM_ON_EXIT.pop(sess_name, None)
        if tmux_start_session(
            sess_name,
            list(cmd),
            cols=cols,
            rows=24,
            title=title,
            icon=icon,
            scope=target_scope,
            anchor=anchor,
        ):
            get_or_start_tui_session(sess_name, tmux_attach_cmd(sess_name), rows=24, cols=cols, cc_panel=cc_panel)
            set_active_tui(sess_name, shell=shell)
            _ensure_tmux_watcher(cc_panel, sess_name, False, False, 1)
            if shell is not None:
                shell.refresh_view()
                _scroll_panel_term_into_view(cc_panel, shell)
            return

    _PANEL_TERM_META = {
        "title": str(title),
        "icon": str(icon or "\uf120"),
        "scope": target_scope,
        "cmd": list(cmd),
        "anchor": anchor,
        "compact": False,
        "popout": False,
    }

    def _wrapped_on_exit() -> bool:
        if cc_panel and getattr(cc_panel, "shell", None):
            cc_panel.shell.refresh_view()
        if callable(on_exit):
            try:
                on_exit()
            except Exception:
                pass
        return False

    start_tui_session(PANEL_TERM_ID, list(cmd), rows=24, cols=cols, cc_panel=cc_panel, on_exit=_wrapped_on_exit)
    if shell is not None:
        shell.refresh_view()
        _scroll_panel_term_into_view(cc_panel, shell)


def close_panel_terminal(cc_panel=None, sess_name: str = "") -> None:
    """Terminate the active Control Center contextual terminal slot and clear its metadata."""
    global _PANEL_TERM_META
    if sess_name and has_tmux():
        tmux_kill_session(sess_name)
    else:
        if has_tmux() and cc_panel is not None:
            sec = getattr(cc_panel, "section", "")
            sub = cc_panel.get_subtab() if hasattr(cc_panel, "get_subtab") else "main"
            tmux_kill_session(tmux_session_name((sec, sub)))
        close_embedded_tui(PANEL_TERM_ID)
        _PANEL_TERM_META = {}
    if cc_panel and getattr(cc_panel, "shell", None):
        cc_panel.shell.refresh_view()


def _status_badge_for_term(dead: bool, exit_code: int | None, *, popout: bool = False, attached: int = 0, sess_name: str = "") -> str:
    if dead:
        if exit_code == 0 or exit_code is None:
            return StateBadge(True, t("common.term_done"))
        return Badge(t("common.term_failed", p0=exit_code), style="crit")
    if popout:
        in_grace = (time.monotonic() - _PANEL_TERM_POPOUT_TS.get(sess_name, 0.0)) < 2.5
        if attached > 0 or in_grace:
            return Badge(t("common.term_external"), style="warn")
        return Badge(t("common.term_detached"), style="muted")
    return Badge(t("common.term_running"), style="warn")


def _close_actions_for_term(sess_name: str, dead: bool) -> list[str]:
    if dead:
        return [ActionBtn(t("common.term_close"), f"cc_term:close:{sess_name}", tone="danger_soft")]
    if sess_name in _PANEL_TERM_CONFIRM_KILL:
        return [
            ActionBtn(t("common.term_kill_confirm"), f"cc_term:close:{sess_name}", tone="danger_soft"),
            ActionBtn(t("common.cancel"), f"cc_term:close_cancel:{sess_name}", tone="neutral"),
        ]
    return [ActionBtn(t("common.term_close"), f"cc_term:close_ask:{sess_name}", tone="danger_soft")]


def _build_popout_card(
    title: str,
    icon: str,
    sess_name: str,
    *,
    dead: bool,
    exit_code: int | None,
    attached: int,
    reattach_uri: str,
    popout_uri: str,
    extra_close_acts: list[str] | None = None,
) -> Box:
    in_grace = (time.monotonic() - _PANEL_TERM_POPOUT_TS.get(sess_name, 0.0)) < 2.5
    is_ext = (not dead) and (attached > 0 or in_grace)
    acts = [
        _status_badge_for_term(dead, exit_code, popout=True, attached=attached, sess_name=sess_name),
        ActionBtn(t("common.term_reattach"), reattach_uri, tone="apply"),
    ]
    if not dead and not is_ext and popout_uri:
        acts.append(ActionBtn(t("common.term_popout"), popout_uri, tone="neutral"))
    if extra_close_acts:
        acts.extend(extra_close_acts)
    box = Box(title, icon=icon, actions=acts, highlighted=False)
    box.add_row(" ")
    desc_k = "common.term_external_desc" if is_ext else "common.term_detached_desc"
    box.add_row(f"  {Txt(t(desc_k, p0=sess_name), role='schema')}")
    box.add_row(" ")
    return box


def build_panel_terminal_card(cc_panel, canvas: Canvas, body_cards: list) -> tuple[object | None, int]:
    """Build the contextual terminal card & insertion index right below its launching `nc-box`."""
    sec = getattr(cc_panel, "section", "")
    sub = cc_panel.get_subtab() if hasattr(cc_panel, "get_subtab") else "main"
    scope = (sec, sub)
    if scope == ("settings", "terminal"):
        return None, len(body_cards)

    if has_tmux():
        sess_name = tmux_session_name(scope)
        info = tmux_query_session(sess_name)
        if info is None:
            return None, len(body_cards)
        if _should_auto_reattach(info):
            tmux_set_opt(sess_name, "@ncui_popout", "0")
            info["popout"] = False
        insert_idx = _find_anchor_insert_idx(body_cards, info["anchor"])
        close_acts = _close_actions_for_term(sess_name, info["dead"])
        if info["popout"]:
            _ensure_tmux_watcher(cc_panel, sess_name, info["dead"], True, info["attached"])
            return (
                _build_popout_card(
                    info["title"],
                    info["icon"],
                    sess_name,
                    dead=info["dead"],
                    exit_code=info["exit_code"],
                    attached=info["attached"],
                    reattach_uri=f"cc_term:reattach:{sess_name}",
                    popout_uri=f"cc_term:popout:{sess_name}",
                    extra_close_acts=close_acts,
                ),
                insert_idx,
            )

        compact = info["compact"]
        acts = [
            _status_badge_for_term(info["dead"], info["exit_code"]),
            ActionBtn(
                t("common.term_expand") if compact else t("common.term_compact"),
                f"cc_term:compact:{sess_name}:{0 if compact else 1}",
                tone="neutral",
            ),
            ActionBtn(t("common.term_popout"), f"cc_term:popout:{sess_name}", tone="neutral"),
            *close_acts,
        ]
        term_pt = get_effective_font_size_pt()
        cols, rows, target_h = _compute_panel_terminal_size(
            cc_panel,
            canvas,
            body_cards,
            info["title"],
            info["icon"],
            font_size_pt=term_pt,
            actions=acts,
            compact=compact,
        )
        sess = get_or_start_tui_session(sess_name, tmux_attach_cmd(sess_name), rows=rows, cols=cols, cc_panel=cc_panel)
        if sess.rows != rows or sess.cols != cols:
            sess.resize(rows, cols)
        if not info["dead"]:
            _ensure_tmux_watcher(cc_panel, sess_name, False, False, info["attached"])
        tui_id = sess_name
        title = info["title"]
        icon = info["icon"]
    else:
        if not _PANEL_TERM_META or tuple(_PANEL_TERM_META.get("scope") or ()) != scope:
            return None, len(body_cards)
        insert_idx = _find_anchor_insert_idx(body_cards, str(_PANEL_TERM_META.get("anchor") or ""))
        title = str(_PANEL_TERM_META.get("title") or "")
        icon = str(_PANEL_TERM_META.get("icon") or "\uf120")
        if _PANEL_TERM_META.get("popout"):
            return (
                _build_popout_card(
                    title,
                    icon,
                    PANEL_TERM_ID,
                    dead=False,
                    exit_code=None,
                    attached=1,
                    reattach_uri=f"cc_term:reattach:{PANEL_TERM_ID}",
                    popout_uri="",
                    extra_close_acts=[ActionBtn(t("common.term_close"), "cc_term:close", tone="danger_soft")],
                ),
                insert_idx,
            )
        sess = get_tui_session(PANEL_TERM_ID)
        if sess is None:
            return None, len(body_cards)
        compact = bool(_PANEL_TERM_META.get("compact", False))
        acts = [
            _status_badge_for_term(not sess.alive, sess.exit_code),
            ActionBtn(
                t("common.term_expand") if compact else t("common.term_compact"),
                f"cc_term:compact:{PANEL_TERM_ID}:{0 if compact else 1}",
                tone="neutral",
            ),
            ActionBtn(t("common.term_close"), "cc_term:close", tone="danger_soft"),
        ]
        term_pt = get_effective_font_size_pt()
        cols, rows, target_h = _compute_panel_terminal_size(
            cc_panel,
            canvas,
            body_cards,
            title,
            icon,
            font_size_pt=term_pt,
            actions=acts,
            compact=compact,
        )
        if sess.rows != rows or sess.cols != cols:
            sess.resize(rows, cols)
        tui_id = PANEL_TERM_ID

    box_top = Box(
        title,
        icon=icon,
        actions=acts,
        highlighted=False,
        open_bottom=True,
    )
    box_top.cairo_close_bottom = True
    shell = getattr(cc_panel, "shell", None)
    bot_inset = shell.get_cairo_bottom_inset_px() if (shell is not None and hasattr(shell, "get_cairo_bottom_inset_px")) else 0
    term_w = EmbeddedTuiWidget(
        tui_id,
        sess,
        map_width=int(round(canvas.total_px)),
        char_w=canvas.char_w,
        target_height_px=target_h,
        mouse_reporting=False,
        show_cursor=True,
        font_size_pt=term_pt,
        flush=True,
        bot_inset_px=bot_inset,
    )
    return AsciiCard(box_top, canvas, embedded_widget=term_w, footer_box_model=None), insert_idx


def handle_panel_terminal_link(cc_panel, uri: str) -> bool:
    """Handle `cc_term:*` actions for contextual persistent terminals."""
    if not uri.startswith("cc_term:"):
        return False
    parts = uri.split(":", 3)
    cmd = parts[1] if len(parts) > 1 else ""
    sess_name = parts[2] if len(parts) > 2 else ""
    arg = parts[3] if len(parts) > 3 else ""
    shell = getattr(cc_panel, "shell", None) if cc_panel is not None else None

    if cmd == "close":
        close_panel_terminal(cc_panel, sess_name)
        return True
    if cmd == "close_ask" and sess_name:
        _PANEL_TERM_CONFIRM_KILL.add(sess_name)
        if shell is not None:
            shell.refresh_view()
        return True
    if cmd == "close_cancel" and sess_name:
        _PANEL_TERM_CONFIRM_KILL.discard(sess_name)
        if shell is not None:
            shell.refresh_view()
        return True
    if cmd == "compact" and sess_name and arg in ("0", "1"):
        if sess_name == PANEL_TERM_ID:
            if _PANEL_TERM_META:
                _PANEL_TERM_META["compact"] = (arg == "1")
        elif has_tmux():
            tmux_set_opt(sess_name, "@ncui_compact", arg)
        if shell is not None:
            shell.refresh_view()
        return True
    if cmd == "popout" and sess_name and has_tmux():
        return tmux_popout_session(cc_panel, sess_name)
    if cmd == "reattach" and sess_name:
        if sess_name == PANEL_TERM_ID and _PANEL_TERM_META:
            _PANEL_TERM_META["popout"] = False
            if shell is not None:
                shell.refresh_view()
        elif has_tmux():
            tmux_reattach_session(cc_panel, sess_name)
        return True
    return False
