#!/usr/bin/env python3
"""NC-UI Control Center Tab: AI Assistant (`TOOLS & UTILITIES -> AI Assistant`)."""

from __future__ import annotations

import time

from core.ai_config import (
    PERM_LEVELS,
    PINNED_MODES,
    discover_ssh_hosts,
    get_available_models,
    get_effective_model_prefs,
    get_models_synced_ts,
    get_provider_cfg,
    get_provider_tool_default,
    is_provider_ready,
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
from ui.canvas import Canvas
from ui.kit import (
    ActionBtn,
    Badge,
    Box,
    CyclePill,
    SelectPill,
    StateBadge,
    Txt,
    feedback_cards,
    sync_boxes_width,
)


def _fmt_tok(n: int) -> str:
    if n >= 1_000_000:
        return f"{n / 1_000_000.0:.1f}M"
    if n >= 1000:
        return f"{n / 1000.0:.1f}k"
    return str(int(n))


def build_cards(cc_panel, canvas: Canvas) -> list:
    cols = canvas.inner_cols
    cards = feedback_cards("cc_ai", "cc_ai.status_title")
    cfg = load_ai_cfg()
    prov_cfg = cfg["provider"]
    ui_cfg = cfg["ui"]
    tools_cfg = cfg["tools"]
    ctx_cfg = cfg["context"]
    perm_cfg = cfg["permissions"]

    provs = discover_providers()
    active_pid = str(prov_cfg.get("active") or "")
    if active_pid not in provs and provs:
        active_pid = next(iter(provs.keys()))
    active_prov = provs.get(active_pid)
    auth_mode = str(getattr(active_prov, "auth_mode", "api_key") or "api_key") if active_prov else "api_key"
    p_cfg = get_provider_cfg(cfg, active_pid)

    prefs = (
        get_effective_model_prefs(cfg, active_pid)
        if active_prov
        else {"default_model": "", "pinned_models": [], "image_model": "", "voice_model": "", "deep_research_agent": ""}
    )
    stored_keys = list_api_keys(active_pid) if active_pid else []
    eff_keys = resolve_api_keys_for_request(active_pid) if (active_prov and auth_mode == "api_key") else []
    avail_models = get_available_models(cfg, provider_id=active_pid) if active_prov else []

    # =========================================================================
    # Card 1: Active Provider Module, Models & Credentials
    # =========================================================================
    if active_prov is None:
        key_badge = Badge(t("cc_ai.state_no_provider"), style="warn")
    elif auth_mode == "none":
        key_badge = StateBadge(True, t("cc_ai.state_local_prov"), on_tone="ok")
    elif is_provider_ready(cfg, active_prov):
        key_badge = StateBadge(True, t("cc_ai.state_ready"), on_tone="ok")
    else:
        key_badge = Badge(t("cc_ai.state_no_key"), style="warn")

    prov_hdr_acts = [
        key_badge,
        ActionBtn(f"\uf021 {t('cc_ai.btn_sync_models')}", "cc_ai:sync_models", tone="neutral"),
        ActionBtn(t("cc_ai.btn_jump_interface"), "cc:section:personalization:ai", tone="neutral"),
        ActionBtn(f"\uf086 {t('cc_ai.btn_open_chat')}", "cc_ai:open_chat", tone="apply"),
    ]
    prov_box = Box(
        t("cc_ai.box_provider"),
        icon="\U000f0674",
        actions=prov_hdr_acts,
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

    if active_prov is not None:
        cur_model = str(prefs.get("default_model") or "")
        pinned = list(prefs.get("pinned_models") or [])
        if cur_model and cur_model not in pinned:
            pinned.insert(0, cur_model)
        mod_pills = " ".join(
            SelectPill(short_model_name(mid, cfg, provider_id=active_pid), f"cc_ai:model:{mid}", selected=(mid == cur_model))
            for mid in pinned[:4]
        ) or Txt(t("cc_ai.unset"), role="inactive")
        prov_box.add_kv(t("cc_ai.kv_default_model"), mod_pills, key_width=16)

        t_levels = active_prov.get_thinking_levels()
        if t_levels:
            tlvl = str(p_cfg.get("thinking_level") or "medium")
            think_pills = " ".join(
                SelectPill(t(f"cc_ai.think_{lv}"), f"cc_ai:think_lvl:{lv}", selected=(tlvl == lv))
                for lv in t_levels
            )
            prov_box.add_kv(t("cc_ai.kv_thinking"), think_pills, key_width=16)

        toggle_tools = [it for it in active_prov.get_native_tools() if it.get("kind") == "toggle"]
        if toggle_tools:
            pt_pills = " ".join(
                SelectPill(
                    t(str(it.get("label_key"))) if it.get("label_key") else str(it.get("label") or it["id"]),
                    f"cc_ai:prov_tool:{it['id']}",
                    selected=get_provider_tool_default(cfg, active_prov, str(it["id"])),
                )
                for it in toggle_tools
            )
            prov_box.add_kv(t("cc_ai.kv_provider_tools"), pt_pills, key_width=16)

        for opt in getattr(active_prov, "extra_settings", ()) or ():
            okey = str(opt.get("key") or "")
            if not okey:
                continue
            olbl = t(str(opt["label_key"])) if opt.get("label_key") else str(opt.get("label") or okey)
            cur_val = str((p_cfg.get("options") or {}).get(okey) or opt.get("default") or "")
            if opt.get("type") == "choice" and opt.get("choices"):
                ch_pills = " ".join(
                    SelectPill(str(ch), f"cc_ai:prov_opt:{okey}:{ch}", selected=(cur_val == str(ch)))
                    for ch in opt["choices"]
                )
                prov_box.add_kv(olbl, ch_pills, key_width=16)
            else:
                disp = canvas.truncate_plain(cur_val, 36) if cur_val else t("cc_ai.unset")
                prov_box.add_kv(
                    olbl,
                    f"{Txt(disp, role='focus_val' if cur_val else 'inactive')} "
                    f"{ActionBtn(t('cc_ai.btn_edit'), f'cc_ai:prov_opt_prompt:{okey}', tone='neutral')}",
                    key_width=16,
                )

        if auth_mode == "api_key":
            fo_on = bool(p_cfg.get("auto_failover_429", True))
            fo_pills = (
                f"{SelectPill(t('cc_ai.failover_on'), 'cc_ai:failover429:1', selected=fo_on)} "
                f"{SelectPill(t('cc_ai.failover_off'), 'cc_ai:failover429:0', selected=not fo_on)}"
            )
            key_summary = (
                Txt(t("cc_ai.keys_count_env", p0=eff_keys[0]["label"]), role="schema")
                if (not stored_keys and eff_keys)
                else Txt(t("cc_ai.keys_count", p0=len(stored_keys)), role="schema")
            )
            prov_box.add_kv(t("cc_ai.kv_failover"), fo_pills, right_markup=key_summary, key_width=16)

        us = get_usage_summary_db(30)
        prov_box.add_kv(
            t("cc_ai.kv_usage_30d"),
            Txt(
                t(
                    "cc_ai.usage_summary",
                    p0=int(us.get("requests") or 0),
                    p1=_fmt_tok(int(us.get("in_tokens") or 0)),
                    p2=_fmt_tok(int(us.get("out_tokens") or 0)),
                    p3=int(us.get("cache_hit_pct") or 0),
                ),
                role="focus_val",
            ),
            key_width=16,
        )

        # Collapsible 1: API Keys (shown only when provider uses API keys)
        if auth_mode == "api_key":
            def _render_keys(b: Box) -> None:
                if stored_keys:
                    mc_tog = max(len(t("cc_ai.btn_enable")), len(t("cc_ai.btn_disable")))
                    k_rows = []
                    for krec in stored_keys:
                        kid = str(krec.get("id") or "")
                        en = bool(krec.get("enabled", True))
                        pri = bool(krec.get("primary", False))
                        st = (
                            StateBadge(True, t("cc_ai.key_primary"), on_tone="ok")
                            if pri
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
                            Txt(str(krec.get("label") or "-"), role="focus"),
                            Txt(mask_api_key(str(krec.get("key") or "")), role="focus_val"),
                            st,
                            " ".join(acts),
                        ])
                    b.add_table(
                        headers=[t("cc_ai.col_label"), t("cc_ai.col_key"), t("cc_ai.col_state"), t("cc_ai.col_actions")],
                        widths=["flex", 14, 11, 24],
                        rows=k_rows,
                        aligns=["left", "left", "left", "right"],
                    )
                else:
                    b.add_row(f"  {Txt(t('cc_ai.no_keys_hint'), role='inactive')}")

            prov_box.add_collapsible(
                cc_panel,
                "cc_ai_keys",
                t("cc_ai.fold_api_keys"),
                _render_keys,
                actions=[ActionBtn(t("cc_ai.btn_add_key"), "cc_ai:key_add_prompt", tone="apply")],
                summary=t("cc_ai.fold_api_keys_summary", p0=len(stored_keys)),
            )

        # Collapsible 2: Specialized Models & Catalog Pinning
        spec_slots = active_prov.get_specialized_slots()

        def _render_catalog_pins(b: Box) -> None:
            for slot in spec_slots:
                skey = str(slot.get("key") or "")
                if not skey:
                    continue
                slbl = t(str(slot["label_key"])) if slot.get("label_key") else str(slot.get("label") or skey)
                sval = str(prefs.get(skey) or "")
                b.add_kv(
                    slbl,
                    f"{Txt(sval or t('cc_ai.unset'), role='focus_val' if sval else 'inactive')} "
                    f"{ActionBtn(t('cc_ai.btn_edit'), f'cc_ai:spec_prompt:{skey}', tone='neutral')}",
                    key_width=16,
                )

            asym = bool(prov_cfg.get("auto_sync_models", True))
            pmode = str(p_cfg.get("pinned_mode") or "auto")
            synced_ts = get_models_synced_ts(active_pid)
            sync_age = (
                t("cc_ai.synced_never")
                if not synced_ts
                else (
                    t("cc_ai.synced_ago_m", p0=max(1, int((time.time() - synced_ts) // 60)))
                    if (time.time() - synced_ts) < 3600
                    else t("cc_ai.synced_ago_h", p0=int((time.time() - synced_ts) // 3600))
                )
            )
            b.add_kv(
                t("cc_ai.kv_auto_sync"),
                f"{SelectPill(t('cc_ai.sync_auto_24h'), 'cc_ai:auto_sync:1', selected=asym)} "
                f"{SelectPill(t('cc_ai.sync_manual'), 'cc_ai:auto_sync:0', selected=not asym)}",
                right_markup=Txt(sync_age, role="schema"),
                key_width=16,
            )
            b.add_kv(
                t("cc_ai.kv_pin_mode"),
                " ".join(SelectPill(t(f"cc_ai.pin_mode_{pm}"), f"cc_ai:pin_mode:{pm}", selected=(pmode == pm)) for pm in PINNED_MODES),
                key_width=16,
            )
            if avail_models:
                pinned_set = set(prefs.get("pinned_models") or [])
                mc_pin = max(len(t("cc_ai.btn_pin")), len(t("cc_ai.btn_unpin")))
                m_rows = []
                for m in avail_models[:16]:
                    mid = str(m.get("id") or "")
                    is_p = mid in pinned_set
                    m_rows.append([
                        Txt(mid, role="focus" if is_p else "focus_val"),
                        Txt(str(m.get("short") or mid), role="schema"),
                        StateBadge(is_p, t("cc_ai.state_pinned"), t("cc_ai.state_hidden"), on_tone="ok"),
                        ActionBtn(
                            t("cc_ai.btn_unpin") if is_p else t("cc_ai.btn_pin"),
                            f"cc_ai:pin_model:{mid}",
                            tone="warn" if is_p else "apply",
                            min_chars=mc_pin,
                        ),
                    ])
                b.add_table(
                    headers=[t("cc_ai.col_model_id"), t("cc_ai.col_short"), t("cc_ai.col_selector"), t("cc_ai.col_actions")],
                    widths=["flex", 13, 10, 11],
                    rows=m_rows,
                    aligns=["left", "left", "left", "right"],
                )

        prov_box.add_collapsible(
            cc_panel,
            "cc_ai_catalog_pins",
            t("cc_ai.fold_catalog_pins", p0=len(avail_models)),
            _render_catalog_pins,
            summary=t("cc_ai.fold_catalog_summary", p0=len(spec_slots), p1=len(prefs.get("pinned_models") or [])),
        )

    prov_box.add_row(" ")

    # =========================================================================
    # Card 2: Assistant Behavior, Context & Storage (Provider-Agnostic)
    # =========================================================================
    beh_box = Box(t("cc_ai.box_behavior_storage"), icon="\uf121", highlighted=False)
    beh_box.add_row(" ")

    ep = bool(ui_cfg.get("ephemeral_default", False))
    beh_box.add_kv(
        t("cc_ai.kv_incognito_def"),
        f"{SelectPill(t('cc_ai.state_on'), 'cc_ai:ephemeral:1', selected=ep)} "
        f"{SelectPill(t('cc_ai.state_off'), 'cc_ai:ephemeral:0', selected=not ep)}",
        key_width=16,
    )

    gl_on = bool(tools_cfg.get("default_guided_learning", False))
    beh_box.add_kv(
        t("cc_ai.kv_guided_def"),
        f"{SelectPill(t('cc_ai.state_on'), 'cc_ai:guided_def:1', selected=gl_on)} "
        f"{SelectPill(t('cc_ai.state_off'), 'cc_ai:guided_def:0', selected=not gl_on)}",
        key_width=16,
    )

    dl = bool(ctx_cfg.get("enable_ncui_deeplinks", True))
    beh_box.add_kv(
        t("cc_ai.kv_deeplinks"),
        f"{SelectPill(t('cc_ai.state_on'), 'cc_ai:deeplinks:1', selected=dl)} "
        f"{SelectPill(t('cc_ai.state_off'), 'cc_ai:deeplinks:0', selected=not dl)}",
        key_width=16,
    )

    c_pr = str(ctx_cfg.get("custom_system_prompt") or "").strip()
    pr_acts = [ActionBtn(t("cc_ai.btn_edit"), "cc_ai:custom_prompt_edit", tone="neutral")]
    if c_pr:
        pr_acts.append(ActionBtn(t("cc_ai.btn_clear"), "cc_ai:custom_prompt_clear", tone="danger_soft"))
    beh_box.add_kv(
        t("cc_ai.kv_custom_prompt"),
        f"{Txt(canvas.truncate_plain(c_pr, 38), role='focus_val') if c_pr else Txt(t('cc_ai.unset'), role='inactive')} "
        f"{' '.join(pr_acts)}",
        key_width=16,
    )

    any_img_cap = any(p.has_cap("image_generation") for p in provs.values())
    any_dr_cap = any(p.has_cap("deep_research") for p in provs.values())

    def _render_storage_dirs(b: Box) -> None:
        if any_img_cap:
            b.add_kv(
                t("cc_ai.kv_images_dir"),
                f"{Txt(canvas.truncate_plain(str(tools_cfg.get('save_images_dir', '')), 38), role='focus_val')} "
                f"{ActionBtn(t('cc_ai.btn_edit'), 'cc_ai:img_dir_prompt', tone='neutral')}",
                key_width=16,
            )
        if any_dr_cap:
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

    beh_box.add_collapsible(
        cc_panel,
        "cc_ai_storage_paths",
        t("cc_ai.fold_storage"),
        _render_storage_dirs,
        summary=t("cc_ai.fold_storage_mem_summary"),
    )
    beh_box.add_row(" ")

    # =========================================================================
    # Card 3: Skills Library (Provider-Agnostic)
    # =========================================================================
    skills = list_skills(cfg)
    sk_box = Box(
        t("cc_ai.box_skills_only", p0=len(skills)),
        icon="\uf02d",
        actions=[
            ActionBtn(t("cc_ai.btn_new_skill"), "cc_ai:skill_new_prompt", tone="apply"),
            ActionBtn(t("cc_ai.btn_open_skills_dir"), "cc_ai:open_skills_dir", tone="neutral"),
        ],
        highlighted=False,
    )
    sk_box.add_row(" ")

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
    sk_box.add_row(" ")

    # =========================================================================
    # Card 4: Observable Tmux Sandbox, Execution Limits & SSH Access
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
    disp_on = bool(perm_cfg.get("allow_display_in_lanes", False))
    perm_box.add_kv(
        t("cc_ai.kv_sandbox"),
        f"{SelectPill(t('cc_ai.iso_bwrap'), 'cc_ai:use_bwrap:' + ('0' if bw_on else '1'), selected=bw_on)} "
        f"{SelectPill(t('cc_ai.iso_cgroup'), 'cc_ai:use_cgroup:' + ('0' if cg_on else '1'), selected=cg_on)} "
        f"{SelectPill(t('cc_ai.iso_wayland'), 'cc_ai:allow_display:' + ('0' if disp_on else '1'), selected=disp_on)}",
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

    cmd_to = int(perm_cfg.get("command_timeout_s", 120))
    idle_to = int(perm_cfg.get("idle_timeout_s", 45))
    cmd_pills = " ".join(
        SelectPill(f"{sec}s", f"cc_ai:cmd_timeout:{sec}", selected=(cmd_to == sec))
        for sec in (60, 120, 300, 600)
    )
    idle_pills = " ".join(
        SelectPill(
            t("cc_ai.timeout_off") if sec == 0 else f"{sec}s",
            f"cc_ai:idle_timeout:{sec}",
            selected=(idle_to == sec),
        )
        for sec in (15, 45, 90, 0)
    )
    perm_box.add_kv(
        t("cc_ai.kv_exec_limits"),
        f"{Txt(t('cc_ai.limit_cmd_lbl'), role='schema')} {cmd_pills}  "
        f"{Txt(t('cc_ai.limit_idle_lbl'), role='schema')} {idle_pills}",
        key_width=16,
    )

    perm_box.add_section(t("cc_ai.sub_active_lanes", p0=len(lanes)))
    if lanes:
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
    else:
        perm_box.add_row(f"  {Txt(t('cc_ai.no_lanes_hint'), role='inactive')}")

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
        t("cc_ai.fold_audit_perms"),
        _render_audit_and_prefixes,
        summary=t("cc_ai.fold_audit_summary"),
    )
    perm_box.add_row(" ")

    sync_boxes_width([prov_box, beh_box, sk_box, perm_box], canvas, cols)
    cards.extend([prov_box, beh_box, sk_box, perm_box])
    return cards
