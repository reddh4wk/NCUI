#!/usr/bin/env python3
"""NC-UI Control Center Tab: Windows 365 Cloud PC & Multi-Monitor TTY Studio (`cc_windows_w365.py`)."""

from __future__ import annotations

from pathlib import Path

from core.i18n import t
from core.privileges import build_privilege_modal_card
from core.state import STATE
from panels.cc_engine_windows import (
    AUTH_PERSISTENCE_MODES,
    CODEC_MODES,
    SCALE_MODES,
    SEC_MODES,
    TEAMS_MODES,
    TEAMS_PLUGIN_SO,
    TTY_RANGE,
    WINDOW_PRESETS,
    bg_status_hint,
    detect_bg_capabilities,
    detect_tty_state,
    effective_bg_profile,
    find_active_pids,
    get_niri_outputs,
    load_cfg,
    make_topology_map,
    read_session_info,
    resolve_topo,
    set_primary_slice,
    slice_widths,
    toggle_output_enabled,
)
from ui.canvas import Canvas
from ui.kit import (
    ActionBtn,
    Badge,
    Box,
    SelectPill,
    StateBadge,
    Txt,
    feedback_cards,
    sync_boxes_width,
)
from ui.widgets import AsciiCard


def _refresh_panel(cc_panel) -> None:
    if cc_panel and cc_panel.shell:
        cc_panel.shell.refresh_view()


def build_cards(cc_panel, canvas: Canvas) -> list:
    cols = canvas.inner_cols
    cfg = load_cfg()
    sess = read_session_info(cfg)
    pids = find_active_pids()
    tty_st = detect_tty_state(cfg)
    connected = bool(pids or tty_st["active_tty"])
    outputs_data = get_niri_outputs()
    topo = resolve_topo(cfg, outputs_data)

    sel_id = str(STATE.get("windows", "selected_slice", "") or "")
    if sel_id not in topo["slices"]:
        sel_id = topo["primary"] if topo["primary"] in topo["slices"] else next(iter(topo["slices"]), "")
        STATE.set("windows", "selected_slice", sel_id)

    cards = feedback_cards("w365", "cc_w365.status_title") + build_privilege_modal_card(cc_panel, canvas)

    # --- Card 1: Session & Launch Controls ---
    if tty_st["active_tty"]:
        st_badge = StateBadge(True, t("cc_w365.state_tty_live", n=tty_st["active_tty"]), on_tone="ok")
    elif connected:
        st_badge = StateBadge(True, t("cc_w365.state_connected"), on_tone="ok")
    elif sess["has_token"]:
        st_badge = StateBadge(True, t("cc_w365.state_ready"), on_tone="ok")
    else:
        st_badge = Badge(t("cc_w365.state_login"), style="warn")

    sess_box = Box(t("cc_w365.card_session"), icon="\uf17a", actions=[st_badge], highlighted=False)
    sess_box.add_row(" ")
    if sess["upn"]:
        host_s = f" · {sess['host']}" if sess["host"] else ""
        acc_val = Txt(canvas.truncate_plain(f"{sess['upn']}{host_s}", max(28, cols - 34)), role="focus_val")
    else:
        acc_val = Txt(t("cc_w365.not_signed"), role="schema")
    sess_box.add_kv(t("cc_w365.kv_account"), acc_val, key_width=15)

    auth_pills = " ".join(
        SelectPill(t(f"cc_w365.auth_{m}"), f"cc_w365:auth_persist:{m}", selected=(cfg["auth_persistence"] == m))
        for m in AUTH_PERSISTENCE_MODES
    )
    sess_box.add_kv(t("cc_w365.kv_auth_persist"), auth_pills, key_width=15)

    if cfg["layout_mode"] == "map" and topo["virt_count"] > 0:
        desk_txt = t(
            "cc_w365.map_summary",
            n=topo["virt_count"],
            p=topo["phys_count"],
            w=topo["span_w"],
            h=topo["span_h"],
            prim=topo["primary_label"],
        )
        if cfg["tty_enabled"] and tty_st["effective_tty"]:
            desk_txt = f"{desk_txt} · TTY{tty_st['effective_tty']}"
    else:
        desk_txt = t("cc_w365.tiled_summary", size=cfg["window_size"])
    sess_box.add_kv(t("cc_w365.kv_desktop"), Txt(desk_txt, role="focus_val"), key_width=15)

    tmode = cfg["teams_mode"]
    if not TEAMS_PLUGIN_SO.is_file():
        t_badge = Badge(t("cc_w365.teams_missing"), style="warn")
    elif tmode == "off":
        t_badge = StateBadge(False, "", t("cc_w365.teams_off"))
    elif tmode == "av":
        t_badge = StateBadge(True, t("cc_w365.teams_av"), on_tone="ok")
    else:
        t_badge = StateBadge(True, t("cc_w365.teams_audio"), on_tone="ok")
    sess_box.add_kv(t("cc_w365.kv_teams"), t_badge, key_width=15)

    acts = []
    if connected:
        if tty_st["active_tty"]:
            acts.append(ActionBtn(f"\uf07e {t('cc_w365.btn_switch_tty', n=tty_st['active_tty'])}", "cc_w365:switch_tty", tone="apply"))
        acts.append(ActionBtn(f"\uf021 {t('cc_w365.btn_reconnect')}", "cc_w365:reconnect", tone="neutral"))
        acts.append(ActionBtn(f"\uf011 {t('cc_w365.btn_disconnect')}", "cc_w365:disconnect", tone="danger_soft"))
    else:
        acts.append(ActionBtn(f"\uf04b {t('cc_w365.btn_connect')}", "cc_w365:connect", tone="apply"))
    acts.append(ActionBtn(f"\uf086 {t('cc_w365.btn_teams')}", "cc_w365:teams", tone="neutral"))
    if sess["has_auth_data"]:
        acts.append(ActionBtn(t("cc_w365.btn_logout"), "cc_w365:logout", tone="danger_soft"))
    sess_box.add_kv(t("cc_w365.kv_actions"), " ".join(acts), key_width=15)
    sess_box.add_row(" ")
    sess_box.set_side_emblem("\uf17a", label=t("cc_w365.emblem_w365"), role="schema", max_rows=5.8)

    # --- Card 2: Monitor Topology & Dedicated TTY ---
    mode_pills = (
        f"{SelectPill(t('cc_w365.mode_map'), 'cc_w365:mode:map', selected=(cfg['layout_mode'] == 'map'))} "
        f"{SelectPill(t('cc_w365.mode_tiled'), 'cc_w365:mode:tiled', selected=(cfg['layout_mode'] == 'tiled'))}"
    )

    topo_hdr_acts = []
    if cfg["layout_mode"] == "map" and cfg["tty_enabled"]:
        if tty_st["effective_tty"]:
            topo_hdr_acts.append(Badge(f"Ctrl+Alt+F{tty_st['ncui_tty']}\u2194F{tty_st['effective_tty']}", style="neutral"))
        if not tty_st["priv_ok"] and tty_st["helper_available"]:
            topo_hdr_acts.append(ActionBtn(f"\uf023 {t('cc_w365.btn_auth_tty')}", "cc_w365:auth_tty", tone="warn"))

    topo_card = None
    map_header = None
    foot_box = None

    if cfg["layout_mode"] == "map" and outputs_data:
        map_header = Box(t("cc_w365.box_topo"), icon="\uf108", actions=topo_hdr_acts, highlighted=False)
        map_header.add_row(" ")
        map_header.add_kv(t("cc_w365.kv_mode"), mode_pills, key_width=15)

        tty_mode_pills = (
            f"{SelectPill(t('cc_w365.tty_same_niri'), 'cc_w365:tty_en:0', selected=not cfg['tty_enabled'])} "
            f"{SelectPill(t('cc_w365.tty_dedicated'), 'cc_w365:tty_en:1', selected=bool(cfg['tty_enabled']))}"
        )
        map_header.add_kv(t("cc_w365.kv_session_space"), tty_mode_pills, key_width=15)

        if cfg["tty_enabled"]:
            tty_items = []
            ncui_n = tty_st["ncui_tty"]
            eff_n = tty_st["effective_tty"]
            used = tty_st["used_ttys"]
            act_n = tty_st["active_tty"]
            for n in TTY_RANGE:
                if n == ncui_n:
                    tty_items.append(Txt(t("cc_w365.tty_ncui_tag", n=n), role="inactive"))
                elif n in used and n != act_n:
                    tty_items.append(Txt(t("cc_w365.tty_busy_tag", n=n), role="inactive"))
                else:
                    tty_items.append(SelectPill(f"TTY{n}", f"cc_w365:tty_num:{n}", selected=(eff_n == n)))
            map_header.add_kv(t("cc_w365.kv_target_tty"), " ".join(tty_items), key_width=15)

        map_header.add_row(" ")
        map_header.open_bottom = True

        foot_box = Box("", highlighted=False)
        foot_box.open_top = True
        foot_box.add_row(" ")

        ordered_sids: list[str] = []
        for o in topo["outputs"]:
            if not o["enabled"]:
                ordered_sids.append(f"{o['name']}:0")
            else:
                ordered_sids.extend(f"{o['name']}:{si}" for si in range(o["split"]))
        target_pills = " ".join(
            SelectPill(topo["slices"][sid]["label"], f"cc_w365:sel:{sid}", selected=(sid == sel_id))
            for sid in ordered_sids
            if sid in topo["slices"]
        )
        foot_box.add_kv(t("cc_w365.kv_target"), target_pills, key_width=13)

        sel_sl = topo["slices"].get(sel_id)
        if sel_sl is not None:
            sel_out = sel_sl["output"]
            sel_en = bool(sel_sl["enabled"])
            out_obj = next((o for o in topo["outputs"] if o["name"] == sel_out), None)

            en_pills = (
                f"{SelectPill(t('cc_w365.out_on'), f'cc_w365:out_en:{sel_out}:1', selected=sel_en)} "
                f"{SelectPill(t('cc_w365.out_off'), f'cc_w365:out_en:{sel_out}:0', selected=not sel_en)}"
            )
            foot_box.add_kv(t("cc_w365.kv_status"), en_pills, key_width=13)

            if sel_en and out_obj and out_obj["w"] >= 2560:
                w2 = slice_widths(out_obj["w"], 2)
                sp_pills = [
                    SelectPill(f"1x {out_obj['w']}", f"cc_w365:split:{sel_out}:1", selected=(out_obj["split"] == 1)),
                    SelectPill(f"2x {w2[0]}+{w2[1]}", f"cc_w365:split:{sel_out}:2", selected=(out_obj["split"] == 2)),
                ]
                if out_obj["w"] >= 3840:
                    w3 = slice_widths(out_obj["w"], 3)
                    sp_pills.append(
                        SelectPill(f"3x {w3[0]}+{w3[1]}+{w3[2]}", f"cc_w365:split:{sel_out}:3", selected=(out_obj["split"] == 3))
                    )
                foot_box.add_kv(t("cc_w365.kv_split"), " ".join(sp_pills), key_width=13)

            if sel_en:
                if sel_sl["primary"]:
                    prim_ctrl = StateBadge(True, t("cc_w365.primary_badge_lbl"), on_tone="ok")
                else:
                    prim_ctrl = ActionBtn(f"★ {t('cc_w365.btn_make_primary')}", f"cc_w365:primary:{sel_sl['id']}", tone="apply")
                foot_box.add_kv(t("cc_w365.kv_primary"), prim_ctrl, key_width=13)

        foot_box.add_row(" ")
    else:
        t_box = Box(t("cc_w365.box_topo"), icon="\uf108", highlighted=False)
        t_box.add_row(" ")
        t_box.add_kv(t("cc_w365.kv_mode"), mode_pills, key_width=15)
        if cfg["layout_mode"] == "tiled":
            win_custom = cfg["window_size"] not in WINDOW_PRESETS
            win_pills = " ".join(
                [SelectPill(ws, f"cc_w365:winsize:{ws}", selected=(cfg["window_size"] == ws)) for ws in WINDOW_PRESETS]
                + [ActionBtn(t("cc_w365.btn_custom_size"), "cc_w365:winsize_prompt", tone="neutral")]
            )
            t_box.add_kv(
                t("cc_w365.kv_window"),
                win_pills,
                right_markup=Txt(cfg["window_size"], role="val") if win_custom else None,
                key_width=15,
            )
            t_box.add_row(f"  {Txt(t('cc_w365.tiled_hint'), role='inactive')}")
        else:
            t_box.add_row(f"  {Txt(t('cc_w365.no_outputs'), role='inactive')}")
        t_box.add_row(" ")
        topo_card = t_box

    # --- Card 3: Stream, Audio, Security & Bridge ---
    stream_box = Box(t("cc_w365.box_stream"), icon="\uf1de", highlighted=False)
    stream_box.add_row(" ")
    tm_pills = " ".join(
        SelectPill(t(f"cc_w365.teams_opt_{m}"), f"cc_w365:teams_mode:{m}", selected=(cfg["teams_mode"] == m))
        for m in TEAMS_MODES
    )
    stream_box.add_kv(t("cc_w365.kv_teams"), tm_pills, key_width=15)

    bg_caps = detect_bg_capabilities()
    if cfg["teams_mode"] == "av" and bg_caps["can_choose"]:
        eff_bg = effective_bg_profile(cfg, bg_caps)
        bg_items = [
            SelectPill(t("cc_w365.bg_quality"), "cc_w365:bg_profile:quality", selected=(eff_bg == "quality")),
            SelectPill(t("cc_w365.bg_fast"), "cc_w365:bg_profile:fast", selected=(eff_bg == "fast")),
        ]
        if eff_bg == "quality" and not bg_caps["has_resnet50"]:
            bg_items.append(ActionBtn(f"\uf019 {t('cc_w365.bg_btn_dl_r50')}", "cc_w365:bg_dl_resnet50", tone="neutral"))
        stream_box.add_kv(
            t("cc_w365.kv_bg_ai"),
            " ".join(bg_items),
            right_markup=Txt(bg_status_hint(eff_bg, bg_caps), role="schema"),
            key_width=15,
        )

    cd_pills = " ".join(
        SelectPill(t(f"cc_w365.codec_{c}"), f"cc_w365:codec:{c}", selected=(cfg["codec"] == c))
        for c in CODEC_MODES
    )
    stream_box.add_kv(t("cc_w365.kv_codec"), cd_pills, key_width=15)

    sc_pills = " ".join(
        SelectPill(f"{sc}%", f"cc_w365:scale:{sc}", selected=(int(cfg["scale"]) == sc))
        for sc in SCALE_MODES
    )
    stream_box.add_kv(t("cc_w365.kv_scale"), sc_pills, key_width=15)

    def _render_advanced(b: Box) -> None:
        mic_pills = (
            f"{SelectPill(t('cc_w365.toggle_on'), 'cc_w365:mic:1', selected=bool(cfg['mic']))} "
            f"{SelectPill(t('cc_w365.toggle_off'), 'cc_w365:mic:0', selected=not bool(cfg['mic']))}"
        )
        b.add_kv(t("cc_w365.kv_mic"), mic_pills, key_width=15)

        cur_share = cfg["share_dir"] or str(Path.home() / "Downloads")
        sh_pills = (
            f"{SelectPill(t('cc_w365.share_on'), 'cc_w365:share:1', selected=bool(cfg['share_downloads']))} "
            f"{SelectPill(t('cc_w365.share_off'), 'cc_w365:share:0', selected=not bool(cfg['share_downloads']))} "
            f"{ActionBtn(t('cc_w365.btn_edit'), 'cc_w365:share_dir_prompt', tone='neutral')}"
        )
        b.add_kv(
            t("cc_w365.kv_share"),
            sh_pills,
            right_markup=Txt(canvas.truncate_plain(cur_share, 26), role="schema") if cfg["share_downloads"] else None,
            key_width=15,
        )

        sec_pills = " ".join(
            SelectPill(t(f"cc_w365.sec_{s}"), f"cc_w365:sec:{s}", selected=(cfg["sec_mode"] == s))
            for s in SEC_MODES
        )
        b.add_kv(t("cc_w365.kv_sec"), sec_pills, key_width=15)

        tgt_lbl = cfg["target"] or t("cc_w365.target_auto")
        tgt_acts = [Txt(canvas.truncate_plain(tgt_lbl, 28), role="focus_val" if cfg["target"] else "schema"), ActionBtn(t("cc_w365.btn_edit"), "cc_w365:target_prompt", tone="neutral")]
        if cfg["target"]:
            tgt_acts.append(ActionBtn(t("cc_w365.btn_clear"), "cc_w365:target_clear", tone="danger_soft"))
        b.add_kv(t("cc_w365.kv_target_pc"), " ".join(tgt_acts), key_width=15)

        ten_acts = f"{Txt(canvas.truncate_plain(cfg['tenant'], 28), role='schema')} {ActionBtn(t('cc_w365.btn_edit'), 'cc_w365:tenant_prompt', tone='neutral')}"
        b.add_kv(t("cc_w365.kv_tenant"), ten_acts, key_width=15)

        b.add_kv(t("cc_w365.kv_bridge"), ActionBtn(f"\uf0c5 {t('cc_w365.btn_copy_bridge')}", "cc_w365:copy_bridge", tone="neutral"), key_width=15)
        b.add_row(f"  {Txt(canvas.truncate_plain(t('cc_w365.gpo_note'), max(44, cols - 6)), role='inactive')}")

    stream_box.add_collapsible(
        cc_panel,
        "w365_advanced",
        Txt(t("cc_w365.sec_devices"), role="focus"),
        _render_advanced,
        label_is_markup=True,
        summary=t("cc_w365.devices_summary"),
    )
    stream_box.add_row(" ")

    if map_header is not None and foot_box is not None:
        shared_cols = sync_boxes_width([sess_box, map_header, foot_box, stream_box], canvas, cols)

        def _on_sel(sid: str) -> None:
            STATE.set("windows", "selected_slice", sid)
            _refresh_panel(cc_panel)

        def _on_prim(sid: str) -> None:
            set_primary_slice(sid)
            _refresh_panel(cc_panel)

        def _on_tog(out_name: str) -> None:
            toggle_output_enabled(out_name)
            _refresh_panel(cc_panel)

        map_widget = make_topology_map(
            outputs_data,
            topo,
            sel_id,
            on_select=_on_sel,
            on_primary=_on_prim,
            on_toggle_enabled=_on_tog,
            map_width=int(round(shared_cols * canvas.char_w)),
            inset_x=max(10, int(round(canvas.char_w * 1.6))),
            padding=max(8, int(round(canvas.char_w * 1.2))),
            fixed_height=220,
            font_px=max(9.0, float(canvas.char_w) * 1.22),
        )
        topo_card = AsciiCard(map_header, canvas, embedded_widget=map_widget, footer_box_model=foot_box)
    else:
        sync_boxes_width([sess_box, topo_card, stream_box], canvas, cols)

    cards.extend([sess_box, topo_card, stream_box])
    return cards
