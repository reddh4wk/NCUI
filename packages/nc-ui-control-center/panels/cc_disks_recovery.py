#!/usr/bin/env python3
"""NC-UI Control Center Tab: Guided Forensics Studio, FS Repair & Partition Backup (`cc_disks_recovery.py`)."""

import os

from core import probe
from core.i18n import t
from core.privileges import build_privilege_modal_card
from ui.canvas import Canvas
from ui.kit import (
    ActionBtn,
    Badge,
    Box,
    SelectPill,
    StateBadge,
    Txt,
)
from ui.widgets import AsciiCard
from panels.cc_disks_cairo import DdrescueMapWidget, DiskPartitionStripWidget
from panels.cc_engine_disks import (
    _collect_disks_data,
    _feedback_cards,
    ensure_disks_probed,
)
from panels.cc_engine_recovery import (
    CARVE_PROFILES,
    RECOVERY_SCENARIOS,
    build_recovery_state,
)


def _tool_state_and_acts(st: dict, tid: str, act_markup: str) -> tuple[str, str]:
    info = st["tools"][tid]
    if not info["available"]:
        return Badge(t("cc_system.disks_pkg_missing", p0="MISSING", p1=info["pkg"]), style="warn"), Txt("-", role="inactive")
    return StateBadge(True, t("cc_system.disks_rec_ready")), act_markup


def _sort_ready_first(items: list[tuple[bool, list]]) -> list[list]:
    """Keep installed READY tools at the top while preserving logical order within each group."""
    items.sort(key=lambda pair: 0 if pair[0] else 1)
    return [row for _avail, row in items]


def _render_stage1(box: Box, st: dict) -> list[str]:
    tools = st["tools"]
    hide_m = st["hide_missing"]
    blocked = st["hw_same_disk"]
    is_img = (st["mode"] == "img")
    items: list[tuple[bool, list]] = []

    if tools["ddrescue"]["available"] or not hide_m:
        btns = [ActionBtn(t("cc_system.rec_btn_pass1"), "cc_rec:run:ddrescue_p1", tone="neutral" if blocked else ("apply" if not is_img else "neutral"))]
        if st["can_pass2"]:
            btns.append(ActionBtn(t("cc_system.rec_btn_pass2"), "cc_rec:run:ddrescue_p2", tone="neutral"))
        btns.append(ActionBtn(t("cc_system.rec_btn_preview"), "cc_rec:preview:ddrescue_p1", tone="neutral"))
        st_c, ac_c = _tool_state_and_acts(st, "ddrescue", " ".join(btns))
        items.append((tools["ddrescue"]["available"], [Txt(tools["ddrescue"]["label"], role="focus"), Txt(t("cc_system.rec_role_ddrescue"), role="schema"), st_c, ac_c]))

    if tools["ddrutility"]["available"] or not hide_m:
        parts = []
        if probe.has_bin("ddru_ntfsbitmap") and st["hw_fstype"].startswith("ntfs") and st["part_seg"] is not None:
            parts.append(ActionBtn(t("cc_system.rec_btn_bitmap"), "cc_rec:run:ddru_ntfs", tone="neutral"))
        if st["can_findbad"]:
            parts.append(ActionBtn(t("cc_system.rec_btn_findbad"), "cc_rec:run:ddru_findbad", tone="neutral"))
        parts.append(ActionBtn(t("cc_system.rec_btn_preview"), "cc_rec:preview:ddru_findbad", tone="neutral"))
        st_c, ac_c = _tool_state_and_acts(st, "ddrutility", " ".join(parts))
        items.append((tools["ddrutility"]["available"], [Txt(tools["ddrutility"]["label"], role="focus"), Txt(t("cc_system.rec_role_ddrutility"), role="schema"), st_c, ac_c]))

    rows = _sort_ready_first(items)
    if rows:
        box.add_table(
            headers=[t("cc_system.disks_rec_col_tool"), t("cc_system.disks_rec_col_purpose"), t("cc_system.col_state"), t("cc_system.col_actions")],
            widths=[14, "flex", 18, 22],
            rows=rows,
            aligns=["left", "left", "center", "right"],
        )
    else:
        box.add_hint(t("cc_system.rec_no_ready_tools"), tone="warn")
    return ["ddrescue", "ddrutility"]


def _render_stage2(box: Box, st: dict) -> list[str]:
    tools = st["tools"]
    hide_m = st["hide_missing"]
    is_img = (st["mode"] == "img")
    s2_hint = t("cc_system.rec_step2_safe") if is_img else t("cc_system.rec_step2_warn")
    box.add_kv("", Txt(s2_hint, role="vitality" if is_img else "attention"))

    items: list[tuple[bool, list]] = []
    stage_ids = ["testdisk", "btrfs", "rlinux", "ntfsundelete"]

    if tools["testdisk"]["available"] or not hide_m:
        td_btns = " ".join([
            ActionBtn(t("cc_system.rec_btn_run"), "cc_rec:run:testdisk", tone="apply" if is_img else "neutral"),
            ActionBtn(t("cc_system.rec_btn_preview"), "cc_rec:preview:testdisk", tone="neutral"),
        ])
        st_c, ac_c = _tool_state_and_acts(st, "testdisk", td_btns)
        items.append((tools["testdisk"]["available"], [Txt(tools["testdisk"]["label"], role="focus"), Txt(t("cc_system.rec_role_testdisk"), role="schema"), st_c, ac_c]))

    show_btrfs = (not st["active_fstype"] or st["active_fstype"] == "btrfs" or not is_img)
    if show_btrfs and (tools["btrfs"]["available"] or not hide_m):
        bt_btns = " ".join([
            SelectPill(t("cc_system.rec_btn_dry"), "cc_rec:btrfs_dry:1", selected=st["btrfs_dry"]),
            SelectPill(t("cc_system.rec_btn_extract"), "cc_rec:btrfs_dry:0", selected=not st["btrfs_dry"]),
            ActionBtn(t("cc_system.rec_btn_run"), "cc_rec:run:btrfs_restore", tone="apply" if is_img else "neutral"),
        ])
        st_c, ac_c = _tool_state_and_acts(st, "btrfs", bt_btns)
        items.append((tools["btrfs"]["available"], [Txt(tools["btrfs"]["label"], role="focus"), Txt(t("cc_system.rec_role_btrfs"), role="schema"), st_c, ac_c]))

    if tools["rlinux"]["available"] or not hide_m:
        rl_btn = ActionBtn(t("cc_system.disks_rec_launch_btn"), "cc_rec:run:rlinux", tone="neutral")
        st_c, ac_c = _tool_state_and_acts(st, "rlinux", rl_btn)
        items.append((tools["rlinux"]["available"], [Txt(tools["rlinux"]["label"], role="focus"), Txt(t("cc_system.rec_role_rlinux"), role="schema"), st_c, ac_c]))

    if tools["ntfsundelete"]["available"]:
        nu_btns = " ".join([
            ActionBtn(t("cc_system.rec_btn_scan"), "cc_rec:run:ntfsundelete", tone="neutral"),
            ActionBtn(t("cc_system.rec_btn_recover"), "cc_rec:run:ntfsundelete_recover", tone="apply" if st["active_fstype"].startswith("ntfs") else "neutral"),
        ])
        items.append((True, [Txt(tools["ntfsundelete"]["label"], role="focus"), Txt(t("cc_system.rec_role_ntfsundel"), role="schema"), StateBadge(True, t("cc_system.disks_rec_ready")), nu_btns]))

    rows = _sort_ready_first(items)
    if rows:
        box.add_table(
            headers=[t("cc_system.disks_rec_col_tool"), t("cc_system.disks_rec_col_purpose"), t("cc_system.col_state"), t("cc_system.col_actions")],
            widths=[14, "flex", 18, 22],
            rows=rows,
            aligns=["left", "left", "center", "right"],
        )
    else:
        box.add_hint(t("cc_system.rec_no_ready_tools"), tone="warn")
    return stage_ids


def _render_stage3(box: Box, st: dict) -> list[str]:
    tools = st["tools"]
    hide_m = st["hide_missing"]
    is_img = (st["mode"] == "img")

    prof_pills = " ".join(
        SelectPill(t(pinfo["label_key"]), f"cc_rec:profile:{pid}", selected=(st["profile"] == pid))
        for pid, pinfo in CARVE_PROFILES.items()
    )
    box.add_kv(t("cc_system.rec_profile_lbl"), prof_pills)
    sc_pills = " ".join([
        SelectPill(t("cc_system.rec_scope_free"), "cc_rec:scope:freespace", selected=(st["scope"] == "freespace")),
        SelectPill(t("cc_system.rec_scope_whole"), "cc_rec:scope:whole", selected=(st["scope"] == "whole")),
    ])
    box.add_kv(t("cc_system.rec_scope_lbl"), sc_pills)

    items: list[tuple[bool, list]] = []
    for tid, role_key in (("photorec", "cc_system.rec_role_photorec"), ("foremost", "cc_system.rec_role_foremost")):
        if tools[tid]["available"] or not hide_m:
            c_btns = " ".join([
                ActionBtn(t("cc_system.rec_btn_run"), f"cc_rec:run:{tid}", tone="apply" if is_img else "neutral"),
                ActionBtn(t("cc_system.rec_btn_preview"), f"cc_rec:preview:{tid}", tone="neutral"),
            ])
            st_c, ac_c = _tool_state_and_acts(st, tid, c_btns)
            items.append((tools[tid]["available"], [Txt(tools[tid]["label"], role="focus"), Txt(t(role_key), role="schema"), st_c, ac_c]))

    rows = _sort_ready_first(items)
    if rows:
        box.add_table(
            headers=[t("cc_system.disks_rec_col_tool"), t("cc_system.disks_rec_col_purpose"), t("cc_system.col_state"), t("cc_system.col_actions")],
            widths=[14, "flex", 18, 22],
            rows=rows,
            aligns=["left", "left", "center", "right"],
        )
    else:
        box.add_hint(t("cc_system.rec_no_ready_tools"), tone="warn")
    return ["photorec", "foremost"]


def _shorten_home(path: str) -> str:
    home = os.path.abspath(os.path.expanduser("~"))
    if path == home:
        return "~"
    if path.startswith(home.rstrip("/") + "/"):
        return "~" + path[len(home):]
    return path


def _build_target_safety_card(cc_panel, canvas: Canvas, st: dict) -> AsciiCard:
    disk = st["disk"]
    is_img = (st["mode"] == "img")

    if st["same_disk"]:
        hdr_badge = Badge(t("cc_system.rec_same_disk_badge"), style="crit")
    elif st["smart_failing"] and not is_img:
        hdr_badge = Badge(t("cc_system.rec_warn_smart_badge"), style="crit")
    elif is_img:
        hdr_badge = StateBadge(True, t("cc_system.rec_badge_img"))
    else:
        hdr_badge = Badge(t("cc_system.rec_badge_clone_first"), style="warn")

    hdr = Box(
        t("cc_system.rec_target_box_title"),
        icon="\uf0a0",
        actions=[hdr_badge, ActionBtn(t("cc_system.disks_usb_rescan_btn"), "cc_rec:rescan", tone="neutral")],
        highlighted=False,
        open_bottom=True,
    )
    hdr.add_row(" ")

    # Drive & cloned image selectors sit directly above the partition strip they control
    if st["disks"]:
        d_pills = [
            SelectPill(f"{d['name']} ({d['size_h']})", f"cc_rec:disk:{d['name']}", selected=(disk is not None and d["name"] == disk["name"] and not is_img))
            for d in st["disks"]
        ]
        d_pills.append(SelectPill(t("cc_system.rec_whole_disk"), "cc_rec:whole", selected=(not is_img and st["part_seg"] is None)))
        hdr.add_kv(t("cc_system.rec_source_lbl"), " ".join(d_pills))

    if st["sessions"]:
        sess_pills = []
        for s in st["sessions"][:4]:
            rcnt = int(s.get("recovered_count") or 0)
            info_s = f"{s['size_h']} · {rcnt}f" if rcnt > 0 else s["size_h"]
            sess_pills.append(
                SelectPill(f"{s['dir_name']}/{s['name']} ({info_s})", f"cc_rec:use_img:{s['id']}", selected=(is_img and st["img_path"] == s["img_path"]))
            )
        hdr.add_kv(t("cc_system.rec_images_lbl"), " ".join(sess_pills))

    foot = Box("", highlighted=False, open_top=True)
    foot.add_row(" ")

    if is_img and st["active_sess"] and st["active_sess"].get("loop_parts"):
        lp_pills = " ".join(
            SelectPill(
                f"{lp['name']} ({lp['fstype']} · {lp['size_h']})",
                f"cc_rec:use_loop:{lp['dev']}",
                selected=(st["active_loop_part"] is not None and st["active_loop_part"]["dev"] == lp["dev"]),
            )
            for lp in st["active_sess"]["loop_parts"][:6]
        )
        foot.add_kv(t("cc_system.rec_loop_parts_lbl"), lp_pills)

    tgt_s = st["active_target"] or "-"
    um_btn = ActionBtn(t("cc_system.rec_btn_umount_src"), "cc_rec:umount_src", tone="danger_soft") if ("src_mounted" in st["warnings"] and not st["src_protected"]) else ""
    foot.add_kv(
        t("cc_system.rec_target_lbl"),
        Txt(canvas.truncate_plain(tgt_s, 54), role="vitality" if is_img else "focus_val"),
        right_markup=um_btn,
    )

    out_disp = _shorten_home(st["out_dir"])
    dest_parts = [Txt(canvas.truncate_plain(out_disp, 26), role="fault" if st["same_disk"] else "val")]
    dest_parts.extend(
        SelectPill(f"{c['label']} ({c['free_h']})", f"cc_rec:dest:{c['id']}", selected=(st["out_dir"] == c["path"]))
        for c in st["dest_candidates"]
    )
    dest_parts.append(ActionBtn(f"\uf044 {t('cc_system.rec_dest_custom')}", "cc_rec:out_prompt", tone="neutral"))
    if st["same_disk"]:
        safe_badge = Badge(t("cc_system.rec_same_disk_badge"), style="crit")
    elif st["low_space"]:
        safe_badge = Badge(t("cc_system.rec_low_space_badge"), style="warn")
    else:
        safe_badge = StateBadge(True, t("cc_system.rec_safe_dest_badge"))
    foot.add_kv(t("cc_system.rec_dest_lbl"), " ".join(dest_parts), right_markup=safe_badge)

    # Contextual safety alerts aligned cleanly inside the KV value column
    alert_items: list[tuple[str, str]] = []
    if "smart_failing" in st["warnings"]:
        alert_items.append((t("cc_system.rec_warn_smart"), "fault"))
    if "src_mounted" in st["warnings"]:
        alert_items.append((t("cc_system.rec_warn_mounted"), "attention"))
    if "ssd_trim" in st["warnings"]:
        alert_items.append((t("cc_system.rec_warn_ssd"), "attention"))
    if "luks_encrypted" in st["warnings"]:
        alert_items.append((t("cc_system.rec_warn_luks"), "attention"))
    for idx, (msg, role) in enumerate(alert_items):
        foot.add_kv(t("cc_system.rec_warn_lbl") if idx == 0 else "", Txt(msg, role=role))

    foot.add_row(" ")
    inset_px = max(14.0, float(canvas.char_w) * 2.0)
    sel_seg_id = st["part_seg"]["id"] if st["part_seg"] is not None else ""
    strip_w = DiskPartitionStripWidget(
        disk,
        disk["pttype"] if disk else "-",
        st["segments"],
        sel_seg_id,
        cc_panel,
        inset_x=inset_px,
        on_select_uri_prefix="cc_rec:part:",
    )
    return AsciiCard(hdr, canvas, embedded_widget=strip_w, footer_box_model=foot)


def _build_workflow_card(cc_panel, st: dict) -> Box:
    scen = st["scenario"]
    is_img = (st["mode"] == "img")
    active_stage = int(st.get("active_stage") or 2)
    rec_stage = int(st.get("rec_stage_recommended") or 2)

    stage_tool_ids = {
        1: ("ddrescue", "ddrutility"),
        2: ("testdisk", "btrfs", "rlinux", "ntfsundelete"),
        3: ("photorec", "foremost"),
    }.get(active_stage, ())
    has_missing = any(not st["tools"][tid]["available"] for tid in stage_tool_ids)

    acts = []
    if has_missing or st["hide_missing"]:
        acts.append(SelectPill(t("cc_system.rec_ready_only_btn"), "cc_rec:toggle_missing", selected=st["hide_missing"]))

    wf = Box(t("cc_system.rec_workflow_title"), icon="\uf002", actions=acts, highlighted=False)
    wf.add_row(" ")

    scen_pills = " ".join(
        SelectPill(t(lbl_k), f"cc_rec:scen:{sid}", selected=(scen == sid))
        for sid, lbl_k, _tip_k in RECOVERY_SCENARIOS
    )
    wf.add_kv(t("cc_system.rec_scenario_lbl"), scen_pills)
    tip_key = next((tip_k for sid, _l, tip_k in RECOVERY_SCENARIOS if sid == scen), "cc_system.rec_tip_deleted")
    wf.add_kv("", Txt(t(tip_key), role="vitality" if is_img else "schema"))

    step_keys = (
        (1, "cc_system.rec_tab_step1"),
        (2, "cc_system.rec_tab_step2"),
        (3, "cc_system.rec_tab_step3"),
    )
    step_pills = " ".join(
        SelectPill(
            t(lk),
            f"cc_rec:stage:{s_num}",
            selected=(s_num == active_stage),
        )
        for s_num, lk in step_keys
    )
    wf.add_kv(t("cc_system.rec_step_lbl"), step_pills)
    wf.add_row(" ")

    if active_stage == 1:
        _render_stage1(wf, st)
    elif active_stage == 3:
        _render_stage3(wf, st)
    else:
        _render_stage2(wf, st)

    if st["preview_cmd"]:
        def _build_cmd_preview(bx: Box) -> None:
            bx.add_row(f"  {Txt(st['preview_cmd'], role='schema')}")

        wf.add_collapsible(
            cc_panel,
            "rec_cmd_open",
            t("cc_system.rec_cmd_lbl"),
            _build_cmd_preview,
            actions=[ActionBtn(t("cc_system.rec_btn_copy_cmd"), "cc_rec:copy_cmd", tone="neutral")],
        )

    return wf


def _build_session_card(canvas: Canvas, st: dict) -> AsciiCard | Box | None:
    sess = st.get("active_sess")
    m_info = st.get("active_map_info")
    if sess is None and m_info is None:
        return None

    acts = []
    if sess and st["mode"] != "img":
        acts.append(ActionBtn(t("cc_system.rec_btn_use_img"), f"cc_rec:use_img:{sess['id']}", tone="apply"))
    if sess and probe.has_bin("losetup"):
        if sess.get("loop_dev"):
            acts.append(ActionBtn(t("cc_system.rec_btn_loop_detach"), f"cc_rec:loop_detach:{sess['loop_dev']}", tone="warn"))
        else:
            acts.append(ActionBtn(t("cc_system.rec_btn_loop_attach"), f"cc_rec:loop_attach:{sess['id']}", tone="neutral"))
    if st["tools"]["ddrescue"]["available"] and st["can_pass2"]:
        acts.append(ActionBtn(t("cc_system.rec_btn_pass2"), "cc_rec:run:ddrescue_p2", tone="neutral"))
    if st["tools"]["ddrutility"]["available"] and st["can_findbad"]:
        acts.append(ActionBtn(t("cc_system.rec_btn_findbad"), "cc_rec:run:ddru_findbad", tone="neutral"))
    if probe.has_bin("xdg-open"):
        acts.append(ActionBtn(t("cc_system.vault_open_btn"), "cc_rec:open_fm", tone="neutral"))
    if probe.has_bin("yazi"):
        acts.append(ActionBtn("Yazi", "cc_rec:open_yazi", tone="neutral"))

    title = t("cc_system.rec_map_title") if m_info is not None else t("cc_system.rec_session_title")
    if m_info is None:
        s_box = Box(title, icon="\uf07c", actions=acts, highlighted=False)
        s_box.add_row(" ")
        if sess:
            rcnt = int(sess.get("recovered_count") or 0)
            s_box.add_kv(
                t("cc_system.rec_session_dir_lbl"),
                Txt(sess["session_dir"], role="val"),
                right_markup=Txt(t("cc_system.rec_recovered_cnt", p0=rcnt), role="vitality" if rcnt > 0 else "schema"),
            )
        s_box.add_row(" ")
        return s_box

    m_hdr = Box(title, icon="\uf0e8", actions=acts, highlighted=False, open_bottom=True)
    m_hdr.add_row(" ")
    m_foot = Box("", highlighted=False, open_top=True)
    m_foot.add_row(" ")
    if sess and int(sess.get("recovered_count") or 0) > 0:
        m_foot.add_kv(
            t("cc_system.rec_session_dir_lbl"),
            Txt(sess["session_dir"], role="schema"),
            right_markup=Txt(t("cc_system.rec_recovered_cnt", p0=int(sess["recovered_count"])), role="vitality"),
        )
        m_foot.add_row(" ")
    inset_px = max(14.0, float(canvas.char_w) * 2.0)
    return AsciiCard(m_hdr, canvas, embedded_widget=DdrescueMapWidget(m_info, inset_x=inset_px), footer_box_model=m_foot)


def build_cards(cc_panel, canvas: Canvas) -> list:
    """Build Recovery Target & Safety, Guided Workflow, Session & Mapfile, fsck, and sfdisk cards."""
    ensure_disks_probed(cc_panel)
    dm = _collect_disks_data()
    disks = dm["physical_disks"]
    cards = _feedback_cards() + build_privilege_modal_card(cc_panel, canvas)

    st = build_recovery_state(dm)
    cards.append(_build_target_safety_card(cc_panel, canvas, st))
    cards.append(_build_workflow_card(cc_panel, st))
    s_card = _build_session_card(canvas, st)
    if s_card is not None:
        cards.append(s_card)

    sel_disk = dm["selected_disk"]
    sel_obj = next((d for d in disks if d["name"] == sel_disk), disks[0] if disks else None)

    # ── Card 4: Filesystem Check & Repair ───────────────────────────────────
    unmounted_vols = [v for v in dm["volumes"] if v["is_mountable"] and not v["mounted"] and not v["is_protected"]]
    sel_vol_name = dm["selected_volume"]
    active_uv = next((v for v in unmounted_vols if v["name"] == sel_vol_name), unmounted_vols[0] if unmounted_vols else None)

    c_box = Box(t("cc_system.disks_rec_fsck_title"), icon="\uf0ad", highlighted=False)
    c_box.add_row(" ")
    if unmounted_vols:
        v_pills = " ".join(
            SelectPill(f"{v['name']} ({v['fstype']})", f"cc_sys:vol_sel:{v['name']}", selected=(active_uv is not None and v["name"] == active_uv["name"]))
            for v in unmounted_vols[:8]
        )
        c_box.add_kv(t("cc_system.disks_rec_target_vol"), v_pills)
        if active_uv is not None:
            chk_btn = ActionBtn(t("cc_system.disks_fsck_btn"), f"cc_sys:vol_fsck_term:{active_uv['name']}", tone="neutral")
            rep_btn = ActionBtn(t("cc_system.disks_rec_repair_btn"), f"cc_sys:vol_fsck_repair:{active_uv['name']}", tone="warn")
            c_box.add_kv(
                t("cc_system.disks_rec_selected_fs"),
                Txt(f"{active_uv['path']} · {active_uv['fstype']} · {active_uv['size_h']}", role="val"),
                right_markup=f"{chk_btn}  {rep_btn}",
            )
    else:
        c_box.add_row(f"  {Txt(t('cc_system.disks_rec_no_unmounted'), role='schema')}")
    c_box.add_row(" ")
    cards.append(c_box)

    # ── Card 5: Partition Table Backup & Restore (sfdisk) ───────────────────
    pt_acts = []
    if sel_obj is not None and probe.has_bin("sfdisk"):
        pt_acts.append(ActionBtn(t("cc_system.disks_pt_backup_btn", p0=sel_obj["name"]), f"cc_sys:disk_pt_backup:{sel_obj['name']}", tone="apply"))

    b_box = Box(t("cc_system.disks_pt_title"), icon="\uf0c7", actions=pt_acts, highlighted=False)
    b_box.add_row(" ")
    if disks:
        d_pills = " ".join(
            SelectPill(f"{d['name']} ({d['pttype']})", f"cc_sys:disk_sel:{d['name']}", selected=(sel_obj is not None and d["name"] == sel_obj["name"]))
            for d in disks
        )
        b_box.add_kv(t("cc_system.disks_insp_sel_drive"), d_pills)

    backups = dm["ptable_backups"]
    rst_conf = dm["ptable_restore_confirm"]
    if backups:
        b_rows = []
        for bk in backups[:8]:
            fn = bk["name"]
            dname = bk["disk"]
            d_obj = next((d for d in disks if d["name"] == dname), None)
            can_restore = bool(d_obj and not d_obj["is_protected"] and d_obj["mounted_cnt"] == 0)
            if rst_conf == fn and can_restore:
                act_s = (
                    f"{ActionBtn(t('cc_system.disks_pt_confirm_btn'), f'cc_sys:disk_pt_restore_do:{dname}:{fn}', tone='danger_soft')} "
                    f"{ActionBtn(t('common.cancel'), 'cc_sys:disk_pt_restore_cancel', tone='neutral')}"
                )
            else:
                parts_btn = []
                if can_restore:
                    parts_btn.append(ActionBtn(t("cc_system.disks_pt_restore_btn"), f"cc_sys:disk_pt_restore_ask:{fn}", tone="warn"))
                else:
                    parts_btn.append(Txt(t("cc_system.disks_tag_system") if (d_obj and d_obj["is_protected"]) else t("cc_system.disks_pt_busy"), role="schema"))
                parts_btn.append(ActionBtn("\uf00d", f"cc_sys:disk_pt_delete:{fn}", tone="danger_soft"))
                act_s = "  ".join(parts_btn)

            b_rows.append([
                Txt(canvas.truncate_plain(fn, 28), role="val"),
                Txt(f"/dev/{dname}", role="focus"),
                Txt(bk["mtime_s"], role="schema"),
                Txt(bk["size_h"], role="schema"),
                act_s,
            ])
        b_box.add_table(
            headers=[
                t("cc_system.disks_pt_col_file"),
                t("cc_system.device"),
                t("cc_system.disks_pt_col_date"),
                t("cc_system.size"),
                t("cc_system.col_actions"),
            ],
            widths=[28, 12, 17, 7, "flex"],
            rows=b_rows,
            aligns=["left", "left", "left", "right", "right"],
        )
    else:
        b_box.add_row(f"  {Txt(t('cc_system.disks_pt_empty'), role='inactive')}")
    b_box.add_row(" ")
    cards.append(b_box)
    return cards
