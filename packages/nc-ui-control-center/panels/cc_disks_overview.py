#!/usr/bin/env python3
"""NC-UI Control Center Tab: Storage Overview, Volumes & Mount Inspector (`cc_disks_overview.py`)."""

from core import probe
from core.disk_sync import collect_disk_sync_state, is_disk_flushing
from core.i18n import t
from core.privileges import build_privilege_modal_card
from ui.canvas import Canvas
from ui.kit import (
    ActionBtn,
    Badge,
    Box,
    InspectorCell,
    SelectPill,
    StateBadge,
    Txt,
)
from ui.markup import format_bytes_short
from ui.widgets import AsciiCard
from panels.cc_disks_cairo import (
    DiskPartitionMapWidget,
    _short_part_num,
    _temp_role,
    _use_role,
)
from panels.cc_engine_disks import (
    _collect_disks_data,
    _feedback_cards,
    ensure_disks_probed,
)


def build_cards(cc_panel, canvas: Canvas) -> list:
    """Build Overview & Volumes cards (interactive topology, volume table, mount/LUKS inspector)."""
    ensure_disks_probed(cc_panel)
    dm = _collect_disks_data()
    disks = dm["physical_disks"]
    cards = _feedback_cards() + build_privilege_modal_card(cc_panel, canvas)
    sync_state = collect_disk_sync_state()

    sel_disk = dm["selected_disk"]
    sel_obj = next((d for d in disks if d["name"] == sel_disk), None)
    any_failed = any(d["smart"].get("passed") is False or (d["smart"].get("bad_sectors") or 0) > 0 for d in disks)
    any_probed = any(d["smart"].get("supported") for d in disks)

    # ── Card 1: Storage Topology Blueprint ──────────────────────────────────
    map_mode = dm["map_mode"]
    top_acts = []
    if dm["disks_busy"]:
        top_acts.append(Badge(dm["disks_busy"], style="warn"))
    elif any_failed:
        top_acts.append(Badge(t("cc_system.disks_badge_warn"), style="crit"))
    elif any_probed:
        top_acts.append(StateBadge(True, t("cc_system.disks_badge_ok")))
    if sel_obj is not None:
        top_acts.append(SelectPill(t("cc_system.disks_scope_all"), "cc_sys:disks_map_mode:all", selected=(map_mode == "all")))
        top_acts.append(SelectPill(sel_obj["name"], "cc_sys:disks_map_mode:disk", selected=(map_mode == "disk")))
    if not dm["priv_disks_ok"] or not dm["helper_synced"]:
        top_acts.append(ActionBtn(t("cc_system.btn_authorize"), "priv:request:disks_inspect", tone="apply"))
    top_acts.append(ActionBtn(t("cc_system.disks_probe_short"), "cc_sys:disks_probe", tone="neutral"))

    if sel_obj is not None:
        sm = sel_obj["smart"]
        bd = sm.get("bad_detail") if isinstance(sm.get("bad_detail"), dict) else {}

        i_hdr = Box(
            t("cc_system.disks_topo_title", p0=len(disks)),
            icon="\uf0a0",
            actions=top_acts,
            highlighted=False,
            open_bottom=True,
        )
        i_hdr.add_row(" ")

        i_foot = Box("", highlighted=False, open_top=True)
        i_foot.add_row(" ")

        fw = sm.get("firmware") or "-"
        bus_info = sel_obj["media"] if sel_obj["tran"].lower() == sel_obj["media"].lower() else f"{sel_obj['tran']} ({sel_obj['media']})"
        hw_tools = []
        if sel_obj["is_ejectable"]:
            if is_disk_flushing(sel_obj["name"], sync_state):
                hw_tools.append(Badge(t("disk_sync.flushing_short"), style="warn"))
            hw_tools.append(ActionBtn(t("cc_system.disks_eject_btn"), f"cc_sys:disk_eject:{sel_obj['name']}", tone="danger_soft"))
        if probe.has_bin("smartctl"):
            hw_tools.append(ActionBtn("smartctl", f"cc_sys:disk_smart_term:{sel_obj['path']}", tone="neutral"))
        i_foot.add_kv(
            t("cc_system.disks_insp_sel_drive"),
            Txt(canvas.truncate_plain(f"{sel_obj['model']} · FW {fw} · {bus_info}", 38), role="val"),
            right_markup=" ".join(hw_tools),
        )

        passed = sm.get("passed")
        bad_n = sm.get("bad_sectors")
        if passed is True:
            sm_badge = StateBadge(True, t("cc_system.disks_smart_ok"))
        elif passed is False:
            sm_badge = Badge(t("cc_system.disks_smart_fail"), style="crit")
        else:
            sm_badge = Txt(t("cc_system.disks_smart_na"), role="inactive")

        tele_parts = []
        if bad_n is not None:
            if bad_n > 0:
                u_err = bd.get("media", 0) or bd.get("uncorr", 0)
                tele_parts.append(Txt(f"Bad {bad_n} (R:{bd.get('realloc', 0)}·P:{bd.get('pending', 0)}·U:{u_err})", role="fault"))
            else:
                tele_parts.append(Txt("Bad 0", role="vitality"))
        if sm.get("temp_c") is not None:
            tele_parts.append(Txt(f"{sm['temp_c']}°C", role=_temp_role(sm["temp_c"])))
        if sm.get("wear_pct") is not None:
            tele_parts.append(Txt(t("cc_system.disks_wear_lbl", p0=sm["wear_pct"]), role="val"))
        tele_mid = " · ".join(tele_parts) if tele_parts else Txt(t("cc_system.disks_smart_hint"), role="schema")

        spare = sm.get("spare_pct")
        tbw = format_bytes_short(sm["bytes_written"]) if sm.get("bytes_written") else ""
        r_parts = []
        if sm.get("power_on_hours") is not None:
            r_parts.append(Txt(f"{sm['power_on_hours']}h", role="schema"))
        if tbw:
            r_parts.append(Txt(tbw, role="schema"))
        if spare is not None:
            r_parts.append(Txt(f"S:{spare}%", role="vitality" if spare > 20 else "attention"))
        elif dm["smart_updated_at"]:
            r_parts.append(Txt(dm["smart_updated_at"][5:16], role="schema"))
        i_foot.add_kv(
            t("cc_system.disks_insp_smart"),
            f"{sm_badge}  {tele_mid}",
            right_markup=" · ".join(r_parts),
        )
        i_foot.add_row(" ")

        inset_px = max(14.0, float(canvas.char_w) * 2.0)
        map_w = DiskPartitionMapWidget(
            disks,
            dm["volumes"],
            dm["vgs"],
            sel_disk,
            dm["selected_volume"],
            map_mode,
            cc_panel,
            inset_x=inset_px,
        )
        cards.append(AsciiCard(i_hdr, canvas, embedded_widget=map_w, footer_box_model=i_foot))
    else:
        empty_box = Box(t("cc_system.disks_topo_title", p0=0), icon="\uf0a0", actions=top_acts, highlighted=False)
        empty_box.add_row(" ")
        empty_box.add_row(f"  {Txt(t('cc_system.disks_none'), role='inactive')}")
        empty_box.add_row(" ")
        cards.append(empty_box)

    # ── Card 2: Partitions, Flags & LVM Volumes ─────────────────────────────
    mnt_lbl = t("cc_system.vault_mount_short")
    umnt_lbl = t("cc_system.vault_umount_short")
    act_w = max(len(mnt_lbl), len(umnt_lbl), 7)

    scope = dm["scope"]
    if scope == "all":
        vols = dm["volumes"]
    elif scope == "mountable":
        vols = [v for v in dm["volumes"] if v["is_mountable"] or v["is_luks_locked"] or v["is_luks_unlocked"]]
    else:
        vols = [v for v in dm["volumes"] if v["disk"] == sel_disk]
    sel_vol = dm["selected_volume"]

    scope_pills = [
        SelectPill(t("cc_system.disks_scope_all"), "cc_sys:disks_scope:all", selected=(scope == "all")),
        SelectPill(t("cc_system.disks_scope_sel", p0=sel_disk or "-"), "cc_sys:disks_scope:disk", selected=(scope == "disk")),
        SelectPill(t("cc_system.disks_scope_mountable"), "cc_sys:disks_scope:mountable", selected=(scope == "mountable")),
    ]
    v_box = Box(
        t("cc_system.disks_vols_title", p0=len(vols)),
        icon="\uf0ce",
        actions=scope_pills,
        highlighted=False,
    )
    v_box.add_row(" ")

    v_rows = []
    for v in vols[:28]:
        indent = "  " * min(2, v["depth"])
        ptag = _short_part_num(v["name"])
        if v["is_mountable"] and v["alias"] != v["name"]:
            vol_lbl = f"{indent}{v['alias']} ({ptag})"
        else:
            vol_lbl = f"{indent}{v['name']}"

        if v["mounted"]:
            mp_cell = Txt(canvas.truncate_plain(v["mountpoint"], 24), role="val")
        elif v["is_mountable"]:
            mp_cell = Txt(canvas.truncate_plain(f"○ {v['target_mp']}", 24), role="inactive")
        else:
            mp_cell = Txt("-", role="inactive")

        if v["is_mountable"]:
            auto_cell = SelectPill(
                t("common.on") if v["automount"] else t("common.off"),
                f"cc_sys:vol_auto_toggle:{v['name']}",
                selected=v["automount"],
                style="secondary",
            )
        elif v["in_fstab"]:
            auto_cell = Txt(t("cc_system.disks_boot_tag"), role="schema")
        else:
            auto_cell = Txt("-", role="inactive")

        up = v["use_pct"]
        cp = v.get("cow_pct")
        if up is not None:
            use_cell = Txt(f"{up:3.0f}%", role=_use_role(up))
        elif cp is not None:
            use_cell = Txt(f"C{cp:2.0f}%", role="attention" if cp >= 60 else "val")
        else:
            use_cell = Txt("-", role="inactive")

        if v["is_protected"]:
            act_cell = Txt(t("cc_system.disks_tag_system"), role="schema")
        elif v["mounted"] and v["is_mountable"]:
            act_cell = ActionBtn(umnt_lbl, f"cc_sys:vol_umount:{v['name']}", tone="danger_soft", min_chars=act_w)
        elif v["is_mountable"]:
            act_cell = ActionBtn(mnt_lbl, f"cc_sys:vol_mount:{v['name']}", tone="apply", min_chars=act_w)
        elif v["is_luks_locked"]:
            act_cell = ActionBtn(t("cc_system.disks_unlock_btn"), f"cc_sys:vol_luks_unlock:{v['name']}", tone="apply")
        elif v["is_luks_unlocked"]:
            act_cell = ActionBtn(t("cc_system.disks_lock_btn"), f"cc_sys:vol_luks_lock:{v['name']}", tone="danger_soft")
        else:
            act_cell = Txt("-", role="inactive")

        v_is_sel = bool(v["name"] == sel_vol)
        v_rows.append([
            InspectorCell(canvas.truncate_plain(vol_lbl, 21), f"cc_sys:vol_sel:{v['name']}", selected=v_is_sel),
            Txt(f"{v['size_h']} · {v['fstype']}", role="val"),
            mp_cell,
            auto_cell,
            use_cell,
            act_cell,
        ])
    if v_rows:
        v_box.add_table(
            headers=[
                t("cc_system.disks_col_volume"),
                t("cc_system.disks_col_size_fs"),
                t("cc_system.mountpoint"),
                t("cc_system.vault_col_auto"),
                t("cc_system.use"),
                t("cc_system.col_actions"),
            ],
            widths=[20, 14, "flex", 7, 6, 10],
            rows=v_rows,
            aligns=["left", "left", "left", "center", "right", "right"],
        )
    else:
        v_box.add_row(f"  {Txt(t('cc_system.disks_vols_empty'), role='inactive')}")

    if dm["lvs"]:
        def _build_lvm(bx: Box):
            lv_rows = [
                [
                    Txt(r["vg_name"], role="schema"),
                    Txt(r["lv_name"], role="focus"),
                    Txt(r["size_h"], role="val"),
                    Txt(r["lv_attr"], role="schema"),
                    Txt(r["data_pct_s"], role="inactive" if r["data_pct_s"] == "-" else "val"),
                ]
                for r in dm["lvs"][:16]
            ]
            bx.add_table(
                headers=["VG", t("cc_system.lv"), t("cc_system.size"), "ATTR", t("cc_system.data")],
                widths=[10, "flex", 10, 12, 10],
                rows=lv_rows,
            )

        vg_sum = " · ".join(f"{vg['vg_name']} {vg['size_h']} ({vg['free_h']} {t('cc_system.disks_map_vg_free').lower()})" for vg in dm["vgs"])
        v_box.add_collapsible(
            cc_panel,
            "sys_lvm",
            t("cc_system.lvm_logical_volumes", p0=len(dm["lvs"])),
            _build_lvm,
            summary=vg_sum,
        )

    v_box.add_row(" ")
    cards.append(v_box)

    return cards
