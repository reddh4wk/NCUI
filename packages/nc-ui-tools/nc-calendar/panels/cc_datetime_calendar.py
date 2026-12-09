#!/usr/bin/env python3
"""NC-UI Control Center Tab: Date & Time -> Calendar & Events (`cc_datetime_calendar.py`)."""

import time
from core.i18n import t
from ui.canvas import Canvas
from ui.kit import ActionBtn, Badge, Box, InlineField, SelectPill, StateBadge, SwatchTxt, Txt
from ui.widgets import AsciiCard
from panels.cc_calendar_cairo import CalendarHeroWidget
from panels.cc_engine_calendar import (
    GCAL_SCOPE_EVENTS,
    GCAL_SCOPE_READONLY,
    LOCAL_CAL_COLOR,
    _feedback_cards,
    get_active_write_target,
    get_calendar_horizon_telemetry,
    get_client_id_masked,
    get_db_stats,
    get_gcal_calendars,
    get_gcal_email,
    get_gcal_last_err,
    get_gcal_last_sync,
    get_reminder_minutes,
    get_sync_interval_min,
    get_token_backend,
    get_view_filter,
    get_writable_targets,
    has_both_sources,
    has_custom_client_config,
    is_calendar_initialized,
    is_gcal_auth_pending,
    is_gcal_connected,
    is_gcal_enabled,
    is_gcal_writable,
    is_local_enabled,
)


def _build_backup_table(b: Box) -> None:
    b.add_table(
        headers=[
            t("cc_calendar.col_operation"),
            t("cc_calendar.col_format"),
            t("cc_calendar.col_pipeline"),
            t("cc_calendar.col_actions"),
        ],
        widths=[17, 19, "flex", 17],
        rows=[
            [
                Txt(t("cc_calendar.op_export"), role="focus"),
                Txt("iCalendar (.ics)", role="val"),
                Txt(t("cc_calendar.pipe_ics_exp"), role="schema"),
                ActionBtn(t("cc_calendar.export_ics"), "cc_cal:export_ics", tone="neutral"),
            ],
            [
                Txt(t("cc_calendar.op_import"), role="focus"),
                Txt("iCalendar (.ics)", role="val"),
                Txt(t("cc_calendar.pipe_ics_imp"), role="schema"),
                ActionBtn(t("cc_calendar.import_ics"), "cc_cal:import_ics", tone="apply"),
            ],
            [
                Txt(t("cc_calendar.op_export"), role="focus"),
                Txt("SQLite (.db)", role="val"),
                Txt(t("cc_calendar.pipe_db_exp"), role="schema"),
                ActionBtn(t("cc_calendar.export_db"), "cc_cal:export_db", tone="neutral"),
            ],
            [
                Txt(t("cc_calendar.op_import"), role="focus"),
                Txt("SQLite (.db)", role="val"),
                Txt(t("cc_calendar.pipe_db_imp"), role="schema"),
                ActionBtn(t("cc_calendar.import_db"), "cc_cal:import_db", tone="neutral"),
            ],
        ],
        aligns=["left", "left", "left", "right"],
    )


def _build_oauth_advanced(b: Box, g_custom: bool) -> None:
    mode_lbl = t("cc_calendar.gcal_mode_custom") if g_custom else t("cc_calendar.gcal_mode_relay")
    b.add_kv(
        t("cc_calendar.gcal_auth_endpoint"),
        f"{Txt(mode_lbl, role='focus')}  {Txt(get_client_id_masked(), role='schema')}",
        key_width=16,
    )
    b.add_kv(
        t("cc_calendar.gcal_scopes_lbl"),
        Txt(f"{GCAL_SCOPE_EVENTS.rsplit('/', 1)[-1]} · {GCAL_SCOPE_READONLY.rsplit('/', 1)[-1]}", role="schema"),
        key_width=16,
    )
    adv_btns = ActionBtn(t("cc_calendar.gcal_import_json_btn"), "cc_cal:gcal_import_json", tone="neutral")
    if g_custom:
        adv_btns += f"  {ActionBtn(t('cc_calendar.gcal_reset_relay_btn'), 'cc_cal:gcal_remove_json', tone='warn')}"
    b.add_kv(t("cc_calendar.gcal_selfhost_lbl"), adv_btns, key_width=16)
    b.add_row(f"  {Txt(t('cc_calendar.gcal_privacy_note'), role='schema')}")


def build_cards(cc_panel, canvas: Canvas) -> list:
    init_ok = is_calendar_initialized()
    loc_on = is_local_enabled()
    g_conn = is_gcal_connected()
    g_on = is_gcal_enabled()
    g_pending_auth = is_gcal_auth_pending()
    stats = get_db_stats()
    hz = get_calendar_horizon_telemetry(days=7)
    g_cals = get_gcal_calendars()
    g_email = get_gcal_email()
    g_err = get_gcal_last_err()
    g_last = get_gcal_last_sync()
    g_custom = has_custom_client_config()
    g_writable = is_gcal_writable()
    sync_mins = get_sync_interval_min()
    sync_str = time.strftime("%H:%M:%S", time.localtime(g_last)) if g_last > 0 else t("cc_calendar.never")
    rem_mins = get_reminder_minutes()
    targets = get_writable_targets()
    active_tgt = get_active_write_target()
    both_on = has_both_sources()
    cur_flt = get_view_filter()

    cards = _feedback_cards()

    # ── CARD 1: Adaptive Cairo Hero (Onboarding vs Live 3-Zone Dashboard) ──
    if g_pending_auth:
        hdr_acts = [
            Badge(t("cc_calendar.gcal_authorizing"), style="warn"),
            ActionBtn(t("common.cancel"), "cc_cal:gcal_cancel_auth", tone="danger_soft"),
        ]
    elif not init_ok:
        hdr_acts = [Badge(t("cc_calendar.hero_not_setup"), style="warn")]
    else:
        if stats["pending"] > 0:
            st_b = Badge(t("cc_calendar.pending_badge", p0=stats["pending"]), style="warn")
        else:
            st_b = StateBadge(True, t("cc_calendar.status_active"), on_tone="ok")
        hdr_acts = [st_b]
        if targets:
            hdr_acts.append(ActionBtn(t("cc_calendar.new_event_btn"), "cc_cal:add_event", tone="apply"))
        if g_on:
            hdr_acts.append(ActionBtn(t("cc_calendar.sync_short"), "cc_cal:sync_now", tone="neutral"))

    hero_title = t("cc_calendar.hero_card_title_active") if init_ok else t("cc_calendar.hero_card_title_setup")
    i_hdr = Box(hero_title, icon="\uf073", actions=hdr_acts, highlighted=False)
    i_hdr.add_row(" ")

    i_foot = Box("", highlighted=False)
    if not init_ok:
        i_foot.add_row(" ")
        if g_pending_auth:
            left_cta = f"  {Txt(t('cc_calendar.gcal_auth_wait_hint'), role='attention')}"
            right_cta = ActionBtn(t("common.cancel"), "cc_cal:gcal_cancel_auth", tone="danger_soft")
        else:
            left_cta = (
                f"  {ActionBtn(t('cc_calendar.gcal_connect_btn'), 'cc_cal:gcal_connect', tone='apply')}"
                f"  {ActionBtn(t('cc_calendar.hero_enable_local'), 'cc_cal:toggle_local', tone='neutral')}"
            )
            right_cta = ActionBtn(t("cc_calendar.import_ics"), "cc_cal:import_ics", tone="neutral")
        i_foot.add_row(left_cta, right_markup=right_cta)
        i_foot.add_row(" ")
    elif both_on or len(targets) > 1:
        i_foot.add_row(" ")
        if both_on:
            flt_pills = "  ".join(
                SelectPill(t(lbl_k), f"cc_cal:filter:{fid}", selected=(cur_flt == fid))
                for fid, lbl_k in (
                    ("all", "cc_calendar.filter_all"),
                    ("google", "cc_calendar.filter_google"),
                    ("local", "cc_calendar.filter_local"),
                )
            )
            i_foot.add_kv(t("cc_calendar.visible_calendars"), flt_pills, key_width=15)
        if len(targets) > 1:
            t_pills = []
            for tgt in targets[:5]:
                lbl = canvas.truncate_plain(tgt["name"], 15)
                tkey = tgt["key"]
                is_sel = bool(active_tgt and active_tgt["key"] == tkey)
                t_pills.append(
                    f"{SwatchTxt(tgt['color'], show_hex=False)} "
                    f"{SelectPill(lbl, f'cc_cal:target:{tkey}', selected=is_sel)}"
                )
            i_foot.add_kv(t("cc_calendar.default_save_target"), "  ".join(t_pills), key_width=15)
        i_foot.add_row(" ")
    else:
        i_foot.add_row(" ")

    inset_px = max(14.0, float(canvas.char_w) * 2.0)
    hero_w = CalendarHeroWidget(
        initialized=init_ok,
        auth_pending=g_pending_auth,
        horizon=hz,
        stats=stats,
        cc_panel=cc_panel,
        inset_x=inset_px,
    )
    cards.append(AsciiCard(i_hdr, canvas, embedded_widget=hero_w, footer_box_model=i_foot))

    # ── CARD 2: Unified Calendar Sources (shown once at least one source is active) ──
    if init_ok:
        enabled_g = sum(1 for c in g_cals if c.get("enabled", False))
        src_acts = []
        if g_conn:
            if g_on:
                src_acts.append(StateBadge(True, f"GOOGLE {enabled_g}/{len(g_cals)}" if g_cals else "GOOGLE", on_tone="ok"))
            else:
                src_acts.append(StateBadge(False, "", t("cc_calendar.gcal_paused_badge")))
            src_acts.append(ActionBtn(t("cc_calendar.gcal_refresh_list"), "cc_cal:gcal_refresh_list", tone="neutral"))

        s_box = Box(t("cc_calendar.sources_card_title"), icon="\uf0c2", actions=src_acts, highlighted=False)
        s_box.add_row(" ")

        if g_conn:
            vault = get_token_backend()
            vault_lbl = t("cc_calendar.vault_keyring") if vault == "keyring" else t("cc_calendar.vault_file")
            scope_lbl = t("cc_calendar.scope_rw") if g_writable else t("cc_calendar.scope_ro")
            g_right = (
                f"{SelectPill(t('common.on') if g_on else t('common.off'), 'cc_cal:toggle_gcal_active', selected=g_on)}"
                f"  {ActionBtn(t('cc_calendar.gcal_disconnect_btn'), 'cc_cal:gcal_disconnect', tone='danger_soft')}"
            )
            s_box.add_kv(
                "Google",
                f"{Txt(g_email or 'Google', role='focus')}  {Txt(f'{scope_lbl} · {vault_lbl}', role='schema')}",
                key_width=13,
                right_markup=g_right,
                icon="\uf1a0",
            )
            interval_pills = "  ".join(
                SelectPill(
                    t("cc_calendar.manual") if m_opt == 0 else lbl_k,
                    f"cc_cal:gcal_sync_interval:{m_opt}",
                    selected=(sync_mins == m_opt),
                )
                for m_opt, lbl_k in ((15, "15m"), (30, "30m"), (60, "1h"), (0, None))
            )
            last_meta = (
                Txt(t("cc_calendar.gcal_queue_short", p0=stats["pending"]), role="attention")
                if stats["pending"] > 0
                else Txt(f"{t('cc_calendar.last_short')}: {sync_str}", role="schema")
            )
            s_box.add_kv(t("cc_calendar.auto_sync"), interval_pills, key_width=13, right_markup=last_meta)
        elif g_pending_auth:
            s_box.add_kv(
                "Google",
                Txt(t("cc_calendar.gcal_auth_wait_hint"), role="attention"),
                key_width=13,
                right_markup=ActionBtn(t("common.cancel"), "cc_cal:gcal_cancel_auth", tone="danger_soft"),
                icon="\uf1a0",
            )
        else:
            s_box.add_kv(
                "Google",
                f"{Txt(t('cc_calendar.gcal_not_signed_in'), role='inactive')}  {Txt(t('cc_calendar.gcal_one_click_hint'), role='schema')}",
                key_width=13,
                right_markup=ActionBtn(t("cc_calendar.gcal_connect_btn"), "cc_cal:gcal_connect", tone="apply"),
                icon="\uf1a0",
            )

        if g_err:
            s_box.add_row(f"  {Txt(f' {g_err}', role='fault')}")

        if g_conn and g_cals:
            s_box.add_section(t("cc_calendar.gcal_calendars_sec"))
            rows = []
            cal_errs = []
            multi_t = len(targets) > 1
            for c in g_cals:
                ckey = str(c.get("key") or "")
                en = bool(c.get("enabled", False))
                role = str(c.get("access_role") or "reader")
                can_w = g_writable and role in ("owner", "writer")
                role_lbl = t("cc_calendar.role_rw") if can_w else t("cc_calendar.role_ro")
                cerr = str(c.get("last_err") or "").strip()
                if cerr:
                    cal_errs.append((c.get("summary") or ckey, cerr))
                    c_badge = Badge(t("common.err"), style="crit")
                else:
                    c_badge = StateBadge(en, t("common.ok"), t("common.off"), on_tone="ok")
                sw = SwatchTxt(str(c.get("color") or "#4285f4"), show_hex=False)
                name_txt = str(c.get("summary") or c.get("id") or "Google")
                if c.get("primary"):
                    name_txt += f" ({t('cc_calendar.primary_tag')})"
                is_def = bool(active_tgt and active_tgt["key"] == ckey)
                def_pill = (
                    f"  {SelectPill(t('cc_calendar.save_pill'), f'cc_cal:target:{ckey}', selected=is_def)}"
                    if (en and can_w and multi_t)
                    else ""
                )
                acts = (
                    f"{SelectPill(t('common.on') if en else t('common.off'), f'cc_cal:gcal_cal_toggle:{ckey}', selected=en)}"
                    f"{def_pill}"
                )
                rows.append([
                    f"{sw} {Txt(name_txt, role='focus' if en else 'inactive')}",
                    Txt(role_lbl, role="val" if en else "inactive"),
                    c_badge,
                    Txt(str(int(c.get("count", 0) or 0)), role="val" if en else "inactive"),
                    acts,
                ])
            s_box.add_table(
                headers=[
                    t("cc_calendar.col_calendar"),
                    t("cc_calendar.col_access"),
                    t("cc_calendar.col_status"),
                    t("cc_calendar.col_events"),
                    t("cc_calendar.col_actions"),
                ],
                widths=["flex", 13, 10, 7, 22],
                rows=rows,
                aligns=["left", "left", "left", "right", "right"],
            )
            for cname, cerr in cal_errs:
                s_box.add_row(f"  {Txt(f' {cname}: {cerr}', role='fault')}")

        s_box.add_section(t("cc_calendar.local_sec_title"))
        loc_meta = t("cc_calendar.local_row_meta", p0=stats["local"], p1=f"{stats['size_kb']:.1f}")
        loc_right = SelectPill(t("common.on") if loc_on else t("common.off"), "cc_cal:toggle_local", selected=loc_on)
        if stats["local"] > 0:
            loc_right += f"  {ActionBtn(t('cc_calendar.clear_short'), 'cc_cal:clear_local', tone='danger_soft')}"
        s_box.add_row(
            f"  {SwatchTxt(LOCAL_CAL_COLOR, show_hex=False)}  "
            f"{Txt(t('cc_calendar.src_local_pill'), role='focus' if loc_on else 'inactive')}   "
            f"{Txt(loc_meta, role='schema')}",
            right_markup=loc_right,
        )

        s_box.add_collapsible(
            cc_panel,
            "cal_gcal_advanced",
            t("cc_calendar.gcal_advanced_title"),
            lambda b: _build_oauth_advanced(b, g_custom),
        )
        s_box.add_row(" ")
        cards.append(s_box)

    # ── CARD 3 (or 2 when uninitialized): Compact Reminders & Backup ──
    rem_badge = StateBadge(rem_mins > 0, t("cc_calendar.min_before", p0=rem_mins), t("common.off"), on_tone="ok")
    p_box = Box(
        t("cc_calendar.prefs_card_title"),
        icon="\uf0f3",
        actions=[rem_badge, ActionBtn(t("cc_calendar.test_notify"), "cc_cal:rem_test", tone="neutral")],
        highlighted=False,
    )
    p_box.add_row(" ")
    presets = [0, 5, 10, 15, 30, 60]
    p_btns = [
        SelectPill(t("common.off") if p == 0 else f"{p}m", f"cc_cal:rem_set:{p}", selected=(rem_mins == p))
        for p in presets
    ]
    is_custom_rem = rem_mins not in presets
    p_btns.append(
        InlineField(
            "cc_cal_rem_inline",
            "cc_cal:rem_inline",
            value=f"{rem_mins}m" if is_custom_rem else "",
            empty_label=t("cc_calendar.custom_short"),
            placeholder="min",
            width=7,
            icon="\u270e",
            tone="neutral",
            selected=is_custom_rem,
        )
    )
    p_box.add_kv(t("cc_calendar.lead_time").rstrip(":"), " ".join(p_btns), key_width=11)

    p_box.add_collapsible(
        cc_panel,
        "cal_backup_io",
        t("cc_calendar.backup_fold_title", p0=stats["total"]),
        _build_backup_table,
    )
    if not init_ok:
        p_box.add_collapsible(
            cc_panel,
            "cal_gcal_advanced",
            t("cc_calendar.gcal_advanced_title"),
            lambda b: _build_oauth_advanced(b, g_custom),
        )
    p_box.add_row(" ")
    cards.append(p_box)
    return cards
