#!/usr/bin/env python3
"""NC-UI Control Center Tab: AI Assistant (`TOOLS & UTILITIES -> AI Assistant`)."""

from __future__ import annotations

import time

from core.ai_config import (
    BAR_GLOW_MODES,
    BAR_ICON_MAP,
    COLUMN_SIDES,
    PERM_LEVELS,
    PINNED_MODES,
    THINKING_LEVELS,
    THINKING_VIS_MODES,
    TMUX_ANCHORS,
    TMUX_LAYOUTS,
    TMUX_MODES,
    WINDOW_MODES,
    discover_ssh_hosts,
    get_available_models,
    get_bar_icon_glyph,
    get_effective_model_prefs,
    get_models_synced_ts,
    list_api_keys,
    list_skills,
    load_ai_cfg,
    mask_api_key,
    resolve_api_keys_for_request,
    short_model_name,
)
from core.ai_providers import discover_providers
from core.ai_security import list_recent_audit, list_saved_permissions, verify_audit_chain
from core.ai_store import get_usage_summary_db
from core.ai_tmux import get_tmux_broker, probe_isolation_caps
from core.ai_worker import is_worker_alive
from core.i18n import t
from core.state import STATE
from ui.canvas import Canvas
from ui.kit import (
    ActionBtn,
    Badge,
    Box,
    CyclePill,
    SelectPill,
    Slider,
    StateBadge,
    Txt,
    feedback_cards,
    sync_boxes_width,
)


def build_cards(cc_panel, canvas: Canvas) -> list:
    cols = canvas.inner_cols
    cfg = load_ai_cfg()
    prov_cfg = cfg["provider"]
    ui_cfg = cfg["ui"]
    td_cfg = cfg["tmux_drawer"]
    tools_cfg = cfg["tools"]
    ctx_cfg = cfg["context"]
    perm_cfg = cfg["permissions"]

    provs = discover_providers()
    active_pid = str(prov_cfg.get("active") or "")
    if active_pid not in provs and provs:
        active_pid = next(iter(provs.keys()))
    active_prov = provs.get(active_pid)
    stored_keys = list_api_keys(active_pid) if active_pid else []
    eff_keys = resolve_api_keys_for_request(active_pid) if active_pid else []
    has_key = bool(eff_keys)
    prefs = get_effective_model_prefs(cfg, active_pid) if active_prov else {"default_model": "", "pinned_models": [], "image_model": "", "voice_model": "", "deep_research_agent": ""}
    ai_glyph = get_bar_icon_glyph(cfg)

    cards = feedback_cards("cc_ai", "cc_ai.status_title")

    # =========================================================================
    # Card 1: Provider, API Keys & Models
    # =========================================================================
    if not active_prov:
        key_badge = Badge(t("cc_ai.state_no_provider"), style="warn")
    elif has_key:
        key_badge = StateBadge(True, t("cc_ai.state_ready"), on_tone="ok")
    else:
        key_badge = Badge(t("cc_ai.state_no_key"), style="warn")
    prov_box = Box(
        t("cc_ai.box_provider"),
        icon=ai_glyph,
        actions=[
            key_badge,
            ActionBtn(f"\uf021 {t('cc_ai.btn_sync_models')}", "cc_ai:sync_models", tone="neutral"),
            ActionBtn(f"\uf086 {t('cc_ai.btn_open_chat')}", "cc_ai:open_chat", tone="apply"),
        ],
        highlighted=False,
    )
    prov_box.add_row(" ")

    if provs:
        prov_pills = " ".join(
            SelectPill(p.name, f"cc_ai:provider:{pid}", selected=(pid == active_pid))
            for pid, p in provs.items()
        )
        prov_box.add_kv(t("cc_ai.kv_provider"), prov_pills, key_width=16)
    else:
        prov_box.add_row(f"  {Txt(t('cc_ai.no_provider_hint'), role='inactive')}")

    pinned = list(prefs.get("pinned_models") or [])
    cur_model = str(prefs.get("default_model") or (pinned[0] if pinned else ""))
    if cur_model and cur_model not in pinned:
        pinned.insert(0, cur_model)
    if pinned:
        mod_pills = " ".join(
            SelectPill(short_model_name(mid, cfg), f"cc_ai:model:{mid}", selected=(mid == cur_model))
            for mid in pinned[:4]
        )
        prov_box.add_kv(t("cc_ai.kv_default_model"), mod_pills, key_width=16)

    tlvl = str(prov_cfg.get("thinking_level") or "medium")
    think_pills = " ".join(
        SelectPill(t(f"cc_ai.think_{lv}"), f"cc_ai:think_lvl:{lv}", selected=(tlvl == lv))
        for lv in THINKING_LEVELS
    )
    prov_box.add_kv(t("cc_ai.kv_thinking"), think_pills, key_width=16)

    fo_on = bool(prov_cfg.get("auto_failover_429", True))
    fo_pills = (
        f"{SelectPill(t('cc_ai.failover_on'), 'cc_ai:failover429:1', selected=fo_on)} "
        f"{SelectPill(t('cc_ai.failover_off'), 'cc_ai:failover429:0', selected=not fo_on)}"
    )
    key_summary = (
        Txt(t("cc_ai.keys_count_env", p0=eff_keys[0]["label"]), role="schema")
        if (has_key and not stored_keys)
        else Txt(t("cc_ai.keys_count", p0=len(stored_keys)), role="schema")
    )
    prov_box.add_kv(t("cc_ai.kv_failover"), fo_pills, right_markup=key_summary, key_width=16)

    def _render_keys_and_catalog(b: Box) -> None:
        b.add_row(
            f"  {Txt(t('cc_ai.sub_api_keys'), role='schema')}",
            right_markup=ActionBtn(t("cc_ai.btn_add_key"), "cc_ai:key_add_prompt", tone="apply"),
        )
        if stored_keys:
            mc_tog = max(len(t("cc_ai.btn_enable")), len(t("cc_ai.btn_disable")))
            k_rows = []
            for k in stored_keys:
                kid = str(k["id"])
                en = bool(k.get("enabled", True))
                pri = bool(k.get("primary", False))
                st = (
                    StateBadge(True, t("cc_ai.key_primary"), on_tone="ok")
                    if (pri and en)
                    else StateBadge(en, t("cc_ai.state_on"), t("cc_ai.state_off"), on_tone="ok")
                )
                acts = []
                if not pri:
                    acts.append(ActionBtn(t("cc_ai.btn_set_primary"), f"cc_ai:key_primary:{kid}", tone="neutral"))
                acts.append(
                    ActionBtn(
                        t("cc_ai.btn_disable") if en else t("cc_ai.btn_enable"),
                        f"cc_ai:key_toggle:{kid}",
                        tone="warn" if en else "apply",
                        min_chars=mc_tog,
                    )
                )
                acts.append(ActionBtn(t("cc_ai.btn_remove"), f"cc_ai:key_rm:{kid}", tone="danger_soft"))
                k_rows.append([
                    Txt(str(k.get("label") or kid), role="focus"),
                    Txt(mask_api_key(str(k.get("key") or "")), role="focus_val"),
                    st,
                    " ".join(acts),
                ])
            b.add_table(
                headers=[t("cc_ai.col_label"), t("cc_ai.col_key"), t("cc_ai.col_state"), t("cc_ai.col_actions")],
                widths=[16, 15, 12, "flex"],
                rows=k_rows,
                aligns=["left", "left", "left", "right"],
            )
        else:
            b.add_row(f"  {Txt(t('cc_ai.no_keys_hint'), role='inactive')}")

        b.add_section(t("cc_ai.sub_specialized_models"))
        us = get_usage_summary_db(30)
        b.add_kv(
            t("cc_ai.kv_usage_30d"),
            Txt(
                t(
                    "cc_ai.usage_summary",
                    p0=us["requests"],
                    p1=us["in_tokens"],
                    p2=us["out_tokens"],
                    p3=us["cache_hit_pct"],
                ),
                role="focus_val",
            ),
            key_width=16,
        )
        b.add_kv(
            t("cc_ai.kv_image_model"),
            f"{Txt(str(prefs.get('image_model') or t('cc_ai.unset')), role='focus_val')} "
            f"{ActionBtn(t('cc_ai.btn_edit'), 'cc_ai:img_model_prompt', tone='neutral')}",
            key_width=16,
        )
        b.add_kv(
            t("cc_ai.kv_voice_model"),
            f"{Txt(str(prefs.get('voice_model') or t('cc_ai.unset')), role='focus_val')} "
            f"{ActionBtn(t('cc_ai.btn_edit'), 'cc_ai:voice_model_prompt', tone='neutral')}",
            key_width=16,
        )
        b.add_kv(
            t("cc_ai.kv_dr_agent"),
            f"{Txt(str(prefs.get('deep_research_agent') or t('cc_ai.unset')), role='focus_val')} "
            f"{ActionBtn(t('cc_ai.btn_edit'), 'cc_ai:dr_agent_prompt', tone='neutral')}",
            key_width=16,
        )

        auto_sync = bool(prov_cfg.get("auto_sync_models", True))
        sync_ts = get_models_synced_ts(active_pid) if active_pid else 0.0
        if sync_ts > 0:
            age_m = max(1, int((time.time() - sync_ts) / 60.0))
            sync_lbl = t("cc_ai.synced_ago_m", p0=age_m) if age_m < 120 else t("cc_ai.synced_ago_h", p0=age_m // 60)
        else:
            sync_lbl = t("cc_ai.synced_never")
        b.add_kv(
            t("cc_ai.kv_auto_sync"),
            f"{SelectPill(t('cc_ai.sync_auto_24h'), 'cc_ai:auto_sync:1', selected=auto_sync)} "
            f"{SelectPill(t('cc_ai.sync_manual'), 'cc_ai:auto_sync:0', selected=not auto_sync)}",
            right_markup=Txt(sync_lbl, role="schema"),
            key_width=16,
        )

        pmode = str(prov_cfg.get("pinned_mode") or "auto")
        b.add_kv(
            t("cc_ai.kv_pin_mode"),
            " ".join(
                SelectPill(t(f"cc_ai.pin_mode_{pm}"), f"cc_ai:pin_mode:{pm}", selected=(pmode == pm))
                for pm in PINNED_MODES
            ),
            key_width=16,
        )

        avail = [
            m for m in get_available_models(cfg, active_pid)
            if m.get("tier") not in ("image", "voice", "research") and not m.get("image")
        ]
        if avail:
            b.add_section(t("cc_ai.sub_model_pins", p0=len(avail)))
            mc_pin = max(len(t("cc_ai.btn_pin")), len(t("cc_ai.btn_unpin")))
            m_rows = []
            pinned_set = set(prefs.get("pinned_models") or [])
            for m in avail[:14]:
                mid = m["id"]
                is_p = mid in pinned_set
                m_rows.append([
                    Txt(mid, role="focus"),
                    Txt(m.get("short") or "", role="schema"),
                    StateBadge(is_p, t("cc_ai.state_pinned"), t("cc_ai.state_hidden"), on_tone="ok"),
                    ActionBtn(
                        t("cc_ai.btn_unpin") if is_p else t("cc_ai.btn_pin"),
                        f"cc_ai:pin_model:{mid}",
                        tone="neutral" if is_p else "apply",
                        min_chars=mc_pin,
                    ),
                ])
            b.add_table(
                headers=[t("cc_ai.col_model_id"), t("cc_ai.col_short"), t("cc_ai.col_selector"), t("cc_ai.col_actions")],
                widths=["flex", 12, 11, 10],
                rows=m_rows,
                aligns=["left", "left", "left", "right"],
            )

    prov_box.add_collapsible(
        cc_panel,
        "cc_ai_keys_models",
        Txt(t("cc_ai.fold_keys_models"), role="focus"),
        _render_keys_and_catalog,
        label_is_markup=True,
        summary=t("cc_ai.fold_keys_summary"),
    )
    prov_box.add_row(" ")

    # =========================================================================
    # Card 2: Window, Composer & Retractable Tmux Drawer
    # =========================================================================
    ui_box = Box(
        t("cc_ai.box_interface"),
        icon="\uf2d0",
        actions=[ActionBtn(f"\uf120 {t('cc_ai.btn_toggle_tmux')}", "cc_ai:toggle_tmux", tone="neutral")],
        highlighted=False,
    )
    ui_box.add_row(" ")

    wm = str(ui_cfg.get("window_mode") or "column")
    wm_pills = " ".join(
        SelectPill(t(f"cc_ai.wmode_{m}"), f"cc_ai:win_mode:{m}", selected=(wm == m))
        for m in WINDOW_MODES
    )
    if wm == "column":
        cs = str(ui_cfg.get("column_side") or "right")
        side_pills = " ".join(
            SelectPill(t(f"cc_ai.side_{s}"), f"cc_ai:col_side:{s}", selected=(cs == s))
            for s in COLUMN_SIDES
        )
        ui_box.add_kv(t("cc_ai.kv_window_mode"), wm_pills, right_markup=side_pills, key_width=16)

        cw_val = int(STATE.get("cc_ai", "column_width_px", ui_cfg["column_width_px"]))
        ui_box.add_kv(
            t("cc_ai.kv_col_width"),
            f"{Slider(cw_val, 'cc_ai:col_width', min_val=380, max_val=1100, step=40, width=18, show_pct=False)}  {Txt(f'{cw_val} px', role='focus_val')}",
            key_width=16,
        )
        push_on = bool(ui_cfg.get("column_push_niri", False))
        ui_box.add_kv(
            t("cc_ai.kv_niri_layout"),
            f"{SelectPill(t('cc_ai.layout_overlay'), 'cc_ai:col_push:0', selected=not push_on)} "
            f"{SelectPill(t('cc_ai.layout_push'), 'cc_ai:col_push:1', selected=push_on)}",
            key_width=16,
        )
    else:
        ui_box.add_kv(t("cc_ai.kv_window_mode"), wm_pills, key_width=16)

    tvis = str(ui_cfg.get("thinking_visibility") or "collapsed")
    tvis_pills = " ".join(
        SelectPill(t(f"cc_ai.tvis_{v}"), f"cc_ai:think_vis:{v}", selected=(tvis == v))
        for v in THINKING_VIS_MODES
    )
    ui_box.add_kv(t("cc_ai.kv_reasoning_vis"), tvis_pills, key_width=16)

    cur_icon = str(ui_cfg.get("bar_icon") or "sparkles")
    icon_pills = " ".join(
        SelectPill(f"{glyph} {t(f'cc_ai.icon_{ik}')}", f"cc_ai:bar_icon:{ik}", selected=(cur_icon == ik))
        for ik, glyph in BAR_ICON_MAP.items()
    )
    ui_box.add_kv(t("cc_ai.kv_bar_icon"), icon_pills, key_width=16)

    def _render_tmux_and_composer(b: Box) -> None:
        tm = str(td_cfg.get("mode") or "lateral")
        b.add_kv(
            t("cc_ai.kv_tmux_mode"),
            " ".join(SelectPill(t(f"cc_ai.tmode_{m}"), f"cc_ai:tmux_mode:{m}", selected=(tm == m)) for m in TMUX_MODES),
            key_width=16,
        )
        if tm == "bar":
            anc = str(td_cfg.get("anchor") or "under_icon")
            b.add_kv(
                t("cc_ai.kv_tmux_anchor"),
                " ".join(SelectPill(t(f"cc_ai.anc_{a}"), f"cc_ai:tmux_anchor:{a}", selected=(anc == a)) for a in TMUX_ANCHORS),
                key_width=16,
            )
        else:
            wp = bool(td_cfg.get("wing_push_niri", False))
            b.add_kv(
                t("cc_ai.kv_wing_niri"),
                f"{SelectPill(t('cc_ai.layout_overlay'), 'cc_ai:tmux_wing_push:0', selected=not wp)} "
                f"{SelectPill(t('cc_ai.layout_push'), 'cc_ai:tmux_wing_push:1', selected=wp)}",
                key_width=16,
            )

        tly = str(td_cfg.get("layout") or "split")
        ao = bool(td_cfg.get("auto_open_on_exec", True))
        b.add_kv(
            t("cc_ai.kv_tmux_layout"),
            " ".join(SelectPill(t(f"cc_ai.tlay_{ly}"), f"cc_ai:tmux_layout:{ly}", selected=(tly == ly)) for ly in TMUX_LAYOUTS)
            + "   "
            + SelectPill(t("cc_ai.auto_open_on"), "cc_ai:tmux_auto_open:1", selected=ao)
            + " "
            + SelectPill(t("cc_ai.auto_open_off"), "cc_ai:tmux_auto_open:0", selected=not ao),
            key_width=16,
        )

        tw_val = int(STATE.get("cc_ai", "tmux_width_px", td_cfg["width_px"]))
        b.add_kv(
            t("cc_ai.kv_tmux_width"),
            f"{Slider(tw_val, 'cc_ai:tmux_width', min_val=420, max_val=1380, step=60, width=16, show_pct=False)}  {Txt(f'{tw_val} px', role='focus_val')}",
            key_width=16,
        )
        th_val = int(STATE.get("cc_ai", "tmux_height_pct", td_cfg["height_pct"]))
        b.add_kv(
            t("cc_ai.kv_tmux_height"),
            f"{Slider(th_val, 'cc_ai:tmux_height', min_val=30, max_val=95, step=5, width=14, show_pct=False)}  {Txt(f'{th_val}%', role='focus_val')}",
            key_width=16,
        )

        b.add_section(t("cc_ai.sub_composer_defaults"))
        ch_val = int(STATE.get("cc_ai", "composer_max_height_px", ui_cfg.get("composer_max_height_px", 220)))
        b.add_kv(
            t("cc_ai.kv_composer_max_h"),
            f"{Slider(ch_val, 'cc_ai:composer_max_h', min_val=80, max_val=480, step=20, width=16, show_pct=False)}  {Txt(f'{ch_val} px', role='focus_val')}",
            key_width=16,
        )
        v_on = bool(tools_cfg.get("voice_enabled", True))
        ep_on = bool(ui_cfg.get("ephemeral_default", False))
        gl = str(ui_cfg.get("bar_glow") or "smart")
        b.add_kv(
            t("cc_ai.kv_voice_mic"),
            f"{SelectPill(t('cc_ai.state_on'), 'cc_ai:voice_en:1', selected=v_on)} "
            f"{SelectPill(t('cc_ai.state_off'), 'cc_ai:voice_en:0', selected=not v_on)}   "
            f"{Txt(t('cc_ai.lbl_incognito'), role='schema')} "
            f"{SelectPill(t('cc_ai.state_on'), 'cc_ai:ephemeral:1', selected=ep_on)} "
            f"{SelectPill(t('cc_ai.state_off'), 'cc_ai:ephemeral:0', selected=not ep_on)}",
            key_width=16,
        )
        b.add_kv(
            t("cc_ai.kv_bar_glow"),
            " ".join(SelectPill(t(f"cc_ai.glow_{g}"), f"cc_ai:bar_glow:{g}", selected=(gl == g)) for g in BAR_GLOW_MODES),
            key_width=16,
        )
        dt_pills = " ".join([
            SelectPill(t("cc_ai.tool_search"), "cc_ai:def_tool:search", selected=bool(tools_cfg.get("default_google_search"))),
            SelectPill(t("cc_ai.tool_url"), "cc_ai:def_tool:url", selected=bool(tools_cfg.get("default_url_context"))),
            SelectPill(t("cc_ai.tool_code"), "cc_ai:def_tool:code", selected=bool(tools_cfg.get("default_code_exec"))),
            SelectPill(t("cc_ai.tool_guided"), "cc_ai:def_tool:guided", selected=bool(tools_cfg.get("default_guided_learning"))),
        ])
        b.add_kv(t("cc_ai.kv_default_tools"), dt_pills, key_width=16)

    ui_box.add_collapsible(
        cc_panel,
        "cc_ai_tmux_composer",
        Txt(t("cc_ai.fold_tmux_drawer"), role="focus"),
        _render_tmux_and_composer,
        label_is_markup=True,
        summary=t("cc_ai.fold_tmux_summary"),
    )
    ui_box.add_row(" ")

    # =========================================================================
    # Card 3: Skills & System Contexts
    # =========================================================================
    skills = list_skills(cfg)
    sk_box = Box(
        t("cc_ai.box_skills", p0=len(skills)),
        icon="\uf02d",
        actions=[
            ActionBtn(t("cc_ai.btn_new_skill"), "cc_ai:skill_new_prompt", tone="apply"),
            ActionBtn(t("cc_ai.btn_open_skills_dir"), "cc_ai:open_skills_dir", tone="neutral"),
        ],
        highlighted=False,
    )
    sk_box.add_row(" ")

    dl_on = bool(ctx_cfg.get("enable_ncui_deeplinks", True))
    sk_box.add_kv(
        t("cc_ai.kv_deeplinks"),
        f"{SelectPill(t('cc_ai.state_on'), 'cc_ai:deeplinks:1', selected=dl_on)} "
        f"{SelectPill(t('cc_ai.state_off'), 'cc_ai:deeplinks:0', selected=not dl_on)}",
        key_width=16,
    )

    cp = str(ctx_cfg.get("custom_system_prompt") or "").strip()
    cp_acts = [
        Txt(canvas.truncate_plain(cp, 34) if cp else t("cc_ai.unset"), role="focus_val" if cp else "inactive"),
        ActionBtn(t("cc_ai.btn_edit"), "cc_ai:custom_prompt_edit", tone="neutral"),
    ]
    if cp:
        cp_acts.append(ActionBtn(t("cc_ai.btn_clear"), "cc_ai:custom_prompt_clear", tone="danger_soft"))
    sk_box.add_kv(t("cc_ai.kv_custom_prompt"), " ".join(cp_acts), key_width=16)

    if skills:
        mc_sk = max(len(t("cc_ai.btn_enable")), len(t("cc_ai.btn_disable")))
        s_rows = []
        for sk in skills:
            sid = sk["id"]
            en = bool(sk["enabled"])
            acts = [
                ActionBtn(
                    t("cc_ai.btn_disable") if en else t("cc_ai.btn_enable"),
                    f"cc_ai:skill_toggle:{sid}",
                    tone="warn" if en else "apply",
                    min_chars=mc_sk,
                ),
                ActionBtn(t("cc_ai.btn_open_file"), f"cc_ai:skill_open:{sid}", tone="neutral"),
            ]
            if sk["source"] == "user":
                acts.append(ActionBtn(t("cc_ai.btn_remove"), f"cc_ai:skill_rm:{sid}", tone="danger_soft"))
            s_rows.append([
                Txt(sk["title"], role="focus"),
                Txt(sk["source"].upper(), role="schema"),
                StateBadge(en, t("cc_ai.state_active"), t("cc_ai.state_off"), on_tone="ok"),
                " ".join(acts),
            ])
        sk_box.add_table(
            headers=[t("cc_ai.col_skill"), t("cc_ai.col_source"), t("cc_ai.col_state"), t("cc_ai.col_actions")],
            widths=["flex", 9, 11, 24],
            rows=s_rows,
            aligns=["left", "left", "left", "right"],
        )

    def _render_storage_dirs(b: Box) -> None:
        b.add_kv(
            t("cc_ai.kv_images_dir"),
            f"{Txt(canvas.truncate_plain(str(tools_cfg.get('save_images_dir', '')), 38), role='focus_val')} "
            f"{ActionBtn(t('cc_ai.btn_edit'), 'cc_ai:img_dir_prompt', tone='neutral')}",
            key_width=16,
        )
        b.add_kv(
            t("cc_ai.kv_research_dir"),
            f"{Txt(canvas.truncate_plain(str(tools_cfg.get('save_research_dir', '')), 38), role='focus_val')} "
            f"{ActionBtn(t('cc_ai.btn_edit'), 'cc_ai:dr_dir_prompt', tone='neutral')}",
            key_width=16,
        )
        b.add_kv(
            t("cc_ai.kv_live_context"),
            f"{ActionBtn(t('cc_ai.btn_open_context'), 'cc_ai:open_context_md', tone='neutral')} "
            f"{ActionBtn(t('cc_ai.btn_open_memory'), 'cc_ai:open_memory_dir', tone='neutral')}",
            key_width=16,
        )

    sk_box.add_collapsible(
        cc_panel,
        "cc_ai_storage_paths",
        Txt(t("cc_ai.fold_storage"), role="focus"),
        _render_storage_dirs,
        label_is_markup=True,
        summary=t("cc_ai.fold_storage_summary"),
    )
    sk_box.add_row(" ")

    # =========================================================================
    # Card 4: Observable Tmux Sandbox & SSH Access
    # =========================================================================
    caps = probe_isolation_caps()
    lanes = get_tmux_broker().list_lanes()
    worker_up = is_worker_alive()
    if perm_cfg["use_bwrap"] and not caps["bwrap"]:
        iso_badge = Badge(t("cc_ai.badge_userns_warn"), style="warn")
    elif caps["bwrap"] and caps["cgroup"]:
        iso_badge = StateBadge(True, t("cc_ai.badge_sandbox_ok"), on_tone="ok")
    else:
        iso_badge = StateBadge(caps["tmux"], t("cc_ai.badge_tmux_only"), t("cc_ai.badge_no_tmux"), on_tone="ok")

    perm_hdr_acts = [iso_badge]
    if lanes:
        perm_hdr_acts.append(ActionBtn(t("cc_ai.btn_stop_lanes"), "cc_ai:lanes_stop_all", tone="warn"))
        perm_hdr_acts.append(ActionBtn(t("cc_ai.btn_kill_lanes"), "cc_ai:lanes_kill_all", tone="danger_soft"))

    perm_box = Box(t("cc_ai.box_execution"), icon="\uf120", actions=perm_hdr_acts, highlighted=False)
    perm_box.add_row(" ")

    loc_p = str(perm_cfg.get("local") or "off")
    loc_pills = " ".join(
        SelectPill(t(f"cc_ai.perm_{pl}"), f"cc_ai:perm_local:{pl}", selected=(loc_p == pl))
        for pl in PERM_LEVELS
    )
    perm_box.add_kv(t("cc_ai.kv_local_access"), loc_pills, key_width=16)

    bw_on = bool(perm_cfg.get("use_bwrap", True))
    cg_on = bool(perm_cfg.get("use_cgroup", True))
    perm_box.add_kv(
        t("cc_ai.kv_sandbox"),
        f"{SelectPill(t('cc_ai.iso_bwrap'), 'cc_ai:use_bwrap:' + ('0' if bw_on else '1'), selected=bw_on)} "
        f"{SelectPill(t('cc_ai.iso_cgroup'), 'cc_ai:use_cgroup:' + ('0' if cg_on else '1'), selected=cg_on)}",
        right_markup=Txt(
            t("cc_ai.worker_up") if worker_up else t("cc_ai.worker_idle"),
            role="vitality" if worker_up else "schema",
        ),
        key_width=16,
    )

    max_l = int(perm_cfg.get("max_parallel_lanes", 4))
    lane_pills = " ".join(
        SelectPill(str(n), f"cc_ai:max_lanes:{n}", selected=(max_l == n))
        for n in (1, 2, 3, 4, 6)
    )
    perm_box.add_kv(
        t("cc_ai.kv_parallel_lanes"),
        lane_pills,
        right_markup=ActionBtn(t("cc_ai.btn_restart_worker"), "cc_ai:worker_restart", tone="neutral"),
        key_width=16,
    )

    if lanes:
        perm_box.add_section(t("cc_ai.sub_active_lanes", p0=len(lanes)))
        l_rows = []
        for ln in lanes:
            lid = ln["id"]
            st = StateBadge(True, t("cc_ai.lane_busy"), on_tone="ok") if ln.get("busy") else StateBadge(False, "", t("cc_ai.lane_idle"))
            l_rows.append([
                Txt(lid, role="focus"),
                Txt(str(ln.get("target") or "local"), role="focus_val"),
                Txt(f"{ln.get('sandbox', '')} · {ln.get('pids', 0)} PID", role="schema"),
                st,
                f"{ActionBtn(t('cc_ai.btn_stop'), f'cc_ai:lane_stop:{lid}', tone='warn')} "
                f"{ActionBtn(t('cc_ai.btn_kill'), f'cc_ai:lane_kill:{lid}', tone='danger_soft')}",
            ])
        perm_box.add_table(
            headers=[t("cc_ai.col_lane"), t("cc_ai.col_target"), t("cc_ai.col_sandbox"), t("cc_ai.col_state"), t("cc_ai.col_actions")],
            widths=[11, 13, "flex", 9, 15],
            rows=l_rows,
            aligns=["left", "left", "left", "left", "right"],
        )

    ssh_hosts = discover_ssh_hosts(cfg)
    perm_box.add_section(
        t("cc_ai.sub_ssh_hosts", p0=len(ssh_hosts)),
        actions=[ActionBtn(t("cc_ai.btn_add_ssh"), "cc_ai:ssh_add_prompt", tone="apply")],
    )
    if ssh_hosts:
        h_rows = []
        for h in ssh_hosts:
            al = h["alias"]
            dest = f"{h['user']}@{h['hostname']}" if h.get("user") else str(h["hostname"])
            if int(h.get("port", 22)) != 22:
                dest += f":{h['port']}"
            p_lvl = h["perm"]
            p_pill = CyclePill(t(f"cc_ai.perm_{p_lvl}"), f"cc_ai:ssh_cycle:{al}", active=(p_lvl != "off"))
            acts = [ActionBtn(t("cc_ai.btn_test"), f"cc_ai:ssh_test:{al}", tone="neutral")]
            if h.get("custom"):
                acts.append(ActionBtn(t("cc_ai.btn_remove"), f"cc_ai:ssh_rm:{al}", tone="danger_soft"))
            h_rows.append([
                Txt(al, role="focus"),
                Txt(canvas.truncate_plain(dest, 24), role="focus_val"),
                p_pill,
                " ".join(acts),
            ])
        perm_box.add_table(
            headers=[t("cc_ai.col_host"), t("cc_ai.col_dest"), t("cc_ai.col_perm"), t("cc_ai.col_actions")],
            widths=[14, "flex", 17, 17],
            rows=h_rows,
            aligns=["left", "left", "left", "right"],
        )
    else:
        perm_box.add_row(f"  {Txt(t('cc_ai.no_ssh_hint'), role='inactive')}")

    def _render_audit_and_prefixes(b: Box) -> None:
        a_ok, a_cnt, a_brk = verify_audit_chain()
        a_badge = (
            StateBadge(True, t("cc_ai.audit_valid", p0=a_cnt), on_tone="ok")
            if a_ok
            else Badge(t("cc_ai.audit_broken", p0=a_brk), style="err")
        )
        b.add_kv(
            t("cc_ai.kv_audit_chain"),
            f"{a_badge}  {ActionBtn(t('cc_ai.btn_verify_chain'), 'cc_ai:audit_verify', tone='neutral')}",
            key_width=16,
        )

        saved_rules = list_saved_permissions()
        sp_acts = [ActionBtn(t("cc_ai.btn_clear_all"), "cc_ai:saved_perms_clear", tone="danger_soft")] if saved_rules else []
        b.add_section(t("cc_ai.sub_saved_perms", p0=len(saved_rules)), actions=sp_acts)
        if saved_rules:
            p_rows = [
                [
                    Txt(str(r["target"]), role="focus"),
                    Txt(str(r["pattern"]), role="focus_val"),
                    ActionBtn(t("cc_ai.btn_remove"), f"cc_ai:saved_perm_rm:{r['id']}", tone="danger_soft"),
                ]
                for r in saved_rules[:10]
            ]
            b.add_table(
                headers=[t("cc_ai.col_target"), t("cc_ai.col_pattern"), t("cc_ai.col_actions")],
                widths=[14, "flex", 12],
                rows=p_rows,
                aligns=["left", "left", "right"],
            )
        else:
            b.add_row(f"  {Txt(t('cc_ai.no_saved_perms'), role='inactive')}")

        recent_a = list_recent_audit(6)
        b.add_section(t("cc_ai.sub_recent_audit", p0=len(recent_a)))
        if recent_a:
            a_rows = [
                [
                    Txt(str(e["target"]), role="focus"),
                    Txt(str(e["action"]), role="focus_val"),
                    Txt(canvas.truncate_plain(str(e["outcome"]), 18), role="schema"),
                    Txt(str(e["hash"]), role="inactive"),
                ]
                for e in recent_a
            ]
            b.add_table(
                headers=[t("cc_ai.col_target"), t("cc_ai.col_action"), t("cc_ai.col_outcome"), t("cc_ai.col_hash")],
                widths=[12, 16, "flex", 12],
                rows=a_rows,
                aligns=["left", "left", "left", "right"],
            )
        else:
            b.add_row(f"  {Txt(t('cc_ai.no_audit_entries'), role='inactive')}")

    perm_box.add_collapsible(
        cc_panel,
        "cc_ai_audit_perms",
        Txt(t("cc_ai.fold_audit_perms"), role="focus"),
        _render_audit_and_prefixes,
        label_is_markup=True,
        summary=t("cc_ai.fold_audit_summary"),
    )

    perm_box.add_row(" ")

    sync_boxes_width([prov_box, ui_box, sk_box, perm_box], canvas, cols)
    cards.extend([prov_box, ui_box, sk_box, perm_box])
    return cards
