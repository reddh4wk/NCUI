#!/usr/bin/env python3
"""NC-UI Control Center — Personalization -> UI Typography, ASCII Widgets & Overlays (`cc_personalization_ui.py`)."""

import math
import os
import time
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Pango", "1.0")
from gi.repository import GLib, Gtk, Pango  # noqa: E402

from core.completion import catalog_mono_fonts, rank_candidates  # noqa: E402
from core.config import (  # noqa: E402
    BOX_STYLES,
    CONFIG,
    NOTIF_STYLES,
    QUICK_RUN_OPTS_SCHEMA,
    QUICK_RUN_STYLES,
    THEME,
    VOLUME_OVERDRIVE_STYLES,
    get_effective_ui_scale,
    get_hover_help_opacity_pct,
    get_hover_help_style,
    get_layout_margins,
    get_quick_run_opacity_pct,
    get_quick_run_opts,
    get_quick_run_radius_pct,
    get_row_gap,
    get_sys_notif_opacity_pct,
    get_sys_notif_style,
    get_toast_opacity_pct,
    get_toast_style,
    get_ui_scale_mode,
    get_volume_overdrive_style,
    hex_to_rgba_f,
)
from core.i18n import t  # noqa: E402
from core.state import STATE  # noqa: E402
from ui.canvas import (  # noqa: E402
    Canvas,
    draw_qr_text_cy,
    draw_quick_run_prompt,
    quick_run_font_desc,
    rounded_rect_path,
    set_widget_cursor,
)
from ui.kit import (  # noqa: E402
    ActionBtn,
    Box,
    FoldToggle,
    InlineField,
    SelectPill,
    Slider,
    Txt,
    get_active_inline_entry,
    get_semantic_palette,
)
from ui.widgets import AsciiCard  # noqa: E402
from panels.cc_engine_personalization import (
    _COLLAPSE_PRESETS,
    _KV_SEP_PRESETS,
    _PILL_DOT_PRESETS,
    _SEARCH_BOX_PRESETS,
    _SLIDER_BRK_PRESETS,
    _SLIDER_GLYPH_PRESETS,
    _TAB_CAP_PRESETS,
    _TABLE_RULE_PRESETS,
    _TITLE_BRK_PRESETS,
    _feedback_cards,
)


_QR_PREVIEW_SAMPLES: tuple[tuple[str, str, str], ...] = (
    ("", "cli", ""),
    ("antigravity-ide", "gui", " --new-window"),
    ("btop", "tui", ""),
    ("uname -a", "cli", ""),
)


class _QuickRunPreviewWidget(Gtk.DrawingArea):
    """Live Cairo Quick Run preview embedded inside Control Center -> UI & Widgets."""

    def __init__(self, canvas: Canvas):
        super().__init__()
        self.canvas = canvas
        self._t0 = time.monotonic()
        self._timer_id: int | None = None
        self.set_size_request(min(320, max(200, int(canvas.total_px))), 112)
        self.set_hexpand(False)
        self.set_vexpand(False)
        self.set_draw_func(self._on_draw)

        click = Gtk.GestureClick.new()
        click.set_button(1)
        click.connect("pressed", self._on_press)
        self.add_controller(click)

        mot = Gtk.EventControllerMotion.new()
        mot.connect("enter", lambda *_a: set_widget_cursor(self, "pointer"))
        mot.connect("leave", lambda *_a: set_widget_cursor(self, None))
        self.add_controller(mot)

        self.connect("map", self._start_timer)
        self.connect("unmap", self._stop_timer)
        self.connect("destroy", self._stop_timer)

    def sync_from(self, other: "_QuickRunPreviewWidget") -> None:
        self.canvas = other.canvas
        self.queue_draw()

    def _on_press(self, *_args) -> None:
        cur = int(STATE.get("personalization", "qr_preview_sample", 0) or 0)
        STATE.set("personalization", "qr_preview_sample", (cur + 1) % len(_QR_PREVIEW_SAMPLES), immediate=False)
        self.queue_draw()

    def _start_timer(self, *_args) -> None:
        if self._timer_id is not None or os.environ.get("NC_UI_OFFSCREEN") == "1":
            return

        def _tick() -> bool:
            if get_quick_run_opts().get("cursor_anim") != "solid":
                self.queue_draw()
            return True

        self._timer_id = GLib.timeout_add(33, _tick)

    def _stop_timer(self, *_args) -> None:
        if self._timer_id is not None:
            try:
                GLib.source_remove(self._timer_id)
            except Exception:
                pass
            self._timer_id = None

    def _preview_cursor_alpha(self, anim: str) -> float:
        if os.environ.get("NC_UI_OFFSCREEN") == "1" or anim == "solid":
            return 1.0
        elapsed = time.monotonic() - self._t0
        if anim == "blink":
            return 1.0 if int(elapsed / 0.53) % 2 == 0 else 0.0
        wave = 0.5 + 0.5 * math.cos(elapsed * math.tau / 1.06)
        return 0.24 + 0.76 * wave

    def _on_draw(self, area, cr, width: int, height: int) -> None:
        w, h = float(width), float(height)
        if w < 180.0 or h < 70.0:
            return
        pal = get_semantic_palette()
        cw = float(self.canvas.char_w)
        inset_x = max(14.0, round(cw * 2.0))
        px0 = inset_x + 0.5
        pw = max(120.0, math.floor(w - 2.0 * inset_x))
        py0 = 6.5
        ph = max(72.0, math.floor(h - 14.0))

        # Dark backdrop stage so both Transparent and Glass Capsule read cleanly
        rounded_rect_path(cr, px0, py0, pw, ph, 6.0, outer=True)
        cr.set_source_rgba(*hex_to_rgba_f("#030605", 0.92))
        cr.fill()

        cr.save()
        rounded_rect_path(cr, px0, py0, pw, ph, 6.0, outer=True)
        cr.clip()
        cr.set_source_rgba(*hex_to_rgba_f(pal["vitality"], 0.09))
        for gx in range(int(px0) + 12, int(px0 + pw) - 6, 18):
            for gy in range(int(py0) + 10, int(py0 + ph) - 6, 14):
                cr.rectangle(gx, gy, 1.5, 1.5)
        cr.fill()

        opts = get_quick_run_opts()
        idx = int(STATE.get("personalization", "qr_preview_sample", 0) or 0) % len(_QR_PREVIEW_SAMPLES)
        sample_cmd, sample_kind, sample_ghost = _QR_PREVIEW_SAMPLES[idx]
        badge_lbl = t(f"run.hint_{sample_kind}") if (opts["cmd_hint"] == "badge" and sample_cmd.strip()) else ""

        cr.save()
        cr.translate(px0, py0)
        draw_quick_run_prompt(
            cr,
            area.get_pango_context(),
            pw,
            ph,
            opts=opts,
            cmd=sample_cmd,
            cursor_pos=len(sample_cmd),
            cur_alpha=self._preview_cursor_alpha(opts["cursor_anim"]),
            cmd_kind=sample_kind,
            ghost=sample_ghost,
            badge_lbl=badge_lbl,
            pad_x_outer=18.0,
            pad_y=10.0,
            center_y=ph * 0.45,
            pal=pal,
        )
        cr.restore()

        fd_hint = quick_run_font_desc(9.0, Pango.Weight.NORMAL)
        draw_qr_text_cy(
            cr,
            area.get_pango_context(),
            t("cc_personalization.quick_run_preview_hint"),
            px0 + pw - 10.0,
            py0 + ph - 10.0,
            fd_hint,
            pal["schema"],
            0.62,
            max_w=max(80.0, pw - 20.0),
            align="right",
        )
        cr.restore()

        rounded_rect_path(cr, px0, py0, pw, ph, 6.0, outer=True)
        cr.set_source_rgba(*hex_to_rgba_f(pal["structure"], 0.72))
        cr.set_line_width(1.0)
        cr.stroke()


def build_cards(cc_panel, canvas: Canvas) -> list:
    cards = _feedback_cards()
    asc = THEME["ascii"]
    geom = THEME["geometry"]
    typo = THEME["typography"]
    cc_cfg = CONFIG.get("control_center", {})
    gen = CONFIG.get("general", {})

    cur_bs = str(asc.get("box_style", "rounded"))
    tb = asc.get("title_brackets", ["[ ", " ]"])
    sb = asc.get("slider_brackets", ["[", "]"])
    pd = asc.get("pill_dots", ["\u25cf", "\u25cb"])
    tc = asc.get("tab_caps", ["\u258f", "\u2595"])
    ci = asc.get("collapsible_icons", ["\u25bc", "\u25b6"])
    sf = str(asc.get("slider_fill", "#"))
    se = str(asc.get("slider_empty", "-"))
    trule = str(asc.get("table_rule", "\u2500"))
    kvsep = str(asc.get("kv_separator", ":"))
    kw_cur = int(geom.get("default_key_width", 20))
    sp_cur = int(geom.get("card_spacing", 6))
    in_pad, out_mar = get_layout_margins()
    cc_side = str(cc_cfg.get("side", gen.get("side", "right")) or "right").strip().lower()
    cc_w = int(cc_cfg.get("width_px", 960) or 960)

    # =====================================================================
    # BOX 1 — Monospace Typography & Layout Geometry
    # =====================================================================
    cur_font = str(typo.get("font_family", "Courier") or "Courier")
    cur_fs = int(typo.get("font_size", 11))
    typo_open, typo_fold = FoldToggle(cc_panel, "pers_sec_typo", default=True, uri_prefix="ui:state")
    typo_box = Box(
        t("cc_personalization.box_typo_geometry"),
        icon="\uf031",
        actions=[typo_fold],
        highlighted=False,
    )
    if not typo_open:
        typo_box.add_row(f"  {Txt(t('cc_personalization.desc_sec_typo'), role='schema')}")
    else:
        fonts = ["Courier"]
        is_custom_font = cur_font not in fonts
        f_btns = " ".join(SelectPill(f.split()[0], f"cc_pers:font:{f}", selected=(cur_font == f)) for f in fonts)
        if is_custom_font:
            f_btns = f"{SelectPill(canvas.truncate_plain(cur_font, 18), f'cc_pers:font:{cur_font}', selected=True)} {f_btns}"
        is_font_open = bool(
            STATE.get("personalization", "font_pick_open", False)
            or get_active_inline_entry() == "cc_pers_font_picker"
        )
        typo_box.add_kv(
            t("cc_personalization.monospace_font"),
            f_btns,
            right_markup=ActionBtn(f"\uf044 {t('cc_personalization.custom')}", "cc_pers:font_pick_open", tone="neutral"),
        )
        if is_font_open:
            fq = str(STATE.get("personalization", "font_query", "") or "").strip()
            f_ranked = rank_candidates(catalog_mono_fonts(), fq, limit=8)
            f_pills = [(canvas.truncate_plain(lb, 24), f"cc_pers:font:{val}") for val, lb in f_ranked]
            typo_box.add_inline_picker(
                "",
                query=fq,
                placeholder=t("cc_personalization.monospace_font_family"),
                trigger_uri="cc_pers:font_pick_open",
                results=f_pills,
                clear_uri="cc_pers:font_pick_clear" if fq else "",
                active=(get_active_inline_entry() == "cc_pers_font_picker"),
                max_pills_per_row=2,
                width=28,
                entry_id="cc_pers_font_picker",
                show_empty=bool(fq),
            )
        fs_btns = " ".join(
            SelectPill(f"{sz}pt", f"cc_pers:font_size:{sz}", selected=(cur_fs == sz))
            for sz in (9, 10, 11, 12, 13, 14)
        )
        typo_box.add_kv(t("cc_personalization.font_size"), fs_btns)
        cur_sc_mode = get_ui_scale_mode()
        eff_sc_pct = int(round(get_effective_ui_scale() * 100.0))
        auto_lbl = f"{t('cc_personalization.ui_scale_auto')} ({eff_sc_pct}%)" if cur_sc_mode == "auto" else t("cc_personalization.ui_scale_auto")
        sc_opts = [
            ("auto", auto_lbl),
            ("85", "85%"),
            ("100", "100%"),
            ("115", "115%"),
            ("130", "130%"),
        ]
        typo_box.add_kv(
            t("cc_personalization.ui_scale_lbl"),
            " ".join(SelectPill(lbl, f"cc_pers:ui_scale:{val}", selected=(cur_sc_mode == val)) for val, lbl in sc_opts),
        )
        typo_box.add_kv(
            t("cc_settings.window_anchor_side"),
            f"{SelectPill(t('cc_settings.left'), 'cc_pers:cc_side:left', selected=(cc_side == 'left'))} "
            f"{SelectPill(t('cc_settings.right'), 'cc_pers:cc_side:right', selected=(cc_side != 'left'))}",
        )
        typo_box.add_kv(
            t("cc_personalization.cc_width_lbl"),
            f"{SelectPill(t('cc_personalization.cc_w_compact'), 'cc_pers:cc_width:840', selected=(cc_w <= 880))} "
            f"{SelectPill(t('cc_personalization.cc_w_standard'), 'cc_pers:cc_width:960', selected=(880 < cc_w <= 1040))} "
            f"{SelectPill(t('cc_personalization.cc_w_wide'), 'cc_pers:cc_width:1120', selected=(cc_w > 1040))}",
        )

        def _build_adv_geom(b: Box) -> None:
            rg_cur = get_row_gap()
            rg_opts = [
                (0, t("cc_personalization.row_gap_0")),
                (2, t("cc_personalization.row_gap_2")),
                (4, t("cc_personalization.row_gap_4")),
            ]
            b.add_kv(
                t("cc_personalization.row_vertical_gap"),
                " ".join(SelectPill(lbl, f"cc_pers:row_gap:{v}", selected=(rg_cur == v)) for v, lbl in rg_opts),
            )
            b.add_kv(
                t("cc_personalization.kv_key_width"),
                " ".join(SelectPill(f"{w}c", f"cc_pers:kwidth:{w}", selected=(kw_cur == w)) for w in (16, 20, 24, 28)),
            )
            b.add_kv(
                t("cc_personalization.card_spacing"),
                " ".join(SelectPill(f"{sp}px", f"cc_pers:spacing:{sp}", selected=(sp_cur == sp)) for sp in (2, 4, 6, 10)),
            )
            b.add_kv(
                t("cc_personalization.inner_pad_lbl"),
                " ".join(SelectPill(f"{p}px", f"cc_pers:inner_pad:{p}", selected=(in_pad == p)) for p in (6, 10, 14, 18)),
                right_markup=InlineField(
                    "cc_pers_inpad",
                    "cc_pers:inline_inner_pad",
                    value=f"{in_pad}px" if in_pad not in (6, 10, 14, 18) else "",
                    empty_label=t("cc_personalization.custom"),
                    placeholder="10",
                    width=7,
                    icon="\u270e",
                    tone="neutral",
                    selected=(in_pad not in (6, 10, 14, 18)),
                ),
            )
            b.add_kv(
                t("cc_personalization.outer_mar_lbl"),
                " ".join(SelectPill(f"{m}px", f"cc_pers:outer_mar:{m}", selected=(out_mar == m)) for m in (4, 8, 12, 16)),
                right_markup=InlineField(
                    "cc_pers_outmar",
                    "cc_pers:inline_outer_mar",
                    value=f"{out_mar}px" if out_mar not in (4, 8, 12, 16) else "",
                    empty_label=t("cc_personalization.custom"),
                    placeholder="8",
                    width=7,
                    icon="\u270e",
                    tone="neutral",
                    selected=(out_mar not in (4, 8, 12, 16)),
                ),
            )

        typo_box.add_collapsible(
            cc_panel,
            "pers_geom",
            t("cc_personalization.adv_layout_geom"),
            _build_adv_geom,
            summary=t("cc_personalization.desc_sec_geom"),
        )
    cards.append(typo_box)

    # =====================================================================
    # BOX 2 — Structural Canvas Frames & Orthogonal Widget Glyphs
    # =====================================================================
    st_open, st_fold = FoldToggle(cc_panel, "pers_sec_ascii", default=True, uri_prefix="ui:state")
    st_box = Box(
        t("cc_personalization.structural_canvas_frames_ascii_pri"),
        icon="\uf031",
        actions=[st_fold],
        highlighted=False,
    )
    if not st_open:
        st_box.add_row(f"  {Txt(t('cc_personalization.desc_sec_ascii'), role='schema')}")
    else:
        st_box.add_kv(
            t("cc_personalization.box_border_style"),
            " ".join(
                SelectPill(s.title(), f"cc_pers:box_style:{s}", selected=(cur_bs == s))
                for s in BOX_STYLES
            ),
        )
        st_box.add_kv(
            t("cc_personalization.title_brackets"),
            " ".join(SelectPill(lbl, f"cc_pers:tbrk:{k}", selected=(list(tb) == [l, r])) for k, (l, r, lbl) in _TITLE_BRK_PRESETS.items()),
        )
        st_box.add_kv(
            t("cc_personalization.pill_status_dots"),
            " ".join(SelectPill(lbl, f"cc_pers:pdots:{k}", selected=(list(pd) == [on_d, off_d])) for k, (on_d, off_d, lbl) in _PILL_DOT_PRESETS.items()),
        )
        st_box.add_kv(
            t("cc_personalization.tab_bar_caps"),
            " ".join(SelectPill(lbl, f"cc_pers:tcaps:{k}", selected=(list(tc) == [l, r])) for k, (l, r, lbl) in _TAB_CAP_PRESETS.items()),
        )

        def _build_adv_glyphs(b: Box) -> None:
            b.add_kv(
                t("cc_personalization.collapsible_icons"),
                " ".join(SelectPill(lbl, f"cc_pers:cicons:{k}", selected=(list(ci) == [o, c])) for k, (o, c, lbl) in _COLLAPSE_PRESETS.items()),
            )
            b.add_kv(
                t("cc_personalization.slider_fill_empty"),
                " ".join(SelectPill(lbl, f"cc_pers:slglyph:{k}", selected=(sf == fg_g and se == em_g)) for k, (fg_g, em_g, lbl) in _SLIDER_GLYPH_PRESETS.items()),
                right_markup=InlineField(
                    "cc_pers_spark",
                    "cc_pers:inline_spark",
                    value="",
                    empty_label=t("cc_personalization.sparkline"),
                    placeholder="\u2581\u2582\u2583\u2584\u2585\u2586\u2587\u2588",
                    width=12,
                    icon="\u270e",
                    tone="neutral",
                ),
            )
            b.add_kv(
                t("cc_personalization.slider_brackets"),
                " ".join(SelectPill(lbl, f"cc_pers:sbrk:{k}", selected=(list(sb) == [l, r])) for k, (l, r, lbl) in _SLIDER_BRK_PRESETS.items()),
            )
            cur_od = get_volume_overdrive_style()
            b.add_kv(
                t("cc_personalization.vol_od_style_lbl"),
                " ".join(SelectPill(t(f"cc_personalization.vol_od_{st}"), f"cc_pers:vol_od_style:{st}", selected=(cur_od == st)) for st in VOLUME_OVERDRIVE_STYLES),
            )
            demo_vol = int(STATE.get("personalization", "vol_od_demo", 165) or 165)
            b.add_kv(
                t("cc_personalization.vol_od_preview_lbl"),
                Slider(
                    demo_vol,
                    "cc_pers:vol_od_demo",
                    min_val=0,
                    max_val=200,
                    width=26,
                    show_pct=True,
                    step=5,
                    scroll_prefix="cc_pers:vol_od_scroll",
                    overdrive_threshold=100,
                    overdrive_style=cur_od,
                ),
            )
            b.add_kv(
                t("cc_personalization.table_rule_char"),
                " ".join(SelectPill(f"'{r}'", f"cc_pers:trule:{i}", selected=(trule == r)) for i, r in enumerate(_TABLE_RULE_PRESETS)),
            )
            b.add_kv(
                t("cc_personalization.kv_separator_char"),
                " ".join(SelectPill(f"'{s}'", f"cc_pers:kvsep:{i}", selected=(kvsep == s)) for i, s in enumerate(_KV_SEP_PRESETS)),
            )
            cur_spref = str(asc.get("search_prefix") or "\uf002 >").strip()
            cur_scur = str(asc.get("search_cursor") or "\u2502")[0]
            b.add_kv(
                t("cc_personalization.search_box_style"),
                " ".join(SelectPill(lbl, f"cc_pers:sbox:{k}", selected=(cur_spref == sp_v and cur_scur == sc_v)) for k, (sp_v, sc_v, lbl) in _SEARCH_BOX_PRESETS.items()),
            )

        st_box.add_collapsible(
            cc_panel,
            "pers_glyphs",
            t("cc_personalization.adv_widget_glyphs"),
            _build_adv_glyphs,
            summary=t("cc_personalization.desc_sec_glyphs"),
        )
    cards.append(st_box)

    # =====================================================================
    # BOX 3 — Notification & Overlay Popups
    # =====================================================================
    toast_op_pct = get_toast_opacity_pct()
    sys_notif_op_pct = get_sys_notif_opacity_pct()
    hover_op_pct = get_hover_help_opacity_pct()
    notif_open, notif_fold = FoldToggle(cc_panel, "pers_sec_notif_styles", default=False, uri_prefix="ui:state")
    notif_acts = [ActionBtn(f"\uf1d8 {t('cc_personalization.test_sys_notif_btn')}", "cc_pers:test_sys_notif", tone="neutral"), notif_fold] if notif_open else [notif_fold]
    notif_box = Box(
        t("cc_personalization.box_notif_styles"),
        icon="\uf0f3",
        actions=notif_acts,
        highlighted=False,
    )
    if not notif_open:
        notif_box.add_row(f"  {Txt(t('cc_personalization.desc_sec_notif_styles'), role='schema')}")
    else:
        cur_sys_st = get_sys_notif_style()
        notif_box.add_kv(
            t("cc_personalization.sec_notif_system"),
            " ".join(SelectPill(t(f"cc_personalization.notif_style_{s}"), f"cc_pers:sys_notif_style:{s}", selected=(cur_sys_st == s)) for s in NOTIF_STYLES),
        )
        notif_box.add_kv(
            t("cc_personalization.sys_notif_layer_opacity"),
            Slider(sys_notif_op_pct, "cc_pers:sys_notif_op", min_val=0, max_val=100, width=26, show_pct=True, step=5),
        )

        notif_box.add_section(t("cc_personalization.sec_notif_cc"))
        cur_toast_st = get_toast_style()
        notif_box.add_kv(
            t("cc_personalization.notif_style_lbl"),
            " ".join(SelectPill(t(f"cc_personalization.notif_style_{s}"), f"cc_pers:toast_style:{s}", selected=(cur_toast_st == s)) for s in NOTIF_STYLES),
        )
        notif_box.add_kv(
            t("cc_personalization.toast_layer_opacity"),
            Slider(toast_op_pct, "cc_pers:toast_op", min_val=0, max_val=100, width=26, show_pct=True, step=5),
        )

        notif_box.add_section(t("cc_personalization.sec_notif_hover"))
        cur_hov_st = get_hover_help_style()
        notif_box.add_kv(
            t("cc_personalization.notif_style_lbl"),
            " ".join(SelectPill(t(f"cc_personalization.notif_style_{s}"), f"cc_pers:help_style:{s}", selected=(cur_hov_st == s)) for s in NOTIF_STYLES),
        )
        notif_box.add_kv(
            t("cc_personalization.notif_opacity_lbl"),
            Slider(hover_op_pct, "cc_pers:hover_help_op", min_val=0, max_val=100, width=26, show_pct=True, step=5),
        )
    cards.append(notif_box)

    # =====================================================================
    # BOX 4 — Quick Run Overlay (Mod+E)
    # =====================================================================
    qr_open, qr_fold = FoldToggle(cc_panel, "pers_sec_quick_run", default=False, uri_prefix="ui:state")
    qr_acts = [ActionBtn(f"\uf120 {t('cc_personalization.test_quick_run_btn')}", "cc_pers:test_quick_run", tone="neutral"), qr_fold] if qr_open else [qr_fold]
    qr_box = Box(
        t("cc_personalization.box_quick_run"),
        icon="\uf120",
        actions=qr_acts,
        highlighted=False,
    )
    if not qr_open:
        qr_box.add_row(f"  {Txt(t('cc_personalization.desc_sec_quick_run'), role='schema')}")
        cards.append(qr_box)
    else:
        qr_opts = get_quick_run_opts()
        cur_qr_st = qr_opts["style"]
        qr_box.add_kv(
            t("cc_personalization.quick_run_style_lbl"),
            " ".join(
                SelectPill(t(f"cc_personalization.quick_run_{s}"), f"cc_pers:quick_run_style:{s}", selected=(cur_qr_st == s))
                for s in QUICK_RUN_STYLES
            ),
        )
        if cur_qr_st != "transparent":
            qr_box.add_kv(
                t("cc_personalization.quick_run_width_lbl"),
                " ".join(
                    SelectPill(
                        t(f"cc_personalization.quick_run_width_{v}"),
                        f"cc_pers:quick_run_opt:width:{v}",
                        selected=(qr_opts["width"] == v),
                    )
                    for v in QUICK_RUN_OPTS_SCHEMA["width"][1]
                ),
            )
            qr_box.add_kv(
                t("cc_personalization.quick_run_opacity_lbl"),
                Slider(get_quick_run_opacity_pct(), "cc_pers:quick_run_op", min_val=20, max_val=100, width=26, show_pct=True, step=5),
            )
            qr_box.add_kv(
                t("cc_personalization.quick_run_radius_lbl"),
                Slider(get_quick_run_radius_pct(), "cc_pers:quick_run_rad", min_val=0, max_val=100, width=26, show_pct=True, step=5),
            )
        for qkey in ("scale", "position"):
            qr_box.add_kv(
                t(f"cc_personalization.quick_run_{qkey}_lbl"),
                " ".join(
                    SelectPill(
                        t(f"cc_personalization.quick_run_{qkey}_{v}"),
                        f"cc_pers:quick_run_opt:{qkey}:{v}",
                        selected=(qr_opts[qkey] == v),
                    )
                    for v in QUICK_RUN_OPTS_SCHEMA[qkey][1]
                ),
            )

        def _build_qr_cursor(b) -> None:
            for qkey in ("cursor_anim", "cursor_shape", "prompt"):
                b.add_kv(
                    t(f"cc_personalization.quick_run_{qkey}_lbl"),
                    " ".join(
                        SelectPill(
                            t(f"cc_personalization.quick_run_{qkey}_{v}"),
                            f"cc_pers:quick_run_opt:{qkey}:{v}",
                            selected=(qr_opts[qkey] == v),
                        )
                        for v in QUICK_RUN_OPTS_SCHEMA[qkey][1]
                    ),
                )

        def _build_qr_behavior(b) -> None:
            for qkey in ("ghost", "cmd_hint", "monitor"):
                b.add_kv(
                    t(f"cc_personalization.quick_run_{qkey}_lbl"),
                    " ".join(
                        SelectPill(
                            t(f"cc_personalization.quick_run_{qkey}_{v}"),
                            f"cc_pers:quick_run_opt:{qkey}:{v}",
                            selected=(qr_opts[qkey] == v),
                        )
                        for v in QUICK_RUN_OPTS_SCHEMA[qkey][1]
                    ),
                )

        qr_box.add_collapsible(
            cc_panel,
            "pers_qr_cursor",
            t("cc_personalization.quick_run_sec_cursor"),
            _build_qr_cursor,
            summary=t("cc_personalization.quick_run_sec_cursor_desc"),
        )
        qr_box.add_collapsible(
            cc_panel,
            "pers_qr_behavior",
            t("cc_personalization.quick_run_sec_behavior"),
            _build_qr_behavior,
            summary=t("cc_personalization.quick_run_sec_behavior_desc"),
        )
        qr_box.open_bottom = True
        qr_foot = Box("", highlighted=False)
        qr_foot.open_top = True
        qr_foot.add_row(" ")
        cards.append(AsciiCard(qr_box, canvas, embedded_widget=_QuickRunPreviewWidget(canvas), footer_box_model=qr_foot))

    return cards
