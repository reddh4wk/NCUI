#!/usr/bin/env python3
"""NC-UI Disks, User Mounts, USB Hub & Storage Topology Engine (`panels/cc_engine_disks.py`)."""

import glob
import json
import os
import re
import shlex
import subprocess
import time
from core import probe
from core.i18n import t
from core.paths import find_libexec_helper
from core.privileges import get_privileged_action, request_privilege_modal
from core.resilience import (
    SBIN_DST_DIR,
    expand_user_token,
    file_sha256,
    run_helper_async as _run_helper_async,
)
from core.state import STATE
from ui.kit import feedback_cards, set_feedback, start_inline_input
from ui.markup import format_bytes_short

_PROTECTED_EXACT = {
    "/", "/boot", "/efi", "/boot/efi", "/home", "/var", "/usr", "/opt",
    "/srv", "/tmp", "/etc", "/root", "/dev", "/proc", "/sys", "/run",
    "[SWAP]", "SWAP",
}
_PROTECTED_PREFIXES = (
    "/var/", "/boot/", "/efi/", "/usr/", "/etc/", "/proc/", "/sys/", "/dev/", "/run/ncui-",
)
_MOUNTABLE_FS = {
    "ntfs", "ntfs3", "vfat", "fat", "msdos", "exfat",
    "ext4", "ext3", "ext2", "btrfs", "xfs", "f2fs", "iso9660", "udf",
}
_POSIX_FS = {"ext4", "ext3", "ext2", "btrfs", "xfs", "f2fs"}
_ALIAS_RE = re.compile(r"^[^/\\\"\x00-\x1f]{1,40}$")
_MP_RE = re.compile(r"^/[a-zA-Z0-9_./-]{1,96}$")
_EXTRA_OPTS_RE = re.compile(r"^[a-zA-Z0-9_.,=:-]{0,96}$")

_USBGUARD_CACHE: dict = {"ts": 0.0, "data": None}


def _set_sys_fb(ok: bool, msg: str) -> None:
    set_feedback("system", ok, msg)


def _feedback_cards() -> list:
    return feedback_cards("system", "cc_system.system_control_status")


def _invalidate_usb_cache() -> None:
    _USBGUARD_CACHE["ts"] = 0.0
    _USBGUARD_CACHE["data"] = None


def _schedule_delayed_refresh(cc_panel, delay_ms: int = 1200) -> None:
    try:
        from gi.repository import GLib

        def _cb() -> bool:
            _invalidate_usb_cache()
            if cc_panel and getattr(cc_panel, "shell", None):
                cc_panel.shell.refresh_view()
            return False

        GLib.timeout_add(delay_ms, _cb)
    except Exception:
        pass


def _is_protected_mp(mp: str) -> bool:
    norm = (mp or "").rstrip("/") or "/"
    if norm in _PROTECTED_EXACT:
        return True
    return any(norm.startswith(p) for p in _PROTECTED_PREFIXES)


def _read_disks_conf() -> dict:
    path = os.environ.get("NC_DISKS_CONF", "/etc/ncui/disks.json")
    out = {
        "settings": {
            "base_mountpoint": "/mnt",
            "visibility": "both",
            "symlink_dir": "~/Disks",
        },
        "volumes": {},
    }
    if os.path.isfile(path):
        try:
            with open(path, "r", encoding="utf-8", errors="ignore") as f:
                raw = json.load(f)
            if isinstance(raw, dict):
                if isinstance(raw.get("settings"), dict):
                    out["settings"].update(raw["settings"])
                if isinstance(raw.get("volumes"), dict):
                    out["volumes"] = raw["volumes"]
        except Exception:
            pass
    return out


def _read_fstab_specs() -> tuple[set[str], set[str]]:
    """Return `(all_fstab_specs, ncui_managed_ids)` parsed from `/etc/fstab` (zero fork)."""
    specs: set[str] = set()
    managed: set[str] = set()
    fpath = os.environ.get("NC_DISKS_FSTAB", "/etc/fstab")
    if not os.path.isfile(fpath):
        return specs, managed
    try:
        with open(fpath, "r", encoding="utf-8", errors="ignore") as f:
            for ln in f:
                if "# ncui-disk:" in ln:
                    mid = ln.split("# ncui-disk:", 1)[1].strip().split()[0]
                    if mid:
                        managed.add(mid)
                code = ln.split("#", 1)[0].strip()
                if code:
                    parts = code.split()
                    if parts:
                        specs.add(parts[0])
    except Exception:
        pass
    return specs, managed


def _is_helper_synced() -> bool:
    src = find_libexec_helper("nc-disks")
    dst = os.path.join(SBIN_DST_DIR, "nc-disks")
    if not src or not os.path.isfile(dst):
        return False
    return file_sha256(src) == file_sha256(dst)


def _slugify(txt: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9_-]+", "-", str(txt or "").strip().lower()).strip("-")
    return s[:32] or "disk"


def _statvfs_metrics(mp: str) -> tuple[int | None, int | None, float | None]:
    try:
        st = os.statvfs(mp)
        tot = int(st.f_blocks) * int(st.f_frsize)
        if tot <= 0:
            return None, None, None
        avail = int(st.f_bavail) * int(st.f_frsize)
        used = max(0, tot - int(st.f_bfree) * int(st.f_frsize))
        pct = min(100.0, max(0.0, (used / float(tot)) * 100.0))
        return used, avail, pct
    except OSError:
        return None, None, None


def _usb_port_for_block(dev_name: str) -> str:
    sys_p = f"/sys/block/{dev_name}"
    if not os.path.exists(sys_p):
        return ""
    try:
        real = os.path.realpath(sys_p)
    except OSError:
        return ""
    m = re.search(r"/(\d+-[0-9.]+):\d+\.\d+/", real)
    return m.group(1) if m else ""


def _read_sysfs_str(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            return f.read().strip()
    except OSError:
        return ""


def _format_usb_speed(speed_raw: str) -> str:
    try:
        sp = int(float(speed_raw))
    except (TypeError, ValueError):
        return "USB"
    if sp >= 20000:
        return "USB3.2 20G"
    if sp >= 10000:
        return "USB3.2 10G"
    if sp >= 5000:
        return "USB3 5G"
    if sp >= 480:
        return "USB2"
    if sp > 0:
        return f"USB {sp}M"
    return "USB"


def _get_usbguard_cached() -> dict:
    now = time.monotonic()
    if _USBGUARD_CACHE["data"] is not None and (now - _USBGUARD_CACHE["ts"]) < 2.0:
        return _USBGUARD_CACHE["data"]
    try:
        from panels.cc_engine_auth import probe_usbguard_devices
        res = probe_usbguard_devices()
    except Exception:
        res = {"active": False, "installed": False, "priv_ok": False, "devices": [], "error": ""}
    _USBGUARD_CACHE["ts"] = now
    _USBGUARD_CACHE["data"] = res
    return res


def _can_edit_label(fst_low: str) -> bool:
    if fst_low in ("vfat", "fat", "msdos"):
        return probe.has_bin("fatlabel")
    if fst_low in ("ext4", "ext3", "ext2"):
        return probe.has_bin("e2label")
    if fst_low == "exfat":
        return probe.has_bin("exfatlabel")
    if fst_low in ("ntfs", "ntfs3"):
        return probe.has_bin("ntfslabel")
    return False


def _avail_usb_formats() -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    if probe.has_bin("mkfs.vfat"):
        out.append(("vfat", "FAT32"))
    if probe.has_bin("mkfs.exfat"):
        out.append(("exfat", "exFAT"))
    if probe.has_bin("mkfs.ext4"):
        out.append(("ext4", "EXT4"))
    if probe.has_bin("mkfs.ntfs"):
        out.append(("ntfs", "NTFS"))
    return out


def _collect_usb_hub(physical_disks: list[dict], all_volumes: list[dict], empty_rm: list[dict]) -> dict:
    ug = _get_usbguard_cached()
    ug_by_port: dict[str, dict] = {}
    for d in ug.get("devices") or []:
        if d.get("cls") == "STORAGE" and d.get("port"):
            ug_by_port[d["port"]] = d

    empty_ports = {r["usb_port"] for r in empty_rm if r.get("usb_port")}
    online_ports: dict[str, dict] = {}
    items: list[dict] = []

    for d in physical_disks:
        if not (d["tran"] == "USB" or d["rm"] or d["hotplug"]):
            continue
        port = d.get("usb_port") or ""
        if port:
            online_ports[port] = d
        d_vols = [v for v in all_volumes if v["disk"] == d["name"] and (v["is_mountable"] or v["mounted"])]
        pri_v = d_vols[0] if d_vols else next((v for v in all_volumes if v["disk"] == d["name"]), None)
        ug_dev = ug_by_port.get(port, {})
        sp_raw = _read_sysfs_str(f"/sys/bus/usb/devices/{port}/speed") if port else ""
        bus_lbl = _format_usb_speed(sp_raw) if port else d["tran"]
        if port:
            bus_lbl = f"{bus_lbl} · {port}"
        disp_name = pri_v["alias"] if (pri_v and pri_v["alias"] != pri_v["name"]) else d["model"]
        items.append({
            "kind": "online",
            "key": f"disk:{d['name']}",
            "disk_name": d["name"],
            "disk_path": d["path"],
            "vol_name": pri_v["name"] if pri_v else "",
            "name": disp_name,
            "dev_tag": pri_v["name"] if pri_v else d["name"],
            "bus_lbl": bus_lbl,
            "size_h": pri_v["size_h"] if pri_v else d["size_h"],
            "fstype": pri_v["fstype"] if pri_v else d["pttype"],
            "mounted": bool(pri_v["mounted"]) if pri_v else (d["mounted_cnt"] > 0),
            "mountpoint": pri_v["mountpoint"] if (pri_v and pri_v["mounted"]) else (pri_v["target_mp"] if pri_v else "-"),
            "is_mountable": bool(pri_v and pri_v["is_mountable"]),
            "is_ejectable": d["is_ejectable"],
            "is_usb_disk": bool(d["tran"] == "USB" and d["is_ejectable"] and not d["name"].startswith(("nvme", "sr"))),
            "can_label": bool(pri_v and not pri_v["mounted"] and pri_v["can_label"]),
            "usbguard_id": str(ug_dev.get("id") or ""),
            "port": port,
        })

    # Inspect sysfs + USBGuard for blocked or standby/ejected USB Mass Storage sticks
    seen_ports = set(online_ports.keys()) | empty_ports
    cand_ports: set[str] = set(ug_by_port.keys())
    if os.path.isdir("/sys/bus/usb/devices"):
        try:
            for entry in os.listdir("/sys/bus/usb/devices"):
                if not re.match(r"^\d+-[0-9.]+$", entry):
                    continue
                ddir = f"/sys/bus/usb/devices/{entry}"
                if _read_sysfs_str(f"{ddir}/bDeviceClass") == "08" or any(
                    _read_sysfs_str(p) == "08" for p in glob.glob(f"{ddir}/{entry}:*/bInterfaceClass")
                ):
                    cand_ports.add(entry)
        except OSError:
            pass

    for port in sorted(cand_ports):
        if port in seen_ports:
            continue
        ddir = f"/sys/bus/usb/devices/{port}"
        ug_dev = ug_by_port.get(port, {})
        if not os.path.isdir(ddir) and not ug_dev:
            continue
        auth_s = _read_sysfs_str(f"{ddir}/authorized") if os.path.isdir(ddir) else ("0" if ug_dev.get("status") != "allow" else "1")
        sp_lbl = _format_usb_speed(_read_sysfs_str(f"{ddir}/speed")) if os.path.isdir(ddir) else "USB"
        prod = _read_sysfs_str(f"{ddir}/product")
        mfg = _read_sysfs_str(f"{ddir}/manufacturer")
        vid = _read_sysfs_str(f"{ddir}/idVendor")
        pid = _read_sysfs_str(f"{ddir}/idProduct")
        vid_pid = str(ug_dev.get("vid_pid") or (f"{vid}:{pid}" if (vid and pid) else ""))
        name = prod or str(ug_dev.get("name") or "") or vid_pid or f"USB {port}"
        if mfg and mfg.lower() not in ("usb", "generic", "generic-") and mfg.lower() not in name.lower():
            name = f"{mfg} {name}"
        is_blocked = (auth_s == "0") or (ug_dev and ug_dev.get("status") in ("block", "reject"))
        items.append({
            "kind": "blocked" if is_blocked else "standby",
            "key": f"usb:{port}",
            "disk_name": "",
            "disk_path": "",
            "vol_name": "",
            "name": name.strip(),
            "dev_tag": port,
            "bus_lbl": f"{sp_lbl} · {port}",
            "size_h": "-",
            "fstype": vid_pid or "USB-MS",
            "mounted": False,
            "mountpoint": "-",
            "is_mountable": False,
            "is_ejectable": False,
            "is_usb_disk": False,
            "can_label": False,
            "usbguard_id": str(ug_dev.get("id") or ""),
            "port": port,
        })

    return {
        "items": items,
        "usbguard_installed": bool(ug.get("installed")),
        "usbguard_active": bool(ug.get("active")),
        "usbguard_priv_ok": bool(ug.get("priv_ok")),
        "avail_formats": _avail_usb_formats(),
    }


def _pick_default_vol(disk_vols: list[dict]) -> str:
    for v in disk_vols:
        if v["is_mountable"] and v["role"] not in ("efi", "winre", "msr"):
            return v["name"]
    for v in disk_vols:
        if v["is_mountable"]:
            return v["name"]
    return disk_vols[0]["name"] if disk_vols else ""


def _collect_disks_data() -> dict:
    cols = (
        "NAME,KNAME,PATH,PKNAME,TYPE,SIZE,FSTYPE,FSVER,LABEL,PARTLABEL,"
        "PARTTYPE,PARTTYPENAME,PARTFLAGS,UUID,PARTUUID,MOUNTPOINTS,FSUSE%,FSAVAIL,FSUSED,"
        "MODEL,SERIAL,TRAN,ROTA,PTTYPE,RM,RO,HOTPLUG,STATE"
    )
    ok, out = probe.run_cmd(["lsblk", "-J", "-b", "-o", cols], timeout=2.0)
    raw_devs = []
    if ok and out:
        try:
            raw_devs = json.loads(out).get("blockdevices") or []
        except Exception:
            raw_devs = []

    smart_cache = {}
    smart_path = os.environ.get("NC_DISKS_CACHE", "/var/lib/ncui/disks-smart.json")
    if os.path.isfile(smart_path):
        try:
            with open(smart_path, "r", encoding="utf-8", errors="ignore") as f:
                smart_cache = json.load(f) or {}
        except Exception:
            smart_cache = {}

    conf = _read_disks_conf()
    settings = conf["settings"]
    vol_confs = conf["volumes"]
    fstab_specs, fstab_managed = _read_fstab_specs()
    base_mp = expand_user_token(str(settings.get("base_mountpoint") or "/mnt")).rstrip("/") or "/mnt"
    vis = str(settings.get("visibility") or "both").lower()
    sym_raw = str(settings.get("symlink_dir") or "~/Disks")
    sym_dir = expand_user_token(sym_raw).rstrip("/")

    def _parse_bytes_int(raw_val) -> int:
        s = str(raw_val or "").strip().rstrip("bB")
        if not s:
            return 0
        try:
            return max(0, int(float(s)))
        except ValueError:
            return 0

    disks_smart = smart_cache.get("disks") if isinstance(smart_cache.get("disks"), dict) else {}
    part_flags_map = smart_cache.get("part_flags") if isinstance(smart_cache.get("part_flags"), dict) else {}
    raw_vgs = smart_cache.get("vgs") if isinstance(smart_cache.get("vgs"), list) else []
    raw_lvs = smart_cache.get("lvs") if isinstance(smart_cache.get("lvs"), list) else []

    vgs = []
    for r in raw_vgs:
        vg_n = str(r.get("vg_name") or "").strip()
        if not vg_n:
            continue
        sz_b = _parse_bytes_int(r.get("vg_size"))
        fr_b = _parse_bytes_int(r.get("vg_free"))
        vgs.append({
            "vg_name": vg_n,
            "size_b": sz_b,
            "size_h": format_bytes_short(sz_b) if sz_b > 0 else "-",
            "free_b": fr_b,
            "free_h": format_bytes_short(fr_b) if fr_b > 0 else "-",
        })

    lvs = []
    lv_meta_by_dm: dict[str, dict] = {}
    for r in raw_lvs:
        vg_n = str(r.get("vg_name") or "-").strip()
        lv_n = str(r.get("lv_name") or "-").strip()
        sz_b = _parse_bytes_int(r.get("lv_size"))
        sz_h = format_bytes_short(sz_b) if sz_b > 0 else (str(r.get("lv_size") or "-"))
        attr = str(r.get("lv_attr") or "-").strip()
        dp_raw = str(r.get("data_percent") or "").strip().rstrip("%")
        try:
            dp_f = float(dp_raw) if dp_raw else None
        except ValueError:
            dp_f = None
        is_snap = attr.lower().startswith("s")
        item = {
            "vg_name": vg_n,
            "lv_name": lv_n,
            "size_b": sz_b,
            "size_h": sz_h,
            "lv_attr": attr,
            "data_pct": dp_f,
            "data_pct_s": f"{dp_f:.1f}%" if dp_f is not None else "-",
            "is_snap": is_snap,
        }
        lvs.append(item)
        dm_k = f"{vg_n.replace('-', '--')}-{lv_n.replace('-', '--')}"
        lv_meta_by_dm[dm_k] = item
        lv_meta_by_dm[f"{vg_n}-{lv_n}"] = item

    physical_disks = []
    empty_rm = []
    all_volumes = []
    used_slugs: set[str] = set()

    def _walk_children(
        node: dict,
        disk_name: str,
        disk_meta: dict,
        depth: int,
        seen_paths: set[str],
    ) -> bool:
        children = node.get("children") or []
        any_child_protected = False
        for ch in children:
            cname = str(ch.get("name") or "")
            cpath = str(ch.get("path") or f"/dev/{cname}")
            ctype = str(ch.get("type") or "")
            if ctype == "lvm" and cname.endswith(("-real", "-cow")):
                if _walk_children(ch, disk_name, disk_meta, depth, seen_paths):
                    any_child_protected = True
                continue
            if cpath in seen_paths:
                continue
            seen_paths.add(cpath)

            idx = len(all_volumes)
            all_volumes.append({})
            child_prot = _walk_children(ch, disk_name, disk_meta, depth + 1, seen_paths)

            fst = str(ch.get("fstype") or "")
            fst_low = fst.lower()
            csz = int(ch.get("size") or 0)
            mps = [str(m) for m in (ch.get("mountpoints") or []) if m]
            mp_clean = ", ".join("SWAP" if m == "[SWAP]" else m for m in mps)
            mounted = bool(mps)
            active_mp = mps[0] if mps else ""
            is_protected = bool(child_prot or any(_is_protected_mp(m) for m in mps))
            if is_protected:
                any_child_protected = True

            use_raw = str(ch.get("fsuse%") or "").strip().rstrip("%")
            try:
                use_pct = float(use_raw) if use_raw else None
            except ValueError:
                use_pct = None
            fsused_b = int(ch["fsused"]) if ch.get("fsused") else None
            fsavail_b = int(ch["fsavail"]) if ch.get("fsavail") else None
            if mounted and active_mp not in ("", "[SWAP]", "SWAP") and (use_pct is None or fsused_b is None):
                st_u, st_a, st_p = _statvfs_metrics(active_mp)
                if fsused_b is None:
                    fsused_b = st_u
                if fsavail_b is None:
                    fsavail_b = st_a
                if use_pct is None:
                    use_pct = st_p

            lv_meta = lv_meta_by_dm.get(cname) if ctype == "lvm" else None
            cow_pct = lv_meta["data_pct"] if (lv_meta and lv_meta["is_snap"]) else None
            lv_attr = lv_meta["lv_attr"] if lv_meta else ""
            is_snap = bool(lv_meta and lv_meta["is_snap"])
            cow_size_b = lv_meta["size_b"] if (lv_meta and lv_meta["is_snap"]) else csz
            cow_size_h = lv_meta["size_h"] if (lv_meta and lv_meta["is_snap"]) else (format_bytes_short(csz) if csz > 0 else "-")

            flags = []
            ptype = str(ch.get("parttype") or "").lower()
            ptname = str(ch.get("parttypename") or "")
            ptn_low = ptname.lower()
            if ptype == "c12a7328-f81f-11d2-ba4b-00a0c93ec93b":
                flags.append("ESP")
            elif ptype == "0657fd6d-a4ab-43c4-84e5-0933c84b4f4f":
                flags.append("SWAP-PT")
            elif ptype == "e6d6d379-f507-44c2-a23c-238f2a3df928":
                flags.append("LVM-PT")
            if fst == "crypto_LUKS" or ctype == "crypt":
                flags.append("LUKS2" if fst == "crypto_LUKS" else "CRYPT")
            if fst == "LVM2_member":
                flags.append("LVM-PV")
            if ctype == "lvm":
                flags.append("SNAP-CoW" if is_snap else "LVM-LV")
            if mp_clean == "SWAP":
                flags.append("SWAP")
            if ch.get("ro") or ctype == "rom" or fst_low in ("iso9660", "udf"):
                flags.append("RO")
            for pf in part_flags_map.get(cpath) or []:
                if pf not in flags:
                    flags.append(pf)

            if is_snap:
                role = "snap"
            elif fst == "crypto_LUKS" or ctype == "crypt":
                role = "luks"
            elif fst == "LVM2_member":
                role = "lvm_pv"
            elif ctype == "lvm":
                role = "lvm_lv"
            elif "ESP" in flags:
                role = "efi"
            elif "microsoft reserved" in ptn_low:
                role = "msr"
            elif "windows recovery" in ptn_low:
                role = "winre"
            elif mp_clean == "SWAP" or fst_low == "swap":
                role = "swap"
            elif disk_meta["rm"] or disk_meta["hotplug"]:
                role = "removable"
            elif fst_low in ("ntfs", "ntfs3"):
                role = "windows" if ("basic data" in ptn_low or disk_meta["has_win"]) else "ntfs"
            elif fst_low in ("vfat", "fat", "msdos", "exfat"):
                role = "fat"
            elif fst_low in _POSIX_FS:
                role = "system" if is_protected else "linux"
            else:
                role = "raw"

            uuid = str(ch.get("uuid") or "")
            partuuid = str(ch.get("partuuid") or "")
            vol_id = uuid if uuid else (f"PARTUUID={partuuid}" if partuuid else "")
            vcfg = vol_confs.get(vol_id) if (vol_id and isinstance(vol_confs.get(vol_id), dict)) else {}
            lbl = str(ch.get("label") or ch.get("partlabel") or "").strip()

            ptag_m = re.search(r"(p?\d+)$", cname)
            ptag_s = ptag_m.group(1) if ptag_m else cname.lower()
            if lbl and lbl.lower() not in ("basic data partition", "efi system partition", "microsoft reserved partition"):
                def_alias = lbl[:40]
                def_slug = _slugify(lbl)
            elif role == "windows":
                def_alias = "Windows"
                def_slug = "windows"
            elif role == "winre":
                def_alias = "WinRE"
                def_slug = f"winre-{ptag_s}"
            elif role == "efi":
                def_alias = "EFI"
                def_slug = f"efi-{ptag_s}"
            elif role == "luks":
                def_alias = f"LUKS-{ptag_s}"
                def_slug = f"luks-{ptag_s}"
            elif role == "removable" and disk_meta["model"]:
                def_alias = disk_meta["model"][:28]
                def_slug = _slugify(disk_meta["model"])
            else:
                def_alias = cname
                def_slug = cname.lower()

            if def_slug in used_slugs:
                def_slug = f"{def_slug}-{cname.lower()}"
            used_slugs.add(def_slug)

            alias = str(vcfg.get("alias") or def_alias)
            def_mp = os.path.join(base_mp, def_slug)
            target_mp = expand_user_token(str(vcfg.get("mountpoint") or def_mp)).rstrip("/") or def_mp
            def_rw = "ro" if (role in ("winre", "efi") or fst_low in ("iso9660", "udf") or ctype == "rom") else "rw"
            rw_mode = str(vcfg.get("rw_mode") or def_rw).lower()
            extra_opts = str(vcfg.get("extra_opts") or "")
            automount = bool(vcfg.get("automount", False))

            is_mountable = bool(
                not is_protected
                and not is_snap
                and fst_low in _MOUNTABLE_FS
                and (vol_id or cpath)
            )
            sub_ch = ch.get("children") or []
            has_unlocked_child = bool(role == "luks" and any(x.get("type") == "crypt" for x in sub_ch))
            is_luks_locked = bool(fst == "crypto_LUKS" and not has_unlocked_child and not sub_ch)
            is_luks_unlocked = bool(not is_protected and ((fst == "crypto_LUKS" and bool(sub_ch)) or ctype == "crypt"))

            posix_root_owned = False
            if mounted and not is_protected and fst_low in _POSIX_FS and active_mp:
                try:
                    posix_root_owned = (os.stat(active_mp).st_uid == 0)
                except OSError:
                    pass

            fstab_spec = f"PARTUUID={partuuid}" if (vol_id.startswith("PARTUUID=")) else (f"UUID={uuid}" if uuid else "")
            in_fstab = bool(fstab_spec and (fstab_spec in fstab_specs or vol_id in fstab_managed))

            safe_sym = re.sub(r"[,:\s]+", "_", alias.strip())[:36] or def_slug
            sym_path = os.path.join(sym_dir, safe_sym) if (sym_dir and vis in ("symlink", "both")) else ""

            all_volumes[idx] = {
                "disk": disk_name,
                "depth": depth,
                "name": cname,
                "lv_short": lv_meta["lv_name"] if lv_meta else cname,
                "vg_name": lv_meta["vg_name"] if lv_meta else "",
                "path": cpath,
                "type": ctype,
                "size_b": cow_size_b if is_snap else csz,
                "size_h": cow_size_h if is_snap else (format_bytes_short(csz) if csz > 0 else "-"),
                "virt_size_h": format_bytes_short(csz) if csz > 0 else "-",
                "fstype": fst or ctype,
                "fstype_low": fst_low,
                "label": lbl,
                "parttypename": ptname,
                "role": role,
                "vol_id": vol_id,
                "uuid": uuid,
                "partuuid": partuuid,
                "alias": alias,
                "def_alias": def_alias,
                "def_mp": def_mp,
                "target_mp": target_mp,
                "is_custom_mp": bool(vcfg.get("mountpoint") and target_mp != def_mp),
                "is_configured": bool(vcfg),
                "automount": automount,
                "in_fstab": in_fstab,
                "rw_mode": rw_mode,
                "def_rw": def_rw,
                "extra_opts": extra_opts,
                "symlink_path": sym_path,
                "mountpoint": mp_clean or "-",
                "active_mp": active_mp,
                "mounted": mounted,
                "is_protected": is_protected,
                "is_mountable": is_mountable,
                "is_luks_locked": is_luks_locked,
                "is_luks_unlocked": is_luks_unlocked,
                "can_label": _can_edit_label(fst_low),
                "posix_root_owned": posix_root_owned,
                "is_ssd": not disk_meta["rota"],
                "use_pct": use_pct,
                "cow_pct": cow_pct,
                "is_snap": is_snap,
                "lv_attr": lv_attr,
                "fsused_h": format_bytes_short(fsused_b) if fsused_b is not None else "-",
                "fsavail_h": format_bytes_short(fsavail_b) if fsavail_b is not None else "-",
                "flags": ", ".join(flags) if flags else "-",
            }
        return any_child_protected

    for d in raw_devs:
        dname = str(d.get("name") or "")
        dpath = str(d.get("path") or f"/dev/{dname}")
        dtype = str(d.get("type") or "")
        dsz = int(d.get("size") or 0)
        if dname.startswith(("zram", "loop", "ram")):
            continue
        usb_port = _usb_port_for_block(dname)
        if dtype == "rom" and not d.get("fstype"):
            empty_rm.append({
                "name": dname,
                "path": dpath,
                "model": str(d.get("model") or "Optical Drive").strip(),
                "tran": str(d.get("tran") or "SATA").upper(),
                "is_optical": True,
                "usb_port": usb_port,
            })
            continue
        if dtype in ("disk", "rom") and dsz == 0 and d.get("rm"):
            empty_rm.append({
                "name": dname,
                "path": dpath,
                "model": str(d.get("model") or "Removable").strip(),
                "tran": str(d.get("tran") or "-").upper(),
                "is_optical": False,
                "usb_port": usb_port,
            })
            continue
        if dtype not in ("disk", "rom") or dsz <= 0:
            continue

        ch_list = d.get("children") or []
        has_win = any(
            "microsoft" in str(c.get("parttypename") or "").lower()
            or "windows" in str(c.get("parttypename") or "").lower()
            for c in ch_list
        )
        model_s = str(d.get("model") or "Block Disk").strip()
        disk_meta = {
            "rm": bool(d.get("rm")),
            "hotplug": bool(d.get("hotplug")),
            "rota": bool(d.get("rota")),
            "has_win": has_win,
            "model": model_s,
        }
        if not ch_list and d.get("fstype"):
            synth = dict(d)
            synth["children"] = []
            disk_prot = _walk_children({"children": [synth]}, dname, disk_meta, 0, set())
        else:
            disk_prot = _walk_children(d, dname, disk_meta, 0, set())

        d_vols = [v for v in all_volumes if v["disk"] == dname and v["depth"] == 0]
        d_all = [v for v in all_volumes if v["disk"] == dname]
        alloc_b = sum(v["size_b"] for v in d_vols)
        sm = disks_smart.get(dpath) if isinstance(disks_smart.get(dpath), dict) else {}
        mounted_cnt = sum(1 for v in d_all if v["mounted"] and v["mountpoint"] != "SWAP")
        mountable_cnt = sum(1 for v in d_all if v["is_mountable"] or v["mounted"])
        tran_up = str(d.get("tran") or ("USB" if usb_port else "-")).upper()
        if dtype == "rom":
            media = "ROM"
        elif tran_up == "USB":
            media = "USB"
        elif d.get("rota"):
            media = "HDD"
        elif tran_up == "NVME":
            media = "NVMe"
        else:
            media = "SSD"

        physical_disks.append({
            "name": dname,
            "path": dpath,
            "size_b": dsz,
            "size_h": format_bytes_short(dsz),
            "alloc_b": alloc_b,
            "alloc_h": format_bytes_short(alloc_b),
            "part_count": len(d_vols),
            "mounted_cnt": mounted_cnt,
            "mountable_cnt": max(mounted_cnt, mountable_cnt),
            "model": model_s,
            "serial": str(d.get("serial") or "-").strip(),
            "tran": tran_up,
            "usb_port": usb_port,
            "media": media,
            "pttype": str(d.get("pttype") or ("ISO" if dtype == "rom" else "-")).upper(),
            "state": str(d.get("state") or "running").upper(),
            "rm": bool(d.get("rm")),
            "hotplug": bool(d.get("hotplug")),
            "is_ejectable": bool((d.get("rm") or d.get("hotplug") or tran_up == "USB") and not disk_prot),
            "is_protected": disk_prot,
            "smart": sm,
        })

    usb_hub = _collect_usb_hub(physical_disks, all_volumes, empty_rm)

    sel_disk = str(STATE.get("system", "selected_disk", "") or "")
    disk_names = [d["name"] for d in physical_disks]
    if sel_disk not in disk_names:
        sel_disk = disk_names[0] if disk_names else ""
        STATE.set("system", "selected_disk", sel_disk)

    sel_vol = str(STATE.get("system", "selected_volume", "") or "")
    vol_names = {v["name"] for v in all_volumes}
    if sel_vol not in vol_names:
        disk_vols = [v for v in all_volumes if v["disk"] == sel_disk]
        sel_vol = _pick_default_vol(disk_vols)
        STATE.set("system", "selected_volume", sel_vol)

    scope = str(STATE.get("system", "disks_scope", "disk") or "disk")
    if scope not in ("disk", "mountable", "all"):
        scope = "disk"
    map_mode = str(STATE.get("system", "disks_map_mode", "") or "")
    if map_mode not in ("all", "disk"):
        map_mode = "all" if len(physical_disks) <= 5 else "disk"

    avail_fs_codes = [c for c, _l in usb_hub["avail_formats"]]
    fmt_fs = str(STATE.get("system", "usb_fmt_fs", "vfat") or "vfat").lower()
    if avail_fs_codes and fmt_fs not in avail_fs_codes:
        fmt_fs = avail_fs_codes[0]

    priv_d = get_privileged_action("disks_inspect")
    return {
        "physical_disks": physical_disks,
        "empty_rm": empty_rm,
        "usb_hub": usb_hub,
        "volumes": all_volumes,
        "vgs": vgs,
        "lvs": lvs,
        "selected_disk": sel_disk,
        "selected_volume": sel_vol,
        "scope": scope,
        "map_mode": map_mode,
        "usb_fmt_disk": str(STATE.get("system", "usb_fmt_disk", "") or ""),
        "usb_fmt_fs": fmt_fs,
        "usb_fmt_lbl": str(STATE.get("system", "usb_fmt_lbl", "USB_DRIVE") or "USB_DRIVE"),
        "usb_fmt_confirm": str(STATE.get("system", "usb_fmt_confirm", "") or ""),
        "settings": {
            "base_mountpoint": base_mp,
            "visibility": vis,
            "symlink_dir": sym_raw,
        },
        "smart_updated_at": str(smart_cache.get("updated_at") or ""),
        "has_smart_cache": bool(smart_cache),
        "priv_disks_ok": bool(priv_d and priv_d.check_installed()),
        "helper_synced": _is_helper_synced(),
        "disks_busy": str(STATE.get("system", "disks_busy", "") or ""),
    }


def ensure_disks_probed(cc_panel) -> None:
    if os.environ.get("NC_UI_OFFSCREEN") == "1":
        return
    if STATE.get("system", "disks_autoloaded", False):
        return
    STATE.set("system", "disks_autoloaded", True)
    smart_path = os.environ.get("NC_DISKS_CACHE", "/var/lib/ncui/disks-smart.json")
    if os.path.isfile(smart_path):
        try:
            if (time.time() - os.path.getmtime(smart_path)) < 300.0:
                return
        except OSError:
            pass
    priv_d = get_privileged_action("disks_inspect")
    if priv_d and priv_d.check_installed():
        handle_cc_disks_link(cc_panel, "cc_sys:disks_probe")


def _find_vol(dm: dict, vname: str) -> dict | None:
    return next((v for v in dm["volumes"] if v["name"] == vname), None)


def _run_disk_op(cc_panel, tag: str, fields: dict[str, str], on_ok=None, timeout: float = 35.0) -> bool:
    if not _is_helper_synced():
        request_privilege_modal(cc_panel, "disks_inspect")
        return False
    stdin_payload = "\n".join(f"{k}={v}" for k, v in fields.items()) + "\n"

    def _on_done(opened: bool, rc: int, out: str):
        if opened:
            return
        _invalidate_usb_cache()
        lines = [ln.strip() for ln in (out or "").splitlines() if ln.strip()]
        last = lines[-1] if lines else ""
        if rc == 0:
            if last.startswith("DISKS_RO_FALLBACK|"):
                mp = last.split("|", 1)[1]
                _set_sys_fb(True, t("cc_system.disks_fb_ro_fallback", p0=mp))
            elif last.startswith("DISKS_CFG_SAVED_BUSY|"):
                _set_sys_fb(False, t("cc_system.disks_fb_busy_umount", p0=last.split("|", 1)[1]))
            elif callable(on_ok):
                on_ok(last)
            else:
                _set_sys_fb(True, t("cc_system.disks_fb_ok"))
        else:
            if "Unknown action" in out or "Unknown op" in out or "not allowed" in out.lower():
                request_privilege_modal(cc_panel, "disks_inspect")
            _set_sys_fb(False, t("cc_system.disks_fb_err", p0=(last or "error")[:140]))

    return _run_helper_async(
        cc_panel,
        "disks_busy",
        tag,
        "nc-disks",
        "disks_inspect",
        ["op-stdin"],
        stdin_data=stdin_payload,
        timeout=timeout,
        on_done=_on_done,
    )


def _open_detached(path: str) -> None:
    if not path or not os.path.isdir(path) or not probe.has_bin("xdg-open"):
        _set_sys_fb(False, t("cc_system.disks_fb_err", p0=path or "-"))
        return
    try:
        subprocess.Popen(
            ["xdg-open", path],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except Exception as e:
        _set_sys_fb(False, t("cc_system.disks_fb_err", p0=str(e)[:120]))


def _copy_text(txt: str) -> bool:
    if not txt:
        return False
    if probe.has_bin("wl-copy"):
        try:
            subprocess.run(["wl-copy"], input=txt, text=True, timeout=2.0, check=True)
            return True
        except Exception:
            pass
    try:
        import gi
        gi.require_version("Gtk", "3.0")
        gi.require_version("Gdk", "3.0")
        from gi.repository import Gdk, Gtk
        Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).set_text(txt, -1)
        return True
    except Exception:
        return False


def handle_cc_disks_link(cc_panel, uri: str) -> bool:
    if not uri.startswith("cc_sys:"):
        return False
    act = uri[len("cc_sys:"):]
    if act == "disks_probe":
        def _on_dprobe(opened: bool, rc: int, out: str):
            if opened:
                return
            _invalidate_usb_cache()
            if rc == 0:
                _set_sys_fb(True, t("cc_system.disks_fb_probed"))
            else:
                _set_sys_fb(False, t("cc_system.disks_fb_err", p0=(out.splitlines()[-1] if out else "error")[:140]))

        _run_helper_async(cc_panel, "disks_busy", "SMART", "nc-disks", "disks_inspect", ["probe"], timeout=35.0, on_done=_on_dprobe)
    elif act == "usb_rescan":
        _invalidate_usb_cache()
    elif act.startswith("usb_guard:") and act.count(":") == 3:
        _, op, persist, did = act.split(":", 3)
        if op in ("allow", "block") and persist in ("perm", "temp") and did.isdigit():
            from panels.cc_engine_auth import _apply_usbguard_rule
            ok, msg, opened_modal = _apply_usbguard_rule(cc_panel, op, did, persist)
            _invalidate_usb_cache()
            if not opened_modal:
                if ok:
                    _set_sys_fb(True, t("cc_system.disks_fb_usbguard_ok", p0=op.upper(), p1=did))
                    _schedule_delayed_refresh(cc_panel, 1200)
                else:
                    _set_sys_fb(False, t("cc_system.disks_fb_err", p0=(msg or "USBGuard error")[:120]))
    elif act.startswith("usb_wake:"):
        port = act.split(":", 1)[1]
        if re.match(r"^\d+-[0-9.]+$", port):
            _run_disk_op(
                cc_panel, "USB",
                {"op": "usb_wake", "port": port},
                on_ok=lambda _r: (
                    _set_sys_fb(True, t("cc_system.disks_fb_usb_woke", p0=port)),
                    _schedule_delayed_refresh(cc_panel, 1100),
                ),
            )
    elif act.startswith("usb_eject_opt:"):
        dev = act.split(":", 1)[1]
        if re.match(r"^/dev/[a-zA-Z0-9._-]+$", dev):
            _run_disk_op(
                cc_panel, "EJECT",
                {"op": "eject_optical", "dev": dev},
                on_ok=lambda _r: _set_sys_fb(True, t("cc_system.disks_fb_opt_ejected", p0=dev)),
            )
    elif act.startswith("usb_fmt_toggle:"):
        dname = act.split(":", 1)[1]
        cur = str(STATE.get("system", "usb_fmt_disk", "") or "")
        STATE.set("system", "usb_fmt_disk", "" if cur == dname else dname)
        STATE.set("system", "usb_fmt_confirm", "")
    elif act.startswith("usb_fmt_fs:"):
        fs = act.split(":", 1)[1].lower()
        if fs in ("vfat", "exfat", "ext4", "ntfs"):
            STATE.set("system", "usb_fmt_fs", fs)
            STATE.set("system", "usb_fmt_confirm", "")
    elif act.startswith("usb_fmt_lbl_open:"):
        cur_l = str(STATE.get("system", "usb_fmt_lbl", "USB_DRIVE") or "USB_DRIVE")
        start_inline_input(
            "usb_fmt_lbl",
            shell=cc_panel.shell,
            trigger_uri=uri,
            initial_text=cur_l,
            max_len=24,
            validator=lambda s: bool(not s.strip() or re.match(r"^[A-Za-z0-9_ -]{1,24}$", s.strip())),
            on_commit=lambda nv: STATE.set("system", "usb_fmt_lbl", nv.strip() or "USB_DRIVE"),
        )
        return True
    elif act.startswith("usb_fmt_ask:"):
        dname = act.split(":", 1)[1]
        if re.match(r"^[a-zA-Z0-9._-]{1,32}$", dname):
            STATE.set("system", "usb_fmt_confirm", dname)
    elif act == "usb_fmt_cancel":
        STATE.set("system", "usb_fmt_confirm", "")
    elif act.startswith("usb_fmt_do:"):
        dname = act.split(":", 1)[1]
        STATE.set("system", "usb_fmt_confirm", "")
        dm = _collect_disks_data()
        d_obj = next((x for x in dm["physical_disks"] if x["name"] == dname), None)
        if d_obj and d_obj["tran"] == "USB" and d_obj["is_ejectable"] and not dname.startswith("nvme"):
            fmt_fs = dm["usb_fmt_fs"]
            fmt_lbl = dm["usb_fmt_lbl"]

            def _on_fmt_ok(res: str):
                STATE.set("system", "usb_fmt_disk", "")
                _set_sys_fb(True, t("cc_system.disks_fb_formatted", p0=res.split("|", 1)[-1], p1=fmt_fs.upper()))
                _schedule_delayed_refresh(cc_panel, 900)

            _run_disk_op(
                cc_panel, "FORMAT",
                {"op": "usb_format", "disk": dname, "fstype": fmt_fs, "label": fmt_lbl},
                on_ok=_on_fmt_ok,
                timeout=75.0,
            )
    elif act.startswith("usb_label_open:"):
        v = _find_vol(_collect_disks_data(), act.split(":", 1)[1])
        if v and not v["mounted"] and v["can_label"]:
            cc_panel.request_prompt(
                f"cc_disks_label|{v['name']}",
                t("cc_system.disks_prompt_label_lbl", p0=v["path"]),
                v["label"] or v["alias"],
                title=t("cc_system.disks_prompt_label_title"),
                required=True,
            )
            return True
    elif act.startswith("usb_flash_iso:"):
        dname = act.split(":", 1)[1]
        dm = _collect_disks_data()
        d_obj = next((x for x in dm["physical_disks"] if x["name"] == dname), None)
        if d_obj and d_obj["tran"] == "USB" and d_obj["is_ejectable"] and not dname.startswith("nvme"):
            cc_panel.request_prompt(
                f"cc_disks_iso|{dname}",
                t("cc_system.disks_prompt_iso_lbl", p0=d_obj["path"], p1=d_obj["size_h"]),
                "",
                title=t("cc_system.disks_prompt_iso_title"),
                required=True,
                completion=("path_ext", [".iso", ".img", ".raw"]),
            )
            return True
    elif act.startswith("disk_sel:"):
        dname = act.split(":", 1)[1]
        if re.match(r"^[a-zA-Z0-9._-]{1,32}$", dname):
            STATE.set("system", "selected_disk", dname)
            dm = _collect_disks_data()
            dvols = [v for v in dm["volumes"] if v["disk"] == dname]
            STATE.set("system", "selected_volume", _pick_default_vol(dvols))
    elif act.startswith("vol_sel:"):
        vname = act.split(":", 1)[1]
        if re.match(r"^[a-zA-Z0-9._/-]{1,48}$", vname):
            STATE.set("system", "selected_volume", vname)
            dm = _collect_disks_data()
            v = _find_vol(dm, vname)
            if v and v["disk"]:
                STATE.set("system", "selected_disk", v["disk"])
    elif act in ("disks_scope:disk", "disks_scope:mountable", "disks_scope:all"):
        STATE.set("system", "disks_scope", act.split(":", 1)[1])
    elif act in ("disks_map_mode:all", "disks_map_mode:disk"):
        STATE.set("system", "disks_map_mode", act.split(":", 1)[1])
    elif act.startswith("vol_mount:"):
        v = _find_vol(_collect_disks_data(), act.split(":", 1)[1])
        if v and v["is_mountable"]:
            _run_disk_op(
                cc_panel, "MOUNT",
                {"op": "mount", "id": v["vol_id"], "dev": v["path"]},
                on_ok=lambda res: _set_sys_fb(True, t("cc_system.disks_fb_mounted", p0=v["alias"], p1=res.split("|", 1)[-1])),
            )
    elif act.startswith("vol_umount:"):
        v = _find_vol(_collect_disks_data(), act.split(":", 1)[1])
        if v and v["mounted"] and not v["is_protected"]:
            _run_disk_op(
                cc_panel, "UMOUNT",
                {"op": "umount", "id": v["vol_id"], "dev": v["path"]},
                on_ok=lambda _r: _set_sys_fb(True, t("cc_system.disks_fb_umounted", p0=v["alias"])),
            )
    elif act.startswith("vol_remount:"):
        v = _find_vol(_collect_disks_data(), act.split(":", 1)[1])
        if v and v["is_mountable"]:
            _run_disk_op(
                cc_panel, "MOUNT",
                {"op": "remount", "id": v["vol_id"], "dev": v["path"]},
                on_ok=lambda res: _set_sys_fb(True, t("cc_system.disks_fb_mounted", p0=v["alias"], p1=res.split("|", 1)[-1])),
            )
    elif act.startswith("vol_auto_toggle:") or act.startswith("vol_auto_set:"):
        parts = act.split(":")
        vname = parts[1]
        v = _find_vol(_collect_disks_data(), vname)
        if v and v["is_mountable"]:
            if not v["vol_id"]:
                _set_sys_fb(False, t("cc_system.disks_fb_no_uuid", p0=v["path"]))
            else:
                target = (not v["automount"]) if act.startswith("vol_auto_toggle:") else (parts[2] == "1")
                _run_disk_op(
                    cc_panel, "CFG",
                    {
                        "op": "config",
                        "id": v["vol_id"],
                        "dev": v["path"],
                        "fstype": v["fstype_low"],
                        "alias": v["alias"],
                        "mountpoint": v["target_mp"],
                        "automount": "1" if target else "0",
                    },
                    on_ok=lambda _r: _set_sys_fb(
                        True,
                        t("cc_system.disks_fb_auto_on" if target else "cc_system.disks_fb_auto_off", p0=v["alias"], p1=v["target_mp"]),
                    ),
                )
    elif act.startswith("vol_rw_set:") and act.count(":") >= 2:
        _, vname, mode = act.split(":", 2)
        v = _find_vol(_collect_disks_data(), vname)
        if v and v["is_mountable"] and mode in ("rw", "ro"):
            _run_disk_op(
                cc_panel, "CFG",
                {"op": "config", "id": v["vol_id"], "dev": v["path"], "fstype": v["fstype_low"], "rw_mode": mode},
                on_ok=lambda _r: _set_sys_fb(True, t("cc_system.disks_fb_rw_set", p0=v["alias"], p1=mode.upper())),
            )
    elif act.startswith("vol_reset_mp:"):
        v = _find_vol(_collect_disks_data(), act.split(":", 1)[1])
        if v and v["is_mountable"]:
            _run_disk_op(
                cc_panel, "CFG",
                {"op": "config", "id": v["vol_id"], "dev": v["path"], "fstype": v["fstype_low"], "mountpoint": v["def_mp"]},
                on_ok=lambda _r: _set_sys_fb(True, t("cc_system.disks_fb_cfg_saved", p0=v["alias"])),
            )
    elif act.startswith("vol_reset:"):
        v = _find_vol(_collect_disks_data(), act.split(":", 1)[1])
        if v and v["vol_id"]:
            _run_disk_op(
                cc_panel, "CFG",
                {"op": "reset_vol", "id": v["vol_id"], "dev": v["path"]},
                on_ok=lambda _r: _set_sys_fb(True, t("cc_system.disks_fb_reset", p0=v["alias"])),
            )
    elif act.startswith("vol_edit_alias:"):
        v = _find_vol(_collect_disks_data(), act.split(":", 1)[1])
        if not (v and v["is_mountable"]):
            return True
        start_inline_input(
            "disk_vol_alias",
            shell=cc_panel.shell,
            trigger_uri=uri,
            initial_text=v["alias"],
            max_len=40,
            validator=lambda s: bool(_ALIAS_RE.match(s.strip())),
            on_commit=lambda nv, vol=v: _run_disk_op(
                cc_panel, "CFG",
                {"op": "config", "id": vol["vol_id"], "dev": vol["path"], "fstype": vol["fstype_low"], "alias": nv.strip()},
                on_ok=lambda _r: _set_sys_fb(True, t("cc_system.disks_fb_cfg_saved", p0=nv.strip())),
            ),
        )
        return True
    elif act.startswith("vol_edit_mp:"):
        v = _find_vol(_collect_disks_data(), act.split(":", 1)[1])
        if not (v and v["is_mountable"]):
            return True

        def _valid_mp(s: str) -> bool:
            exp = expand_user_token(s.strip()).rstrip("/")
            return bool(exp and ".." not in exp and _MP_RE.match(exp) and not _is_protected_mp(exp))

        start_inline_input(
            "disk_vol_mp",
            shell=cc_panel.shell,
            trigger_uri=uri,
            initial_text=v["target_mp"],
            max_len=96,
            completion="path_dir",
            validator=_valid_mp,
            on_commit=lambda nv, vol=v: _run_disk_op(
                cc_panel, "CFG",
                {
                    "op": "config",
                    "id": vol["vol_id"],
                    "dev": vol["path"],
                    "fstype": vol["fstype_low"],
                    "mountpoint": expand_user_token(nv.strip()).rstrip("/"),
                },
                on_ok=lambda _r: _set_sys_fb(True, t("cc_system.disks_fb_cfg_saved", p0=vol["alias"])),
            ),
        )
        return True
    elif act.startswith("vol_edit_opts:"):
        v = _find_vol(_collect_disks_data(), act.split(":", 1)[1])
        if not (v and v["is_mountable"]):
            return True
        start_inline_input(
            "disk_vol_opts",
            shell=cc_panel.shell,
            trigger_uri=uri,
            initial_text=v["extra_opts"],
            max_len=96,
            validator=lambda s: bool(_EXTRA_OPTS_RE.match(s.strip())),
            on_commit=lambda nv, vol=v: _run_disk_op(
                cc_panel, "CFG",
                {"op": "config", "id": vol["vol_id"], "dev": vol["path"], "fstype": vol["fstype_low"], "extra_opts": nv.strip()},
                on_ok=lambda _r: _set_sys_fb(True, t("cc_system.disks_fb_cfg_saved", p0=vol["alias"])),
            ),
        )
        return True
    elif act.startswith("disks_vis_set:"):
        vis = act.split(":", 1)[1]
        if vis in ("both", "symlink", "filemanager", "none"):
            _run_disk_op(
                cc_panel, "CFG",
                {"op": "config", "visibility": vis},
                on_ok=lambda _r: _set_sys_fb(True, t("cc_system.disks_fb_settings_saved")),
            )
    elif act == "disks_edit_base_mp":
        dm = _collect_disks_data()
        start_inline_input(
            "disks_base_mp",
            shell=cc_panel.shell,
            trigger_uri=uri,
            initial_text=dm["settings"]["base_mountpoint"],
            max_len=64,
            completion="path_dir",
            validator=lambda s: bool(_MP_RE.match(expand_user_token(s.strip()).rstrip("/")) and ".." not in s and not _is_protected_mp(expand_user_token(s.strip()))),
            on_commit=lambda nv: _run_disk_op(
                cc_panel, "CFG",
                {"op": "config", "base_mountpoint": expand_user_token(nv.strip()).rstrip("/")},
                on_ok=lambda _r: _set_sys_fb(True, t("cc_system.disks_fb_settings_saved")),
            ),
        )
        return True
    elif act == "disks_edit_symdir":
        dm = _collect_disks_data()
        start_inline_input(
            "disks_symdir",
            shell=cc_panel.shell,
            trigger_uri=uri,
            initial_text=dm["settings"]["symlink_dir"],
            max_len=64,
            validator=lambda s: bool(s.strip() and ".." not in s and _MP_RE.match(expand_user_token(s.strip()).rstrip("/"))),
            on_commit=lambda nv: _run_disk_op(
                cc_panel, "CFG",
                {"op": "config", "symlink_dir": nv.strip()},
                on_ok=lambda _r: _set_sys_fb(True, t("cc_system.disks_fb_settings_saved")),
            ),
        )
        return True
    elif act.startswith("vol_take_own:"):
        v = _find_vol(_collect_disks_data(), act.split(":", 1)[1])
        if v and v["mounted"] and not v["is_protected"]:
            _run_disk_op(
                cc_panel, "CHOWN",
                {"op": "take_ownership", "id": v["vol_id"], "dev": v["path"]},
                on_ok=lambda res: _set_sys_fb(True, t("cc_system.disks_fb_owned", p0=res.split("|", 1)[-1])),
            )
    elif act.startswith("vol_trim:"):
        v = _find_vol(_collect_disks_data(), act.split(":", 1)[1])
        if v and v["mounted"]:
            _run_disk_op(
                cc_panel, "TRIM",
                {"op": "trim", "id": v["vol_id"], "dev": v["path"]},
                on_ok=lambda res: _set_sys_fb(True, t("cc_system.disks_fb_trimmed", p0=res.split("|", 1)[-1])),
            )
    elif act.startswith("disk_eject:"):
        dname = act.split(":", 1)[1]
        if re.match(r"^[a-zA-Z0-9._-]{1,32}$", dname):
            _run_disk_op(
                cc_panel, "EJECT",
                {"op": "eject", "disk": dname},
                on_ok=lambda _r: _set_sys_fb(True, t("cc_system.disks_fb_ejected", p0=dname)),
            )
    elif act.startswith("vol_luks_unlock:"):
        v = _find_vol(_collect_disks_data(), act.split(":", 1)[1])
        if v and v["is_luks_locked"]:
            cc_panel.request_prompt(
                f"cc_disks_luks|{v['name']}",
                t("cc_system.disks_prompt_luks_lbl", p0=v["path"]),
                "",
                secret=True,
                title=t("cc_system.disks_prompt_luks_title"),
                required=True,
            )
            return True
    elif act.startswith("vol_luks_lock:"):
        v = _find_vol(_collect_disks_data(), act.split(":", 1)[1])
        if v and v["is_luks_unlocked"]:
            _run_disk_op(
                cc_panel, "LUKS",
                {"op": "luks_lock", "dev": v["path"]},
                on_ok=lambda _r: _set_sys_fb(True, t("cc_system.disks_fb_luks_locked", p0=v["name"])),
            )
    elif act.startswith("vol_open_fm:"):
        v = _find_vol(_collect_disks_data(), act.split(":", 1)[1])
        if v and v["active_mp"]:
            _open_detached(v["active_mp"])
        return True
    elif act.startswith("vol_open_yazi:"):
        v = _find_vol(_collect_disks_data(), act.split(":", 1)[1])
        if v and v["active_mp"] and probe.has_bin("yazi"):
            from ui.embedded_tui import start_panel_terminal
            start_panel_terminal(cc_panel, f"Yazi — {v['alias']}", ["yazi", v["active_mp"]])
        return True
    elif act.startswith("vol_copy_uuid:"):
        v = _find_vol(_collect_disks_data(), act.split(":", 1)[1])
        if v and v["uuid"]:
            if _copy_text(v["uuid"]):
                _set_sys_fb(True, t("cc_system.disks_fb_uuid_copied", p0=v["uuid"]))
            else:
                _set_sys_fb(False, t("cc_system.disks_fb_err", p0="clipboard unavailable"))
    elif act.startswith("vol_fsck_term:"):
        v = _find_vol(_collect_disks_data(), act.split(":", 1)[1])
        if v and not v["mounted"] and not v["is_protected"]:
            from ui.embedded_tui import start_panel_terminal
            fst = v["fstype_low"]
            if fst in ("ntfs", "ntfs3") and probe.has_bin("ntfsfix"):
                cmd = ["sudo", "ntfsfix", "-n", v["path"]]
            elif probe.has_bin("fsck") and fst not in ("ntfs", "ntfs3"):
                cmd = ["sudo", "fsck", "-f", v["path"]]
            else:
                cmd = ["sudo", "blkid", "-p", v["path"]]
            start_panel_terminal(
                cc_panel,
                t("common.term_title", p0=f"Check {v['path']}"),
                cmd,
                on_exit=lambda _rc: cc_panel.shell.refresh_view() if (cc_panel and cc_panel.shell) else None,
            )
        return True
    elif act.startswith("disk_cfdisk:"):
        dp = act.split(":", 1)[1]
        if probe.has_bin("cfdisk") and re.match(r"^/dev/[a-zA-Z0-9._-]+$", dp):
            from ui.embedded_tui import start_panel_terminal
            start_panel_terminal(
                cc_panel,
                t("common.term_title", p0=f"cfdisk {dp}"),
                ["sudo", "cfdisk", dp],
                on_exit=lambda _rc: cc_panel.shell.refresh_view() if (cc_panel and cc_panel.shell) else None,
            )
        return True
    elif act.startswith("disk_smart_term:"):
        dp = act.split(":", 1)[1]
        if probe.has_bin("smartctl") and re.match(r"^/dev/[a-zA-Z0-9._-]+$", dp):
            from ui.embedded_tui import start_panel_terminal
            start_panel_terminal(cc_panel, t("common.term_title", p0=f"SMART {dp}"), ["sudo", "smartctl", "-a", dp])
        return True
    else:
        return False

    if cc_panel and cc_panel.shell:
        cc_panel.shell.refresh_view()
    return True


def handle_cc_disks_prompt(cc_panel, action_id: str, text: str) -> bool:
    if action_id.startswith("cc_disks_luks|"):
        vname = action_id.split("|", 1)[1]
        pw = str(text or "")
        if not pw:
            return True
        v = _find_vol(_collect_disks_data(), vname)
        if not v or not v["is_luks_locked"]:
            return True
        _run_disk_op(
            cc_panel,
            "LUKS",
            {"op": "luks_unlock", "dev": v["path"], "passphrase": pw},
            on_ok=lambda res: _set_sys_fb(True, t("cc_system.disks_fb_luks_open", p0=res.split("|", 1)[-1])),
        )
        return True

    if action_id.startswith("cc_disks_label|"):
        vname = action_id.split("|", 1)[1]
        lbl = str(text or "").strip()
        if not lbl or not _ALIAS_RE.match(lbl):
            _set_sys_fb(False, t("cc_system.disks_fb_err", p0=lbl or "empty"))
            return True
        v = _find_vol(_collect_disks_data(), vname)
        if not v or v["mounted"]:
            return True
        _run_disk_op(
            cc_panel,
            "LABEL",
            {"op": "set_label", "dev": v["path"], "label": lbl},
            on_ok=lambda res: _set_sys_fb(True, t("cc_system.disks_fb_labeled", p0=res.split("|", 1)[-1])),
        )
        return True

    if action_id.startswith("cc_disks_iso|"):
        dname = action_id.split("|", 1)[1]
        iso_p = os.path.expanduser(str(text or "").strip())
        if not iso_p or not os.path.isfile(iso_p) or os.path.getsize(iso_p) <= 0:
            _set_sys_fb(False, t("cc_system.disks_fb_iso_missing", p0=iso_p or "-"))
            return True
        dm = _collect_disks_data()
        d_obj = next((x for x in dm["physical_disks"] if x["name"] == dname), None)
        if not d_obj or d_obj["tran"] != "USB" or not d_obj["is_ejectable"] or dname.startswith("nvme"):
            return True
        from ui.embedded_tui import start_panel_terminal
        q_iso = shlex.quote(iso_p)
        q_dev = shlex.quote(d_obj["path"])
        q_mod = shlex.quote(f"{d_obj['model']} ({d_obj['size_h']})")
        script = (
            f"echo 'Target USB : '{q_dev}' — '{q_mod}; "
            f"echo 'Source ISO : '{q_iso}; echo; "
            f"read -r -p 'Type YES to overwrite {d_obj['path']}: ' ans; "
            f"if [ \"$ans\" != 'YES' ]; then echo 'Aborted.'; exit 1; fi; "
            f"sudo umount {q_dev}* 2>/dev/null || true; "
            f"sudo dd if={q_iso} of={q_dev} bs=4M status=progress conv=fsync && sync && echo 'FLASH COMPLETE.'"
        )
        start_panel_terminal(
            cc_panel,
            t("common.term_title", p0=f"Flash ISO -> {d_obj['path']}"),
            ["bash", "-c", script],
            on_exit=lambda _rc: cc_panel.shell.refresh_view() if (cc_panel and cc_panel.shell) else None,
        )
        return True

    return False
