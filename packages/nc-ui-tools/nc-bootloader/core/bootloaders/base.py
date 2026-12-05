#!/usr/bin/env python3
"""Abstract base class, shared config helpers, and UEFI NVRAM support for NC-UI Bootloader packs."""

from __future__ import annotations

import os
import re
from typing import Any

from core import probe
from core.i18n import t
from core.privileges import get_privileged_action
from core.resilience import run_helper_async as _run_helper_async
from ui.kit import set_feedback


def esp_candidates() -> list[str]:
    mounts = probe.detect_esp_mounts()
    return mounts if mounts else ["/efi", "/boot/efi", "/boot"]


def norm_hex6(raw: str, default: str = "#ffffff") -> str:
    s = str(raw or "").strip().lstrip("#")
    if len(s) == 8 and re.match(r"^[0-9a-fA-F]{8}$", s):
        s = s[2:]
    if len(s) == 6 and re.match(r"^[0-9a-fA-F]{6}$", s):
        return f"#{s.lower()}"
    return default


def parse_bool_yesno(raw: str, default: bool = False) -> bool:
    s = str(raw or "").strip().lower()
    if s in ("yes", "true", "1", "on"):
        return True
    if s in ("no", "false", "0", "off"):
        return False
    return default


def open_boot_config_in_editor(cp: str) -> None:
    """Open active bootloader configuration file inside configured terminal editor."""
    if not cp:
        set_feedback("system", False, t("cc_system.boot_no_entries"))
        return
    ok_ed, ed_info = probe.open_in_editor(cp, sudo=True)
    if ok_ed:
        set_feedback("system", True, t("cc_settings.opened_in_terminal_editor", p0=cp))
    elif ed_info == "unset":
        set_feedback("system", False, t("common.editor_not_configured"))
    else:
        set_feedback("system", False, t("common.editor_not_found", p0=ed_info.split(":", 1)[-1]))


def run_boot_helper_async(
    cc_panel,
    busy_tag: str,
    args: list[str],
    stdin_data: str = "",
    timeout: float = 45.0,
    on_done=None,
) -> bool:
    """Execute privileged `nc-boot-ctl` subcommand asynchronously via `boot_manage`."""
    return _run_helper_async(
        cc_panel,
        "rescue_busy",
        busy_tag,
        "nc-boot-ctl",
        "boot_manage",
        args,
        stdin_data=stdin_data,
        timeout=timeout,
        on_done=on_done,
    )


def boot_helper_priv_ok() -> bool:
    priv = get_privileged_action("boot_manage")
    return bool(priv and priv.check_installed())


def parse_efibootmgr_output(raw: str, is_uefi: bool = True, has_bin: bool = True) -> dict[str, Any]:
    """Parse `efibootmgr -v` output deterministically into structured NVRAM state."""
    out: dict[str, Any] = {
        "is_uefi": bool(is_uefi),
        "available": bool(is_uefi and has_bin),
        "boot_current": "",
        "boot_next": "",
        "timeout": "",
        "boot_order": [],
        "entries": [],
    }
    if not raw:
        return out

    m_cur = re.search(r"^BootCurrent:\s*([0-9A-Fa-f]{4})\b", raw, re.MULTILINE)
    if m_cur:
        out["boot_current"] = m_cur.group(1).upper()

    m_nxt = re.search(r"^BootNext:\s*([0-9A-Fa-f]{4})\b", raw, re.MULTILINE)
    if m_nxt:
        out["boot_next"] = m_nxt.group(1).upper()

    m_to = re.search(r"^Timeout:\s*(\d+)\s*seconds?", raw, re.MULTILINE)
    if m_to:
        out["timeout"] = m_to.group(1)

    m_ord = re.search(r"^BootOrder:\s*([0-9A-Fa-f,\s]+)$", raw, re.MULTILINE)
    if m_ord:
        out["boot_order"] = [
            tok.strip().upper()
            for tok in m_ord.group(1).split(",")
            if re.fullmatch(r"[0-9A-Fa-f]{4}", tok.strip())
        ]

    by_num: dict[str, dict[str, Any]] = {}
    for ln in raw.splitlines():
        m_e = re.match(r"^Boot([0-9A-Fa-f]{4})(\*)?\s+(.+)$", ln.strip())
        if not m_e:
            continue
        num = m_e.group(1).upper()
        active = bool(m_e.group(2))
        rest = m_e.group(3).strip()
        label = rest
        dev_path = ""
        if "\t" in rest:
            label, dev_path = rest.split("\t", 1)
        else:
            m_dev = re.search(r"\s+((?:HD|PciRoot|Fv|USB|VenHw|CDROM)\(.*)", rest)
            if m_dev:
                label = rest[:m_dev.start()].strip()
                dev_path = m_dev.group(1).strip()
        by_num[num] = {
            "num": num,
            "active": active,
            "label": label.strip() or f"Boot{num}",
            "path": dev_path.strip(),
        }

    ordered: list[dict[str, Any]] = []
    seen: set[str] = set()
    for num in out["boot_order"]:
        if num in by_num:
            ordered.append(by_num[num])
            seen.add(num)
    for num, ent in by_num.items():
        if num not in seen:
            ordered.append(ent)
    out["entries"] = ordered
    return out


def probe_uefi_nvram() -> dict[str, Any]:
    """Probe live UEFI NVRAM boot variables via `efibootmgr -v`."""
    is_uefi = os.path.isdir("/sys/firmware/efi")
    has_bin = probe.has_bin("efibootmgr")
    if not (is_uefi and has_bin):
        return parse_efibootmgr_output("", is_uefi=is_uefi, has_bin=has_bin)
    ok, txt = probe.run_cmd(["efibootmgr", "-v"], timeout=2.0)
    if not ok:
        ok, txt = probe.run_cmd(["efibootmgr"], timeout=2.0)
    return parse_efibootmgr_output(txt if ok else "", is_uefi=is_uefi, has_bin=has_bin)


class BootloaderBackend:
    """Interface implemented by each split `nc-boot-*` compatibility pack."""

    kind: str = "generic"

    def build_cards(self, cc_panel, canvas, bl_info: dict) -> list:
        raise NotImplementedError

    def handle_link(self, cc_panel, uri: str) -> bool:
        return False

    def handle_prompt(self, cc_panel, action_id: str, text: str) -> bool:
        return False
