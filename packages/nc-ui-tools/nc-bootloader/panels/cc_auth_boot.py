#!/usr/bin/env python3
"""Control Center panel: Bootloader Studio & UEFI NVRAM (`panels/cc_auth_boot.py`).

Loads the modular `nc-boot-*` compatibility pack matching the detected bootloader and renders
an optional core UEFI NVRAM (`efibootmgr`) card on all UEFI systems.
"""

from __future__ import annotations

from core.bootloaders import (
    detect_bootloader,
    get_bootloader_backend,
    list_installed_bootloader_packs,
)
from core.bootloaders.base import probe_uefi_nvram
from core.i18n import t
from core.privileges import build_privilege_modal_card
from ui.canvas import Canvas
from ui.kit import (
    ActionBtn,
    Box,
    SelectPill,
    StateBadge,
    Txt,
    feedback_cards,
)


def _build_missing_pack_card(canvas: Canvas, bl: dict) -> Box:
    dname = str(bl.get("display_name") or bl.get("kind") or "Bootloader")
    pack = str(bl.get("pack_name") or "")
    acts = [StateBadge(False, dname, t("cc_system.boot_missing_pack_badge"), on_tone="warn")]
    if bl.get("conf_path"):
        acts.append(ActionBtn(t("cc_system.open_in_editor"), "cc_boot:open_editor", tone="neutral"))

    box = Box(dname, icon="\uf013", actions=acts, highlighted=False)
    box.add_kv(t("cc_system.boot_detected_type"), Txt(dname, role="val"))
    box.add_kv(t("cc_system.boot_pack_lbl"), Txt(pack or "-", role="warn"))
    if bl.get("conf_path"):
        box.add_kv(t("cc_system.boot_conf_path"), Txt(canvas.truncate_plain(bl["conf_path"], 46), role="schema"))
    esps = ", ".join(bl.get("esp_mounts") or []) or "-"
    box.add_kv(t("cc_system.boot_esp_mounts"), Txt(esps, role="val"))
    box.add_hint(t("cc_system.boot_missing_pack_hint", p0=pack, p1=dname), tone="warn")
    return box


def _build_no_bootloader_card(bl: dict) -> Box:
    installed_packs = list_installed_bootloader_packs()
    packs_str = ", ".join(f"nc-boot-{k}" for k in installed_packs) if installed_packs else "-"
    esps = ", ".join(bl.get("esp_mounts") or []) or "-"

    box = Box(
        t("cc_system.boot_none_title"),
        icon="\uf059",
        actions=[StateBadge(False, t("cc_system.boot_detected_type"), t("cc_system.boot_not_detected"), on_tone="warn")],
        highlighted=False,
    )
    box.add_kv(t("cc_system.boot_detected_type"), Txt(t("cc_system.boot_not_detected"), role="schema"))
    box.add_kv(t("cc_system.boot_esp_mounts"), Txt(esps, role="val"))
    box.add_kv("UKIs", Txt(str(len(bl.get("ukis") or [])), role="val"))
    box.add_kv(t("cc_system.boot_pack_lbl"), Txt(packs_str, role="schema"))
    return box


def _populate_nvram_entries(target_box: Box, canvas: Canvas, nv: dict, can_write: bool) -> None:
    cur = str(nv.get("boot_current") or "")
    nxt = str(nv.get("boot_next") or "")
    cur_to = str(nv.get("timeout") or "")
    order = list(nv.get("boot_order") or [])

    if can_write:
        to_pills = [
            SelectPill(f"{sec}s", f"cc_boot:nvram:timeout:{sec}", selected=(cur_to == str(sec)))
            for sec in ("0", "2", "5", "10")
        ]
        to_pills.append(ActionBtn(t("cc_system.edit"), "cc_boot:nvram:timeout_prompt", tone="neutral"))
        target_box.add_kv(
            t("cc_system.nvram_timeout"),
            Txt(f"{cur_to}s" if cur_to else "-", role="val"),
            right_markup=" ".join(to_pills),
        )

    rows = []
    entries = nv.get("entries") or []
    for ent in entries:
        bnum = str(ent.get("num") or "")
        is_cur = bool(cur and bnum == cur)
        is_nxt = bool(nxt and bnum == nxt)
        is_active = bool(ent.get("active"))

        num_lbl = f"Boot{bnum}"
        if is_cur:
            num_lbl += " *"
        if is_nxt:
            num_lbl += " →"

        lbl = canvas.truncate_plain(str(ent.get("label") or num_lbl), 32)
        state_badge = StateBadge(is_active, "ON", "OFF", on_tone="ok")

        acts = []
        if can_write:
            if is_nxt:
                acts.append(ActionBtn(t("cc_system.nvram_next_clear"), "cc_boot:nvram:bootnext_clear", tone="warn"))
            else:
                acts.append(ActionBtn(t("cc_system.boot_next_btn"), f"cc_boot:nvram:bootnext:{bnum}", tone="neutral"))

            if bnum in order:
                idx = order.index(bnum)
                if idx > 0:
                    acts.append(ActionBtn("↑", f"cc_boot:nvram:up:{bnum}", tone="neutral", min_chars=1))
                if idx < len(order) - 1:
                    acts.append(ActionBtn("↓", f"cc_boot:nvram:dn:{bnum}", tone="neutral", min_chars=1))

            acts.append(
                SelectPill(
                    "ON" if is_active else "OFF",
                    f"cc_boot:nvram:toggle:{bnum}:{'0' if is_active else '1'}",
                    selected=is_active,
                )
            )
        rows.append([Txt(num_lbl, role="ok" if is_cur else "val"), Txt(lbl, role="val"), state_badge, " ".join(acts)])

    if rows:
        target_box.add_table(
            headers=[t("cc_system.nvram_col_num"), t("cc_system.nvram_col_label"), t("cc_system.nvram_col_state"), t("cc_system.col_actions")],
            widths=[14, 34, 8, 28],
            rows=rows,
            aligns=["left", "left", "center", "right"],
        )


def _build_uefi_nvram_card(cc_panel, canvas: Canvas, nv: dict, expanded_by_default: bool) -> Box:
    avail = bool(nv.get("available"))
    can_write = avail
    cur = str(nv.get("boot_current") or "-")
    nxt = str(nv.get("boot_next") or "-")

    acts = [StateBadge(avail, "UEFI", t("cc_system.nvram_no_bin"), on_tone="info")]
    if can_write and nv.get("boot_next"):
        acts.append(ActionBtn(t("cc_system.nvram_next_clear"), "cc_boot:nvram:bootnext_clear", tone="warn"))

    box = Box(t("cc_system.nvram_box_title"), icon="\uf2db", actions=acts, highlighted=False)
    if not avail:
        box.add_hint(t("cc_system.nvram_no_bin"), tone="warn")
        return box

    box.add_kv(
        t("cc_system.nvram_current"),
        Txt(f"Boot{cur}" if cur != "-" else "-", role="ok" if cur != "-" else "schema"),
        right_markup=Txt(f"{t('cc_system.nvram_next')}: Boot{nxt}" if nxt != "-" else f"{t('cc_system.nvram_next')}: -", role="info" if nxt != "-" else "schema"),
    )
    box.add_kv(
        t("cc_system.nvram_timeout"),
        Txt(f"{nv.get('timeout') or '-'}s", role="val"),
        right_markup=Txt(f"{len(nv.get('entries') or [])} NVRAM", role="schema"),
    )

    if expanded_by_default:
        _populate_nvram_entries(box, canvas, nv, can_write)
    else:
        box.add_collapsible(
            cc_panel,
            "boot_nvram_open",
            t("cc_system.nvram_sec"),
            lambda sub_box: _populate_nvram_entries(sub_box, canvas, nv, can_write),
        )
    return box


def build_cards(cc_panel, canvas: Canvas) -> list:
    bl = detect_bootloader()
    kind = str(bl.get("kind") or "none")
    cards = feedback_cards("system", "cc_system.rescue_title") + build_privilege_modal_card(cc_panel, canvas)

    backend = get_bootloader_backend(kind) if bl.get("pack_installed") else None
    if backend is not None:
        cards.extend(backend.build_cards(cc_panel, canvas, bl))
    elif kind != "none" and not bl.get("pack_installed"):
        cards.append(_build_missing_pack_card(canvas, bl))
    else:
        cards.append(_build_no_bootloader_card(bl))

    nv = probe_uefi_nvram()
    if nv.get("is_uefi"):
        cards.append(_build_uefi_nvram_card(cc_panel, canvas, nv, expanded_by_default=(kind == "none")))

    return cards
