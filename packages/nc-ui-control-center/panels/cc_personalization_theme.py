#!/usr/bin/env python3
from core.config import (
    THEME,
    get_box_opacity_pct,
    get_effective_window_radius,
    get_surface_bg_hex,
    get_ui_transparency_pct,
    is_live_bar_backend,
)
from core.i18n import t
from ui.canvas import Canvas
from ui.kit import (
    ActionBtn,
    Badge,
    Box,
    FoldToggle,
    InlineField,
    InlineFilter,
    InspectorCell,
    ProgressBar,
    SelectPill,
    Slider,
    Sparkline,
    StateBadge,
    SwatchTxt,
    Txt,
)
from panels.cc_engine_personalization import (
    THEME_PRESETS,
    _feedback_cards,
    _list_saved_themes,
    get_active_theme_preset_id,
    render_color_studio_table,
)


def build_cards(cc_panel, canvas: Canvas) -> list:
    cards = _feedback_cards()
    trans_pct = get_ui_transparency_pct()
    box_op_pct = get_box_opacity_pct()
    colors = THEME["colors"]
    geom = THEME["geometry"]
    cur_surf = get_surface_bg_hex().lower()
    rad_cur = get_effective_window_radius()
    bw_cur = int(geom.get("window_border_width", 1))
    saved = _list_saved_themes()
    active_preset = get_active_theme_preset_id()
    live_bar = is_live_bar_backend()

    # =====================================================================
    # BOX 1 — Live Theme Sandbox, 1-Click Presets & Saved Profiles
    # =====================================================================
    sb_box = Box(
        t("cc_personalization.live_theme_sandbox_preview"),
        icon="\uf108",
        actions=[
            InlineField(
                "cc_pers_save_theme",
                "cc_pers:inline_save_theme",
                value="",
                empty_label=t("cc_personalization.save"),
                placeholder="cyberdeck-custom",
                width=16,
                icon="\uf0c7",
                tone="apply",
            ),
            ActionBtn(t("cc_personalization.export"), "cc_pers:export_theme_prompt", tone="neutral"),
            ActionBtn(t("cc_personalization.import_toml"), "cc_pers:import_theme_prompt", tone="neutral"),
            ActionBtn(t("cc_personalization.reset"), "cc_pers:reset_theme", tone="warn"),
        ],
        highlighted=False,
    )
    sb_box.add_kv(
        t("cc_personalization.sample_telemetry"),
        f"{StateBadge(True, t('cc_personalization.online'))}  "
        f"{ProgressBar(36, width=10)}  {ProgressBar(72, width=10)}  "
        f"{Sparkline([18, 35, 58, 82, 44, 92, 65, 28])}  "
        f"{Badge(t('cc_personalization.wp_badge_preview'), style='warn')}",
    )
    sb_box.add_kv(
        t("cc_personalization.sample_controls"),
        f"{SelectPill(t('cc_personalization.active'), 'cc_pers:noop', selected=True)} "
        f"{SelectPill(t('cc_personalization.dirty'), 'cc_pers:noop', selected=True, dirty=True)} "
        f"{SelectPill(t('cc_personalization.idle'), 'cc_pers:noop', selected=False)} "
        f"{ActionBtn(t('cc_personalization.apply'), 'cc_pers:noop', tone='apply')} "
        f"{ActionBtn(t('cc_personalization.stop'), 'cc_pers:noop', tone='danger_soft')}",
    )
    sb_box.add_kv(
        t("cc_personalization.sample_searchbox"),
        InlineFilter(
            "cc_pers_demo_q",
            "cyberdeck",
            t("cc_personalization.filter_items"),
            "cc_pers:noop",
            clear_uri="cc_pers:noop",
            width=28,
        ),
    )

    sb_box.add_section(t("cc_personalization.sample_multi_column_component_prev"))
    sb_box.add_table(
        headers=[t("cc_personalization.component"), t("cc_personalization.status"), t("cc_personalization.live_metric")],
        widths=[28, 22, "flex"],
        rows=[
            [
                InspectorCell(t("cc_personalization.compositor_bridge"), "cc_pers:noop", selected=True),
                StateBadge(True, t("cc_personalization.synced")),
                Txt("60 FPS \u00b7 16.6 ms", role="val"),
            ],
            [
                InspectorCell(t("cc_personalization.rule_evaluator"), "cc_pers:noop", selected=False, is_alive=False),
                StateBadge(False, "ON", t("cc_personalization.standby")),
                Txt(t("cc_personalization.0_warnings"), role="inactive"),
            ],
        ],
    )

    sb_box.add_section(
        t("cc_personalization.sec_1click_presets"),
        actions=[] if live_bar else [ActionBtn(t("cc_personalization.apply_bar"), "cc_pers:bar_apply_preset_palette", tone="apply")],
    )
    row_cyber = " ".join(
        SelectPill(THEME_PRESETS[pid]["label"], f"cc_pers:preset:{pid}", selected=(active_preset == pid))
        for pid in ("cyberdeck", "arasaka", "ghost_net", "matrix")
    )
    sb_box.add_kv(t("cc_personalization.cyber_tactical"), row_cyber)

    sb_box.add_section(t("cc_personalization.saved_theme_profiles_config_nc_ui", p0=len(saved)))
    if not saved:
        sb_box.add_row(f"  {Txt(t('cc_personalization.no_custom_themes_saved_yet_click_s'), role='inactive')}")
    else:
        prof_rows = [
            [
                Txt(f"{nm}.toml", role="focus"),
                f"{ActionBtn(t('cc_personalization.load'), f'cc_pers:load_theme:{nm}', tone='apply')} "
                f"{ActionBtn(t('cc_personalization.cur_del_x'), f'cc_pers:del_theme:{nm}', tone='danger_soft')}",
            ]
            for nm in saved[:10]
        ]
        sb_box.add_table(
            headers=["", ""],
            widths=["flex", 18],
            rows=prof_rows,
            aligns=["left", "right"],
            show_headers=False,
        )
    cards.append(sb_box)

    # =====================================================================
    # BOX 2 — Window Surfaces, Opacity, Corner Radius & Border
    # =====================================================================
    surf_open, surf_fold = FoldToggle(cc_panel, "pers_sec_opacity", default=True, uri_prefix="ui:state")
    surf_box = Box(
        t("cc_personalization.box_window_surfaces"),
        icon="\uf042",
        actions=[surf_fold],
        highlighted=False,
    )
    if not surf_open:
        surf_box.add_row(f"  {Txt(t('cc_personalization.desc_sec_surfaces'), role='schema')}")
    else:
        surf_box.add_kv(
            t("cc_personalization.window_transparency"),
            Slider(trans_pct, "cc:trans", min_val=5, max_val=100, width=26, show_pct=True, step=5),
        )
        surf_box.add_kv(
            t("cc_personalization.box_layer_opacity"),
            Slider(box_op_pct, "cc_pers:box_op", min_val=0, max_val=100, width=26, show_pct=True, step=5),
        )

        surf_swatches = ["#080a0f", "#000000", "#070d17", "#041107"]
        vis_surf = list(surf_swatches[:3])
        if cur_surf in surf_swatches and cur_surf not in vis_surf:
            vis_surf[-1] = cur_surf
        is_custom_surf = cur_surf not in vis_surf
        surf_pills = " ".join(
            SelectPill(hx.upper(), f"cc_pers:set_color:surface_bg:{hx}", selected=(cur_surf == hx))
            for hx in vis_surf
        )
        surf_box.add_kv(
            t("cc_personalization.base_surface_color"),
            f"{SwatchTxt(cur_surf)}  {surf_pills} "
            f"{InlineField('cc_col_surface_bg', 'cc_pers:inline_col:surface_bg', value=cur_surf.upper() if is_custom_surf else '', empty_label=t('cc_personalization.hex_2'), placeholder=cur_surf.upper(), width=9, icon='', tone='neutral', is_hex_color=True, selected=is_custom_surf)}",
        )
        surf_box.add_kv(
            t("cc_personalization.win_radius_lbl"),
            " ".join(SelectPill(f"{r}px", f"cc_pers:winrad:{r}", selected=(rad_cur == r)) for r in (0, 8, 16, 24)),
        )
        surf_box.add_kv(
            t("cc_personalization.win_border_lbl"),
            " ".join(SelectPill(f"{w}px", f"cc_pers:winbw:{w}", selected=(bw_cur == w)) for w in (0, 1, 2)),
        )
    cards.append(surf_box)

    # =====================================================================
    # BOX 3 — 7-Axis Semantic Color Studio (theme.toml)
    # =====================================================================
    col_open, col_fold = FoldToggle(cc_panel, "pers_sec_colors", default=False, uri_prefix="ui:state")
    col_acts = [ActionBtn(t("cc_personalization.reset_theme"), "cc_pers:reset_theme", tone="warn"), col_fold] if col_open else [col_fold]
    col_box = Box(
        t("cc_personalization.7_axis_semantic_color_studio_profi"),
        icon="\uf53f",
        actions=col_acts,
        highlighted=False,
    )
    if not col_open:
        col_box.add_row(f"  {Txt(t('cc_personalization.desc_sec_colors'), role='schema')}")
    else:
        axis_specs = [
            ("structure",  t("cc_personalization.axis_structure"),  ["#3e465c", "#47424f", "#2d4263", "#1b452e"]),
            ("inactive",   t("cc_personalization.axis_inactive"),   ["#596278", "#665f73", "#4a6285", "#346b4c"]),
            ("schema",     t("cc_personalization.axis_schema"),     ["#8b9bb8", "#9a94ab", "#7fa0c9", "#6eb58c"]),
            ("focus",      t("cc_personalization.axis_focus"),      ["#ffffff", "#f7f5fa", "#eef5ff", "#f2fff7"]),
            ("intent",     t("cc_personalization.axis_intent"),     ["#00f0ff", "#ffb800", "#b57aff", "#00ff73"]),
            ("vitality",   t("cc_personalization.axis_vitality"),   ["#00f57a", "#2ee68a", "#00e699", "#00e5c3"]),
            ("attention",  t("cc_personalization.axis_attention"),  ["#ffe619", "#ff7b1c", "#ffd93d", "#ffd026"]),
            ("interrupt",  t("cc_personalization.axis_interrupt"),  ["#ff2a9d", "#ff3377", "#ff4da6", "#e040fb"]),
            ("fault",      t("cc_personalization.axis_fault"),      ["#ff2442", "#ff1e38", "#ff3855", "#ff1e38"]),
        ]
        render_color_studio_table(col_box, colors, canvas, axis_specs, "cc_pers:set_color", "cc_col", "cc_pers:inline_col")
    cards.append(col_box)

    return cards
