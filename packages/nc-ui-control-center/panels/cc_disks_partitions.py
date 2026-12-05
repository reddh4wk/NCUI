#!/usr/bin/env python3
"""NC-UI Control Center Tab: USB & Removable Media (`cc_disks_partitions.py`)."""

from core import probe
from core.disk_sync import collect_disk_sync_state, is_disk_flushing
from core.i18n import t
from core.privileges import build_privilege_modal_card
from ui.canvas import Canvas
from ui.kit import (
    ActionBtn,
    Badge,
    Box,
    SelectPill,
    Txt,
)
from ui.widgets import AsciiCard
from panels.cc_disks_cairo import DiskPartitionStripWidget
from panels.cc_engine_disks import (
    _collect_disks_data,
    _feedback_cards,
    build_disk_strip_segments,
    ensure_disks_probed,
)


def _is_removable_usb(d: dict | None) -> bool:
    return bool(
        d
        and d.get("tran") == "USB"
        and d.get("is_ejectable")
        and not str(d.get("name") or "").startswith("nvme")
    )


def _pick_usb_default_disk(dm: dict) -> dict | None:
    disks = dm["physical_disks"]
    if not disks:
        return None
    sel_name = dm["selected_disk"]
    sel_obj = next((d for d in disks if d["name"] == sel_name), None)
    if sel_obj is not None:
        return sel_obj
    usb_obj = next((d for d in disks if _is_removable_usb(d)), None)
    return usb_obj or disks[0]


def _render_usb_format_section(u_foot: Box, dm: dict, sel_d: dict) -> None:
    u_foot.add_section(t("cc_system.disks_fmt_studio_title"))
    if not _is_removable_usb(sel_d):
        u_foot.add_row(f"  {Txt(t('cc_system.disks_usb_only_lock'), role='schema')}")
        return

    fmt_pt = dm["usb_fmt_ptable"]
    u_foot.add_kv(
        t("cc_system.disks_fmt_ptable"),
        " ".join([
            SelectPill(t("cc_system.disks_fmt_pt_gpt"), "cc_sys:usb_fmt_ptable:gpt", selected=(fmt_pt == "gpt")),
            SelectPill(t("cc_system.disks_fmt_pt_mbr"), "cc_sys:usb_fmt_ptable:mbr", selected=(fmt_pt == "mbr")),
        ]),
    )

    fs_cat = dm["fs_catalog"]
    fmt_fs = dm["usb_fmt_fs"]
    avail_pills = [
        SelectPill(item["label"], f"cc_sys:usb_fmt_fs:{item['code']}", selected=(fmt_fs == item["code"]))
        for item in fs_cat if item["available"]
    ]
    u_foot.add_kv(
        t("cc_system.disks_fmt_fs"),
        " ".join(avail_pills) if avail_pills else Txt("-", role="inactive"),
    )

    missing_fs = [item for item in fs_cat if not item["available"]]
    if missing_fs and not dm["hide_missing"]:
        miss_badges = "  ".join(
            Badge(t("cc_system.disks_pkg_missing", p0=item["label"], p1=item["pkg"]), style="warn")
            for item in missing_fs
        )
        u_foot.add_kv(t("cc_system.disks_fmt_missing_fs"), miss_badges)

    fmt_w = dm["usb_fmt_wipe"]
    u_foot.add_kv(
        t("cc_system.disks_fmt_wipe_mode"),
        " ".join([
            SelectPill(t("cc_system.disks_fmt_wipe_quick"), "cc_sys:usb_fmt_wipe:quick", selected=(fmt_w == "quick")),
            SelectPill(t("cc_system.disks_fmt_wipe_zero"), "cc_sys:usb_fmt_wipe:zero", selected=(fmt_w == "zero")),
        ]),
    )

    if dm["usb_fmt_confirm"] == sel_d["name"]:
        wipe_act = " ".join([
            ActionBtn(t("cc_system.disks_usb_fmt_confirm"), f"cc_sys:usb_fmt_do:{sel_d['name']}", tone="danger_soft"),
            ActionBtn(t("common.cancel"), "cc_sys:usb_fmt_cancel", tone="neutral"),
        ])
    else:
        wipe_act = ActionBtn(
            t("cc_system.disks_usb_fmt_wipe", p0=f"/dev/{sel_d['name']}"),
            f"cc_sys:usb_fmt_ask:{sel_d['name']}",
            tone="danger_soft",
        )
    lbl_btn = ActionBtn(f"\uf044 {dm['usb_fmt_lbl']}", f"cc_sys:usb_fmt_lbl_open:{sel_d['name']}", tone="neutral")
    u_foot.add_kv(t("cc_system.disks_fmt_label"), lbl_btn, right_markup=wipe_act)


def _build_empty_rm_card(cc_panel, dm: dict) -> Box | None:
    if not dm["empty_rm"]:
        return None
    has_eject = probe.has_bin("eject")
    rm_box = Box(
        t("cc_system.disks_empty_rm_sec", p0=len(dm["empty_rm"])),
        icon="\uf0c8",
        highlighted=False,
    )
    rm_box.add_row(" ")
    rm_rows = []
    for r in dm["empty_rm"]:
        opt_act = (
            ActionBtn(t("cc_system.disks_usb_eject_short"), f"cc_sys:usb_eject_opt:{r['path']}", tone="neutral")
            if (r.get("is_optical") and has_eject)
            else Txt("-", role="inactive")
        )
        rm_rows.append([
            Txt(r["path"], role="schema"),
            Txt(r["tran"], role="schema"),
            Txt(r["model"], role="val"),
            opt_act,
        ])
    rm_box.add_table(
        headers=[
            t("cc_system.device"),
            t("cc_system.disks_col_bus"),
            t("cc_system.disks_col_model"),
            t("cc_system.col_actions"),
        ],
        widths=[13, 8, "flex", 10],
        rows=rm_rows,
        aligns=["left", "left", "left", "right"],
    )
    rm_box.add_row(" ")
    return rm_box


def build_cards(cc_panel, canvas: Canvas) -> list:
    """Build USB & Removable Media cards with Cairo layout strip and USBGuard section link."""
    ensure_disks_probed(cc_panel)
    dm = _collect_disks_data()
    cards = _feedback_cards() + build_privilege_modal_card(cc_panel, canvas)
    sync_state = collect_disk_sync_state()

    disks = dm["physical_disks"]
    sel_d = _pick_usb_default_disk(dm)
    segs = build_disk_strip_segments(sel_d, dm["volumes"])

    hdr_acts = []
    if dm["usb_hub"]["usbguard_installed"]:
        hdr_acts.append(ActionBtn(t("cc_system.disks_open_usbguard_btn"), "cc:section:auth:usbguard", tone="neutral"))
    if sel_d is not None:
        if probe.has_bin("gparted"):
            hdr_acts.append(ActionBtn(t("cc_system.disks_open_gparted_btn"), f"cc_sys:disk_gparted:{sel_d['path']}", tone="neutral"))
        if probe.has_bin("cfdisk"):
            hdr_acts.append(ActionBtn("cfdisk", f"cc_sys:disk_cfdisk:{sel_d['path']}", tone="neutral"))
    hdr_acts.append(ActionBtn(t("cc_system.disks_usb_rescan_btn"), "cc_sys:disks_probe", tone="neutral"))

    u_hdr = Box(
        t("cc_system.disks_usb_layout_title"),
        icon="\uf287",
        actions=hdr_acts,
        highlighted=False,
        open_bottom=True,
    )
    u_hdr.add_row(" ")

    u_foot = Box("", highlighted=False, open_top=True)
    u_foot.add_row(" ")

    if sel_d is not None:
        d_pills = " ".join(
            SelectPill(f"{d['name']} ({d['size_h']})", f"cc_sys:disk_sel:{d['name']}", selected=(d["name"] == sel_d["name"]))
            for d in disks
        )
        r_acts = []
        if _is_removable_usb(sel_d):
            if is_disk_flushing(sel_d["name"], sync_state):
                r_acts.append(Badge(t("disk_sync.flushing_short"), style="warn"))
            d_mnt = next((v for v in dm["volumes"] if v["disk"] == sel_d["name"] and v["mounted"]), None)
            if d_mnt is not None:
                r_acts.append(ActionBtn(t("cc_system.disks_umount_btn"), f"cc_sys:vol_umount:{d_mnt['name']}", tone="danger_soft"))
            r_acts.append(ActionBtn(t("cc_system.disks_eject_btn"), f"cc_sys:disk_eject:{sel_d['name']}", tone="danger_soft"))
            r_acts.append(ActionBtn(t("cc_system.disks_usb_iso_btn"), f"cc_sys:usb_flash_iso:{sel_d['name']}", tone="warn"))
        u_foot.add_kv(t("cc_system.disks_insp_sel_drive"), d_pills, right_markup=" ".join(r_acts))
        _render_usb_format_section(u_foot, dm, sel_d)
    else:
        u_foot.add_row(f"  {Txt(t('cc_system.disks_none'), role='inactive')}")

    u_foot.add_row(" ")
    inset_px = max(14.0, float(canvas.char_w) * 2.0)
    sel_vol = dm["selected_volume"]
    strip_sel_id = sel_vol if any(s["id"] == sel_vol for s in segs) else (segs[0]["id"] if segs else "")
    strip_w = DiskPartitionStripWidget(
        sel_d,
        sel_d["pttype"] if sel_d else "-",
        segs,
        strip_sel_id,
        cc_panel,
        inset_x=inset_px,
        on_select_uri_prefix="cc_sys:vol_sel:",
    )
    cards.append(AsciiCard(u_hdr, canvas, embedded_widget=strip_w, footer_box_model=u_foot))

    rm_card = _build_empty_rm_card(cc_panel, dm)
    if rm_card is not None:
        cards.append(rm_card)
    return cards
