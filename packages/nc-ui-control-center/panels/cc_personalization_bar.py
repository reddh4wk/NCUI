#!/usr/bin/env python3
"""NC-UI Control Center — Personalization -> Status Bar Aesthetics (`cc_personalization_bar.py`)."""

from core.config import (
    THEME,
    get_bar_animations_enabled,
    get_bar_bg_opacity_pct,
    get_bar_center_mode,
    get_bar_focus_ring_style,
    get_bar_font_size_px,
    get_bar_font_sync_ui,
    get_bar_hover_brightness_pct,
    get_bar_hover_tint_pct,
    get_bar_icon_size_pct,
    get_bar_layout_style,
    get_bar_pill_opacity_pct,
    get_bar_pill_style,
    get_bar_popup_icon_size_pct,
    get_bar_sync_color,
    get_bar_sync_opacity,
    get_bar_workspace_icon_style,
    is_live_bar_backend,
)
from core.i18n import t
from ui.canvas import Canvas
from ui.kit import ActionBtn, Box, FoldToggle, SelectPill, Slider, StateBadge, Txt
from panels.cc_engine_personalization import _feedback_cards, _read_bar_config, render_color_studio_table


def build_cards(cc_panel, canvas: Canvas) -> list:
    cards = _feedback_cards()
    bar_cfg = _read_bar_config()
    colors = THEME["colors"]
    live_bar = is_live_bar_backend()

    bar_pos = str(bar_cfg.get("position") or "top").strip().lower()
    bar_h = max(22, min(56, int(bar_cfg.get("height") or 30)))
    bar_sp = int(bar_cfg.get("spacing") if bar_cfg.get("spacing") is not None else 6)
    layout_st = get_bar_layout_style()
    center_mode = get_bar_center_mode()

    # =====================================================================
    # BOX 1 — Status Bar Geometry & Layout
    # =====================================================================
    geom_open, geom_fold = FoldToggle(cc_panel, "bar_pers_sec_geom", default=True, uri_prefix="ui:state")
    geom_badge = StateBadge(True, t("cc_bar.live_sync_badge"), on_tone="ok") if live_bar else ActionBtn(t("cc_personalization.apply_bar"), "cc:trans_apply", tone="apply")
    geom_box = Box(
        t("cc_personalization.box_bar_geom"),
        icon="\uf0db",
        actions=[geom_badge, geom_fold] if geom_open else [geom_fold],
        highlighted=False,
    )
    if not geom_open:
        geom_box.add_row(f"  {Txt(t('cc_personalization.desc_bar_geom'), role='schema')}")
    else:
        geom_box.add_kv(
            t("cc_personalization.bar_pos_lbl"),
            f"{SelectPill(t('cc_personalization.bar_pos_top'), 'cc_pers:bar_pos:top', selected=(bar_pos != 'bottom'))} "
            f"{SelectPill(t('cc_personalization.bar_pos_bottom'), 'cc_pers:bar_pos:bottom', selected=(bar_pos == 'bottom'))}",
        )
        geom_box.add_kv(
            t("cc_personalization.bar_height_lbl"),
            f"{Slider(bar_h, 'cc_pers:bar_height', min_val=22, max_val=56, width=20, show_pct=False, step_buttons=True, step=2, scroll_prefix='cc_pers:bar_height_scroll')}  "
            f"{Txt(f'{bar_h}px', role='val')}",
        )
        geom_box.add_kv(
            t("cc_personalization.bar_layout_lbl"),
            f"{SelectPill(t('cc_personalization.bar_layout_floating'), 'cc_pers:bar_layout:floating', selected=(layout_st == 'floating'))} "
            f"{SelectPill(t('cc_personalization.bar_layout_docked'), 'cc_pers:bar_layout:docked', selected=(layout_st == 'docked'))}",
        )
        geom_box.add_kv(
            t("cc_settings.bar_center_mode_lbl"),
            f"{SelectPill(t('cc_settings.bar_center_calendar'), 'cc_pers:bar_center:calendar', selected=(center_mode == 'calendar'))} "
            f"{SelectPill(t('cc_settings.bar_center_block'), 'cc_pers:bar_center:block', selected=(center_mode == 'block'))}",
        )
        geom_box.add_kv(
            t("cc_personalization.bar_spacing_lbl"),
            " ".join(SelectPill(f"{sp}px", f"cc_pers:bar_spacing:{sp}", selected=(bar_sp == sp)) for sp in (2, 4, 6, 10, 14)),
        )
    cards.append(geom_box)

    # =====================================================================
    # BOX 2 — Pill Style, Typography & Visual Effects
    # =====================================================================
    pill_st = get_bar_pill_style()
    sync_op = get_bar_sync_opacity()
    bar_bg_op = get_bar_bg_opacity_pct()
    bar_pill_op = get_bar_pill_opacity_pct()
    hover_bright = get_bar_hover_brightness_pct()
    hover_tint = get_bar_hover_tint_pct()
    font_sync = get_bar_font_sync_ui()
    font_px = get_bar_font_size_px()
    bar_icon_pct = get_bar_icon_size_pct()
    popup_icon_pct = get_bar_popup_icon_size_pct()
    ring_st = get_bar_focus_ring_style()
    anim_on = get_bar_animations_enabled()
    ws_icon = get_bar_workspace_icon_style()

    st_open, st_fold = FoldToggle(cc_panel, "bar_pers_sec_style", default=True, uri_prefix="ui:state")
    st_box = Box(
        t("cc_personalization.box_bar_style"),
        icon="\uf0d0",
        actions=[st_fold],
        highlighted=False,
    )
    if not st_open:
        st_box.add_row(f"  {Txt(t('cc_personalization.desc_bar_style'), role='schema')}")
    else:
        st_box.add_kv(
            t("cc_personalization.bar_pill_style_lbl"),
            " ".join(
                SelectPill(t(f"cc_personalization.bar_pill_{ps}"), f"cc_pers:bar_pill_style:{ps}", selected=(pill_st == ps))
                for ps in ("pill", "rounded", "sharp", "flat")
            ),
        )
        st_box.add_kv(
            t("cc_personalization.bar_bg_op_lbl"),
            Slider(bar_bg_op, "cc_pers:bar_bg_op", min_val=5, max_val=100, width=22, show_pct=True, step=5, scroll_prefix="cc_pers:bar_bg_op_scroll", enabled=(not sync_op)),
            right_markup=SelectPill(t("cc_personalization.bar_sync_opacity"), "cc_pers:bar_sync_op", selected=sync_op),
        )
        st_box.add_kv(
            t("cc_personalization.bar_pill_op_lbl"),
            Slider(bar_pill_op, "cc_pers:bar_pill_op", min_val=0, max_val=100, width=22, show_pct=True, step=5, scroll_prefix="cc_pers:bar_pill_op_scroll", enabled=(pill_st != "flat")),
        )
        st_box.add_kv(
            t("cc_personalization.bar_hover_bright_lbl"),
            Slider(hover_bright, "cc_pers:bar_hover_bright", min_val=0, max_val=100, width=22, show_pct=True, step=5, scroll_prefix="cc_pers:bar_hover_bright_scroll"),
        )
        st_box.add_kv(
            t("cc_personalization.bar_hover_tint_lbl"),
            Slider(hover_tint, "cc_pers:bar_hover_tint", min_val=0, max_val=100, width=22, show_pct=True, step=5, scroll_prefix="cc_pers:bar_hover_tint_scroll", enabled=(hover_bright > 0)),
        )
        st_box.add_kv(
            t("cc_personalization.bar_font_lbl"),
            f"{SelectPill(t('cc_personalization.bar_font_sync_pill'), 'cc_pers:bar_font_sync:1' if not font_sync else 'cc_pers:bar_font_sync:0', selected=font_sync)}  "
            + " ".join(SelectPill(f"{sz}px", f"cc_pers:bar_font_px:{sz}", selected=(font_px == sz)) for sz in (11, 12, 13, 14, 15)),
        )
        st_box.add_kv(
            t("cc_personalization.bar_icon_size_lbl"),
            Slider(bar_icon_pct, "cc_pers:bar_icon_size", min_val=70, max_val=160, width=22, show_pct=True, step_buttons=True, step=5, scroll_prefix="cc_pers:bar_icon_size_scroll"),
        )
        st_box.add_kv(
            t("cc_personalization.bar_popup_icon_size_lbl"),
            Slider(popup_icon_pct, "cc_pers:bar_popup_icon_size", min_val=70, max_val=160, width=22, show_pct=True, step_buttons=True, step=5, scroll_prefix="cc_pers:bar_popup_icon_size_scroll"),
        )
        st_box.add_kv(
            t("cc_personalization.bar_ring_lbl"),
            " ".join(
                SelectPill(t(f"cc_personalization.bar_ring_{rk}"), f"cc_pers:bar_focus_ring:{rk}", selected=(ring_st == rk))
                for rk in ("glow", "border", "solid")
            ),
        )
        st_box.add_kv(
            t("cc_personalization.bar_anim_lbl"),
            f"{SelectPill(t('common.on'), 'cc_pers:bar_anim:1', selected=anim_on)} "
            f"{SelectPill(t('common.off'), 'cc_pers:bar_anim:0', selected=not anim_on)}",
        )
        st_box.add_kv(
            t("cc_personalization.bar_ws_icon_lbl"),
            " ".join(
                SelectPill(t(f"cc_personalization.bar_ws_icon_{ik}"), f"cc_pers:bar_ws_icon:{ik}", selected=(ws_icon == ik))
                for ik in ("dots", "numbers", "bars")
            ),
        )
    cards.append(st_box)

    # =====================================================================
    # BOX 3 — Status Bar Color Palette & Theme Sync (bar/style.css)
    # =====================================================================
    sync_col = get_bar_sync_color()
    bar_open, bar_fold = FoldToggle(cc_panel, "pers_sec_bar_colors", default=False, uri_prefix="ui:state")
    bar_acts = (
        (
            [ActionBtn(t("cc_personalization.bar_sync_theme_btn"), "cc_pers:bar_sync_from_theme", tone="warn")]
            + ([ActionBtn(t("cc_personalization.apply_bar"), "cc_pers:bar_apply_palette", tone="apply")] if not live_bar else [])
            + [bar_fold]
        )
        if bar_open
        else [bar_fold]
    )
    bar_box = Box(
        t("cc_personalization.box_bar_colors"),
        icon="\uf1fc",
        actions=bar_acts,
        highlighted=False,
    )
    if not bar_open:
        bar_box.add_row(f"  {Txt(t('cc_personalization.desc_sec_bar_colors'), role='schema')}")
    else:
        bar_box.add_kv(
            t("cc_personalization.bar_sync_row"),
            f"{SelectPill(t('cc_personalization.bar_sync_opacity'), 'cc_pers:bar_sync_op', selected=sync_op)} "
            f"{SelectPill(t('cc_personalization.bar_sync_color'), 'cc_pers:bar_sync_col', selected=sync_col)}",
        )
        bar_specs = [
            ("bar_bg",      t("cc_personalization.axis_bar_bg"),      ["#080a0f", "#0b0a0e", "#070d17", "#030906"]),
            ("bar_pill_bg", t("cc_personalization.axis_bar_pill_bg"), ["#141824", "#17141d", "#0f1a2c", "#091a11"]),
            ("bar_fg",      t("cc_personalization.axis_bar_fg"),      ["#dce6f7", "#e0dce8", "#cfe0fa", "#c4f2d5"]),
            ("bar_accent",  t("cc_personalization.axis_bar_accent"),  ["#00f0ff", "#ffb800", "#b57aff", "#00ff73"]),
            ("bar_active",  t("cc_personalization.axis_bar_active"),  ["#00f57a", "#2ee68a", "#00e699", "#00e5c3"]),
            ("bar_warn",    t("cc_personalization.axis_bar_warn"),    ["#ffe619", "#ff7b1c", "#ffd93d", "#ffd026"]),
            ("bar_crit",    t("cc_personalization.axis_bar_crit"),    ["#ff2442", "#ff1e38", "#ff3855", "#ff1e38"]),
        ]
        render_color_studio_table(bar_box, colors, canvas, bar_specs, "cc_pers:bar_color", "cc_bar_col", "cc_pers:inline_bar_col")
    cards.append(bar_box)

    return cards
