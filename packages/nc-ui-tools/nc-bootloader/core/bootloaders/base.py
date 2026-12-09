#!/usr/bin/env python3
"""Abstract base class, shared config helpers, and UEFI NVRAM support for NC-UI Bootloader packs."""

from __future__ import annotations

import copy
import os
import re
from typing import Any

from core import probe
from core.i18n import t
from core.privileges import get_privileged_action
from core.resilience import run_helper_async as _run_helper_async
from core.state import STATE
from ui.kit import set_feedback


def esp_candidates() -> list[str]:
    mounts = probe.detect_esp_mounts()
    return mounts if mounts else ["/efi", "/boot/efi", "/boot"]


def find_limine_conf(search_esps: list[str] | None = None) -> str:
    for esp in (search_esps or esp_candidates()):
        for rel in ("limine.conf", os.path.join("limine", "limine.conf")):
            cand = os.path.join(esp, rel)
            if os.path.exists(cand):
                return cand
    return ""


def stage_boot_draft(state_key: str, loader, mutator, *, post=None) -> None:
    """Deep-copy current studio model, mutate it in place, and store under `STATE['telemetry'][state_key]`."""
    draft = copy.deepcopy(loader()["model"])
    mutator(draft)
    if post is not None:
        post(draft)
    STATE.set("telemetry", state_key, draft)


def boot_fb_callback(ok_msg: str, *, err_key: str = "cc_system.boot_fb_err", on_ok=None):
    """Build standard async helper callback reporting success/last-line error feedback."""
    def _cb(opened: bool, rc: int, out: str) -> None:
        if opened:
            return
        if rc == 0:
            if on_ok is not None:
                on_ok()
            set_feedback("system", True, ok_msg)
        else:
            set_feedback("system", False, t(err_key, p0=(out.splitlines()[-1] if out else "error")[:140]))
    return _cb


def apply_boot_draft(
    cc_panel,
    state_key: str,
    busy_tag: str,
    subcmd: str,
    render_fn,
    *,
    timeout: float = 20.0,
    ok_key: str = "cc_system.limine_fb_applied",
    err_key: str = "cc_system.boot_fb_err",
    preview_key: str = "",
) -> None:
    """Render and apply a staged bootloader draft asynchronously via `nc-boot-ctl`."""
    draft = STATE.get("telemetry", state_key, None)
    if not isinstance(draft, dict):
        set_feedback("system", True, t("cc_system.limine_fb_no_changes"))
        return

    def _clear() -> None:
        STATE.set("telemetry", state_key, None)
        if preview_key:
            STATE.set("telemetry", preview_key, "")

    run_boot_helper_async(
        cc_panel,
        busy_tag,
        [subcmd],
        stdin_data=render_fn(draft),
        timeout=timeout,
        on_done=boot_fb_callback(t(ok_key), err_key=err_key, on_ok=_clear),
    )


def handle_wallpaper_prompt(
    cc_panel,
    text: str,
    subcmd: str,
    ok_prefix: str,
    preview_key: str,
    stage_fn,
    field: str,
    *,
    err_key: str = "cc_system.boot_fb_err",
    name_idx: int = 2,
) -> bool:
    """Validate and stage a bootloader wallpaper/banner path via `nc-boot-ctl`."""
    wp_p = str(text or "").strip()
    if not wp_p or ".." in wp_p or not os.path.isfile(wp_p):
        set_feedback("system", False, t(err_key, p0=wp_p or "missing file"))
        return True

    def _on_wp(opened: bool, rc: int, out: str) -> None:
        if opened:
            return
        if rc == 0 and ok_prefix in out:
            parts = out.splitlines()[-1].split("|")
            val = parts[1] if len(parts) > 1 else (os.path.basename(wp_p) if name_idx == 1 else "")
            label = parts[name_idx] if len(parts) > name_idx and parts[name_idx] else os.path.basename(wp_p)
            if val:
                STATE.set("telemetry", preview_key, wp_p)
                stage_fn(lambda m, v=val: m.__setitem__(field, v))
            set_feedback("system", True, t("cc_system.limine_fb_wp_staged", p0=label))
        else:
            set_feedback("system", False, t(err_key, p0=(out.splitlines()[-1] if out else "error")[:140]))

    run_boot_helper_async(cc_panel, "WALL", [subcmd], stdin_data=f"{wp_p}\n", timeout=25.0, on_done=_on_wp)
    return True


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
