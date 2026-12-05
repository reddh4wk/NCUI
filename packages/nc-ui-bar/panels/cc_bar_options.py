#!/usr/bin/env python3
import importlib.util
from core.config import (
    CONFIG,
    estimate_bar_free_chars_budget,
    get_bar_backend,
    get_bar_media_bg_opacity_pct,
    get_bar_window_bg_opacity_pct,
    get_bar_workspace_count,
    get_bar_workspace_style,
    get_network_show_bar_speed,
    get_screen_lock_cmd,
    get_waybar_compat_enabled,
    is_live_bar_backend,
    is_waybar_compat_available,
)
from core.disk_sync import (
    get_disk_sync_bar_mode,
    get_disk_sync_bar_width,
    get_disk_sync_btn_width,
    get_disk_sync_show_text,
    get_disk_sync_threshold_mb,
)
from core.i18n import t
from core.state import STATE
from ui.canvas import Canvas
from ui.kit import ActionBtn, Badge, Box, FoldToggle, ProgressBar, SelectPill, Slider, StateBadge, Txt
from panels.cc_engine_network import get_interfaces_fast
from panels.cc_engine_bar import (
    get_bar_feedback_cards,
    is_bar_module_active,
    is_waybar_installed,
    iter_user_plugin_option_cards,
)


def _build_bar_options_tab(cc_panel, canvas: Canvas) -> list:
    cards = []

    # ── CARD 0: VIRTUAL DESKTOPS & WORKSPACES (niri/workspaces) ──
    ws_cnt = get_bar_workspace_count()
    ws_st = get_bar_workspace_style()
    ws_badge = StateBadge(True, t("cc_bar.ws_badge", p0=ws_cnt), on_tone="ok")
    ws_box = Box(
        t("cc_bar.ws_card_title"),
        icon="\uf111",
        actions=[ws_badge],
        highlighted=False,
    )
    ws_box.add_row(" ")
    ws_slider = Slider(
        ws_cnt,
        "cc_bar:ws_count",
        min_val=1,
        max_val=10,
        width=20,
        show_pct=False,
        step_buttons=True,
        step=1,
        scroll_prefix="cc_bar:ws_count_scroll",
    )
    ws_box.add_kv(
        t("cc_bar.ws_count_lbl"),
        f"{ws_slider}  {Txt(f'{ws_cnt} / 10', role='val')}",
    )
    ws_pills = (
        f"{SelectPill(t('cc_bar.ws_style_multi'), 'cc_bar:ws_style:multi', selected=(ws_st == 'multi'))} "
        f"{SelectPill(t('cc_bar.ws_style_single'), 'cc_bar:ws_style:single', selected=(ws_st == 'single'))}"
    )
    ws_box.add_kv(t("cc_bar.ws_style_lbl"), ws_pills)
    ws_box.add_row(f"  {Txt(t('cc_bar.ws_shortcuts_hint'), role='inactive')}")
    ws_box.add_row(" ")
    cards.append(ws_box)

    # ── CARD 1: SCREEN LOCK & SESSION PLUGIN OPTIONS (custom/session) ──
    lock_cmd = get_screen_lock_cmd()
    lock_badge = StateBadge(True, t("cc_bar.configured"), on_tone="ok") if lock_cmd else StateBadge(True, t("cc_bar.not_set"), on_tone="warn")
    lock_box = Box(
        t("cc_bar.screen_lock_session_plugin_custom"),
        icon="\uf023",
        actions=[
            lock_badge,
            ActionBtn(t("cc_bar.set_lock_command"), "cc_bar:prompt_lock_cmd", tone="neutral"),
        ],
        highlighted=False,
    )
    lock_box.add_row(" ")
    lock_disp = (
        Txt(lock_cmd, role="val")
        if lock_cmd
        else Txt(t("cc_bar.not_configured_select_a_preset_or"), role="inactive")
    )
    lock_box.add_kv(
        t("cc_bar.lock_command"),
        lock_disp,
        right_markup=ActionBtn(t("cc_bar.clear"), "cc_bar:set_lock:", tone="danger_soft") if lock_cmd else "",
    )
    presets = [
        ("swaylock", "swaylock -f -c 000000"),
        ("hyprlock", "hyprlock"),
        ("gtklock", "gtklock"),
        ("waylock", "waylock"),
        ("loginctl", "loginctl lock-session"),
    ]
    preset_btns = "  ".join(
        SelectPill(lbl, f"cc_bar:set_lock:{cmd_v}", selected=(lock_cmd == cmd_v))
        for lbl, cmd_v in presets
    )
    lock_box.add_kv(t("cc_bar.quick_presets"), preset_btns)
    lock_box.add_row(" ")
    cards.append(lock_box)

    # ── CARD 2: NETWORK PLUGIN OPTIONS (custom/netcycle) ──
    show_spd = get_network_show_bar_speed()
    unit_mode = str(STATE.get("network", "speed_unit", CONFIG.get("network", {}).get("default_speed_unit", "bytes")))
    mon_iface = str(STATE.get("network", "monitored_iface", CONFIG.get("network", {}).get("monitored_interfaces", "auto")))
    ifaces = [i["name"] for i in get_interfaces_fast()]

    net_badge = StateBadge(show_spd, t("cc_bar.speed_on"), t("cc_bar.icons_only"), on_tone="ok")
    net_box = Box(
        t("cc_bar.network_pill_plugin_options_custom"),
        icon="\uf6ff",
        actions=[net_badge],
        highlighted=False,
    )
    net_box.add_row(" ")
    spd_on_btn = SelectPill(t("cc_bar.on_show_speed"), "cc_bar:net_spd:on", selected=show_spd)
    spd_off_btn = SelectPill(t("cc_bar.off_icons_only"), "cc_bar:net_spd:off", selected=not show_spd)
    net_box.add_kv(
        t("cc_bar.traffic_speed"),
        f"{spd_on_btn}   {spd_off_btn}",
    )

    u_bytes_btn = SelectPill(t("cc_bar.bytes_kb_s_mb_s"), "cc_bar:net_unit:bytes", selected=(unit_mode == "bytes"))
    u_bits_btn = SelectPill(t("cc_bar.bits_kb_s_mb_s"), "cc_bar:net_unit:bits", selected=(unit_mode == "bits"))
    net_box.add_kv(
        t("cc_bar.speed_unit"),
        f"{u_bytes_btn}   {u_bits_btn}",
    )

    if_candidates = ["auto", "ALL"] + ifaces[:6]
    if_btns = "  ".join(
        SelectPill(ic_name, f"cc_bar:net_if:{ic_name}", selected=(mon_iface == ic_name))
        for ic_name in if_candidates
    )
    net_box.add_kv(t("cc_bar.monitored_dev"), if_btns)
    net_box.add_row(" ")
    cards.append(net_box)

    # ── CARD 3: LUNGHEZZA PERCENTUALE BARRA DEL TITOLO E SPOTIFY/MUSICA ──
    budget = estimate_bar_free_chars_budget()
    win_pct = budget["window_pct"]
    med_pct = budget["media_pct"]
    win_chars = budget["window_chars"]
    med_chars = budget["media_chars"]
    tot_chars = budget["total_free_chars"]
    mon_w = budget["mon_w"]
    has_win = budget["has_window"]
    has_med = budget["has_media"]

    live_bar = is_live_bar_backend()
    apply_btn = (
        StateBadge(True, t("cc_bar.live_sync_badge"), on_tone="ok")
        if live_bar
        else ActionBtn(t("cc_bar.apply_reload"), "cc_bar:apply", tone="apply")
    )
    len_box = Box(
        t("cc_bar.elastic_text_bars_width_free_bar_s"),
        icon="\uf07e",
        actions=[Txt(t("cc_bar.px_chars", p0=mon_w, p1=tot_chars), role="schema"), apply_btn],
        highlighted=False,
    )

    win_status = t("cc_bar.on_bar") if has_win else t("cc_bar.disabled")
    len_box.add_section(
        t("cc_bar.window_title_bar_niri_window", p0=win_status),
        actions=[Txt(t("cc_bar.chars", p0=win_pct, p1=win_chars), role="schema")],
    )
    win_slider = Slider(
        win_pct,
        "cc_bar:win_pct",
        min_val=5,
        max_val=100,
        width=28,
        show_pct=True,
        step_buttons=True,
        step=5,
        enabled=bool(has_win),
    )
    len_box.add_kv(t("cc_bar.title_width"), win_slider)
    win_presets = "  ".join(
        SelectPill(f"{p}%", f"cc_bar:win_pct:{p}", selected=(abs(win_pct - p) <= 2))
        for p in (15, 25, 35, 45, 60, 75, 90)
    )
    len_box.add_kv(t("cc_bar.quick_presets"), win_presets)
    win_bg_op = get_bar_window_bg_opacity_pct()
    len_box.add_kv(
        t("cc_bar.title_bg_opacity"),
        Slider(
            win_bg_op,
            "cc_bar:win_bg_op",
            min_val=0,
            max_val=100,
            width=28,
            show_pct=True,
            step_buttons=True,
            step=5,
            scroll_prefix="cc_bar:win_bg_op_scroll",
            enabled=bool(has_win),
        ),
    )

    med_status = t("cc_bar.on_bar") if has_med else t("cc_bar.disabled")
    len_box.add_section(
        t("cc_bar.spotify_music_bar_custom_media", p0=med_status),
        actions=[Txt(t("cc_bar.chars", p0=med_pct, p1=med_chars), role="schema")],
    )
    med_slider = Slider(
        med_pct,
        "cc_bar:med_pct",
        min_val=5,
        max_val=100,
        width=28,
        show_pct=True,
        step_buttons=True,
        step=5,
        enabled=bool(has_med),
    )
    len_box.add_kv(t("cc_bar.music_width"), med_slider)
    med_presets = "  ".join(
        SelectPill(f"{p}%", f"cc_bar:med_pct:{p}", selected=(abs(med_pct - p) <= 2))
        for p in (15, 25, 35, 45, 60, 75, 90)
    )
    len_box.add_kv(t("cc_bar.quick_presets"), med_presets)
    med_bg_op = get_bar_media_bg_opacity_pct()
    len_box.add_kv(
        t("cc_bar.music_bg_opacity"),
        Slider(
            med_bg_op,
            "cc_bar:med_bg_op",
            min_val=0,
            max_val=100,
            width=28,
            show_pct=True,
            step_buttons=True,
            step=5,
            scroll_prefix="cc_bar:med_bg_op_scroll",
            enabled=bool(has_med),
        ),
    )

    used_pct = min(100, (win_pct if has_win else 0) + (med_pct if has_med else 0))
    free_margin_pct = max(0, 100 - used_pct)
    len_box.add_section(t("cc_bar.available_space_allocation"))
    len_box.add_kv(
        t("cc_bar.total_allocated"),
        f"{ProgressBar(used_pct, width=24, color_by_threshold=False)}   "
        f"{Txt(t('cc_bar.used', p0=used_pct), role='val')} {Txt(t('cc_bar.margin', p0=free_margin_pct), role='schema')}",
    )
    hint_key = "cc_bar.elastic_bars_live_hint" if live_bar else "cc_bar.music_bar_updates_live_immediately"
    len_box.add_row(Txt(t(hint_key), role="inactive"))
    cards.append(len_box)

    # ── CARD 4: CPU & RAM CRITICAL GLOW (custom/cpu, custom/ram) ──
    sys_glow = bool(STATE.get("bar", "sys_glow_enabled", STATE.get("waybar", "sys_glow_enabled", True)))
    sys_thresh = max(50, min(95, int(STATE.get("bar", "sys_glow_threshold", STATE.get("waybar", "sys_glow_threshold", 80)) or 80)))
    sys_badge = StateBadge(sys_glow, t("cc_bar.sys_glow_on", p0=sys_thresh), t("cc_bar.sys_glow_off"), on_tone="ok")
    sys_box = Box(
        t("cc_bar.sys_glow_card_title"),
        icon="\uf2db",
        actions=[sys_badge],
        highlighted=False,
    )
    sys_box.add_row(" ")
    sys_box.add_kv(
        t("cc_bar.sys_glow_enable_lbl"),
        f"{SelectPill(t('common.on'), 'cc_bar:sys_glow:1', selected=sys_glow)} "
        f"{SelectPill(t('common.off'), 'cc_bar:sys_glow:0', selected=not sys_glow)}",
    )
    sys_box.add_kv(
        t("cc_bar.sys_glow_thresh_lbl"),
        Slider(
            sys_thresh,
            "cc_bar:sys_glow_thresh",
            min_val=50,
            max_val=95,
            width=18,
            show_pct=True,
            step_buttons=True,
            step=5,
            enabled=sys_glow,
        ),
    )
    sys_box.add_row(" ")
    cards.append(sys_box)

    # ── CARD 5: PRINT SPOOLER INDICATOR PLUGIN (custom/printers) ──
    if importlib.util.find_spec("panels.cc_printers_devices") is not None:
        prn_vis = str(STATE.get("bar", "printers_bar_mode", STATE.get("waybar", "printers_bar_mode", "auto")) or "auto").lower()
        if prn_vis not in ("auto", "always"):
            prn_vis = "auto"
        prn_badge = (
            StateBadge(True, t("cc_bar.prn_auto_badge"), on_tone="ok")
            if prn_vis == "auto"
            else StateBadge(True, t("cc_bar.prn_always_badge"), on_tone="ok")
        )
        prn_box = Box(
            t("cc_bar.printers_plugin_custom"),
            icon="\uf02f",
            actions=[
                prn_badge,
                ActionBtn(t("cc_bar.open_printers_sec"), "cc:section:printers", tone="neutral"),
            ],
            highlighted=False,
        )
        prn_box.add_row(" ")
        vis_pills = (
            f"{SelectPill(t('cc_bar.prn_vis_auto'), 'cc_bar:prn_vis:auto', selected=(prn_vis == 'auto'))} "
            f"{SelectPill(t('cc_bar.prn_vis_always'), 'cc_bar:prn_vis:always', selected=(prn_vis == 'always'))}"
        )
        prn_box.add_kv(t("cc_bar.prn_vis_lbl"), vis_pills)
        prn_box.add_row(" ")
        cards.append(prn_box)

    # ── CARD 6: WRITEBACK & DISK SYNC QUEUE PLUGIN (custom/disk_sync) ──
    ds_mode = get_disk_sync_bar_mode()
    ds_btn_w = get_disk_sync_btn_width()
    ds_bar_w = get_disk_sync_bar_width()
    ds_show_txt = get_disk_sync_show_text()
    ds_thresh = get_disk_sync_threshold_mb()
    ds_on_bar = is_bar_module_active("custom/disk_sync")

    ds_badge = StateBadge(
        True,
        t("cc_bar.ds_auto_badge") if ds_mode == "auto" else t("cc_bar.ds_always_badge"),
        on_tone="ok",
    )
    ds_acts = [ds_badge]
    if not ds_on_bar:
        ds_acts.append(ActionBtn(t("cc_bar.ds_add_bar_btn"), "cc_bar:ds_add_bar", tone="apply"))
    ds_acts.append(ActionBtn(t("cc_bar.open_disks_sec"), "cc:section:disks", tone="neutral"))

    ds_box = Box(
        t("cc_bar.ds_plugin_custom"),
        icon="\uf0a0",
        actions=ds_acts,
        highlighted=False,
    )
    ds_box.add_row(" ")
    ds_vis_pills = (
        f"{SelectPill(t('cc_bar.ds_vis_auto'), 'cc_bar:ds_vis:auto', selected=(ds_mode == 'auto'))} "
        f"{SelectPill(t('cc_bar.ds_vis_always'), 'cc_bar:ds_vis:always', selected=(ds_mode == 'always'))}"
    )
    ds_box.add_kv(t("cc_bar.ds_vis_lbl"), ds_vis_pills)

    ds_btn_slider = Slider(
        ds_btn_w,
        "cc_bar:ds_btn_w",
        min_val=76,
        max_val=280,
        width=22,
        show_pct=False,
        step_buttons=True,
        step=8,
        scroll_prefix="cc_bar:ds_btn_w_scroll",
    )
    ds_box.add_kv(
        t("cc_bar.ds_btn_w_lbl"),
        f"{ds_btn_slider}  {Txt(f'{ds_btn_w} px', role='val')}",
    )

    ds_bar_slider = Slider(
        ds_bar_w,
        "cc_bar:ds_bar_w",
        min_val=24,
        max_val=220,
        width=22,
        show_pct=False,
        step_buttons=True,
        step=4,
        scroll_prefix="cc_bar:ds_bar_w_scroll",
    )
    ds_box.add_kv(
        t("cc_bar.ds_bar_w_lbl"),
        f"{ds_bar_slider}  {Txt(f'{ds_bar_w} px', role='val')}",
    )

    ds_box.add_kv(
        t("cc_bar.ds_text_lbl"),
        f"{SelectPill(t('common.on'), 'cc_bar:ds_text:1', selected=ds_show_txt)} "
        f"{SelectPill(t('common.off'), 'cc_bar:ds_text:0', selected=not ds_show_txt)}",
    )
    ds_thresh_pills = " ".join(
        SelectPill(f"{m} MiB", f"cc_bar:ds_thresh:{m}", selected=(ds_thresh == m))
        for m in (16, 32, 64, 128)
    )
    ds_box.add_kv(t("cc_bar.ds_thresh_lbl"), ds_thresh_pills)
    ds_box.add_row(" ")
    cards.append(ds_box)

    cards.extend(iter_user_plugin_option_cards(cc_panel, canvas))

    # ── CARD 6 (CONDITIONAL): OPTIONAL WAYBAR LEGACY COMPATIBILITY ──
    if is_waybar_compat_available():
        backend = get_bar_backend()
        wb_compat_en = get_waybar_compat_enabled()
        wb_installed = is_waybar_installed()
        wb_open, wb_fold = FoldToggle(cc_panel, "bar_sec_waybar_compat", default=False, uri_prefix="ui:state")
        wb_badge = (
            StateBadge(True, t("cc_bar.backend_ncbar_badge"), on_tone="ok")
            if backend == "nc-bar"
            else Badge(t("cc_bar.backend_waybar_badge"), style="warn")
        )
        wb_box = Box(
            t("cc_bar.wb_compat_card_title"),
            icon="\uf126",
            actions=[wb_badge, wb_fold],
            highlighted=False,
        )
        if not wb_open:
            wb_box.add_row(f"  {Txt(t('cc_bar.wb_compat_summary'), role='schema')}")
        else:
            wb_box.add_row(" ")
            be_pills = SelectPill(t("cc_bar.backend_ncbar"), "cc_bar:backend:nc-bar", selected=(backend == "nc-bar"))
            if wb_installed:
                be_pills += " " + SelectPill(t("cc_bar.backend_waybar"), "cc_bar:backend:waybar", selected=(backend == "waybar"))
            else:
                be_pills += f"  {Txt(t('cc_bar.wb_not_installed'), role='inactive')}"
            wb_box.add_kv(t("cc_bar.wb_backend_lbl"), be_pills)

            compat_pills = (
                f"{SelectPill(t('common.on'), 'cc_bar:wb_compat:1', selected=wb_compat_en)} "
                f"{SelectPill(t('common.off'), 'cc_bar:wb_compat:0', selected=not wb_compat_en)}"
            )
            wb_box.add_kv(t("cc_bar.wb_compat_toggle_lbl"), compat_pills)

            mig_acts = ActionBtn(t("cc_bar.wb_import_btn"), "cc_bar:wb_import", tone="apply")
            if wb_installed:
                mig_acts += f" {ActionBtn(t('cc_bar.wb_sync_btn'), 'cc_bar:wb_sync', tone='neutral')}"
            wb_box.add_kv(t("cc_bar.wb_migrate_lbl"), mig_acts)
            wb_box.add_row(" ")
        cards.append(wb_box)

    cards.extend(get_bar_feedback_cards())
    return cards


def build_cards(cc_panel, canvas: Canvas) -> list:
    return _build_bar_options_tab(cc_panel, canvas)
