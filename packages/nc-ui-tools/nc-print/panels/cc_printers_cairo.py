#!/usr/bin/env python3
"""NC-UI Control Center — Ricoh-Style Cairo Print Preferences Studio (`panels/cc_printers_cairo.py`)."""

from __future__ import annotations

import math
import cairo
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Pango", "1.0")
gi.require_version("PangoCairo", "1.0")
from gi.repository import Gtk, Pango, PangoCairo  # noqa: E402

from core.config import THEME, hex_to_rgba_f  # noqa: E402
from core.i18n import t  # noqa: E402
from ui.canvas import Canvas, rounded_rect_path, stroke_styled_frame  # noqa: E402
from ui.kit import ActionBtn, Box, CyclePill, SelectPill, get_semantic_palette  # noqa: E402
from ui.widgets import AsciiCard  # noqa: E402
from panels.cc_engine_printers import humanize_ppd_choice  # noqa: E402

_PREFERRED_PAGE_SIZES = (
    "A4",
    "A3",
    "A5",
    "A6",
    "Letter",
    "Legal",
    "Executive",
    "ISOB5",
    "B5",
    "EnvDL",
    "EnvC5",
    "Env10",
    "EnvMonarch",
)

_PAGE_MM: dict[str, tuple[int, int]] = {
    "a4": (210, 297),
    "a3": (297, 420),
    "a5": (148, 210),
    "a6": (105, 148),
    "letter": (216, 279),
    "legal": (216, 356),
    "executive": (184, 267),
    "isob5": (176, 250),
    "b5": (176, 250),
    "env10": (105, 241),
    "envdl": (110, 220),
    "envc5": (162, 229),
    "envmonarch": (98, 191),
    "3x5": (76, 127),
    "oficio": (216, 340),
    "fanfoldgermanlegal": (216, 330),
    "215x345mm": (215, 345),
}

_PRESETS = (
    ("standard", "preset_standard", "preset_standard_sub"),
    ("eco_duplex", "preset_eco", "preset_eco_sub"),
    ("handout_4up", "preset_handout", "preset_handout_sub"),
    ("hq_color", "preset_hq", "preset_hq_sub"),
)


def sort_page_sizes(choices: list[str], current: str) -> list[str]:
    """Order common ISO/US paper sizes first while preserving `current` in the leading slice."""
    rank = {name.lower(): idx for idx, name in enumerate(_PREFERRED_PAGE_SIZES)}
    ordered = sorted(choices, key=lambda c: (rank.get(c.lower(), 100), c.lower()))
    if current in ordered and ordered.index(current) >= 6:
        ordered = [c for c in ordered if c != current]
        ordered.insert(0, current)
    return ordered


def _norm_duplex(raw: str) -> str:
    vl = str(raw or "").strip().lower()
    if vl in ("duplexnotumble", "two-sided-long-edge"):
        return "long"
    if vl in ("duplextumble", "two-sided-short-edge"):
        return "short"
    return "off"


def _norm_color(raw: str) -> str:
    vl = str(raw or "").strip().lower()
    if vl in ("gray", "grayscale", "monochrome", "black", "devicegray", "processgray"):
        return "mono"
    return "color"


def _norm_quality(raw: str) -> str:
    vl = str(raw or "").strip().lower()
    if vl in ("3", "draft", "fastdraft", "economy") or "300" in vl:
        return "draft"
    if vl in ("5", "high", "best", "fine", "photo") or "1200" in vl or "2400" in vl:
        return "high"
    return "normal"


def _norm_media_type(raw: str) -> str:
    vl = str(raw or "").strip().lower()
    if "photo" in vl or "glossy" in vl:
        return "photo"
    if "envelope" in vl:
        return "envelope"
    if "label" in vl:
        return "labels"
    if "recycled" in vl:
        return "recycled"
    if "heavy" in vl or "thick" in vl or "card" in vl or "bond" in vl:
        return "thick"
    if "light" in vl or "thin" in vl:
        return "light"
    return "plain"


def _normalize_print_state(sel: dict, opts: dict, supplies: dict) -> dict:
    ppd = opts.get("ppd") or {}
    job = opts.get("job") or {}

    media = ppd["PageSize"]["current"] if "PageSize" in ppd else job.get("media", "A4")
    mm_w, mm_h = _PAGE_MM.get(media.lower(), (210, 297))
    ori_raw = str(job.get("orientation-requested", "3") or "3")
    orientation = "landscape" if ori_raw in ("4", "5") else "portrait"

    dup_raw = ppd["Duplex"]["current"] if "Duplex" in ppd else job.get("sides", "one-sided")
    duplex = _norm_duplex(dup_raw)

    col_raw = ppd["ColorModel"]["current"] if "ColorModel" in ppd else job.get("print-color-mode", "color")
    color_mode = _norm_color(col_raw)

    q_key = "cupsPrintQuality" if "cupsPrintQuality" in ppd else ("Resolution" if "Resolution" in ppd else "")
    q_raw = ppd[q_key]["current"] if q_key else job.get("print-quality", "4")
    quality = _norm_quality(q_raw)

    try:
        nup = int(job.get("number-up", "1") or 1)
    except ValueError:
        nup = 1
    if nup not in (1, 2, 4, 6):
        nup = 1

    scaling = str(job.get("print-scaling", "auto") or "auto").lower()
    if scaling not in ("auto", "fit", "fill", "none"):
        scaling = "auto"

    if "InputSlot" in ppd:
        tray_raw = ppd["InputSlot"]["current"]
        tray_lbl = humanize_ppd_choice("InputSlot", tray_raw)
    else:
        tray_raw = job.get("media-source", "auto")
        tray_lbl = humanize_ppd_choice("media-source", tray_raw)
    is_manual_tray = tray_raw.lower() in ("manual", "manualfeed", "bypass", "mptray", "by-pass-tray")

    mtype_raw = ppd["MediaType"]["current"] if "MediaType" in ppd else "Stationery"
    mtype_norm = _norm_media_type(mtype_raw)
    mtype_lbl = humanize_ppd_choice("MediaType", mtype_raw) if "MediaType" in ppd else t("cc_printers.mtype_plain")

    outbin_raw = ppd["OutputBin"]["current"] if "OutputBin" in ppd else "FaceDown"
    outbin_lbl = humanize_ppd_choice("OutputBin", outbin_raw)

    banner = str(job.get("job-sheets", "none") or "none").lower()
    err_policy = str(sel.get("error_policy") or "retry-job")

    sides_per_sheet = nup * (2 if duplex != "off" else 1)
    sheets_for_12 = int(math.ceil(12.0 / float(max(1, sides_per_sheet))))
    paper_saved_pct = int(round((1.0 - (1.0 / float(max(1, sides_per_sheet)))) * 100.0))

    active_preset = ""
    if orientation == "portrait" and media.lower() == "a4":
        if duplex == "off" and color_mode == "color" and nup == 1 and quality == "normal":
            active_preset = "standard"
        elif duplex == "long" and color_mode == "mono" and nup == 2:
            active_preset = "eco_duplex"
        elif duplex != "off" and nup == 4 and scaling == "fit":
            active_preset = "handout_4up"
        elif duplex == "off" and color_mode == "color" and nup == 1 and quality == "high":
            active_preset = "hq_color"

    return {
        "printer": str(sel.get("name") or ""),
        "proto": str(sel.get("proto") or "LOCAL"),
        "state": str(sel.get("state") or "idle"),
        "enabled": bool(sel.get("enabled", True)),
        "media": media,
        "mm_w": mm_w,
        "mm_h": mm_h,
        "orientation": orientation,
        "ori_raw": ori_raw,
        "duplex": duplex,
        "duplex_lbl": humanize_ppd_choice("Duplex" if "Duplex" in ppd else "sides", dup_raw),
        "color_mode": color_mode,
        "quality": quality,
        "quality_lbl": humanize_ppd_choice(q_key or "print-quality", q_raw),
        "nup": nup,
        "scaling": scaling,
        "tray_lbl": tray_lbl,
        "is_manual_tray": is_manual_tray,
        "mtype_norm": mtype_norm,
        "mtype_lbl": mtype_lbl,
        "outbin_raw": outbin_raw,
        "outbin_lbl": outbin_lbl,
        "banner": banner,
        "err_policy": err_policy,
        "markers": list((supplies or {}).get("markers") or []),
        "sheets_for_12": sheets_for_12,
        "paper_saved_pct": paper_saved_pct,
        "active_preset": active_preset,
    }


class _PrinterStudioPreviewWidget(Gtk.DrawingArea):
    """Spacious 2-Column + Full-Width Preset Dock Cairo Print Blueprint Studio."""

    def __init__(self, state: dict, inset_x: float = 16.0, fixed_height: int = 296) -> None:
        super().__init__()
        self._st = dict(state or {})
        self._inset_x = max(8.0, float(inset_x))
        self._fixed_h = int(fixed_height)
        self._hitboxes: list[tuple[float, float, float, float, str, str]] = []
        self._hover_id: str | None = None

        self.set_size_request(460, self._fixed_h)
        self.set_hexpand(True)
        self.set_draw_func(self._on_draw)

        mot = Gtk.EventControllerMotion()
        mot.connect("motion", self._on_motion)
        mot.connect("leave", self._on_leave)
        self.add_controller(mot)

        click = Gtk.GestureClick()
        click.set_button(1)
        click.connect("released", self._on_release)
        self.add_controller(click)

    def sync_from(self, other: "_PrinterStudioPreviewWidget") -> None:
        if not isinstance(other, _PrinterStudioPreviewWidget):
            return
        self._st = dict(other._st)
        self._inset_x = other._inset_x
        if other._fixed_h != self._fixed_h:
            self._fixed_h = other._fixed_h
            self.set_size_request(460, self._fixed_h)
        self.queue_draw()

    def _hit(self, x: float, y: float) -> tuple[str, str] | None:
        for rx, ry, rw, rh, hid, uri in self._hitboxes:
            if rx <= x <= rx + rw and ry <= y <= ry + rh:
                return hid, uri
        return None

    def _on_motion(self, _ctrl, x: float, y: float) -> None:
        res = self._hit(float(x), float(y))
        hid = res[0] if res else None
        if hid != self._hover_id:
            self._hover_id = hid
            self.set_cursor_from_name("pointer" if hid else None)
            self.queue_draw()

    def _on_leave(self, _ctrl) -> None:
        if self._hover_id is not None:
            self._hover_id = None
            self.set_cursor(None)
            self.queue_draw()

    def _on_release(self, _gesture, _n_press: int, x: float, y: float) -> None:
        res = self._hit(float(x), float(y))
        if not res:
            return
        card = self.get_ancestor(AsciiCard)
        on_link = getattr(card, "on_link", None) if card is not None else None
        if callable(on_link):
            on_link(res[1])

    @staticmethod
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
    ) -> tuple[float, float]:
        """Render Pango text vertically centered by optical ink extents around `cy`."""
        lay = Pango.Layout.new(pctx)
        lay.set_font_description(fd)
        if max_w > 0.0:
            lay.set_width(int(max_w * Pango.SCALE))
            lay.set_ellipsize(Pango.EllipsizeMode.END)
        if align == "right":
            lay.set_alignment(Pango.Alignment.RIGHT)
        elif align == "center":
            lay.set_alignment(Pango.Alignment.CENTER)
        lay.set_text(str(text), -1)
        ink, log = lay.get_pixel_extents()
        pw, ph = lay.get_pixel_size()
        ink_cy = (float(ink.y) + float(ink.height) * 0.5) if ink.height > 0 else (float(log.height or ph) * 0.5)
        dx = x
        if align == "right":
            dx = (x - max_w) if max_w > 0.0 else (x - float(pw))
        elif align == "center":
            dx = (x - max_w * 0.5) if max_w > 0.0 else (x - float(pw) * 0.5)
        cr.set_source_rgba(*hex_to_rgba_f(color_hex, alpha))
        cr.move_to(dx, cy - ink_cy)
        PangoCairo.show_layout(cr, lay)
        return float(ink.width or pw), float(ink.height or ph)

    @classmethod
    def _draw_dot_label(
        cls,
        cr,
        pctx,
        x: float,
        cy: float,
        dot_r: float,
        dot_hex: str,
        text: str,
        fd,
        txt_hex: str,
        *,
        filled: bool = True,
        dot_alpha: float = 0.95,
        txt_alpha: float = 0.96,
        gap_px: float = 7.0,
        max_w: float = 0.0,
    ) -> tuple[float, float]:
        """Draw a circular LED/bullet optically centered on the same `cy` as its label."""
        cr.new_sub_path()
        cr.arc(x + dot_r, cy, dot_r, 0.0, math.tau)
        cr.set_source_rgba(*hex_to_rgba_f(dot_hex, dot_alpha))
        if filled:
            cr.fill()
        else:
            cr.set_line_width(1.2)
            cr.stroke()
        off = dot_r * 2.0 + gap_px
        rem_w = max(20.0, max_w - off) if max_w > 0.0 else 0.0
        return cls._draw_text_cy(cr, pctx, text, x + off, cy, fd, txt_hex, txt_alpha, max_w=rem_w, align="left")

    @staticmethod
    def _draw_zone_frame(cr, x: float, y: float, w: float, h: float, pal: dict, border_hex: str | None = None) -> None:
        rounded_rect_path(cr, x + 0.5, y + 0.5, w - 1.0, h - 1.0, 6.0)
        cr.set_source_rgba(*hex_to_rgba_f(pal["structure_bg"], 0.55))
        cr.fill()
        cr.set_source_rgba(*hex_to_rgba_f(border_hex or pal["structure"], 0.65))
        cr.set_line_width(1.0)
        stroke_styled_frame(cr, x + 0.5, y + 0.5, w - 1.0, h - 1.0, 6.0)

    def _on_draw(self, _w, cr, width: int, height: int) -> None:
        w, h = float(width), float(height)
        if w < 380.0 or h < 180.0:
            return

        self._hitboxes = []
        pal = get_semantic_palette()
        surf_hex = str((THEME.get("colors") or {}).get("surface") or pal["structure_bg"])
        typo = THEME.get("typography", {})
        ff = str(typo.get("font_family") or "Courier")
        base_pt = float(typo.get("font_size_pt") or 11.5)
        pctx = self.get_pango_context()

        fd_hdr = Pango.FontDescription(f"{ff} Bold {max(8.8, base_pt - 2.2):.1f}")
        fd_title = Pango.FontDescription(f"{ff} Bold {max(9.8, base_pt - 1.2):.1f}")
        fd_body = Pango.FontDescription(f"{ff} {max(8.8, base_pt - 2.3):.1f}")
        fd_sub = Pango.FontDescription(f"{ff} {max(8.2, base_pt - 3.0):.1f}")
        fd_num = Pango.FontDescription(f"{ff} Bold {max(8.4, base_pt - 2.8):.1f}")

        st = self._st
        pname = st["printer"]
        pad_x = self._inset_x
        x0 = pad_x
        usable_w = max(420.0, w - 2.0 * pad_x)
        y0 = 4.0
        y1 = h - 4.0
        gap = 10.0

        dock_h = 74.0
        dock_y = y1 - dock_h
        top_y = y0
        top_h = max(140.0, dock_y - gap - top_y)

        w_left = max(280.0, min(392.0, usable_w * 0.41))
        x_right = x0 + w_left + gap
        w_right = max(240.0, usable_w - w_left - gap)

        # ==================================================================
        # TOP-LEFT: Live Sheet & Duplex Architectural Blueprint
        # ==================================================================
        self._draw_zone_frame(cr, x0, top_y, w_left, top_h, pal)
        z1_pad = 12.0
        hdr_cy = top_y + 15.0

        mm_w, mm_h = st["mm_w"], st["mm_h"]
        is_land = st["orientation"] == "landscape"
        if is_land and mm_h > mm_w:
            mm_w, mm_h = mm_h, mm_w
        elif (not is_land) and mm_w > mm_h:
            mm_w, mm_h = mm_h, mm_w

        self._draw_dot_label(
            cr,
            pctx,
            x0 + z1_pad,
            hdr_cy,
            3.2,
            pal["intent"],
            t("cc_printers.cairo_sheet_lbl"),
            fd_hdr,
            pal["schema"],
            max_w=w_left - 125.0,
        )
        self._draw_text_cy(
            cr,
            pctx,
            f"{st['media']} \u00b7 {mm_w}\u00d7{mm_h}",
            x0 + w_left - z1_pad,
            hdr_cy,
            fd_hdr,
            pal["focus"],
            0.96,
            max_w=112.0,
            align="right",
        )

        # Drafting stage with architectural dot grid
        stg_x = x0 + z1_pad
        stg_y = top_y + 29.0
        stg_w = w_left - 2.0 * z1_pad
        stg_h = max(72.0, top_h - 65.0)
        rounded_rect_path(cr, stg_x, stg_y, stg_w, stg_h, 4.0)
        cr.set_source_rgba(*hex_to_rgba_f(surf_hex, 0.96))
        cr.fill_preserve()
        cr.set_source_rgba(*hex_to_rgba_f(pal["structure"], 0.55))
        cr.set_line_width(1.0)
        cr.stroke()

        cr.save()
        rounded_rect_path(cr, stg_x + 1.0, stg_y + 1.0, stg_w - 2.0, stg_h - 2.0, 3.0)
        cr.clip()
        cr.set_source_rgba(*hex_to_rgba_f(pal["structure"], 0.34))
        gx = stg_x + 10.0
        while gx < stg_x + stg_w - 6.0:
            gy = stg_y + 10.0
            while gy < stg_y + stg_h - 6.0:
                cr.rectangle(gx, gy, 1.2, 1.2)
                gy += 14.0
            gx += 14.0
        cr.fill()
        cr.restore()

        avail_w = max(60.0, stg_w - 62.0)
        avail_h = max(48.0, stg_h - 32.0)
        scale = min(avail_w / float(mm_w), avail_h / float(mm_h))
        sh_w = mm_w * scale
        sh_h = mm_h * scale
        sh_x = stg_x + 36.0 + (avail_w - sh_w) * 0.5
        sh_y = stg_y + 21.0 + (avail_h - sh_h) * 0.5

        next_ori = "3" if is_land else "4"
        self._hitboxes.append((stg_x, stg_y, stg_w, stg_h, "sheet", f"cc_prn:set_opt:{pname}:orientation-requested={next_ori}"))

        # Top caliper ruler
        ry_top = sh_y - 9.0
        cr.set_source_rgba(*hex_to_rgba_f(pal["schema"], 0.62))
        cr.set_line_width(0.9)
        cr.move_to(sh_x, ry_top - 3.0)
        cr.line_to(sh_x, ry_top + 3.0)
        cr.move_to(sh_x + sh_w, ry_top - 3.0)
        cr.line_to(sh_x + sh_w, ry_top + 3.0)
        cr.move_to(sh_x, ry_top)
        cr.line_to(sh_x + sh_w, ry_top)
        cr.stroke()
        mw_lbl = f"{mm_w} mm"
        lay_mw = Pango.Layout.new(pctx)
        lay_mw.set_font_description(fd_sub)
        lay_mw.set_text(mw_lbl, -1)
        mww, mwh = lay_mw.get_pixel_size()
        rounded_rect_path(cr, sh_x + sh_w * 0.5 - mww * 0.5 - 4.0, ry_top - mwh * 0.5, mww + 8.0, mwh, 2.5)
        cr.set_source_rgba(*hex_to_rgba_f(surf_hex, 0.96))
        cr.fill()
        self._draw_text_cy(cr, pctx, mw_lbl, sh_x + sh_w * 0.5, ry_top, fd_sub, pal["focus_val"], 0.92, align="center")

        # Left caliper ruler
        rx_left = sh_x - 8.0
        cr.set_source_rgba(*hex_to_rgba_f(pal["schema"], 0.62))
        cr.set_line_width(0.9)
        cr.move_to(rx_left - 3.0, sh_y)
        cr.line_to(rx_left + 3.0, sh_y)
        cr.move_to(rx_left - 3.0, sh_y + sh_h)
        cr.line_to(rx_left + 3.0, sh_y + sh_h)
        cr.move_to(rx_left, sh_y)
        cr.line_to(rx_left, sh_y + sh_h)
        cr.stroke()
        self._draw_text_cy(cr, pctx, f"{mm_h}", rx_left - 5.0, sh_y + sh_h * 0.5, fd_sub, pal["focus_val"], 0.88, align="right")

        # Duplex offset back-sheet
        dup = st["duplex"]
        if dup != "off":
            rounded_rect_path(cr, sh_x + 6.0, sh_y + 5.0, sh_w, sh_h, 2.5)
            cr.set_source_rgba(*hex_to_rgba_f(pal["structure_bg"], 0.92))
            cr.fill_preserve()
            cr.set_source_rgba(*hex_to_rgba_f(pal["intent"] if dup == "long" else pal["attention"], 0.48))
            cr.set_line_width(1.0)
            cr.stroke()

        # Front sheet
        sheet_hov = self._hover_id == "sheet"
        rounded_rect_path(cr, sh_x, sh_y, sh_w, sh_h, 2.5)
        cr.set_source_rgba(*hex_to_rgba_f(pal["focus"], 0.08 if st["mtype_norm"] != "thick" else 0.13))
        cr.fill_preserve()
        sh_brd = pal["intent"] if sheet_hov else pal["focus_val"]
        cr.set_source_rgba(*hex_to_rgba_f(sh_brd, 0.96 if sheet_hov else 0.82))
        cr.set_line_width(1.6 if sheet_hov else (1.9 if st["mtype_norm"] == "thick" else 1.15))
        cr.stroke()

        # Sheet surface & N-up mini-pages
        cr.save()
        rounded_rect_path(cr, sh_x + 1.0, sh_y + 1.0, sh_w - 2.0, sh_h - 2.0, 2.0)
        cr.clip()
        if st["mtype_norm"] == "photo":
            sheen = cairo.LinearGradient(sh_x, sh_y, sh_x + sh_w, sh_y + sh_h)
            sheen.add_color_stop_rgba(0.0, 1.0, 1.0, 1.0, 0.16)
            sheen.add_color_stop_rgba(0.45, 1.0, 1.0, 1.0, 0.02)
            sheen.add_color_stop_rgba(1.0, 0.0, 0.94, 1.0, 0.09)
            cr.rectangle(sh_x, sh_y, sh_w, sh_h)
            cr.set_source(sheen)
            cr.fill()
        elif st["mtype_norm"] == "envelope":
            cr.set_source_rgba(*hex_to_rgba_f(pal["schema"], 0.44))
            cr.set_line_width(0.85)
            cr.move_to(sh_x, sh_y)
            cr.line_to(sh_x + sh_w * 0.5, sh_y + sh_h * 0.46)
            cr.line_to(sh_x + sh_w, sh_y)
            cr.stroke()
        elif st["mtype_norm"] == "labels":
            cr.set_source_rgba(*hex_to_rgba_f(pal["schema"], 0.30))
            cr.set_line_width(0.75)
            for row_i in range(1, 3):
                ly = sh_y + sh_h * (row_i / 3.0)
                cr.move_to(sh_x + 3.0, ly)
                cr.line_to(sh_x + sh_w - 3.0, ly)
            cr.move_to(sh_x + sh_w * 0.5, sh_y + 3.0)
            cr.line_to(sh_x + sh_w * 0.5, sh_y + sh_h - 3.0)
            cr.stroke()

        sc = st["scaling"]
        if sc in ("fit", "fill"):
            br_c = pal["intent"] if sc == "fit" else pal["attention"]
            cr.set_source_rgba(*hex_to_rgba_f(br_c, 0.88))
            cr.set_line_width(1.25)
            ins = 3.0 if sc == "fit" else 1.5
            bl = 6.0
            for cx_c, cy_c, sx_d, sy_d in (
                (sh_x + ins, sh_y + ins, 1, 1),
                (sh_x + sh_w - ins, sh_y + ins, -1, 1),
                (sh_x + ins, sh_y + sh_h - ins, 1, -1),
                (sh_x + sh_w - ins, sh_y + sh_h - ins, -1, -1),
            ):
                cr.move_to(cx_c, cy_c + sy_d * bl)
                cr.line_to(cx_c, cy_c)
                cr.line_to(cx_c + sx_d * bl, cy_c)
            cr.stroke()

        nup = st["nup"]
        if nup == 1:
            cols_g, rows_g = 1, 1
        elif nup == 2:
            cols_g, rows_g = (2, 1) if is_land else (1, 2)
        elif nup == 4:
            cols_g, rows_g = 2, 2
        else:
            cols_g, rows_g = (3, 2) if is_land else (2, 3)

        in_pad = 5.5
        cg = 3.0
        gw = max(6.0, (sh_w - 2.0 * in_pad - (cols_g - 1) * cg) / float(cols_g))
        gh = max(6.0, (sh_h - 2.0 * in_pad - (rows_g - 1) * cg) / float(rows_g))
        is_col = st["color_mode"] == "color"
        qual = st["quality"]

        for r_i in range(rows_g):
            for c_i in range(cols_g):
                idx = r_i * cols_g + c_i + 1
                px = sh_x + in_pad + c_i * (gw + cg)
                py = sh_y + in_pad + r_i * (gh + cg)
                if nup > 1:
                    rounded_rect_path(cr, px, py, gw, gh, 1.2)
                    cr.set_source_rgba(*hex_to_rgba_f(pal["schema"], 0.45))
                    cr.set_line_width(0.8)
                    cr.stroke()

                sw_h = max(3.5, gh * 0.22)
                if is_col:
                    seg_w = (gw - 4.0) / 3.0
                    for si, col_k in enumerate(("intent", "interrupt", "attention")):
                        cr.set_source_rgba(*hex_to_rgba_f(pal[col_k], 0.90 if qual != "draft" else 0.48))
                        cr.rectangle(px + 2.0 + si * seg_w, py + 2.0, max(1.5, seg_w - 0.8), sw_h)
                        cr.fill()
                else:
                    cr.set_source_rgba(*hex_to_rgba_f(pal["schema"], 0.74 if qual != "draft" else 0.42))
                    cr.rectangle(px + 2.0, py + 2.0, max(2.0, gw - 4.0), sw_h)
                    cr.fill()

                n_lines = 5 if qual == "high" else (2 if qual == "draft" else 3)
                line_start_y = py + sw_h + 4.5
                line_span = max(2.0, gh - sw_h - 7.0)
                for li in range(n_lines):
                    ly = line_start_y + (li / float(max(1, n_lines))) * line_span
                    if ly > py + gh - 3.0:
                        break
                    lw = (gw - 4.0) * (0.62 if li == n_lines - 1 else 0.92)
                    cr.set_source_rgba(*hex_to_rgba_f(pal["focus_val"] if qual == "high" else pal["schema"], 0.60 if qual != "draft" else 0.35))
                    cr.rectangle(px + 2.0, ly, max(2.0, lw), 1.35)
                    cr.fill()

                if nup > 1 and gw >= 14.0 and gh >= 14.0:
                    self._draw_text_cy(cr, pctx, str(idx), px + 3.0, py + gh - 6.0, fd_num, pal["focus"] if is_col else pal["schema"], 0.92, align="left")

        cr.restore()

        # Duplex binding rail + external flip badge (never overlaps N-up numbers)
        if dup != "off":
            d_col = pal["intent"] if dup == "long" else pal["attention"]
            bind_top = (dup == "short" and not is_land) or (dup == "long" and is_land)
            cr.set_source_rgba(*hex_to_rgba_f(d_col, 0.95))
            cr.set_line_width(2.0)
            if bind_top:
                cr.move_to(sh_x + 2.0, sh_y + 1.0)
                cr.line_to(sh_x + sh_w - 2.0, sh_y + 1.0)
                cr.stroke()
                for ti in range(4):
                    tx = sh_x + sh_w * (0.2 + 0.2 * ti)
                    cr.rectangle(tx - 1.0, sh_y - 2.0, 2.0, 4.5)
                cr.fill()
            else:
                cr.move_to(sh_x + 1.0, sh_y + 2.0)
                cr.line_to(sh_x + 1.0, sh_y + sh_h - 2.0)
                cr.stroke()
                for ti in range(4):
                    ty = sh_y + sh_h * (0.2 + 0.2 * ti)
                    cr.rectangle(sh_x - 2.0, ty - 1.0, 4.5, 2.0)
                cr.fill()

            flip_sym = "\u21c4" if dup == "long" else "\u21c5"
            fb_x = min(stg_x + stg_w - 20.0, sh_x + sh_w + 8.0)
            fb_y = sh_y + sh_h - 17.0
            rounded_rect_path(cr, fb_x, fb_y, 17.0, 16.0, 3.0)
            cr.set_source_rgba(*hex_to_rgba_f(pal["intent_bg"] if dup == "long" else pal["attention_bg"], 0.96))
            cr.fill_preserve()
            cr.set_source_rgba(*hex_to_rgba_f(d_col, 0.92))
            cr.set_line_width(1.0)
            cr.stroke()
            self._draw_text_cy(cr, pctx, flip_sym, fb_x + 8.5, fb_y + 8.0, fd_num, d_col, 0.98, align="center")

        if st["banner"] == "standard":
            cov_lbl = t("cc_printers.cairo_cover_tag")
            if sh_w >= 62.0:
                cov_w = min(58.0, sh_w - 4.0)
                cov_x, cov_y = sh_x + sh_w - cov_w - 2.0, sh_y + 2.0
            else:
                cov_w = 62.0
                cov_x, cov_y = stg_x + stg_w - cov_w - 6.0, stg_y + 6.0
            rounded_rect_path(cr, cov_x, cov_y, cov_w, 14.0, 2.5)
            cr.set_source_rgba(*hex_to_rgba_f(pal["attention_bg"], 0.94))
            cr.fill()
            self._draw_text_cy(cr, pctx, cov_lbl, cov_x + cov_w * 0.5, cov_y + 7.0, fd_sub, pal["attention"], 0.96, max_w=cov_w - 4.0, align="center")

        # Bottom interactive pills inside Top-Left panel
        btn_y = top_y + top_h - 30.0
        btn_h = 22.0
        btn_cy = btn_y + btn_h * 0.5
        ori_lbl = f"\u21bb {t('cc_printers.orient_landscape' if is_land else 'cc_printers.orient_portrait')}"
        dup_sym = "\u21c4" if dup == "long" else ("\u21c5" if dup == "short" else "\u25a1")
        dup_lbl = f"{dup_sym} {st['duplex_lbl']}"
        p1_w = (stg_w - 8.0) * 0.46
        p2_w = (stg_w - 8.0) - p1_w

        for px_i, pw_i, hid, p_txt, p_active, p_col, uri in (
            (stg_x, p1_w, "sheet", ori_lbl, is_land or self._hover_id == "sheet", pal["intent"], f"cc_prn:set_opt:{pname}:orientation-requested={next_ori}"),
            (stg_x + p1_w + 8.0, p2_w, "duplex", dup_lbl, dup != "off" or self._hover_id == "duplex", pal["attention"] if dup == "short" else pal["intent"], f"cc_prn:cycle_duplex:{pname}"),
        ):
            hov = self._hover_id == hid
            rounded_rect_path(cr, px_i, btn_y, pw_i, btn_h, 4.0)
            cr.set_source_rgba(*hex_to_rgba_f(pal["intent_bg"] if p_active else surf_hex, 0.94))
            cr.fill_preserve()
            cr.set_source_rgba(*hex_to_rgba_f(p_col if (p_active or hov) else pal["structure"], 0.88 if (p_active or hov) else 0.62))
            cr.set_line_width(1.1)
            cr.stroke()
            self._draw_text_cy(cr, pctx, p_txt, px_i + pw_i * 0.5, btn_cy, fd_body, p_col if (p_active or hov) else pal["schema"], 0.96, max_w=pw_i - 10.0, align="center")
            self._hitboxes.append((px_i, btn_y, pw_i, btn_h, hid, uri))

        # ==================================================================
        # TOP-RIGHT (1): Hardware Paper-Path & Engine Core
        # ==================================================================
        r_top_h = 100.0
        self._draw_zone_frame(cr, x_right, top_y, w_right, r_top_h, pal)
        r_pad = 12.0
        rx0 = x_right + r_pad
        rw_in = w_right - 2.0 * r_pad
        rh_cy = top_y + 15.0

        self._draw_dot_label(cr, pctx, rx0, rh_cy, 3.0, pal["vitality"] if is_col else pal["schema"], t("cc_printers.cairo_path_lbl"), fd_hdr, pal["schema"], max_w=rw_in * 0.58)
        path_tag = t("cc_printers.cairo_duplex_loop" if dup != "off" else "cc_printers.cairo_simplex_path")
        self._draw_text_cy(cr, pctx, path_tag, rx0 + rw_in, rh_cy, fd_hdr, pal["intent"] if dup != "off" else pal["schema"], 0.94, max_w=rw_in * 0.42, align="right")

        pp_y = top_y + 28.0
        pp_h = r_top_h - 35.0
        rounded_rect_path(cr, rx0, pp_y, rw_in, pp_h, 4.0)
        cr.set_source_rgba(*hex_to_rgba_f(surf_hex, 0.94))
        cr.fill_preserve()
        cr.set_source_rgba(*hex_to_rgba_f(pal["structure"], 0.55))
        cr.set_line_width(1.0)
        cr.stroke()

        cy_path = pp_y + 22.0
        lbl_cy = pp_y + pp_h - 11.0
        in_w, eng_w, out_w = 54.0, 76.0, 54.0
        in_x = rx0 + 34.0
        eng_x = rx0 + rw_in * 0.5 - eng_w * 0.5
        out_x = rx0 + rw_in - 34.0 - out_w

        # Input feeder cassette
        rounded_rect_path(cr, in_x, cy_path - 11.0, in_w, 22.0, 3.0)
        cr.set_source_rgba(*hex_to_rgba_f(pal["structure_bg"], 0.96))
        cr.fill_preserve()
        cr.set_source_rgba(*hex_to_rgba_f(pal["attention"] if st["is_manual_tray"] else pal["schema"], 0.80))
        cr.set_line_width(1.1)
        cr.stroke()
        for si in range(3):
            cr.set_source_rgba(*hex_to_rgba_f(pal["focus_val"], 0.48))
            cr.rectangle(in_x + 7.0, cy_path - 4.0 + si * 4.0, in_w - 14.0, 1.5)
        cr.fill()
        if st["is_manual_tray"]:
            cr.set_source_rgba(*hex_to_rgba_f(pal["attention"], 0.85))
            cr.set_line_width(1.4)
            cr.move_to(in_x - 6.0, cy_path - 14.0)
            cr.line_to(in_x + 4.0, cy_path - 5.0)
            cr.stroke()
        self._draw_text_cy(cr, pctx, st["tray_lbl"], in_x + in_w * 0.5, lbl_cy, fd_body, pal["focus_val"], 0.94, max_w=120.0, align="center")

        # Engine core
        rounded_rect_path(cr, eng_x, cy_path - 15.0, eng_w, 30.0, 4.0)
        cr.set_source_rgba(*hex_to_rgba_f(pal["structure_bg"], 0.98))
        cr.fill_preserve()
        cr.set_source_rgba(*hex_to_rgba_f(pal["intent"] if is_col else pal["schema"], 0.80))
        cr.set_line_width(1.2)
        cr.stroke()
        if is_col:
            for di, dk in enumerate(("intent", "interrupt", "attention", "focus")):
                cr.new_sub_path()
                cr.arc(eng_x + 14.0 + di * 16.0, cy_path, 4.8, 0.0, math.tau)
                cr.set_source_rgba(*hex_to_rgba_f(pal[dk], 0.92))
                cr.fill()
        else:
            cr.new_sub_path()
            cr.arc(eng_x + eng_w * 0.5, cy_path, 7.5, 0.0, math.tau)
            cr.set_source_rgba(*hex_to_rgba_f(pal["focus_val"], 0.88))
            cr.fill()
        self._draw_text_cy(cr, pctx, st["mtype_lbl"], eng_x + eng_w * 0.5, lbl_cy, fd_body, pal["schema"], 0.94, max_w=150.0, align="center")

        # Output tray
        rounded_rect_path(cr, out_x, cy_path - 11.0, out_w, 22.0, 3.0)
        cr.set_source_rgba(*hex_to_rgba_f(pal["structure_bg"], 0.96))
        cr.fill_preserve()
        cr.set_source_rgba(*hex_to_rgba_f(pal["schema"], 0.76))
        cr.set_line_width(1.1)
        cr.stroke()
        self._draw_text_cy(cr, pctx, st["outbin_lbl"], out_x + out_w * 0.5, lbl_cy, fd_body, pal["focus_val"], 0.94, max_w=120.0, align="center")

        # Paper path ribbon + arrows
        rib_hex = pal["intent"] if is_col else pal["focus_val"]
        rib_y = cy_path - 5.0
        cr.set_source_rgba(*hex_to_rgba_f(rib_hex, 0.88))
        cr.set_line_width(1.8)
        cr.move_to(in_x + in_w, rib_y)
        cr.line_to(eng_x, rib_y)
        cr.move_to(eng_x + eng_w, rib_y)
        cr.line_to(out_x, rib_y)
        cr.stroke()
        for ax in ((in_x + in_w + eng_x) * 0.5, (eng_x + eng_w + out_x) * 0.5):
            cr.move_to(ax - 3.5, rib_y - 3.5)
            cr.line_to(ax + 3.0, rib_y)
            cr.line_to(ax - 3.5, rib_y + 3.5)
            cr.close_path()
            cr.fill()

        if dup != "off":
            loop_c = pal["intent"] if dup == "long" else pal["attention"]
            cr.save()
            cr.set_dash([3.5, 2.5])
            cr.set_source_rgba(*hex_to_rgba_f(loop_c, 0.88))
            cr.set_line_width(1.4)
            cr.move_to(eng_x + eng_w + 8.0, rib_y + 1.0)
            cr.line_to(eng_x + eng_w + 16.0, cy_path + 11.0)
            cr.line_to(eng_x - 16.0, cy_path + 11.0)
            cr.line_to(eng_x - 8.0, rib_y + 1.0)
            cr.stroke()
            cr.restore()

        # ==================================================================
        # TOP-RIGHT (2): Supplies & Efficiency Telemetry
        # ==================================================================
        r_bot_y = top_y + r_top_h + gap
        r_bot_h = max(78.0, top_y + top_h - r_bot_y)
        self._draw_zone_frame(cr, x_right, r_bot_y, w_right, r_bot_h, pal)
        rb_cy = r_bot_y + 15.0

        st_col = pal["vitality"] if st["enabled"] else pal["fault"]
        self._draw_dot_label(cr, pctx, rx0, rb_cy, 3.2, st_col, t("cc_printers.cairo_telemetry_lbl"), fd_hdr, pal["schema"], max_w=rw_in * 0.58)
        self._draw_text_cy(cr, pctx, f"{st['proto']} \u00b7 {st['err_policy']}", rx0 + rw_in, rb_cy, fd_sub, pal["schema"], 0.90, max_w=rw_in * 0.42, align="right")

        by = r_bot_y + 28.0
        bh = max(44.0, r_bot_h - 36.0)
        markers = st["markers"]
        saved = st["paper_saved_pct"]

        if markers:
            left_w = rw_in * 0.56
            n_m = min(4, len(markers))
            row_h = bh / float(n_m)
            for mi, mk in enumerate(markers[:4]):
                rcy = by + (mi + 0.5) * row_h
                lvl = max(0, min(100, int(mk.get("level", 0))))
                m_col = pal["fault"] if lvl <= 10 else (pal["attention"] if lvl <= 25 else pal["vitality"])
                self._draw_text_cy(cr, pctx, str(mk.get("name") or ""), rx0, rcy, fd_sub, pal["focus_val"], 0.94, max_w=58.0, align="left")
                bx_bar = rx0 + 64.0
                bw_bar = max(36.0, left_w - 106.0)
                bh_bar = 6.0
                rounded_rect_path(cr, bx_bar, rcy - bh_bar * 0.5, bw_bar, bh_bar, 3.0)
                cr.set_source_rgba(*hex_to_rgba_f(surf_hex, 0.96))
                cr.fill_preserve()
                cr.set_source_rgba(*hex_to_rgba_f(pal["structure"], 0.58))
                cr.set_line_width(0.9)
                cr.stroke()
                fw = max(bh_bar, (bw_bar - 2.0) * (lvl / 100.0))
                rounded_rect_path(cr, bx_bar + 1.0, rcy - bh_bar * 0.5 + 1.0, fw, bh_bar - 2.0, 2.0)
                cr.set_source_rgba(*hex_to_rgba_f(m_col, 0.94))
                cr.fill()
                self._draw_text_cy(cr, pctx, f"{lvl}%", rx0 + left_w, rcy, fd_num, m_col, 0.96, max_w=36.0, align="right")

            div_x = rx0 + left_w + 12.0
            cr.set_source_rgba(*hex_to_rgba_f(pal["structure"], 0.50))
            cr.set_line_width(1.0)
            cr.move_to(div_x, by + 2.0)
            cr.line_to(div_x, by + bh - 2.0)
            cr.stroke()

            rx_col = div_x + 12.0
            rw_col = max(70.0, rx0 + rw_in - rx_col)
            self._draw_text_cy(cr, pctx, t("cc_printers.cairo_doc_calc", p0=st["sheets_for_12"]), rx_col, by + bh * 0.32, fd_title, pal["focus"], 0.96, max_w=rw_col)
            sav_s = f"-{saved}% \u00b7 {st['quality_lbl']}" if saved > 0 else f"{st['quality_lbl']} \u00b7 {st['nup']}-up"
            self._draw_text_cy(cr, pctx, sav_s, rx_col, by + bh * 0.68, fd_body, pal["vitality"] if saved > 0 else pal["schema"], 0.94, max_w=rw_col)
        else:
            ring_r = min(24.0, bh * 0.42)
            rcx = rx0 + ring_r + 6.0
            rcy = by + bh * 0.5
            cr.new_sub_path()
            cr.arc(rcx, rcy, ring_r, 0.0, math.tau)
            cr.set_source_rgba(*hex_to_rgba_f(pal["structure"], 0.48))
            cr.set_line_width(5.2)
            cr.stroke()
            if saved > 0:
                cr.new_sub_path()
                cr.arc(rcx, rcy, ring_r, -math.pi * 0.5, -math.pi * 0.5 + math.tau * (saved / 100.0))
                cr.set_source_rgba(*hex_to_rgba_f(pal["vitality"], 0.95))
                cr.set_line_width(5.2)
                cr.stroke()
            self._draw_text_cy(cr, pctx, f"{saved}%", rcx, rcy, fd_title, pal["vitality"] if saved > 0 else pal["schema"], 0.96, align="center")

            mid_x = rcx + ring_r + 14.0
            div_x = rx0 + rw_in * 0.52
            mid_w = max(60.0, div_x - mid_x - 8.0)
            self._draw_text_cy(cr, pctx, t("cc_printers.cairo_paper_saved"), mid_x, by + bh * 0.30, fd_body, pal["schema"], 0.94, max_w=mid_w)
            self._draw_text_cy(cr, pctx, t("cc_printers.cairo_doc_calc", p0=st["sheets_for_12"]), mid_x, by + bh * 0.68, fd_title, pal["focus"], 0.96, max_w=mid_w)

            cr.set_source_rgba(*hex_to_rgba_f(pal["structure"], 0.50))
            cr.set_line_width(1.0)
            cr.move_to(div_x, by + 2.0)
            cr.line_to(div_x, by + bh - 2.0)
            cr.stroke()

            rx_col = div_x + 14.0
            rw_col = max(70.0, rx0 + rw_in - rx_col)
            col_lbl = t("cc_printers.cairo_color_cmyk" if is_col else "cc_printers.cairo_color_mono")
            self._draw_dot_label(cr, pctx, rx_col, by + bh * 0.30, 3.2, pal["intent"] if is_col else pal["vitality"], col_lbl, fd_body, pal["intent"] if is_col else pal["vitality"], max_w=rw_col)
            self._draw_dot_label(cr, pctx, rx_col, by + bh * 0.68, 3.2, pal["schema"], f"{st['quality_lbl']} \u00b7 {st['nup']}-up \u00b7 {st['scaling']}", fd_body, pal["focus_val"], max_w=rw_col)

        # ==================================================================
        # BOTTOM FULL-WIDTH DOCK: 4 Ricoh One-Click Presets
        # ==================================================================
        self._draw_zone_frame(cr, x0, dock_y, usable_w, dock_h, pal)
        d_pad = 12.0
        self._draw_dot_label(cr, pctx, x0 + d_pad, dock_y + 13.0, 2.8, pal["schema"], t("cc_printers.preset_sec_lbl"), fd_hdr, pal["schema"], max_w=usable_w - 2.0 * d_pad)

        tile_y = dock_y + 24.0
        tile_h = max(36.0, dock_h - 32.0)
        tgap = 8.0
        tile_w = (usable_w - 2.0 * d_pad - 3.0 * tgap) / 4.0

        for idx_p, (pid, lbl_k, sub_k) in enumerate(_PRESETS):
            bx_p = x0 + d_pad + idx_p * (tile_w + tgap)
            is_act = st["active_preset"] == pid
            is_hov = self._hover_id == f"preset:{pid}"

            rounded_rect_path(cr, bx_p, tile_y, tile_w, tile_h, 4.0)
            cr.set_source_rgba(*hex_to_rgba_f(pal["intent_bg"] if is_act else surf_hex, 0.95))
            cr.fill_preserve()
            cr.set_source_rgba(*hex_to_rgba_f(pal["intent"] if (is_act or is_hov) else pal["structure"], 0.94 if is_act else (0.80 if is_hov else 0.55)))
            cr.set_line_width(1.35 if is_act else 1.0)
            cr.stroke()

            if is_act:
                cr.set_source_rgba(*hex_to_rgba_f(pal["intent"], 0.95))
                cr.rectangle(bx_p + 1.0, tile_y + 4.0, 3.0, tile_h - 8.0)
                cr.fill()

            self._draw_dot_label(
                cr,
                pctx,
                bx_p + 10.0,
                tile_y + 14.0,
                3.2,
                pal["intent"] if is_act else pal["inactive"],
                t(f"cc_printers.{lbl_k}"),
                fd_title,
                pal["intent"] if is_act else pal["focus_val"],
                filled=is_act,
                max_w=tile_w - 16.0,
            )
            self._draw_text_cy(
                cr,
                pctx,
                t(f"cc_printers.{sub_k}"),
                bx_p + 10.0,
                tile_y + 31.0,
                fd_sub,
                pal["schema"],
                0.92,
                max_w=tile_w - 16.0,
                align="left",
            )
            self._hitboxes.append((bx_p, tile_y, tile_w, tile_h, f"preset:{pid}", f"cc_prn:preset:{pname}:{pid}"))


def _pill_row(prn_name: str, key: str, current: str, choices: list[tuple[str, str]]) -> str:
    return " ".join(
        SelectPill(lbl, f"cc_prn:set_opt:{prn_name}:{key}={val}", selected=(current == val))
        for val, lbl in choices
    )


def _with_more_cycle(pname: str, key: str, current: str, full_choices: list[tuple[str, str]], shown_n: int) -> str:
    shown = full_choices[:shown_n]
    markup = _pill_row(pname, key, current, shown)
    if len(full_choices) > shown_n:
        cur_lbl = next((lbl for val, lbl in full_choices if val == current), current)
        in_tail = current not in [val for val, _ in shown]
        cyc = CyclePill(f"{t('cc_printers.cairo_more_sizes')}: {cur_lbl}" if in_tail else t("cc_printers.cairo_more_sizes"), f"cc_prn:cycle_opt:{pname}:{key}", active=in_tail)
        markup = f"{markup} {cyc}"
    return markup


def build_printer_preferences_card(cc_panel, canvas: Canvas, sel: dict, opts: dict, supplies: dict) -> AsciiCard:
    """Build the Ricoh-style Cairo Print Blueprint & Categorized 4-Tab Preferences Card."""
    pname = sel["name"]
    ppd = opts["ppd"]
    job = opts["job"]
    st = _normalize_print_state(sel, opts, supplies)

    hdr = Box(
        t("cc_printers.sec_printing_prefs"),
        icon="\uf02f",
        actions=[ActionBtn(t("cc_printers.reset_user_opts_btn"), f"cc_prn:reset_user_opts:{pname}", tone="warn")],
        highlighted=False,
        open_bottom=True,
    )

    foot = Box("", highlighted=False, open_top=True)
    active_tab = str(cc_panel.get_state("prn_pref_tab", "quick") or "quick")
    if active_tab not in ("quick", "media", "layout", "advanced"):
        active_tab = "quick"

    foot.add_tabs(
        active_tab,
        [
            ("quick", t("cc_printers.pref_tab_quick")),
            ("media", t("cc_printers.pref_tab_media")),
            ("layout", t("cc_printers.pref_tab_layout")),
            ("advanced", t("cc_printers.pref_tab_advanced")),
        ],
        uri_prefix="cc_prn:pref_tab",
        min_tab_cols=17,
    )

    if "PageSize" in ppd:
        ps_sorted = sort_page_sizes(ppd["PageSize"]["choices"], ppd["PageSize"]["current"])
        ps_choices = [(c, c) for c in ps_sorted]
        ps_key, ps_cur = "PageSize", ppd["PageSize"]["current"]
    else:
        ps_choices = [("A4", "A4"), ("Letter", "Letter"), ("A3", "A3"), ("A5", "A5"), ("Legal", "Legal")]
        ps_key, ps_cur = "media", job.get("media", "A4")

    if "InputSlot" in ppd:
        tray_choices = [(c, humanize_ppd_choice("InputSlot", c)) for c in ppd["InputSlot"]["choices"][:6]]
        tray_key, tray_cur = "InputSlot", ppd["InputSlot"]["current"]
    else:
        tray_choices = [
            ("auto", t("cc_printers.tray_auto")),
            ("tray-1", f"{t('cc_printers.tray_n')} 1"),
            ("tray-2", f"{t('cc_printers.tray_n')} 2"),
            ("manual", t("cc_printers.tray_manual")),
        ]
        tray_key, tray_cur = "media-source", job.get("media-source", "auto")

    if "Duplex" in ppd:
        dup_choices = [(c, humanize_ppd_choice("Duplex", c)) for c in ppd["Duplex"]["choices"][:4]]
        dup_key, dup_cur = "Duplex", ppd["Duplex"]["current"]
    else:
        dup_choices = [
            ("one-sided", t("cc_printers.duplex_off")),
            ("two-sided-long-edge", t("cc_printers.duplex_long")),
            ("two-sided-short-edge", t("cc_printers.duplex_short")),
        ]
        dup_key, dup_cur = "sides", job.get("sides", "one-sided")

    if "ColorModel" in ppd:
        col_choices = [(c, humanize_ppd_choice("ColorModel", c)) for c in ppd["ColorModel"]["choices"][:4]]
        col_key, col_cur = "ColorModel", ppd["ColorModel"]["current"]
    else:
        col_choices = [("color", t("cc_printers.color_rgb")), ("monochrome", t("cc_printers.color_mono"))]
        col_key, col_cur = "print-color-mode", job.get("print-color-mode", "color")

    q_key = "cupsPrintQuality" if "cupsPrintQuality" in ppd else ("Resolution" if "Resolution" in ppd else "")
    if q_key:
        q_choices = [(c, humanize_ppd_choice(q_key, c)) for c in ppd[q_key]["choices"][:5]]
        q_cur = ppd[q_key]["current"]
    else:
        q_key = "print-quality"
        q_choices = [("3", t("cc_printers.qual_draft")), ("4", t("cc_printers.qual_normal")), ("5", t("cc_printers.qual_high"))]
        q_cur = job.get("print-quality", "4")

    if active_tab == "quick":
        foot.add_kv(t("cc_printers.opt_duplex"), _pill_row(pname, dup_key, dup_cur, dup_choices))
        foot.add_kv(t("cc_printers.opt_color_mode"), _pill_row(pname, col_key, col_cur, col_choices))
        foot.add_kv(t("cc_printers.opt_media_size"), _with_more_cycle(pname, ps_key, ps_cur, ps_choices, 6))
        foot.add_kv(t("cc_printers.opt_quality"), _pill_row(pname, q_key, q_cur, q_choices))
        foot.add_kv(t("cc_printers.opt_input_tray"), _pill_row(pname, tray_key, tray_cur, tray_choices))
    elif active_tab == "media":
        foot.add_kv(t("cc_printers.opt_media_size"), _with_more_cycle(pname, ps_key, ps_cur, ps_choices, 7))
        foot.add_kv(t("cc_printers.opt_input_tray"), _pill_row(pname, tray_key, tray_cur, tray_choices))
        if "MediaType" in ppd:
            mt_choices = [(c, humanize_ppd_choice("MediaType", c)) for c in ppd["MediaType"]["choices"]]
            foot.add_kv(t("cc_printers.opt_media_type"), _with_more_cycle(pname, "MediaType", ppd["MediaType"]["current"], mt_choices, 5))
        if "OutputBin" in ppd:
            ob_choices = [(c, humanize_ppd_choice("OutputBin", c)) for c in ppd["OutputBin"]["choices"][:4]]
            foot.add_kv(t("cc_printers.opt_output_bin"), _pill_row(pname, "OutputBin", ppd["OutputBin"]["current"], ob_choices))
    elif active_tab == "layout":
        ori_p = _pill_row(
            pname,
            "orientation-requested",
            job.get("orientation-requested", "3"),
            [("3", t("cc_printers.orient_portrait")), ("4", t("cc_printers.orient_landscape"))],
        )
        foot.add_kv(t("cc_printers.opt_orientation"), ori_p)
        foot.add_kv(
            t("cc_printers.opt_nup"),
            _pill_row(pname, "number-up", job.get("number-up", "1"), [("1", "1-up"), ("2", "2-up"), ("4", "4-up"), ("6", "6-up")]),
        )
        scale_p = _pill_row(
            pname,
            "print-scaling",
            job.get("print-scaling", "auto"),
            [
                ("auto", t("cc_printers.scale_auto")),
                ("fit", t("cc_printers.scale_fit")),
                ("fill", t("cc_printers.scale_fill")),
                ("none", t("cc_printers.scale_none")),
            ],
        )
        foot.add_kv(t("cc_printers.opt_scaling"), scale_p)
        foot.add_kv(t("cc_printers.opt_duplex"), _pill_row(pname, dup_key, dup_cur, dup_choices))
    else:
        err_p = " ".join(
            SelectPill(lbl, f"cc_prn:err_policy:{pname}:{pol}", selected=(sel["error_policy"] == pol))
            for pol, lbl in (
                ("retry-job", t("cc_printers.epol_retry")),
                ("abort-job", t("cc_printers.epol_abort")),
                ("stop-printer", t("cc_printers.epol_stop")),
            )
        )
        foot.add_kv(t("cc_printers.opt_error_policy"), err_p)
        ban_p = _pill_row(
            pname,
            "job-sheets",
            job.get("job-sheets", "none"),
            [("none", t("cc_printers.banner_none")), ("standard", t("cc_printers.banner_std"))],
        )
        foot.add_kv(t("cc_printers.opt_banner"), ban_p)

        extra_opts = opts["extra"]
        extra_groups = opts.get("extra_groups", [])
        if extra_opts:
            foot.add_section(t("cc_printers.sec_ppd_extra_opts"))
            cur_grp = str(cc_panel.get_state("prn_ppd_group", "") or "")
            valid_gids = [g[0] for g in extra_groups]
            if cur_grp not in valid_gids and valid_gids:
                cur_grp = valid_gids[0]
            if len(extra_groups) > 1:
                grp_pills = " ".join(
                    SelectPill(canvas.truncate_plain(glbl, 18), f"cc_prn:ppd_grp:{gid}", selected=(gid == cur_grp))
                    for gid, glbl in extra_groups
                )
                foot.add_kv("", grp_pills)
            shown_extras = [e for e in extra_opts if not cur_grp or e.get("group") == cur_grp]
            for ext in shown_extras:
                if len(ext["choices"]) <= 6:
                    ch = [(c, humanize_ppd_choice(ext["key"], c)) for c in ext["choices"]]
                    foot.add_kv(canvas.truncate_plain(ext["label"], 20), _pill_row(pname, ext["key"], ext["current"], ch))
                else:
                    cur_lbl = humanize_ppd_choice(ext["key"], ext["current"])
                    foot.add_kv(
                        canvas.truncate_plain(ext["label"], 20),
                        CyclePill(canvas.truncate_plain(cur_lbl, 28), f"cc_prn:cycle_opt:{pname}:{ext['key']}", active=True),
                    )

    foot.add_row(" ")
    inset_px = max(14.0, float(canvas.char_w) * 2.0)
    return AsciiCard(hdr, canvas, embedded_widget=_PrinterStudioPreviewWidget(st, inset_x=inset_px), footer_box_model=foot)
