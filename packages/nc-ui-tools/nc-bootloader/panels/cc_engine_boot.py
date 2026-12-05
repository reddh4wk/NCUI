#!/usr/bin/env python3
"""NC-UI Modular Bootloader Studio & UEFI NVRAM Engine (`panels/cc_engine_boot.py`).

Thin coordinator delegating bootloader-specific parsing, previewing, and editing to the
installed `nc-boot-*` compatibility pack (`core.bootloaders`), while handling shared
editor launch, `bootctl status`, and core UEFI NVRAM (`efibootmgr`) actions.
"""

from __future__ import annotations

import re

from core import probe
from core.bootloaders import (  # noqa: F401
    bootloader_pack_name,
    detect_bootloader,
    get_bootloader_backend,
    list_installed_bootloader_packs,
)
from core.bootloaders.base import (  # noqa: F401
    open_boot_config_in_editor,
    probe_uefi_nvram,
    run_boot_helper_async,
)
from core.i18n import t
from ui.kit import set_feedback


def _format_bootctl_status(raw: str) -> str:
    interesting: list[str] = []
    for ln in (raw or "").splitlines():
        s = ln.strip()
        if any(
            s.startswith(pfx)
            for pfx in (
                "Product:",
                "Firmware:",
                "Secure Boot:",
                "Current Boot Loader:",
                "ESP:",
                "Stub:",
            )
        ):
            interesting.append(s)
        if len(interesting) >= 3:
            break
    if interesting:
        return " · ".join(interesting)[:180]
    first = next((ln.strip() for ln in (raw or "").splitlines() if ln.strip()), "")
    return first[:180] or "bootctl ok"


def _dispatch_nvram_action(cc_panel, payload: str) -> bool:
    def _on_done(opened: bool, rc: int, out: str):
        if opened:
            return
        if rc == 0:
            set_feedback("system", True, t("cc_system.nvram_fb_updated"))
        else:
            err = out.splitlines()[-1] if out else "error"
            set_feedback("system", False, t("cc_system.boot_fb_err", p0=err[:140]))

    run_boot_helper_async(cc_panel, "NVRAM", ["nvram-action-stdin"], stdin_data=payload, on_done=_on_done)
    return True


def _handle_nvram_link(cc_panel, sub: str) -> bool:
    parts = sub.split(":")
    op = parts[1] if len(parts) > 1 else ""

    if op == "bootnext" and len(parts) > 2:
        bnum = parts[2].strip().upper()
        if not re.fullmatch(r"[0-9A-F]{4}", bnum):
            return False
        return _dispatch_nvram_action(cc_panel, f"bootnext:{bnum}\n")

    if op == "bootnext_clear":
        return _dispatch_nvram_action(cc_panel, "bootnext-clear\n")

    if op in ("up", "dn") and len(parts) > 2:
        bnum = parts[2].strip().upper()
        nv = probe_uefi_nvram()
        order = list(nv.get("boot_order") or [])
        if bnum not in order:
            return True
        idx = order.index(bnum)
        swap_idx = idx - 1 if op == "up" else idx + 1
        if swap_idx < 0 or swap_idx >= len(order):
            return True
        order[idx], order[swap_idx] = order[swap_idx], order[idx]
        return _dispatch_nvram_action(cc_panel, f"order:{','.join(order)}\n")

    if op == "toggle" and len(parts) > 3:
        bnum = parts[2].strip().upper()
        state = "1" if parts[3] == "1" else "0"
        if not re.fullmatch(r"[0-9A-F]{4}", bnum):
            return False
        return _dispatch_nvram_action(cc_panel, f"toggle:{bnum}:{state}\n")

    if op == "timeout" and len(parts) > 2:
        try:
            sec = max(0, min(60, int(parts[2])))
        except ValueError:
            return False
        return _dispatch_nvram_action(cc_panel, f"timeout:{sec}\n")

    if op == "timeout_prompt":
        nv = probe_uefi_nvram()
        cc_panel.open_prompt("cc_boot_nvram_timeout", t("cc_system.nvram_timeout"), nv.get("timeout") or "5")
        return True

    return False


def handle_cc_boot_link(cc_panel, uri: str) -> bool:
    """Dispatch `cc_boot:*` actions to shared NVRAM/editor handlers or the active `nc-boot-*` backend."""
    if not uri.startswith("cc_boot:"):
        return False

    sub = uri[len("cc_boot:"):]
    if sub == "open_editor" or sub.startswith("open_editor:"):
        path = sub.split(":", 1)[1] if ":" in sub else ""
        if not path:
            path = str(detect_bootloader().get("conf_path") or "")
        open_boot_config_in_editor(path)
        return True

    if sub == "bootctl_status":
        ok, out = probe.run_cmd(["bootctl", "status"], timeout=3.0)
        if ok:
            set_feedback("system", True, _format_bootctl_status(out))
        else:
            err = (out or "bootctl unavailable").splitlines()[-1]
            set_feedback("system", False, t("cc_system.boot_fb_err", p0=err[:140]))
        return True

    if sub.startswith("nvram:"):
        return _handle_nvram_link(cc_panel, sub)

    backend = get_bootloader_backend()
    if backend and backend.handle_link(cc_panel, uri):
        return True
    return False


def handle_cc_boot_prompt(cc_panel, action_id: str, text: str) -> bool:
    """Handle submitted prompt dialogs for Bootloader Studio and UEFI NVRAM."""
    if action_id == "cc_boot_nvram_timeout":
        try:
            sec = int(str(text or "").strip())
        except ValueError:
            set_feedback("system", False, t("cc_system.boot_fb_err", p0="0..60"))
            return True
        if sec < 0 or sec > 60:
            set_feedback("system", False, t("cc_system.boot_fb_err", p0="0..60"))
            return True
        return _dispatch_nvram_action(cc_panel, f"timeout:{sec}\n")

    backend = get_bootloader_backend()
    if backend and backend.handle_prompt(cc_panel, action_id, text):
        return True
    return False
