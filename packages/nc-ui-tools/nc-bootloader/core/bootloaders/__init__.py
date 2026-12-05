#!/usr/bin/env python3
"""NC-UI Multi-Bootloader Detection & Split Compatibility Pack Loader (`core/bootloaders`)."""

import glob
import importlib
import importlib.util
import os
import pkgutil
import re

from core import probe
from core.resilience import read_env_kv as _read_env_kv

# Extend package __path__ so split bootloader packs (`packages/nc-ui-bootloaders/nc-boot-*`)
# work seamlessly both in the monorepo and when installed into `/usr/lib/ncui/core/bootloaders`.
__path__ = pkgutil.extend_path(__path__, __name__)

KNOWN_BOOTLOADER_PACKS: tuple[str, ...] = (
    "limine",
    "grub",
    "systemd",
    "refind",
)

_KIND_ALIASES: dict[str, str] = {
    "limine": "limine",
    "grub": "grub",
    "grub2": "grub",
    "systemd": "systemd",
    "systemd-boot": "systemd",
    "sd-boot": "systemd",
    "sdboot": "systemd",
    "refind": "refind",
}

_BACKEND_CLASSES: dict[str, tuple[str, str]] = {
    "limine": ("core.bootloaders.limine", "LimineBackend"),
    "grub": ("core.bootloaders.grub", "GrubBackend"),
    "systemd": ("core.bootloaders.systemd", "SystemdBootBackend"),
    "refind": ("core.bootloaders.refind", "RefindBackend"),
}

_DISPLAY_NAMES: dict[str, str] = {
    "limine": "Limine",
    "grub": "GRUB2",
    "systemd": "systemd-boot",
    "refind": "rEFInd",
}


def normalize_bootloader_kind(kind: str) -> str:
    """Normalize bootloader identifier aliases (`systemd-boot` -> `systemd`, etc.)."""
    return _KIND_ALIASES.get(str(kind or "").strip().lower(), "none")


def bootloader_pack_name(kind: str) -> str:
    """Return split package name for bootloader `kind` (e.g. `nc-boot-grub`)."""
    k = normalize_bootloader_kind(kind)
    return f"nc-boot-{k}" if k in _BACKEND_CLASSES else ""


def bootloader_display_name(kind: str) -> str:
    """Return human-readable bootloader name."""
    k = normalize_bootloader_kind(kind)
    return _DISPLAY_NAMES.get(k, "Unknown")


def is_bootloader_pack_installed(kind: str) -> bool:
    """Return True if the `nc-boot-<kind>` compatibility module is importable."""
    k = normalize_bootloader_kind(kind)
    entry = _BACKEND_CLASSES.get(k)
    if not entry:
        return False
    try:
        return importlib.util.find_spec(entry[0]) is not None
    except Exception:
        return False


def list_installed_bootloader_packs() -> list[str]:
    """Return ordered list of bootloader kinds whose `nc-boot-*` pack is installed."""
    return [k for k in KNOWN_BOOTLOADER_PACKS if is_bootloader_pack_installed(k)]


def esp_candidates() -> list[str]:
    """Return detected EFI System Partition mountpoints or standard fallbacks."""
    mounts = probe.detect_esp_mounts()
    return mounts if mounts else ["/efi", "/boot/efi", "/boot"]


def _find_limine_conf(search_esps: list[str] | None = None) -> str:
    for esp in (search_esps or esp_candidates()):
        for rel in ("limine.conf", os.path.join("limine", "limine.conf")):
            cand = os.path.join(esp, rel)
            if os.path.exists(cand):
                return cand
    return ""


def _find_refind_conf(search_esps: list[str] | None = None) -> str:
    for esp in (search_esps or esp_candidates()):
        for rel in (
            os.path.join("EFI", "refind", "refind.conf"),
            os.path.join("EFI", "BOOT", "refind.conf"),
        ):
            cand = os.path.join(esp, rel)
            if os.path.isfile(cand):
                return cand
    return ""


def _find_grub_cfg(search_esps: list[str] | None = None) -> tuple[str, bool]:
    """Locate active main `grub.cfg` and return `(cfg_path, is_bls_fedora)`."""
    if os.path.isfile("/boot/grub2/grub.cfg"):
        return "/boot/grub2/grub.cfg", os.path.isdir("/boot/loader/entries")
    if os.path.isfile("/boot/grub/grub.cfg"):
        return "/boot/grub/grub.cfg", os.path.isdir("/boot/loader/entries")
    for esp in (search_esps or esp_candidates()):
        for p in sorted(glob.glob(os.path.join(esp, "EFI", "*", "grub.cfg"))):
            if os.path.isfile(p):
                # Check whether it is Fedora's 3-line stub forwarding elsewhere
                try:
                    txt = open(p, "r", encoding="utf-8", errors="ignore").read(512)
                    if "configfile" in txt and len(txt.splitlines()) <= 10 and os.path.isdir("/boot/grub2"):
                        return "/boot/grub2/grub.cfg", os.path.isdir("/boot/loader/entries")
                except OSError:
                    pass
                return p, os.path.isdir("/boot/loader/entries")
    return "", os.path.isdir("/boot/loader/entries")


def _active_uefi_hint() -> str:
    """Check `BootCurrent` via `efibootmgr` or `/sys/firmware/efi/efivars/LoaderInfo-*`."""
    if os.path.isdir("/sys/firmware/efi/efivars"):
        if glob.glob("/sys/firmware/efi/efivars/LoaderInfo-*"):
            return "systemd"
    if probe.has_bin("efibootmgr"):
        ok, out = probe.run_cmd(["efibootmgr"], timeout=1.2)
        if ok and out:
            cur = ""
            m_cur = re.search(r"^BootCurrent:\s*([0-9A-Fa-f]{4})", out, re.MULTILINE)
            if m_cur:
                cur = m_cur.group(1).upper()
            if cur:
                m_line = re.search(rf"^Boot{cur}\*?\s+([^\n]+)", out, re.MULTILINE)
                if m_line:
                    lbl = m_line.group(1).lower()
                    if "refind" in lbl:
                        return "refind"
                    if "limine" in lbl:
                        return "limine"
                    if "systemd-boot" in lbl or "linux boot manager" in lbl:
                        return "systemd"
                    if "grub" in lbl or "fedora" in lbl or "debian" in lbl or "ubuntu" in lbl:
                        return "grub"
    return ""


def detect_bootloader() -> dict:
    """Detect active bootloader (`limine` | `grub` | `systemd` | `refind` | `none`) and ESP state."""
    esp_mounts = probe.detect_esp_mounts()
    search_esps = esp_mounts or ["/efi", "/boot/efi", "/boot"]
    ukis: list[str] = []
    for esp in search_esps:
        for p in sorted(glob.glob(os.path.join(esp, "EFI", "Linux", "*.efi"))):
            if p not in ukis:
                ukis.append(p)
    has_bootctl = probe.has_bin("bootctl")
    has_efibootmgr = probe.has_bin("efibootmgr")
    rescue_env = _read_env_kv("/var/lib/ncui/rescue-status.env")

    limine_conf = _find_limine_conf(search_esps)
    if not limine_conf and rescue_env.get("LIMINE_CONF_PATH") and os.path.exists(rescue_env["LIMINE_CONF_PATH"]):
        limine_conf = rescue_env["LIMINE_CONF_PATH"]

    refind_conf = _find_refind_conf(search_esps)

    sd_conf = ""
    sd_esp = ""
    for esp in search_esps:
        cand = os.path.join(esp, "loader", "loader.conf")
        if os.path.isfile(cand):
            sd_conf = cand
            sd_esp = esp
            break
    sd_installed = bool(sd_conf)
    if not sd_installed and has_bootctl:
        ok_bc, out_bc = probe.run_cmd(["bootctl", "is-installed"], timeout=1.5)
        sd_installed = ok_bc and out_bc.strip().lower() == "yes"

    grub_cfg, grub_bls = _find_grub_cfg(search_esps)
    grub_present = bool(grub_cfg or os.path.isfile("/etc/default/grub"))

    # Disambiguate when multiple bootloaders are present on disk (e.g. Fedora creates
    # /boot/loader/entries for BLS while booting via GRUB2, or multi-boot systems).
    uefi_hint = _active_uefi_hint()
    chosen_kind = "none"
    if uefi_hint == "refind" and refind_conf:
        chosen_kind = "refind"
    elif uefi_hint == "limine" and (limine_conf or os.path.isfile("/var/lib/ncui/limine.conf.cache")):
        chosen_kind = "limine"
    elif uefi_hint == "systemd" and sd_installed:
        chosen_kind = "systemd"
    elif uefi_hint == "grub" and grub_present:
        chosen_kind = "grub"
    elif limine_conf:
        chosen_kind = "limine"
    elif refind_conf:
        chosen_kind = "refind"
    elif sd_installed and not (grub_present and grub_bls and not os.path.isfile("/boot/loader/loader.conf") and not sd_conf):
        chosen_kind = "systemd"
    elif grub_present:
        chosen_kind = "grub"
    elif sd_installed:
        chosen_kind = "systemd"
    elif os.path.isfile("/var/lib/ncui/limine.conf.cache"):
        chosen_kind = "limine"

    conf_path = ""
    entries: list[dict] = []
    loader_cfg: dict[str, str] = {}

    if chosen_kind == "limine":
        conf_path = limine_conf or rescue_env.get("LIMINE_CONF_PATH") or os.path.join(search_esps[0], "limine.conf")
    elif chosen_kind == "refind":
        conf_path = refind_conf
    elif chosen_kind == "systemd":
        conf_path = sd_conf or os.path.join(sd_esp or search_esps[0], "loader", "loader.conf")
        if sd_conf:
            try:
                with open(sd_conf, "r", encoding="utf-8", errors="ignore") as f:
                    for ln in f:
                        s = ln.strip()
                        if not s or s.startswith("#"):
                            continue
                        parts = s.split(None, 1)
                        if len(parts) == 2:
                            loader_cfg[parts[0].lower()] = parts[1].strip()
            except OSError:
                pass
        seen_ids: set[str] = set()
        for esp in ([sd_esp] if sd_esp else search_esps):
            for ep in sorted(glob.glob(os.path.join(esp, "loader", "entries", "*.conf"))):
                eid = os.path.basename(ep)
                if eid in seen_ids:
                    continue
                seen_ids.add(eid)
                meta = {"id": eid, "title": eid, "version": "-", "target": "-"}
                try:
                    with open(ep, "r", encoding="utf-8", errors="ignore") as f:
                        for ln in f:
                            s = ln.strip()
                            if not s or s.startswith("#"):
                                continue
                            parts = s.split(None, 1)
                            if len(parts) == 2:
                                k, v = parts[0].lower(), parts[1].strip()
                                if k == "title":
                                    meta["title"] = v
                                elif k == "version":
                                    meta["version"] = v
                                elif k in ("linux", "efi"):
                                    meta["target"] = v
                except OSError:
                    pass
                entries.append(meta)
        for uki in ukis:
            ub = os.path.basename(uki)
            if ub not in seen_ids:
                entries.append({"id": ub, "title": ub, "version": "UKI", "target": uki})
    elif chosen_kind == "grub":
        conf_path = "/etc/default/grub" if os.path.isfile("/etc/default/grub") else grub_cfg

    pack_name = bootloader_pack_name(chosen_kind)
    return {
        "kind": chosen_kind,
        "display_name": bootloader_display_name(chosen_kind),
        "conf_path": conf_path,
        "grub_cfg_path": grub_cfg,
        "esp_mounts": esp_mounts,
        "ukis": ukis,
        "entries": entries,
        "loader_cfg": loader_cfg,
        "has_bootctl": has_bootctl,
        "has_efibootmgr": has_efibootmgr,
        "is_uefi": os.path.isdir("/sys/firmware/efi"),
        "pack_name": pack_name,
        "pack_installed": is_bootloader_pack_installed(chosen_kind),
    }


def get_bootloader_backend(kind: str | None = None):
    """Instantiate the installed `nc-boot-*` backend for `kind` (or detected bootloader), or `None`."""
    target = normalize_bootloader_kind(kind or detect_bootloader().get("kind", ""))
    entry = _BACKEND_CLASSES.get(target)
    if not entry:
        return None
    mod_name, cls_name = entry
    try:
        mod = importlib.import_module(mod_name)
        cls = getattr(mod, cls_name, None)
        return cls() if cls is not None else None
    except ImportError:
        return None
    except Exception:
        return None
