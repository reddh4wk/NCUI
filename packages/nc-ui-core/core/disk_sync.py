#!/usr/bin/env python3
"""Zero-fork Linux kernel writeback & disk sync queue telemetry engine."""

import os
import re
import threading
import time

from core.state import STATE

_FLUSH_RE = re.compile(r"\+flush-(\d+:\d+)$")
_OCTAL_ESC_RE = re.compile(r"\\([0-7]{3})")
_SKIP_DEV_PREFIXES = ("loop", "ram", "zram", "fd", "sr")
_KERN_PROC_PREFIXES = ("kworker/", "jbd2/", "usb-storage", "scsi_", "nvme", "dm-", "md", "xfs", "btrfs-")

_LOCK = threading.RLock()
_PREV_DISKSTATS: dict[str, tuple[float, int]] = {}
_TRACKER: dict = {
    "active": False,
    "started_ts": 0.0,
    "peak_bytes": 0,
    "prev_ts": 0.0,
    "prev_pending": 0,
    "rate_ema_mb_s": 0.0,
    "idle_since_ts": 0.0,
}


# ---------------------------------------------------------------------------
# Plug-in configuration getters / setters
# ---------------------------------------------------------------------------

def get_disk_sync_bar_mode() -> str:
    val = str(STATE.get("bar", "disk_sync_bar_mode", "auto") or "auto").strip().lower()
    return val if val in ("auto", "always") else "auto"


def set_disk_sync_bar_mode(mode: str) -> str:
    clean = str(mode or "auto").strip().lower()
    if clean not in ("auto", "always"):
        clean = "auto"
    STATE.set("bar", "disk_sync_bar_mode", clean)
    return clean


def get_disk_sync_btn_width() -> int:
    try:
        v = int(STATE.get("bar", "disk_sync_btn_width", 148) or 148)
    except (TypeError, ValueError):
        v = 148
    return max(76, min(280, v))


def set_disk_sync_btn_width(px: int) -> int:
    try:
        v = int(round(float(px)))
    except (TypeError, ValueError):
        v = 148
    v = max(76, min(280, v))
    STATE.set("bar", "disk_sync_btn_width", v)
    return v


def get_disk_sync_bar_width() -> int:
    try:
        v = int(STATE.get("bar", "disk_sync_bar_width", 56) or 56)
    except (TypeError, ValueError):
        v = 56
    return max(24, min(220, v))


def set_disk_sync_bar_width(px: int) -> int:
    try:
        v = int(round(float(px)))
    except (TypeError, ValueError):
        v = 56
    v = max(24, min(220, v))
    STATE.set("bar", "disk_sync_bar_width", v)
    return v


def get_disk_sync_show_text() -> bool:
    return bool(STATE.get("bar", "disk_sync_show_text", True))


def set_disk_sync_show_text(val: bool) -> bool:
    clean = bool(val)
    STATE.set("bar", "disk_sync_show_text", clean)
    return clean


def get_disk_sync_threshold_mb() -> int:
    try:
        v = int(STATE.get("bar", "disk_sync_threshold_mb", 32) or 32)
    except (TypeError, ValueError):
        v = 32
    return max(8, min(256, v))


def set_disk_sync_threshold_mb(mb: int) -> int:
    try:
        v = int(round(float(mb)))
    except (TypeError, ValueError):
        v = 32
    v = max(8, min(256, v))
    STATE.set("bar", "disk_sync_threshold_mb", v)
    return v


# ---------------------------------------------------------------------------
# Kernel telemetry probes
# ---------------------------------------------------------------------------

def _read_sysfs_str(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            return f.read().strip()
    except OSError:
        return ""


def _unescape_mount_path(raw: str) -> str:
    return _OCTAL_ESC_RE.sub(lambda m: chr(int(m.group(1), 8)), raw)


def _read_meminfo_writeback() -> tuple[int, int]:
    """Return `(dirty_bytes, writeback_bytes)` from `/proc/meminfo`."""
    dirty_kib = 0
    wb_kib = 0
    try:
        with open("/proc/meminfo", "r", encoding="utf-8", errors="ignore") as f:
            for ln in f:
                if ln.startswith("Dirty:"):
                    parts = ln.split()
                    if len(parts) >= 2 and parts[1].isdigit():
                        dirty_kib = int(parts[1])
                elif ln.startswith("Writeback:"):
                    parts = ln.split()
                    if len(parts) >= 2 and parts[1].isdigit():
                        wb_kib = int(parts[1])
    except OSError:
        pass
    return dirty_kib * 1024, wb_kib * 1024


def _read_mountinfo_map() -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """Parse `/proc/self/mountinfo` into `(by_dev_basename, by_maj_min)` mountpoint maps."""
    by_dev: dict[str, list[str]] = {}
    by_mm: dict[str, list[str]] = {}
    try:
        with open("/proc/self/mountinfo", "r", encoding="utf-8", errors="ignore") as f:
            for ln in f:
                sep = ln.find(" - ")
                if sep < 0:
                    continue
                left = ln[:sep].split()
                right = ln[sep + 3:].split()
                if len(left) < 5 or len(right) < 2:
                    continue
                mm = left[2]
                mp = _unescape_mount_path(left[4])
                src = _unescape_mount_path(right[1])
                if mm and ":" in mm:
                    lst = by_mm.setdefault(mm, [])
                    if mp not in lst:
                        lst.append(mp)
                if src.startswith("/dev/"):
                    real_src = src
                    try:
                        real_src = os.path.realpath(src)
                    except OSError:
                        pass
                    for cand in (os.path.basename(src), os.path.basename(real_src)):
                        if cand:
                            lst = by_dev.setdefault(cand, [])
                            if mp not in lst:
                                lst.append(mp)
    except OSError:
        pass
    return by_dev, by_mm


def _scan_block_devices(
    mount_by_dev: dict[str, list[str]],
    mount_by_mm: dict[str, list[str]],
) -> tuple[dict[str, dict], dict[str, str]]:
    """Inspect `/sys/block/*` and return `(devices_by_name, majmin_to_disk_name)`."""
    by_name: dict[str, dict] = {}
    mm_to_name: dict[str, str] = {}
    sys_block = "/sys/block"
    try:
        entries = sorted(os.listdir(sys_block))
    except OSError:
        return by_name, mm_to_name

    for dev_name in entries:
        if dev_name.startswith(_SKIP_DEV_PREFIXES):
            continue
        bdir = os.path.join(sys_block, dev_name)
        mm = _read_sysfs_str(os.path.join(bdir, "dev"))
        if not mm or ":" not in mm:
            continue
        mm_to_name[mm] = dev_name

        try:
            real_sys = os.path.realpath(bdir)
        except OSError:
            real_sys = bdir
        is_usb = "/usb" in real_sys
        is_dm = dev_name.startswith("dm-")
        removable = _read_sysfs_str(os.path.join(bdir, "removable")) == "1"
        dm_name = _read_sysfs_str(os.path.join(bdir, "dm", "name")) if is_dm else ""
        model = dm_name or _read_sysfs_str(os.path.join(bdir, "device", "model")) or dev_name

        inf_raw = _read_sysfs_str(os.path.join(bdir, "inflight")).split()
        inf_r = int(inf_raw[0]) if len(inf_raw) >= 1 and inf_raw[0].isdigit() else 0
        inf_w = int(inf_raw[1]) if len(inf_raw) >= 2 and inf_raw[1].isdigit() else 0

        mps: list[str] = []
        for mp in mount_by_dev.get(dev_name, ()) + mount_by_mm.get(mm, ()):
            if mp not in mps:
                mps.append(mp)
        if dm_name:
            for mp in mount_by_dev.get(dm_name, ()):
                if mp not in mps:
                    mps.append(mp)

        try:
            for child in sorted(os.listdir(bdir)):
                if not child.startswith(dev_name):
                    continue
                c_mm = _read_sysfs_str(os.path.join(bdir, child, "dev"))
                if c_mm and ":" in c_mm:
                    mm_to_name[c_mm] = dev_name
                for mp in mount_by_dev.get(child, ()) + mount_by_mm.get(c_mm, ()):
                    if mp not in mps:
                        mps.append(mp)
        except OSError:
            pass

        if is_usb:
            bus = "USB"
        elif dev_name.startswith("nvme"):
            bus = "NVMe"
        elif is_dm:
            bus = "LVM"
        elif removable:
            bus = "RM"
        else:
            bus = "SATA"

        by_name[dev_name] = {
            "name": dev_name,
            "maj_min": mm,
            "model": model,
            "bus": bus,
            "is_usb": is_usb,
            "is_dm": is_dm,
            "removable": removable,
            "inflight_r": inf_r,
            "inflight_w": inf_w,
            "mountpoints": mps,
            "write_mb_s": 0.0,
            "flushing": False,
        }

    return by_name, mm_to_name


def _sample_diskstats_write_mb_s(now: float) -> dict[str, float]:
    """Read `/proc/diskstats` and return per-block-device write throughput in MB/s."""
    rates: dict[str, float] = {}
    try:
        with open("/proc/diskstats", "r", encoding="utf-8", errors="ignore") as f:
            lines = f.read().splitlines()
    except OSError:
        return rates

    with _LOCK:
        for ln in lines:
            parts = ln.split()
            if len(parts) < 14:
                continue
            name = parts[2]
            if name.startswith(_SKIP_DEV_PREFIXES):
                continue
            try:
                wr_sec = int(parts[9])
            except ValueError:
                continue
            wr_bytes = wr_sec * 512
            prev = _PREV_DISKSTATS.get(name)
            _PREV_DISKSTATS[name] = (now, wr_bytes)
            if prev is not None:
                dt = now - prev[0]
                if dt > 0.05 and wr_bytes >= prev[1]:
                    rates[name] = ((wr_bytes - prev[1]) / (1024.0 * 1024.0)) / dt
    return rates


def _scan_proc_sync(mm_to_name: dict[str, str]) -> tuple[set[str], list[dict]]:
    """Scan `/proc` for active `+flush-MAJ:MIN` workers and D-state/sync processes."""
    flushing: set[str] = set()
    procs: list[dict] = []
    ppid_comm_cache: dict[str, str] = {}

    def _read_comm(pid_s: str) -> str:
        cached = ppid_comm_cache.get(pid_s)
        if cached is not None:
            return cached
        c = _read_sysfs_str(f"/proc/{pid_s}/comm")
        ppid_comm_cache[pid_s] = c
        return c

    try:
        proc_iter = os.scandir("/proc")
    except OSError:
        return flushing, procs

    with proc_iter:
        for entry in proc_iter:
            pid_s = entry.name
            if not pid_s.isdigit():
                continue
            stat_s = _read_sysfs_str(f"/proc/{pid_s}/stat")
            if not stat_s:
                continue
            i1 = stat_s.find("(")
            i2 = stat_s.rfind(")")
            if i1 < 0 or i2 <= i1:
                continue
            comm = stat_s[i1 + 1:i2]
            rest = stat_s[i2 + 2:].split()
            if len(rest) < 2:
                continue
            state = rest[0]
            ppid = rest[1]

            m_fl = _FLUSH_RE.search(comm)
            if m_fl:
                d_name = mm_to_name.get(m_fl.group(1), "")
                if d_name:
                    flushing.add(d_name)
                continue

            if state != "D":
                continue
            if comm.startswith(_KERN_PROC_PREFIXES):
                continue

            raw_cmd = ""
            try:
                with open(f"/proc/{pid_s}/cmdline", "rb") as cf:
                    raw_cmd = cf.read(256).replace(b"\x00", b" ").decode("utf-8", errors="ignore").strip()
            except OSError:
                pass
            if not raw_cmd and comm != "sync":
                continue

            wchan = _read_sysfs_str(f"/proc/{pid_s}/wchan")
            parent = _read_comm(ppid) if ppid.isdigit() and ppid != "0" else ""
            is_sync = (comm == "sync") or ("wb_wait" in wchan) or ("sync" in wchan)
            procs.append({
                "pid": int(pid_s),
                "comm": comm,
                "parent": parent,
                "cmdline": raw_cmd or comm,
                "wchan": wchan,
                "is_sync": is_sync,
            })

    procs.sort(key=lambda p: (not p["is_sync"], p["pid"]))
    return flushing, procs


def format_eta(sec: float | None) -> str:
    """Format an ETA duration cleanly (e.g. `45s`, `3m 12s`, `1h 05m`)."""
    if sec is None or sec < 0 or sec > 86400 * 7:
        return "-"
    total = int(round(sec))
    if total < 60:
        return f"{total}s"
    mins, rem_s = divmod(total, 60)
    if mins < 60:
        return f"{mins}m {rem_s:02d}s"
    hrs, rem_m = divmod(mins, 60)
    return f"{hrs}h {rem_m:02d}m"


def _demo_disk_sync_state() -> dict:
    """Deterministic sample payload for offscreen `NC_SHOT_DISK_SYNC_DEMO=1` visual QA."""
    dirty_b = int(1.80 * 1024 ** 3)
    wb_b = 16 * 1024 ** 2
    pend_b = dirty_b + wb_b
    peak_b = int(4.20 * 1024 ** 3)
    pct = max(0.0, min(99.0, ((peak_b - pend_b) / peak_b) * 100.0))
    devs = [
        {
            "name": "sde",
            "maj_min": "8:64",
            "model": "SanDisk Ultra",
            "bus": "USB",
            "is_usb": True,
            "is_dm": False,
            "removable": True,
            "inflight_r": 0,
            "inflight_w": 2,
            "mountpoints": ["/run/media/damiano/USB_DRIVE"],
            "write_mb_s": 8.4,
            "flushing": True,
        },
    ]
    procs = [
        {"pid": 2469142, "comm": "sync", "parent": "nc-snap", "cmdline": "sync", "wchan": "wb_wait_for_completion", "is_sync": True},
        {"pid": 2414038, "comm": "cp", "parent": "yazi", "cmdline": "cp -r /nas/ISO/win11.iso /run/media/damiano/USB_DRIVE/", "wchan": "folio_wait_writeback", "is_sync": False},
    ]
    return {
        "active": True,
        "demo": True,
        "dirty_bytes": dirty_b,
        "writeback_bytes": wb_b,
        "pending_bytes": pend_b,
        "peak_bytes": peak_b,
        "progress_pct": pct,
        "indeterminate": False,
        "rate_mb_s": 8.4,
        "eta_sec": 222.0,
        "elapsed_sec": 285.0,
        "threshold_mb": get_disk_sync_threshold_mb(),
        "devices": devs,
        "flushing_names": ["sde"],
        "procs": procs,
        "has_sync_waiter": True,
        "primary_usb": True,
    }


def collect_disk_sync_state() -> dict:
    """Collect current kernel writeback queue, flushing disks, speed, and ETA."""
    if os.environ.get("NC_SHOT_DISK_SYNC_DEMO") == "1":
        return _demo_disk_sync_state()

    now = time.monotonic()
    thresh_mb = get_disk_sync_threshold_mb()
    thresh_b = thresh_mb * 1024 * 1024

    dirty_b, wb_b = _read_meminfo_writeback()
    pending_b = dirty_b + wb_b

    mount_by_dev, mount_by_mm = _read_mountinfo_map()
    by_name, mm_to_name = _scan_block_devices(mount_by_dev, mount_by_mm)
    wr_rates = _sample_diskstats_write_mb_s(now)
    flushing_set, procs = _scan_proc_sync(mm_to_name)

    for d_name, d_info in by_name.items():
        d_info["write_mb_s"] = round(wr_rates.get(d_name, 0.0), 2)
        d_info["flushing"] = d_name in flushing_set

    has_sync_waiter = any(p["is_sync"] for p in procs)
    any_usb_flushing = any(
        d["is_usb"] and (d["flushing"] or d["inflight_w"] > 0)
        for d in by_name.values()
    )

    active_devs = [
        d for d in by_name.values()
        if d["flushing"] or d["inflight_w"] > 0 or d["write_mb_s"] >= 0.25
    ]
    # Prefer showing physical disks over stacked dm-* when physical is present, or keep all if needed
    phys_active = [d for d in active_devs if not d["is_dm"]]
    disp_devs = phys_active if phys_active else active_devs
    disp_devs.sort(
        key=lambda d: (
            not d["flushing"],
            not d["is_usb"],
            -d["write_mb_s"],
            -d["inflight_w"],
            d["name"],
        )
    )

    active = bool(
        pending_b >= thresh_b
        or has_sync_waiter
        or (any_usb_flushing and pending_b >= 2 * 1024 * 1024)
        or (len(procs) > 0 and pending_b >= 2 * 1024 * 1024)
    )

    with _LOCK:
        was_active = bool(_TRACKER["active"])
        if active:
            if not was_active:
                _TRACKER["active"] = True
                _TRACKER["started_ts"] = now
                _TRACKER["peak_bytes"] = pending_b
                _TRACKER["rate_ema_mb_s"] = 0.0
                _TRACKER["idle_since_ts"] = 0.0
            else:
                if pending_b > int(_TRACKER["peak_bytes"]):
                    _TRACKER["peak_bytes"] = pending_b
                _TRACKER["idle_since_ts"] = 0.0

            flushing_rate = sum(
                d["write_mb_s"] for d in disp_devs if (d["flushing"] or d["inflight_w"] > 0)
            )
            drain_rate = 0.0
            prev_ts = float(_TRACKER["prev_ts"] or 0.0)
            prev_pend = int(_TRACKER["prev_pending"] or 0)
            if prev_ts > 0.0 and (now - prev_ts) >= 0.25 and prev_pend > pending_b:
                drain_rate = ((prev_pend - pending_b) / (1024.0 * 1024.0)) / (now - prev_ts)

            inst_rate = flushing_rate if flushing_rate >= 0.1 else drain_rate
            ema = float(_TRACKER["rate_ema_mb_s"] or 0.0)
            if inst_rate >= 0.05:
                ema = inst_rate if ema <= 0.0 else (0.35 * inst_rate + 0.65 * ema)
            elif ema > 0.0:
                ema *= 0.85
                if ema < 0.05:
                    ema = 0.0
            _TRACKER["rate_ema_mb_s"] = ema
            _TRACKER["prev_ts"] = now
            _TRACKER["prev_pending"] = pending_b

            peak_b = int(_TRACKER["peak_bytes"] or pending_b)
            elapsed = max(0.0, now - float(_TRACKER["started_ts"] or now))
        else:
            if was_active:
                idle_t = float(_TRACKER["idle_since_ts"] or 0.0)
                if idle_t <= 0.0:
                    _TRACKER["idle_since_ts"] = now
                elif (now - idle_t) > 6.0:
                    _TRACKER["active"] = False
                    _TRACKER["started_ts"] = 0.0
                    _TRACKER["peak_bytes"] = 0
                    _TRACKER["rate_ema_mb_s"] = 0.0
            _TRACKER["prev_ts"] = now
            _TRACKER["prev_pending"] = pending_b
            peak_b = 0
            ema = 0.0
            elapsed = 0.0

    # When peak fell back to pending or < 4 MiB, render smooth indeterminate sweep
    indeterminate = True
    progress_pct = 0.0
    if active and peak_b >= 4 * 1024 * 1024 and pending_b < int(peak_b * 0.985):
        indeterminate = False
        progress_pct = max(1.0, min(99.0, ((peak_b - pending_b) / float(peak_b)) * 100.0))

    eta_sec = None
    if active and ema >= 0.15 and pending_b > 0:
        eta_sec = (pending_b / (1024.0 * 1024.0)) / ema

    flushing_names = sorted(flushing_set | {d["name"] for d in disp_devs if d["inflight_w"] > 0})
    primary_usb = bool(disp_devs and disp_devs[0]["is_usb"])

    return {
        "active": active,
        "demo": False,
        "dirty_bytes": dirty_b,
        "writeback_bytes": wb_b,
        "pending_bytes": pending_b,
        "peak_bytes": peak_b,
        "progress_pct": progress_pct,
        "indeterminate": indeterminate,
        "rate_mb_s": round(ema, 2),
        "eta_sec": eta_sec,
        "elapsed_sec": elapsed,
        "threshold_mb": thresh_mb,
        "devices": disp_devs[:4],
        "flushing_names": flushing_names,
        "procs": procs[:4],
        "has_sync_waiter": has_sync_waiter,
        "primary_usb": primary_usb,
    }


def is_disk_flushing(disk_name: str, sync_state: dict | None = None) -> bool:
    """Return True if `disk_name` currently has active writeback/flush or sync waits."""
    st = sync_state if sync_state is not None else collect_disk_sync_state()
    if not st.get("active"):
        return False
    return str(disk_name or "").strip() in set(st.get("flushing_names") or ())
