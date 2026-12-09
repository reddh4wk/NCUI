#!/usr/bin/env python3
"""Native GTK4/Cairo Hero & 7-Day Stacked Workload widget for NC-UI Calendar."""

import calendar
import datetime
import math
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Pango", "1.0")
gi.require_version("PangoCairo", "1.0")
from gi.repository import Gtk, Pango, PangoCairo  # noqa: E402

from core.config import THEME  # noqa: E402
from core.i18n import t  # noqa: E402
from ui.kit import (  # noqa: E402
    get_semantic_palette,
    hex_to_rgba_f as _rgba,
    rounded_rect_path as _rrect,
)
from ui.markup import format_date_it, get_days_short, get_months_short  # noqa: E402

_GOOGLE_HEX = "#4285f4"
_LOCAL_HEX = "#ffb300"


def _font(family: str, pt: float, bold: bool = False) -> Pango.FontDescription:
    fd = Pango.FontDescription()
    fd.set_family(family)
    fd.set_size(int(round(pt * Pango.SCALE)))
    fd.set_weight(Pango.Weight.BOLD if bold else Pango.Weight.NORMAL)
    return fd


def _draw_text(
    cr,
    text: str,
    x: float,
    y: float,
    fd: Pango.FontDescription,
    color_hex: str,
    alpha: float = 1.0,
    max_w: float = 0.0,
    align=Pango.Alignment.LEFT,
) -> tuple[float, float]:
    lay = PangoCairo.create_layout(cr)
    lay.set_font_description(fd)
    if max_w > 0.0:
        lay.set_width(int(max(1.0, max_w) * Pango.SCALE))
        lay.set_ellipsize(Pango.EllipsizeMode.END)
    lay.set_alignment(align)
    lay.set_text(str(text), -1)
    _, log = lay.get_pixel_extents()
    cr.set_source_rgba(*_rgba(color_hex, alpha))
    cr.move_to(x, y)
    PangoCairo.show_layout(cr, lay)
    return float(log.width), float(log.height)


def _draw_icon_centered(cr, glyph: str, cx: float, cy: float, fd: Pango.FontDescription, color_hex: str, alpha: float = 1.0) -> None:
    lay = PangoCairo.create_layout(cr)
    lay.set_font_description(fd)
    lay.set_text(glyph, -1)
    ink, _ = lay.get_pixel_extents()
    tx = cx - (ink.x + ink.width / 2.0)
    ty = cy - (ink.y + ink.height / 2.0)
    cr.set_source_rgba(*_rgba(color_hex, alpha))
    cr.move_to(tx, ty)
    PangoCairo.show_layout(cr, lay)


def _v_dashed(cr, x: float, y0: float, y1: float, color_hex: str, alpha: float = 0.42) -> None:
    cr.save()
    cr.set_source_rgba(*_rgba(color_hex, alpha))
    cr.set_line_width(1.0)
    cr.set_dash([2.5, 3.5])
    cr.move_to(round(x) + 0.5, y0)
    cr.line_to(round(x) + 0.5, y1)
    cr.stroke()
    cr.restore()


class CalendarHeroWidget(Gtk.Box):
    """Adaptive Cairo canvas: interactive onboarding tiles when empty, live 3-zone telemetry when active."""

    def __init__(
        self,
        *,
        initialized: bool,
        auth_pending: bool,
        horizon: dict,
        stats: dict,
        cc_panel=None,
        inset_x: float = 16.0,
    ):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self._init = bool(initialized)
        self._auth_pending = bool(auth_pending)
        self._hz = horizon or {}
        self._stats = stats or {}
        self._cc_panel = cc_panel
        self._inset_x = max(8.0, float(inset_x))
        self._hits: list[tuple[float, float, float, float, str]] = []
        self._hover_uri: str = ""
        self._height = 224 if self._init else 208

        self._da = Gtk.DrawingArea()
        self._da.set_size_request(420, self._height)
        self._da.set_hexpand(True)
        self._da.set_draw_func(self._on_draw)
        self.append(self._da)

        click = Gtk.GestureClick.new()
        click.set_button(1)
        click.connect("pressed", self._on_press)
        self._da.add_controller(click)

        motion = Gtk.EventControllerMotion.new()
        motion.connect("motion", self._on_motion)
        motion.connect("leave", self._on_leave)
        self._da.add_controller(motion)

    def _hit(self, x: float, y: float) -> str:
        for rx, ry, rw, rh, uri in self._hits:
            if rx <= x <= rx + rw and ry <= y <= ry + rh:
                return uri
        return ""

    def _on_motion(self, _ctrl, x: float, y: float) -> None:
        u = self._hit(x, y)
        if u != self._hover_uri:
            self._hover_uri = u
            self._da.queue_draw()
        self.set_cursor_from_name("pointer" if u else "default")

    def _on_leave(self, _ctrl) -> None:
        if self._hover_uri:
            self._hover_uri = ""
            self._da.queue_draw()
        self.set_cursor(None)

    def _on_press(self, gesture, _n_press: int, x: float, y: float) -> None:
        u = self._hit(x, y)
        if u and self._cc_panel is not None:
            from panels.cc_engine_calendar import handle_cc_calendar_link
            if handle_cc_calendar_link(self._cc_panel, u):
                gesture.set_state(Gtk.EventSequenceState.CLAIMED)

    def _on_draw(self, _da, cr, width: int, height: int) -> None:
        self._hits.clear()
        if width < 160 or height < 80:
            return
        pal = get_semantic_palette()
        fam = str(THEME.get("font", {}).get("family") or "monospace")
        bg_hex = str(THEME.get("colors", {}).get("bg_card") or "#0b0f14")

        x0 = self._inset_x
        y0 = 2.0
        fw = max(240.0, float(width) - 2.0 * self._inset_x)
        fh = float(height) - 6.0
        foot_h = 28.0
        y_foot = y0 + fh - foot_h

        # Outer hairline sub-frame matching Storage Topology / GPU Telemetry
        _rrect(cr, x0, y0, fw, fh, 7.0)
        cr.set_source_rgba(*_rgba(bg_hex, 0.55))
        cr.fill_preserve()
        cr.set_source_rgba(*_rgba(pal["structure"], 0.72))
        cr.set_line_width(1.0)
        cr.stroke()

        # Subtle inner bottom status bar hairline
        cr.set_source_rgba(*_rgba(pal["structure"], 0.45))
        cr.set_line_width(1.0)
        cr.move_to(x0 + 1.0, round(y_foot) + 0.5)
        cr.line_to(x0 + fw - 1.0, round(y_foot) + 0.5)
        cr.stroke()

        pad_x = 14.0
        cy = y0 + 11.0
        ch = (y_foot - cy) - 10.0

        # Shared Left Zone: 01 // TODAY (Date sheet tile + live mini-month matrix)
        left_w = min(198.0, max(158.0, fw * (0.225 if self._init else 0.245)))
        self._draw_today_zone(cr, fam, pal, x0 + pad_x, cy, left_w - pad_x, ch)

        div1_x = x0 + left_w + 10.0
        _v_dashed(cr, div1_x, y0 + 10.0, y_foot - 8.0, pal["structure"], 0.45)

        rx = div1_x + 14.0
        rw = (x0 + fw - pad_x) - rx
        if not self._init:
            self._draw_onboarding_tiles(cr, fam, pal, rx, cy, rw, ch)
            self._draw_onboarding_footer(cr, fam, pal, x0 + pad_x, y_foot, fw - 2.0 * pad_x, foot_h)
        else:
            mid_w = max(210.0, rw * 0.54)
            self._draw_workload_chart(cr, fam, pal, rx, cy, mid_w - 10.0, ch)
            div2_x = rx + mid_w
            _v_dashed(cr, div2_x, y0 + 10.0, y_foot - 8.0, pal["structure"], 0.45)
            ux = div2_x + 14.0
            uw = (x0 + fw - pad_x) - ux
            self._draw_upcoming_timeline(cr, fam, pal, ux, cy, uw, ch)
            self._draw_active_footer(cr, fam, pal, x0 + pad_x, y_foot, fw - 2.0 * pad_x, foot_h)

    def _draw_today_zone(self, cr, fam: str, pal: dict, x: float, y: float, w: float, h: float) -> None:
        today = datetime.date.today()
        months_s = get_months_short()
        days_s = get_days_short()
        wk_num = today.isocalendar()[1]

        _draw_text(cr, f"01 // {t('cc_calendar.hero_today').upper()}", x, y, _font(fam, 7.6, True), pal["intent"], 0.95, w)

        # Precision calendar page tile
        ty = y + 18.0
        th = 66.0
        _rrect(cr, x, ty, w, th, 6.0)
        cr.set_source_rgba(*_rgba(pal["intent"], 0.06))
        cr.fill_preserve()
        cr.set_source_rgba(*_rgba(pal["intent"], 0.42))
        cr.set_line_width(1.0)
        cr.stroke()

        # Top month banner inside date tile
        hdr_h = 18.0
        cr.save()
        _rrect(cr, x, ty, w, th, 6.0)
        cr.clip()
        cr.set_source_rgba(*_rgba(pal["intent"], 0.18))
        cr.rectangle(x, ty, w, hdr_h)
        cr.fill()
        cr.restore()

        # Binding rings left/right
        for px in (x + 14.0, x + w - 14.0):
            cr.arc(px, ty + hdr_h / 2.0, 2.2, 0.0, math.tau)
            cr.set_source_rgba(*_rgba(pal["intent"], 0.85))
            cr.fill()

        mon_lbl = f"{months_s[today.month].upper()} {today.year}"
        _draw_text(cr, mon_lbl, x, ty + 2.5, _font(fam, 7.4, True), pal["intent"], 1.0, w, Pango.Alignment.CENTER)

        # Big bold day number + stacked weekday/week/count
        day_str = f"{today.day:02d}"
        dw, _ = _draw_text(cr, day_str, x + 12.0, ty + 21.0, _font(fam, 22.5, True), pal["focus"], 1.0)
        sx = x + 12.0 + dw + 10.0
        sw = max(36.0, (x + w - 8.0) - sx)
        wd_lbl = f"{days_s[today.weekday()].upper()} · W{wk_num:02d}"
        _draw_text(cr, wd_lbl, sx, ty + 25.0, _font(fam, 8.0, True), pal["attention"], 0.96, sw)
        if self._init:
            td_cnt = int(self._hz.get("today_count", 0) or 0)
            sub_lbl = t("cc_calendar.hero_today_n", p0=td_cnt) if td_cnt > 0 else t("cc_calendar.day_free")
            sub_col = pal["vitality"] if td_cnt > 0 else pal["schema"]
        else:
            sub_lbl = t("cc_calendar.hero_ready")
            sub_col = pal["schema"]
        _draw_text(cr, sub_lbl, sx, ty + 40.0, _font(fam, 7.2, False), sub_col, 0.92, sw)

        # Live mini-month dot matrix
        my = ty + th + 10.0
        mh = max(44.0, (y + h) - my)
        mat = calendar.monthcalendar(today.year, today.month)
        col_w = w / 7.0
        for i in range(7):
            ch_lbl = days_s[i][:1].upper()
            _draw_text(cr, ch_lbl, x + i * col_w, my, _font(fam, 6.4, True), pal["schema"], 0.72, col_w, Pango.Alignment.CENTER)

        gy = my + 12.0
        nrows = max(5, len(mat))
        row_h = min(12.5, max(8.0, (mh - 12.0) / float(nrows)))
        dots = self._hz.get("month_dots") or {}
        pip_w = min(13.0, col_w - 6.0)
        pip_h = min(6.2, row_h - 3.2)

        for r_idx, week in enumerate(mat):
            py = gy + r_idx * row_h + (row_h - pip_h) / 2.0
            for c_idx, d_num in enumerate(week):
                if d_num == 0:
                    continue
                px = x + c_idx * col_w + (col_w - pip_w) / 2.0
                ev_cols = dots.get(d_num) or []
                is_td = d_num == today.day
                if is_td:
                    _rrect(cr, px - 1.5, py - 1.2, pip_w + 3.0, pip_h + 2.4, 2.5)
                    cr.set_source_rgba(*_rgba(pal["attention"], 0.92))
                    cr.fill()
                elif ev_cols and self._init:
                    n_c = min(2, len(ev_cols))
                    seg_w = (pip_w - (1.0 if n_c == 2 else 0.0)) / float(n_c)
                    for si in range(n_c):
                        _rrect(cr, px + si * (seg_w + 1.0), py, seg_w, pip_h, 1.8)
                        cr.set_source_rgba(*_rgba(ev_cols[si], 0.92))
                        cr.fill()
                else:
                    _rrect(cr, px + 1.5, py + 1.0, max(3.0, pip_w - 3.0), max(2.5, pip_h - 2.0), 1.4)
                    cr.set_source_rgba(*_rgba(pal["structure"], 0.44))
                    cr.fill()

    def _draw_onboarding_tiles(self, cr, fam: str, pal: dict, x: float, y: float, w: float, h: float) -> None:
        gap = 14.0
        cw = max(140.0, (w - gap) / 2.0)

        g_uri = "cc_cal:gcal_cancel_auth" if self._auth_pending else "cc_cal:gcal_connect"
        self._draw_choice_tile(
            cr,
            fam,
            pal,
            x,
            y,
            cw,
            h,
            sec_hdr=f"02 // {t('cc_calendar.hero_sec_cloud').upper()}",
            accent=_GOOGLE_HEX if not self._auth_pending else pal["attention"],
            icon="\uf1a0",
            title="Google Calendar",
            tag=t("cc_calendar.gcal_authorizing") if self._auth_pending else t("cc_calendar.hero_tag_oauth"),
            bullets=[
                t("cc_calendar.hero_g_b1"),
                t("cc_calendar.hero_g_b2"),
                t("cc_calendar.hero_g_b3"),
            ],
            cta=f"\u25b8 {t('common.cancel')}" if self._auth_pending else f"\u25b8 {t('cc_calendar.gcal_connect_btn')}",
            cta_col=pal["interrupt"] if self._auth_pending else pal["vitality"],
            uri=g_uri,
        )

        self._draw_choice_tile(
            cr,
            fam,
            pal,
            x + cw + gap,
            y,
            cw,
            h,
            sec_hdr=f"03 // {t('cc_calendar.hero_sec_local').upper()}",
            accent=_LOCAL_HEX,
            icon="\uf1c0",
            title=t("cc_calendar.src_local_pill"),
            tag=t("cc_calendar.hero_tag_offline"),
            bullets=[
                t("cc_calendar.hero_l_b1"),
                t("cc_calendar.hero_l_b2"),
                t("cc_calendar.hero_l_b3"),
            ],
            cta=f"\u25b8 {t('cc_calendar.hero_enable_local')}",
            cta_col=pal["attention"],
            uri="cc_cal:toggle_local",
        )

    def _draw_choice_tile(
        self,
        cr,
        fam: str,
        pal: dict,
        x: float,
        y: float,
        w: float,
        h: float,
        *,
        sec_hdr: str,
        accent: str,
        icon: str,
        title: str,
        tag: str,
        bullets: list[str],
        cta: str,
        cta_col: str,
        uri: str,
    ) -> None:
        _draw_text(cr, sec_hdr, x, y, _font(fam, 7.6, True), accent, 0.95, w)
        ty = y + 18.0
        th = max(90.0, h - 18.0)
        hovered = self._hover_uri == uri
        self._hits.append((x, ty, w, th, uri))

        _rrect(cr, x, ty, w, th, 7.0)
        cr.set_source_rgba(*_rgba(accent, 0.13 if hovered else 0.055))
        cr.fill_preserve()
        cr.set_source_rgba(*_rgba(accent, 0.92 if hovered else 0.42))
        cr.set_line_width(1.35 if hovered else 1.0)
        cr.stroke()

        # Icon medallion
        bx, by, bs = x + 13.0, ty + 12.0, 32.0
        _rrect(cr, bx, by, bs, bs, 6.0)
        cr.set_source_rgba(*_rgba(accent, 0.22 if hovered else 0.14))
        cr.fill_preserve()
        cr.set_source_rgba(*_rgba(accent, 0.65))
        cr.set_line_width(1.0)
        cr.stroke()
        _draw_icon_centered(cr, icon, bx + bs / 2.0, by + bs / 2.0, _font(fam, 13.5, False), accent, 1.0)

        tx = bx + bs + 11.0
        tw = max(40.0, (x + w - 12.0) - tx)
        _draw_text(cr, title, tx, by + 1.0, _font(fam, 10.2, True), pal["focus"], 1.0, tw)
        _draw_text(cr, tag, tx, by + 17.5, _font(fam, 6.9, True), accent, 0.88, tw)

        # Inner divider
        ly = by + bs + 10.0
        cr.set_source_rgba(*_rgba(pal["structure"], 0.40))
        cr.set_line_width(1.0)
        cr.move_to(x + 12.0, round(ly) + 0.5)
        cr.line_to(x + w - 12.0, round(ly) + 0.5)
        cr.stroke()

        # 3 crisp bullets
        cur_y = ly + 9.0
        bw = max(40.0, w - 38.0)
        for bl in bullets[:3]:
            _draw_text(cr, "\u2713", x + 14.0, cur_y, _font(fam, 7.6, True), accent, 0.90)
            _draw_text(cr, bl, x + 28.0, cur_y, _font(fam, 7.6, False), pal["schema"], 0.96, bw)
            cur_y += 16.5

        # Bottom CTA pill line
        _draw_text(
            cr,
            cta,
            x + 12.0,
            ty + th - 21.0,
            _font(fam, 7.8, True),
            cta_col,
            1.0 if hovered else 0.90,
            w - 24.0,
            Pango.Alignment.RIGHT,
        )

    def _draw_workload_chart(self, cr, fam: str, pal: dict, x: float, y: float, w: float, h: float) -> None:
        wk_c = int(self._hz.get("week_count", 0) or 0)
        mo_c = int(self._hz.get("month_count", 0) or 0)
        _draw_text(cr, f"02 // {t('cc_calendar.horizon_7d_hdr').upper()}", x, y, _font(fam, 7.6, True), pal["vitality"], 0.95, w * 0.68)
        sum_s = t("cc_calendar.horizon_summary", p0=wk_c, p1=mo_c)
        _draw_text(cr, sum_s, x, y + 0.5, _font(fam, 7.2, False), pal["schema"], 0.88, w, Pango.Alignment.RIGHT)

        days = list(self._hz.get("horizon_days") or [])
        if not days:
            return

        gutter_w = 24.0
        px = x + gutter_w
        pw = max(120.0, w - gutter_w - 2.0)
        top_y = y + 31.0
        bot_y = y + h - 25.0
        plot_h = max(48.0, bot_y - top_y)

        max_booked_h = max((float(d.get("booked_mins", 0) or 0) / 60.0 for d in days), default=0.0)
        scale_h = max(4.0, min(12.0, float(math.ceil(max(0.1, max_booked_h) / 2.0) * 2)))
        if max_booked_h > scale_h:
            scale_h = float(math.ceil(max_booked_h))

        # Horizontal guidelines (max, mid, 0)
        for frac, hval in ((0.0, scale_h), (0.5, scale_h / 2.0), (1.0, 0.0)):
            gy = round(top_y + frac * plot_h) + 0.5
            cr.save()
            cr.set_source_rgba(*_rgba(pal["structure"], 0.52 if frac == 1.0 else 0.28))
            cr.set_line_width(1.0)
            if frac < 1.0:
                cr.set_dash([2.0, 4.0])
            cr.move_to(px, gy)
            cr.line_to(px + pw, gy)
            cr.stroke()
            cr.restore()
            lbl_g = f"{int(hval)}h" if float(hval).is_integer() else f"{hval:.1f}h"
            _draw_text(cr, lbl_g, x, gy - 5.5, _font(fam, 6.4, False), pal["schema"], 0.65, gutter_w - 4.0, Pango.Alignment.RIGHT)

        n = len(days)
        slot_w = pw / float(n)
        bar_w = min(32.0, max(14.0, slot_w - 14.0))
        days_s = get_days_short()

        for i, hd in enumerate(days):
            bx = px + i * slot_w + (slot_w - bar_w) / 2.0
            is_td = bool(hd.get("is_today"))
            booked_m = int(hd.get("booked_mins", 0) or 0)
            segs = list(hd.get("segments") or [])

            # Faint architectural slot capsule
            _rrect(cr, bx, top_y, bar_w, plot_h, 4.0)
            cr.set_source_rgba(*_rgba(pal["structure"], 0.14 if is_td else 0.08))
            cr.fill_preserve()
            cr.set_source_rgba(*_rgba(pal["attention"] if is_td else pal["structure"], 0.28 if is_td else 0.18))
            cr.set_line_width(0.8)
            cr.stroke()

            if booked_m > 0 and segs:
                tot_h = max(7.0, min(plot_h, (booked_m / 60.0 / scale_h) * plot_h))
                cur_bot = bot_y
                cr.save()
                _rrect(cr, bx, bot_y - tot_h, bar_w, tot_h, 4.0)
                cr.clip()
                seg_sum = sum(m for _c, m in segs) or 1
                gap_s = 1.5 if len(segs) > 1 else 0.0
                usable_h = max(4.0, tot_h - gap_s * (len(segs) - 1))
                for si, (col_hex, s_min) in enumerate(segs):
                    sh = (float(s_min) / float(seg_sum)) * usable_h
                    sy = (bot_y - tot_h) if si == len(segs) - 1 else (cur_bot - sh)
                    rh = cur_bot - sy
                    cr.set_source_rgba(*_rgba(col_hex, 0.88))
                    cr.rectangle(bx, sy, bar_w, rh)
                    cr.fill()
                    cur_bot = sy - gap_s
                # Crisp top specular accent line
                cr.set_source_rgba(*_rgba("#ffffff", 0.30))
                cr.rectangle(bx, bot_y - tot_h, bar_w, 1.5)
                cr.fill()
                cr.restore()

                # Subtle neutral outer hairline so each stacked color stays pure
                _rrect(cr, bx, bot_y - tot_h, bar_w, tot_h, 4.0)
                cr.set_source_rgba(*_rgba(pal["focus"] if is_td else pal["structure"], 0.45 if is_td else 0.50))
                cr.set_line_width(0.8)
                cr.stroke()

                hrs_lbl = f"{booked_m / 60.0:.1f}h"
                _draw_text(
                    cr,
                    hrs_lbl,
                    px + i * slot_w,
                    max(y + 16.0, bot_y - tot_h - 13.5),
                    _font(fam, 6.7, is_td),
                    pal["attention"] if is_td else pal["focus_val"],
                    0.96,
                    slot_w,
                    Pango.Alignment.CENTER,
                )

            # Bottom x-axis label: weekday + day number
            try:
                dt = datetime.date.fromisoformat(str(hd["date_iso"]))
                wd = days_s[dt.weekday()][:3]
                dd = f"{dt.day:02d}"
            except Exception:
                wd, dd = str(hd.get("date_iso", ""))[-2:], ""
            lbl_col = pal["attention"] if is_td else (pal["focus"] if booked_m > 0 else pal["schema"])
            _draw_text(cr, wd, px + i * slot_w, bot_y + 4.0, _font(fam, 6.8, is_td), lbl_col, 0.95 if is_td else 0.82, slot_w, Pango.Alignment.CENTER)
            _draw_text(cr, dd, px + i * slot_w, bot_y + 13.5, _font(fam, 6.6, is_td), lbl_col, 0.95 if is_td else 0.66, slot_w, Pango.Alignment.CENTER)
            if is_td:
                uw_pip = min(18.0, bar_w * 0.7)
                _rrect(cr, bx + (bar_w - uw_pip) / 2.0, bot_y + 23.0, uw_pip, 2.0, 1.0)
                cr.set_source_rgba(*_rgba(pal["attention"], 0.95))
                cr.fill()

    def _draw_upcoming_timeline(self, cr, fam: str, pal: dict, x: float, y: float, w: float, h: float) -> None:
        up = list(self._hz.get("upcoming_list") or [])
        _draw_text(cr, f"03 // {t('cc_calendar.upcoming_hdr').upper()}", x, y, _font(fam, 7.6, True), pal["attention"], 0.95, w - 28.0)
        _draw_text(cr, f"({len(up)})", x, y + 0.5, _font(fam, 7.2, False), pal["schema"], 0.85, w, Pango.Alignment.RIGHT)

        top_y = y + 20.0
        avail_h = max(40.0, h - 20.0)
        if not up:
            by = top_y + (avail_h - 46.0) / 2.0
            _rrect(cr, x + 4.0, by, max(60.0, w - 8.0), 46.0, 6.0)
            cr.set_source_rgba(*_rgba(pal["structure"], 0.12))
            cr.fill_preserve()
            cr.set_source_rgba(*_rgba(pal["structure"], 0.35))
            cr.set_line_width(1.0)
            cr.stroke()
            _draw_text(cr, f"\u2713  {t('cc_calendar.hero_clear_title')}", x + 8.0, by + 9.0, _font(fam, 8.2, True), pal["vitality"], 0.90, w - 16.0, Pango.Alignment.CENTER)
            _draw_text(cr, t("cc_calendar.no_upcoming_events"), x + 8.0, by + 25.0, _font(fam, 6.9, False), pal["schema"], 0.78, w - 16.0, Pango.Alignment.CENTER)
            return

        shown = up[:5]
        row_h = min(30.0, avail_h / float(max(1, len(shown))))
        spine_x = x + 7.0
        today_iso = datetime.date.today().isoformat()

        if len(shown) > 1:
            cr.set_source_rgba(*_rgba(pal["structure"], 0.45))
            cr.set_line_width(1.2)
            cr.move_to(spine_x, top_y + 10.0)
            cr.line_to(spine_x, top_y + (len(shown) - 1) * row_h + 10.0)
            cr.stroke()

        for idx, ev in enumerate(shown):
            ry = top_y + idx * row_h
            col = str(ev.get("color") or _LOCAL_HEX)
            is_td = str(ev.get("date") or "") == today_iso
            # Halo around the immediate next event
            if idx == 0:
                cr.arc(spine_x, ry + 10.0, 6.2, 0.0, math.tau)
                cr.set_source_rgba(*_rgba(col, 0.24))
                cr.fill()
            cr.arc(spine_x, ry + 10.0, 3.4, 0.0, math.tau)
            cr.set_source_rgba(*_rgba(col, 0.98))
            cr.fill()

            tx = x + 19.0
            tw = max(40.0, w - 20.0)
            dt_s = format_date_it(str(ev.get("date") or ""))
            tm_s = ev["start_time"][:5] if ev.get("start_time") else t("calendar.all_day_short")
            src_s = str(ev.get("source_name") or t("cc_calendar.local_label"))[:11]
            src_w = min(74.0, max(40.0, len(src_s) * 5.6 + 6.0))
            _draw_text(cr, f"{dt_s} · {tm_s}", tx, ry + 1.0, _font(fam, 6.9, is_td), pal["attention"] if is_td else pal["vitality"], 0.94, tw - src_w)
            _draw_text(cr, src_s, tx + tw - src_w, ry + 1.2, _font(fam, 6.5, False), pal["schema"], 0.72, src_w, Pango.Alignment.RIGHT)

            tit = str(ev.get("title") or "")
            if ev.get("pending"):
                _draw_text(cr, "\u21bb", tx + tw - 12.0, ry + 12.0, _font(fam, 7.8, True), pal["attention"], 0.95, 12.0, Pango.Alignment.RIGHT)
                _draw_text(cr, tit, tx, ry + 12.0, _font(fam, 7.9, idx == 0), pal["focus"], 0.96, tw - 14.0)
            else:
                _draw_text(cr, tit, tx, ry + 12.0, _font(fam, 7.9, idx == 0), pal["focus"], 0.96, tw)

    def _draw_onboarding_footer(self, cr, fam: str, pal: dict, x: float, y: float, w: float, h: float) -> None:
        ty = y + (h - 12.0) / 2.0
        _draw_text(cr, t("cc_calendar.hero_onboard_foot_l"), x, ty, _font(fam, 7.2, False), pal["schema"], 0.85, w * 0.66)
        _draw_text(cr, t("cc_calendar.hero_onboard_foot_r"), x, ty, _font(fam, 7.2, False), pal["vitality"], 0.82, w, Pango.Alignment.RIGHT)

    def _draw_active_footer(self, cr, fam: str, pal: dict, x: float, y: float, w: float, h: float) -> None:
        ty = y + (h - 12.0) / 2.0
        g_cnt = int(self._stats.get("google", 0) or 0)
        l_cnt = int(self._stats.get("local", 0) or 0)
        p_cnt = int(self._stats.get("pending", 0) or 0)
        kb = float(self._stats.get("size_kb", 0.0) or 0.0)
        right_parts = [f"Google {g_cnt}", f"{t('cc_calendar.local_label')} {l_cnt}", f"{kb:.1f} KB"]
        if p_cnt > 0:
            right_parts.append(f"\u21bb {p_cnt}")
        right_s = "  \u00b7  ".join(right_parts)
        rw_est = min(w * 0.48, len(right_s) * 6.0 + 16.0)
        _draw_text(
            cr,
            right_s,
            x + w - rw_est,
            ty,
            _font(fam, 7.2, p_cnt > 0),
            pal["attention"] if p_cnt > 0 else pal["schema"],
            0.92,
            rw_est,
            Pango.Alignment.RIGHT,
        )

        nxt = self._hz.get("next_event")
        lw = max(80.0, w - rw_est - 16.0)
        if nxt:
            col = str(nxt.get("color") or _LOCAL_HEX)
            _rrect(cr, x, ty + 2.5, 7.0, 7.0, 1.5)
            cr.set_source_rgba(*_rgba(col, 0.95))
            cr.fill()
            dt_s = format_date_it(str(nxt.get("date") or ""))
            tm_s = nxt["start_time"][:5] if nxt.get("start_time") else t("calendar.all_day_short")
            lead = f"{t('cc_calendar.next_appointment')}: {dt_s} · {tm_s}  "
            lead_w, _ = _draw_text(cr, lead, x + 12.0, ty, _font(fam, 7.2, True), pal["vitality"], 0.94, lw)
            if lw - lead_w - 14.0 > 24.0:
                _draw_text(cr, str(nxt.get("title") or ""), x + 12.0 + lead_w, ty, _font(fam, 7.2, False), pal["focus"], 0.96, lw - lead_w - 14.0)
        else:
            _draw_text(cr, t("cc_calendar.hero_active_foot_empty"), x, ty, _font(fam, 7.2, False), pal["schema"], 0.78, lw)
