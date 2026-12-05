#!/usr/bin/env python3
"""NC-UI Control Center — Personalizations -> AI Interface (`cc_personalization_ai.py`)."""

from __future__ import annotations

import math
from typing import Any

import cairo
import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Pango", "1.0")
gi.require_version("PangoCairo", "1.0")
from gi.repository import Gtk, Pango, PangoCairo  # noqa: E402

from core.ai_config import (  # noqa: E402
    BAR_GLOW_MODES,
    BAR_ICON_MAP,
    COLUMN_SIDES,
    THINKING_VIS_MODES,
    TMUX_ANCHORS,
    TMUX_LAYOUTS,
    TMUX_MODES,
    WINDOW_MODES,
    load_ai_cfg,
)
from core.config import THEME, get_surface_bg_rgb  # noqa: E402
from core.i18n import t  # noqa: E402
from ui.canvas import Canvas  # noqa: E402
from ui.kit import (  # noqa: E402
    ActionBtn,
    Box,
    SelectPill,
    Slider,
    Txt,
    feedback_cards,
    get_semantic_palette,
    sync_boxes_width,
)
from ui.widgets import AsciiCard  # noqa: E402


def _hex_rgb(hx: str, fallback: tuple[float, float, float] = (0.35, 0.4, 0.48)) -> tuple[float, float, float]:
    s = str(hx or "").strip().lstrip("#")
    if len(s) >= 6:
        try:
            return int(s[0:2], 16) / 255.0, int(s[2:4], 16) / 255.0, int(s[4:6], 16) / 255.0
        except ValueError:
            pass
    return fallback


class AiLayoutPreviewWidget(Gtk.DrawingArea):
    """Live Cairo 16:9 desktop wireframe previewing Chat Window and Tmux Wing/Drawer placement."""

    def __init__(self, cfg: dict[str, Any], inset_x: float = 16.0) -> None:
        super().__init__()
        self._cfg = cfg
        self._inset_x = max(8.0, float(inset_x))
        self.set_size_request(360, 146)
        self.set_hexpand(True)
        self.connect("draw", self._on_draw)

    @staticmethod
    def _round_rect(cr: cairo.Context, x: float, y: float, w: float, h: float, r: float) -> None:
        r = max(0.0, min(r, w * 0.5, h * 0.5))
        cr.new_sub_path()
        if r <= 0.2:
            cr.rectangle(x, y, w, h)
            return
        cr.arc(x + w - r, y + r, r, -math.pi / 2.0, 0.0)
        cr.arc(x + w - r, y + h - r, r, 0.0, math.pi / 2.0)
        cr.arc(x + r, y + h - r, r, math.pi / 2.0, math.pi)
        cr.arc(x + r, y + r, r, math.pi, 3.0 * math.pi / 2.0)
        cr.close_path()

    @staticmethod
    def _draw_label(
        cr: cairo.Context,
        text: str,
        x: float,
        y: float,
        w: float,
        h: float,
        fdesc: Pango.FontDescription,
        rgb: tuple[float, float, float],
        alpha: float = 1.0,
    ) -> None:
        lay = PangoCairo.create_layout(cr)
        lay.set_font_description(fdesc)
        lay.set_text(text, -1)
        lay.set_width(int(max(10.0, w - 6.0) * Pango.SCALE))
        lay.set_ellipsize(Pango.EllipsizeMode.END)
        lay.set_alignment(Pango.Alignment.CENTER)
        _ink, log = lay.get_extents()
        tw = max(0.0, log.width / Pango.SCALE)
        th = max(0.0, log.height / Pango.SCALE)
        cr.save()
        cr.set_source_rgba(rgb[0], rgb[1], rgb[2], alpha)
        cr.move_to(x + max(3.0, (w - max(tw, w - 6.0)) * 0.5), y + max(1.0, (h - th) * 0.5))
        PangoCairo.show_layout(cr, lay)
        cr.restore()

    def _on_draw(self, _w: Gtk.Widget, cr: cairo.Context) -> bool:
        aw = float(self.get_allocated_width())
        ah = float(self.get_allocated_height())
        if aw < 80 or ah < 60:
            return False

        pal = get_semantic_palette()
        c_str = _hex_rgb(pal["structure"])
        c_sch = _hex_rgb(pal["schema"])
        c_foc = _hex_rgb(pal["focus"])
        c_fvl = _hex_rgb(pal["focus_val"])
        c_int = _hex_rgb(pal["intent"])
        c_att = _hex_rgb(pal["attention"])
        sr, sg, sb = get_surface_bg_rgb()
        bg_rgb = (sr / 255.0, sg / 255.0, sb / 255.0)

        ff = str((THEME.get("typography") or {}).get("font_family") or "monospace")
        fd = Pango.FontDescription(f"{ff} 8")

        ui = self._cfg.get("ui") or {}
        td = self._cfg.get("tmux_drawer") or {}
        wm = str(ui.get("window_mode") or "column")
        side = str(ui.get("column_side") or "right")
        col_w_px = int(ui.get("column_width_px") or 540)
        pop_w_px = int(ui.get("popup_width_px") or 560)
        pop_h_px = int(ui.get("popup_height_px") or 680)
        t_mode = str(td.get("mode") or "lateral")
        t_anc = str(td.get("anchor") or "under_icon")
        t_w_px = int(td.get("width_px") or 660)
        t_h_pct = int(td.get("height_pct") or 55)

        pad_y = 6.0
        max_w = max(120.0, aw - 2.0 * self._inset_x)
        mon_h = max(72.0, ah - 2.0 * pad_y)
        mon_w = min(max_w * 0.56, mon_h * (16.0 / 9.0))
        mon_h = mon_w * (9.0 / 16.0)
        sx = self._inset_x
        sy = max(pad_y, (ah - mon_h) * 0.5)

        # 16:9 Screen frame
        cr.save()
        cr.set_source_rgba(bg_rgb[0], bg_rgb[1], bg_rgb[2], 0.85)
        self._round_rect(cr, sx, sy, mon_w, mon_h, 4.0)
        cr.fill()
        cr.set_source_rgba(c_str[0], c_str[1], c_str[2], 0.95)
        cr.set_line_width(1.0)
        self._round_rect(cr, sx + 0.5, sy + 0.5, mon_w - 1.0, mon_h - 1.0, 4.0)
        cr.stroke()

        # Top Waybar strip
        bar_h = 11.0
        bar_pad = 4.0
        bar_y = sy + bar_pad
        cr.set_source_rgba(c_str[0], c_str[1], c_str[2], 0.28)
        self._round_rect(cr, sx + bar_pad, bar_y, mon_w - 2.0 * bar_pad, bar_h, 2.5)
        cr.fill()

        # Active AI icon pill inside top bar (right-aligned)
        pill_w = 14.0
        pill_x = sx + mon_w - bar_pad - pill_w - 3.0
        cr.set_source_rgba(c_int[0], c_int[1], c_int[2], 0.85)
        self._round_rect(cr, pill_x, bar_y + 2.0, pill_w, bar_h - 4.0, 2.0)
        cr.fill()

        work_y = bar_y + bar_h + 3.0
        work_h = max(20.0, mon_h - (work_y - sy) - bar_pad)
        work_x = sx + bar_pad
        work_w = mon_w - 2.0 * bar_pad

        ref_w, ref_h = 1920.0, 1080.0
        gap = 3.0

        # Chat geometry inside desktop wireframe
        if wm == "column":
            cw = max(24.0, min(work_w * 0.58, (col_w_px / ref_w) * work_w))
            ch = work_h
            cy = work_y
            cx = work_x if side == "left" else (work_x + work_w - cw)
        else:
            cw = max(26.0, min(work_w * 0.72, (pop_w_px / ref_w) * work_w))
            ch = max(24.0, min(work_h * 0.94, (pop_h_px / ref_h) * work_h))
            cy = work_y
            cx = max(work_x, min(work_x + work_w - cw, (pill_x + pill_w * 0.5) - cw * 0.5))

        # Tmux drawer geometry
        if t_mode == "lateral" and wm == "column":
            tw = max(22.0, min(work_w - cw - gap - 6.0, (t_w_px / ref_w) * work_w))
            th = work_h
            ty = work_y
            tx = (cx + cw + gap) if side == "left" else (cx - gap - tw)
        else:
            tw = max(22.0, min(work_w * 0.78, (t_w_px / ref_w) * work_w))
            th = max(18.0, min(work_h * 0.92, work_h * (t_h_pct / 100.0)))
            if t_anc.startswith("bottom_"):
                ty = work_y + work_h - th
                tx = work_x if t_anc == "bottom_left" else (work_x + work_w - tw)
            elif t_anc == "top_left":
                ty = work_y
                tx = work_x
            elif t_anc == "top_center":
                ty = work_y
                tx = work_x + (work_w - tw) * 0.5
            elif t_anc == "top_right":
                ty = work_y
                tx = work_x + work_w - tw
            else:  # under_icon
                ty = work_y
                tx = max(work_x, min(work_x + work_w - tw, (pill_x + pill_w * 0.5) - tw * 0.5))

        # Draw Tmux box first (dashed amber accent so Chat stays primary focus)
        cr.save()
        cr.set_source_rgba(c_att[0], c_att[1], c_att[2], 0.10)
        self._round_rect(cr, tx, ty, tw, th, 2.5)
        cr.fill()
        cr.set_source_rgba(c_att[0], c_att[1], c_att[2], 0.78)
        cr.set_dash([3.0, 2.0])
        cr.set_line_width(1.0)
        self._round_rect(cr, tx + 0.5, ty + 0.5, tw - 1.0, th - 1.0, 2.5)
        cr.stroke()
        cr.restore()
        self._draw_label(cr, t("cc_ai.preview_tmux"), tx, ty, tw, th, fd, c_att, 0.95)

        # Draw Chat box (cyan intent fill + border)
        cr.set_source_rgba(c_int[0], c_int[1], c_int[2], 0.22)
        self._round_rect(cr, cx, cy, cw, ch, 2.5)
        cr.fill()
        cr.set_source_rgba(c_int[0], c_int[1], c_int[2], 0.95)
        cr.set_line_width(1.2)
        self._round_rect(cr, cx + 0.5, cy + 0.5, cw - 1.0, ch - 1.0, 2.5)
        cr.stroke()
        self._draw_label(cr, t("cc_ai.preview_chat"), cx, cy, cw, ch, fd, c_foc, 1.0)

        # Right-hand compact architectural legend next to wireframe
        lx = sx + mon_w + 18.0
        lw = max(60.0, sx + max_w - lx)
        fd_info = Pango.FontDescription(f"{ff} 9")
        chat_dim = f"{col_w_px}px ({t(f'cc_ai.side_{side}')})" if wm == "column" else f"{pop_w_px}x{pop_h_px}px"
        tmux_dim = f"{t_w_px}px" if (t_mode == "lateral" and wm == "column") else f"{t_w_px}px · {t_h_pct}%"
        bar_ic = str(ui.get("bar_icon") or "sparkles")
        rows_info = [
            (c_int, f"{t('cc_ai.preview_chat')}: {t(f'cc_ai.wmode_{wm}')} · {chat_dim}"),
            (c_att, f"{t('cc_ai.preview_tmux')}: {t(f'cc_ai.tmode_{t_mode}')} · {tmux_dim}"),
            (c_sch, f"{t('cc_ai.kv_bar_icon')}: {t(f'cc_ai.icon_{bar_ic}')}"),
        ]
        ry = sy + max(4.0, (mon_h - len(rows_info) * 24.0) * 0.5)
        for dot_rgb, line_txt in rows_info:
            cr.set_source_rgba(dot_rgb[0], dot_rgb[1], dot_rgb[2], 0.95)
            cr.arc(lx + 4.0, ry + 7.5, 3.0, 0.0, 2.0 * math.pi)
            cr.fill()
            lay = PangoCairo.create_layout(cr)
            lay.set_font_description(fd_info)
            lay.set_text(line_txt, -1)
            lay.set_width(int(max(20.0, lw - 14.0) * Pango.SCALE))
            lay.set_ellipsize(Pango.EllipsizeMode.END)
            cr.set_source_rgba(c_fvl[0], c_fvl[1], c_fvl[2], 0.95)
            cr.move_to(lx + 12.0, ry)
            PangoCairo.show_layout(cr, lay)
            ry += 24.0

        cr.restore()
        return False


def build_cards(cc_panel, canvas: Canvas) -> list:
    cards = feedback_cards("cc_ai", "cc_ai.status_title")
    cfg = load_ai_cfg()
    ui_cfg = cfg["ui"]
    td_cfg = cfg["tmux_drawer"]
    tools_cfg = cfg["tools"]

    wm = str(ui_cfg.get("window_mode") or "column")
    side = str(ui_cfg.get("column_side") or "right")
    col_w = int(ui_cfg.get("column_width_px") or 540)
    pop_w = int(ui_cfg.get("popup_width_px") or 560)
    pop_h = int(ui_cfg.get("popup_height_px") or 680)
    tvis = str(ui_cfg.get("thinking_visibility") or "collapsed")
    comp_h = int(ui_cfg.get("composer_max_height_px") or 220)

    # =========================================================================
    # CARD 1: Chat Window & Live Layout Preview
    # =========================================================================
    win_hdr = Box(
        t("cc_ai.box_window_geom"),
        icon="\uf086",
        actions=[
            ActionBtn(f"\uf086 {t('cc_ai.btn_open_chat')}", "cc_ai:open_chat", tone="apply"),
            ActionBtn(t("cc_ai.btn_jump_assistant"), "cc:section:windows:ai", tone="neutral"),
        ],
        highlighted=False,
        open_bottom=True,
    )
    win_hdr.add_row(" ")

    win_foot = Box("", highlighted=False, open_top=True)
    win_foot.add_row(" ")

    wm_pills = " ".join(
        SelectPill(t(f"cc_ai.wmode_{m}"), f"cc_ai:win_mode:{m}", selected=(wm == m))
        for m in WINDOW_MODES
    )
    win_foot.add_kv(t("cc_ai.kv_window_mode"), wm_pills, key_width=18)

    if wm == "column":
        side_pills = " ".join(
            SelectPill(t(f"cc_ai.side_{s}"), f"cc_ai:col_side:{s}", selected=(side == s))
            for s in COLUMN_SIDES
        )
        win_foot.add_kv(t("cc_ai.kv_side"), side_pills, key_width=18)
        win_foot.add_kv(
            t("cc_ai.kv_col_width"),
            Slider(col_w, "cc_ai:col_width", min_val=380, max_val=1100, step=20, width=36, show_pct=False),
            right_markup=Txt(f"{col_w} px", role="focus_val"),
            key_width=18,
        )
    else:
        win_foot.add_kv(
            t("cc_ai.kv_pop_width"),
            Slider(pop_w, "cc_ai:pop_width", min_val=420, max_val=900, step=20, width=36, show_pct=False),
            right_markup=Txt(f"{pop_w} px", role="focus_val"),
            key_width=18,
        )
        win_foot.add_kv(
            t("cc_ai.kv_pop_height"),
            Slider(pop_h, "cc_ai:pop_height", min_val=420, max_val=1100, step=20, width=36, show_pct=False),
            right_markup=Txt(f"{pop_h} px", role="focus_val"),
            key_width=18,
        )

    tvis_pills = " ".join(
        SelectPill(t(f"cc_ai.tvis_{tv}"), f"cc_ai:think_vis:{tv}", selected=(tvis == tv))
        for tv in THINKING_VIS_MODES
    )
    win_foot.add_kv(t("cc_ai.kv_reasoning_vis"), tvis_pills, key_width=18)
    win_foot.add_kv(
        t("cc_ai.kv_composer_max_h"),
        Slider(comp_h, "cc_ai:composer_max_h", min_val=80, max_val=420, step=20, width=36, show_pct=False),
        right_markup=Txt(f"{comp_h} px", role="focus_val"),
        key_width=18,
    )
    win_foot.add_row(" ")

    # =========================================================================
    # CARD 2: Retractable Tmux Wing & Drawer
    # =========================================================================
    drawer_box = Box(
        t("cc_ai.box_tmux_drawer"),
        icon="\uf120",
        actions=[ActionBtn(f"\uf120 {t('cc_ai.btn_toggle_tmux')}", "cc_ai:toggle_tmux", tone="neutral")],
        highlighted=False,
    )
    drawer_box.add_row(" ")

    tmode = str(td_cfg.get("mode") or "lateral")
    tmode_pills = " ".join(
        SelectPill(t(f"cc_ai.tmode_{tm}"), f"cc_ai:tmux_mode:{tm}", selected=(tmode == tm))
        for tm in TMUX_MODES
    )
    drawer_box.add_kv(t("cc_ai.kv_tmux_mode"), tmode_pills, key_width=18)

    if tmode == "bar":
        tanc = str(td_cfg.get("anchor") or "under_icon")
        anc_r1 = " ".join(
            SelectPill(t(f"cc_ai.anc_{a}"), f"cc_ai:tmux_anchor:{a}", selected=(tanc == a))
            for a in TMUX_ANCHORS[:3]
        )
        anc_r2 = " ".join(
            SelectPill(t(f"cc_ai.anc_{a}"), f"cc_ai:tmux_anchor:{a}", selected=(tanc == a))
            for a in TMUX_ANCHORS[3:]
        )
        drawer_box.add_kv(t("cc_ai.kv_tmux_anchor"), anc_r1, key_width=18)
        drawer_box.add_kv("", anc_r2, key_width=18)

    tlay = str(td_cfg.get("layout") or "split")
    ao = bool(td_cfg.get("auto_open_on_exec", True))
    lay_pills = " ".join(
        SelectPill(t(f"cc_ai.tlay_{ly}"), f"cc_ai:tmux_layout:{ly}", selected=(tlay == ly))
        for ly in TMUX_LAYOUTS
    )
    ao_pills = (
        f"{SelectPill(t('cc_ai.auto_open_on'), 'cc_ai:tmux_auto_open:1', selected=ao)} "
        f"{SelectPill(t('cc_ai.auto_open_off'), 'cc_ai:tmux_auto_open:0', selected=not ao)}"
    )
    drawer_box.add_kv(t("cc_ai.kv_tmux_layout"), lay_pills, right_markup=ao_pills, key_width=18)

    tw = int(td_cfg.get("width_px") or 660)
    th = int(td_cfg.get("height_pct") or 55)
    drawer_box.add_kv(
        t("cc_ai.kv_tmux_width"),
        Slider(tw, "cc_ai:tmux_width", min_val=360, max_val=1200, step=40, width=36, show_pct=False),
        right_markup=Txt(f"{tw} px", role="focus_val"),
        key_width=18,
    )
    drawer_box.add_kv(
        t("cc_ai.kv_tmux_height"),
        Slider(th, "cc_ai:tmux_height", min_val=30, max_val=95, step=5, width=36, show_pct=False),
        right_markup=Txt(f"{th}%", role="focus_val"),
        key_width=18,
    )

    fpt = round(float(td_cfg.get("font_size_pt") or 9.0), 1)
    font_pills = " ".join(
        SelectPill(f"{pt}pt", f"cc_ai:tmux_font:{pt}", selected=(abs(fpt - pt) < 0.25))
        for pt in (8, 9, 10, 11, 12)
    )
    drawer_box.add_kv(t("cc_ai.kv_tmux_font"), font_pills, key_width=18)
    drawer_box.add_row(" ")

    # =========================================================================
    # CARD 3: Status Bar Indicator & Dictation
    # =========================================================================
    bar_box = Box(
        t("cc_ai.box_bar_controls"),
        icon=BAR_ICON_MAP.get(str(ui_cfg.get("bar_icon") or "sparkles"), "\U000f0674"),
        actions=[ActionBtn(t("cc_ai.btn_bar_options"), "cc:section:bar:options", tone="neutral")],
        highlighted=False,
    )
    bar_box.add_row(" ")

    cur_ic = str(ui_cfg.get("bar_icon") or "sparkles")
    ic_pills = " ".join(
        SelectPill(f"{glyph} {t(f'cc_ai.icon_{ik}')}", f"cc_ai:bar_icon:{ik}", selected=(cur_ic == ik))
        for ik, glyph in BAR_ICON_MAP.items()
    )
    bar_box.add_kv(t("cc_ai.kv_bar_icon"), ic_pills, key_width=18)

    gs = str(ui_cfg.get("bar_glow") or "smart")
    glow_pills = " ".join(
        SelectPill(t(f"cc_ai.glow_{g}"), f"cc_ai:bar_glow:{g}", selected=(gs == g))
        for g in BAR_GLOW_MODES
    )
    bar_box.add_kv(t("cc_ai.kv_bar_glow"), glow_pills, key_width=18)

    voice_on = bool(tools_cfg.get("voice_enabled", True))
    bar_box.add_kv(
        t("cc_ai.kv_voice_mic"),
        f"{SelectPill(t('cc_ai.state_on'), 'cc_ai:voice_en:1', selected=voice_on)} "
        f"{SelectPill(t('cc_ai.state_off'), 'cc_ai:voice_en:0', selected=not voice_on)}",
        key_width=18,
    )
    bar_box.add_row(" ")

    # Synchronize exact box widths before wrapping preview widget inside Card 1
    sync_boxes_width([win_hdr, win_foot, drawer_box, bar_box], canvas, canvas.inner_cols)
    inset_px = max(14.0, float(canvas.char_w) * 2.0)
    preview_w = AiLayoutPreviewWidget(cfg, inset_x=inset_px)
    cards.append(AsciiCard(win_hdr, canvas, embedded_widget=preview_w, footer_box_model=win_foot))
    cards.extend([drawer_box, bar_box])
    return cards
