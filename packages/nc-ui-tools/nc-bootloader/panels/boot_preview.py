#!/usr/bin/env python3
"""Shared Cairo Display Bezel Preview Widget for Bootloader Studios (Limine, GRUB2, rEFInd)."""

from __future__ import annotations

import os

import cairo
import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("Pango", "1.0")
gi.require_version("PangoCairo", "1.0")
from gi.repository import Gdk, GdkPixbuf, Gtk, Pango, PangoCairo  # noqa: E402

from core.i18n import t  # noqa: E402
from ui.kit import get_semantic_palette, hex_to_rgba_f, rounded_rect_path  # noqa: E402


def hex_to_rgb(hx: str, default: tuple[float, float, float] = (0.0, 0.0, 0.0)) -> tuple[float, float, float]:
    return hex_to_rgba_f(hx, 1.0, fallback=default)[:3]


def parse_res_aspect(res_str: str, default: tuple[int, int] = (2560, 1440)) -> tuple[int, int]:
    if "x" in str(res_str or ""):
        parts = str(res_str).lower().split("x", 1)
        try:
            rw, rh = int(parts[0].strip()), int(parts[1].strip())
            if rw >= 320 and rh >= 200:
                return rw, rh
        except ValueError:
            pass
    return default


_PIXBUF_CACHE: dict[str, tuple[float, object]] = {}


def load_cached_pixbuf(path: str):
    if not path or not os.path.isfile(path):
        return None
    try:
        mt = os.path.getmtime(path)
        cached = _PIXBUF_CACHE.get(path)
        if cached and cached[0] == mt:
            return cached[1]
        pb = GdkPixbuf.Pixbuf.new_from_file(path)
        if len(_PIXBUF_CACHE) > 4:
            _PIXBUF_CACHE.clear()
        _PIXBUF_CACHE[path] = (mt, pb)
        return pb
    except Exception:
        return None


class BootDisplayBezelBase(Gtk.EventBox):
    """Shared interactive Cairo display bezel with aspect frame, wallpaper scaler, status pill & HUD."""

    click_prefix: str = "cc_boot:preview_sel:"

    def __init__(self, studio: dict, cc_panel, inset_x: float = 16.0, height_px: int = 306) -> None:
        super().__init__()
        self._studio = studio
        self._cc_panel = cc_panel
        self._inset_x = float(inset_x)
        self._hit_rects: list[tuple[float, float, float, float, Any]] = []  # type: ignore[name-defined]
        self._hover_hit: Any = None

        self.set_visible_window(False)
        self.set_above_child(True)
        self.add_events(
            Gdk.EventMask.BUTTON_PRESS_MASK
            | Gdk.EventMask.POINTER_MOTION_MASK
            | Gdk.EventMask.LEAVE_NOTIFY_MASK
        )
        self.connect("button-press-event", self._on_press)
        self.connect("motion-notify-event", self._on_motion)
        self.connect("leave-notify-event", self._on_leave)

        self._da = Gtk.DrawingArea()
        self._da.set_size_request(-1, height_px)
        self._da.set_hexpand(True)
        self._da.set_halign(Gtk.Align.FILL)
        self._da.connect("draw", self._on_draw)
        self.add(self._da)

    def _hit_test(self, x: float, y: float):
        for rx, ry, rw, rh, hid in self._hit_rects:
            if rx <= x <= rx + rw and ry <= y <= ry + rh:
                return hid
        return None

    def _on_motion(self, _w, ev) -> bool:
        hid = self._hit_test(ev.x, ev.y)
        if hid != self._hover_hit:
            self._hover_hit = hid
            self._da.queue_draw()
        win = self.get_window()
        if win is not None:
            disp = self.get_display()
            cur = Gdk.Cursor.new_from_name(disp, "pointer" if hid is not None else "default")
            win.set_cursor(cur)
        return False

    def _on_leave(self, _w, _ev) -> bool:
        if self._hover_hit is not None:
            self._hover_hit = None
            self._da.queue_draw()
        win = self.get_window()
        if win is not None:
            win.set_cursor(None)
        return False

    def _on_press(self, _w, ev) -> bool:
        if ev.button != 1:
            return False
        hid = self._hit_test(ev.x, ev.y)
        if hid is not None and self._cc_panel is not None:
            self._cc_panel.on_link(f"{self.click_prefix}{hid}")
            return True
        return False

    def _draw_text(
        self,
        cr: cairo.Context,
        text: str,
        x: float,
        y: float,
        rgb: tuple[float, float, float],
        alpha: float = 1.0,
        size_pt: float = 9.0,
        bold: bool = False,
        max_w: float = 0.0,
        align: Pango.Alignment = Pango.Alignment.LEFT,
    ) -> float:
        layout = PangoCairo.create_layout(cr)
        fd = Pango.FontDescription("monospace")
        fd.set_size(int(size_pt * Pango.SCALE))
        if bold:
            fd.set_weight(Pango.Weight.BOLD)
        layout.set_font_description(fd)
        layout.set_text(str(text or ""), -1)
        if max_w > 0:
            layout.set_width(int(max_w * Pango.SCALE))
            layout.set_ellipsize(Pango.EllipsizeMode.END)
            layout.set_alignment(align)
        cr.save()
        cr.set_source_rgba(rgb[0], rgb[1], rgb[2], alpha)
        cr.move_to(x, y)
        PangoCairo.show_layout(cr, layout)
        cr.restore()
        _w_px, h_px = layout.get_pixel_size()
        return float(h_px)

    def _paint_wallpaper(self, cr: cairo.Context, pb, sx: float, sy: float, sw: float, sh: float, style: str, res_w: int) -> None:
        if pb is None:
            return
        pw = float(pb.get_width())
        ph = float(pb.get_height())
        if pw <= 0 or ph <= 0:
            return
        cr.save()
        cr.rectangle(sx, sy, sw, sh)
        cr.clip()
        if style == "centered":
            scale = min(sw / float(max(640, res_w)), 1.0)
            dw, dh = pw * scale, ph * scale
            if dw > sw:
                fit = sw / pw
                dw, dh = pw * fit, ph * fit
            dx = sx + (sw - dw) / 2.0
            dy = sy + (sh - dh) / 2.0
            cr.translate(dx, dy)
            cr.scale(dw / pw, dh / ph)
            Gdk.cairo_set_source_pixbuf(cr, pb, 0, 0)
            cr.paint()
        elif style == "tiled":
            scale = max(0.08, sw / float(max(800, res_w)))
            cr.translate(sx, sy)
            cr.scale(scale, scale)
            Gdk.cairo_set_source_pixbuf(cr, pb, 0, 0)
            pat = cr.get_source()
            pat.set_extend(cairo.Extend.REPEAT)
            cr.paint()
        else:
            cr.translate(sx, sy)
            cr.scale(sw / pw, sh / ph)
            Gdk.cairo_set_source_pixbuf(cr, pb, 0, 0)
            cr.paint()
        cr.restore()

    def get_aspect_resolution(self) -> tuple[int, int]:
        return 2560, 1440

    def get_hud_labels(self) -> tuple[str, str]:
        return "BOOT", ""

    def render_screen(
        self,
        cr: cairo.Context,
        sx: float,
        sy: float,
        sw: float,
        sh: float,
        res_w: int,
        res_h: int,
        pal: dict[str, str],
    ) -> None:
        return

    def _on_draw(self, widget, cr: cairo.Context) -> bool:
        self._hit_rects.clear()
        alloc = widget.get_allocation()
        w = float(alloc.width)
        h = float(alloc.height)
        if w < 120 or h < 80:
            return False

        pal = get_semantic_palette()
        st = self._studio
        is_dirty = bool(st.get("is_dirty"))
        res_w, res_h = self.get_aspect_resolution()

        bx = self._inset_x
        bw = max(80.0, w - bx * 2.0)
        rounded_rect_path(cr, bx + 0.5, 0.5, bw - 1.0, h - 1.0, 6.0)
        s_bg = hex_to_rgb(pal["structure_bg"], (0.10, 0.11, 0.14))
        s_br = hex_to_rgb(pal["structure"], (0.26, 0.29, 0.36))
        cr.set_source_rgba(s_bg[0], s_bg[1], s_bg[2], 0.65)
        cr.fill_preserve()
        cr.set_source_rgba(s_br[0], s_br[1], s_br[2], 0.85)
        cr.set_line_width(1.0)
        cr.stroke()

        pad_x, pad_y = 22.0, 10.0
        avail_w = max(160.0, bw - pad_x * 2.0)
        avail_h = max(100.0, h - pad_y * 2.0)
        aspect = float(res_w) / float(res_h)
        if avail_w / aspect <= avail_h:
            mon_w = avail_w
            mon_h = avail_w / aspect
        else:
            mon_h = avail_h
            mon_w = avail_h * aspect
        mon_x = bx + (bw - mon_w) / 2.0
        mon_y = (h - mon_h) / 2.0

        accent = hex_to_rgb(pal["attention"] if is_dirty else pal["intent"])
        focus_rgb = hex_to_rgb(pal["focus"], (1.0, 1.0, 1.0))
        ok_rgb = hex_to_rgb(pal["vitality"], (0.0, 1.0, 0.45))

        bezel_pad = 3.0
        rounded_rect_path(cr, mon_x, mon_y, mon_w, mon_h, 5.0)
        cr.set_source_rgba(0.03, 0.04, 0.05, 0.96)
        cr.fill_preserve()
        cr.set_source_rgba(accent[0], accent[1], accent[2], 0.95)
        cr.set_line_width(1.5)
        cr.stroke()

        sx = mon_x + bezel_pad
        sy = mon_y + bezel_pad
        sw = max(40.0, mon_w - bezel_pad * 2.0)
        sh = max(30.0, mon_h - bezel_pad * 2.0 - 22.0)

        cr.save()
        rounded_rect_path(cr, sx, sy, sw, sh, 3.0)
        cr.clip()

        self.render_screen(cr, sx, sy, sw, sh, res_w, res_h, pal)

        badge_lbl = t("cc_system.boot_preview_badge") if is_dirty else t("cc_system.boot_live_badge")
        badge_rgb = hex_to_rgb(pal["attention"]) if is_dirty else ok_rgb
        b_w = max(44.0, float(len(badge_lbl)) * 7.5 + 10.0)
        b_x = sx + sw - b_w - 6.0
        b_y = sy + 5.0
        rounded_rect_path(cr, b_x, b_y, b_w, 16.0, 2.5)
        cr.set_source_rgba(0.03, 0.04, 0.05, 0.80)
        cr.fill_preserve()
        cr.set_source_rgba(badge_rgb[0], badge_rgb[1], badge_rgb[2], 0.85)
        cr.set_line_width(0.8)
        cr.stroke()
        self._draw_text(
            cr,
            badge_lbl,
            b_x + 2.0,
            b_y + 1.5,
            badge_rgb,
            alpha=0.95,
            size_pt=8.2,
            bold=True,
            max_w=b_w - 4.0,
            align=Pango.Alignment.CENTER,
        )

        cr.restore()

        hud_y = sy + sh + 1.0
        cr.set_source_rgba(0.05, 0.06, 0.08, 0.92)
        cr.rectangle(sx, hud_y, sw, 20.0)
        cr.fill()
        hud_left, hud_right = self.get_hud_labels()
        self._draw_text(cr, hud_left, sx + 6.0, hud_y + 3.0, focus_rgb, alpha=0.88, size_pt=8.8, max_w=sw * 0.72)
        if hud_right:
            self._draw_text(
                cr,
                hud_right,
                sx + sw * 0.72,
                hud_y + 3.0,
                accent,
                alpha=0.90,
                size_pt=8.8,
                max_w=sw * 0.28 - 6.0,
                align=Pango.Alignment.RIGHT,
            )
        return False
