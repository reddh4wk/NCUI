#!/usr/bin/env python3
"""NC-UI Guided Forensics & Data Recovery Studio Engine (`panels/cc_engine_recovery.py`)."""

import glob
import json
import os
import re
import shlex
import subprocess
import time

from core import probe
from core.i18n import t
from core.state import STATE
from ui.markup import format_bytes_short
from panels.cc_engine_disks import (
    _collect_disks_data,
    _open_detached,
    _set_sys_fb,
    build_disk_strip_segments,
    handle_cc_disks_link,
)

# Valid PhotoRec `fileopt` family names and Foremost `-t` built-in types
CARVE_PROFILES = {
    "photos": {
        "label_key": "cc_system.rec_prof_photos",
        "photorec": "jpg,png,tif,gif,bmp",
        "foremost": "jpg,png,gif,bmp",
        "ntfs_glob": "*.jpg",
    },
    "docs": {
        "label_key": "cc_system.rec_prof_docs",
        "photorec": "pdf,doc,zip,rtf,tx?",
        "foremost": "pdf,doc,ole,zip",
        "ntfs_glob": "*.pdf",
    },
    "media": {
        "label_key": "cc_system.rec_prof_media",
        "photorec": "mov,mpg,avi,mp3,flac,wav,ogg",
        "foremost": "mp4,mov,avi,mpg,wav",
        "ntfs_glob": "*.mp4",
    },
    "archives": {
        "label_key": "cc_system.rec_prof_archives",
        "photorec": "zip,gz,7z,tar,rar,gpg",
        "foremost": "zip,rar",
        "ntfs_glob": "*.zip",
    },
    "all": {
        "label_key": "cc_system.rec_prof_all",
        "photorec": "everything",
        "foremost": "all",
        "ntfs_glob": "*",
    },
}

RECOVERY_SCENARIOS = (
    ("deleted", "cc_system.rec_scen_deleted", "cc_system.rec_tip_deleted"),
    ("failing", "cc_system.rec_scen_failing", "cc_system.rec_tip_failing"),
    ("corrupt", "cc_system.rec_scen_corrupt", "cc_system.rec_tip_corrupt"),
    ("formatted", "cc_system.rec_scen_formatted", "cc_system.rec_tip_formatted"),
)

_SCENARIO_IDS = {s[0] for s in RECOVERY_SCENARIOS}
_SAFE_LOOP_RE = re.compile(r"^/dev/loop\d+$")
_SYS_DEST_PREFIXES = ("/boot", "/efi", "/usr", "/etc", "/var", "/tmp", "/dev", "/proc", "/sys", "/run/ncui-")
_MAP_STATUS_PRIO = {"-": 4, "*": 3, "/": 3, "?": 2, "+": 1}


def _find_rlinux_bin() -> str | None:
    for cand in ("r-linux", "rlinux", "R-Linux"):
        if probe.has_bin(cand):
            return cand
    for fixed in ("/usr/local/R-Linux/bin/R-Linux", "/opt/r-linux/bin/R-Linux"):
        if os.path.isfile(fixed) and os.access(fixed, os.X_OK):
            return fixed
    return None


def _get_tool_inventory() -> dict[str, dict]:
    rl_bin = _find_rlinux_bin()
    ddru_bmp = probe.has_bin("ddru_ntfsbitmap")
    ddru_find = "ddru_ntfsfindbad" if probe.has_bin("ddru_ntfsfindbad") else ("ddru_findbad" if probe.has_bin("ddru_findbad") else "")
    specs = {
        "ddrescue": ("GNU ddrescue", "ddrescue", probe.has_bin("ddrescue"), "ddrescue"),
        "ddrutility": ("ddrutility", "ddrutility (AUR)", bool(ddru_bmp or ddru_find), ddru_find or "ddru_ntfsbitmap"),
        "testdisk": ("TestDisk", "testdisk", probe.has_bin("testdisk"), "testdisk"),
        "btrfs": ("btrfs restore", "btrfs-progs", probe.has_bin("btrfs"), "btrfs"),
        "rlinux": ("R-Linux", "r-linux (AUR)", bool(rl_bin), rl_bin or "r-linux"),
        "ntfsundelete": ("ntfsundelete", "ntfs-3g", probe.has_bin("ntfsundelete"), "ntfsundelete"),
        "photorec": ("PhotoRec", "testdisk", probe.has_bin("photorec"), "photorec"),
        "foremost": ("Foremost", "foremost", probe.has_bin("foremost"), "foremost"),
    }
    return {
        k: {"id": k, "label": lbl, "pkg": pkg, "available": bool(avail), "bin": bname}
        for k, (lbl, pkg, avail, bname) in specs.items()
    }


def _nearest_existing_dir(path: str) -> str:
    cur = os.path.abspath(os.path.expanduser(str(path or "~")))
    while cur and cur != "/" and not os.path.exists(cur):
        cur = os.path.dirname(cur)
    return cur or "/"


def _resolve_sysfs_root_disks(maj: int, min_n: int) -> set[str]:
    roots: set[str] = set()
    visited: set[str] = set()
    queue = [f"{maj}:{min_n}"]
    while queue:
        dev_id = queue.pop(0)
        if dev_id in visited:
            continue
        visited.add(dev_id)
        sys_p = f"/sys/dev/block/{dev_id}"
        if not os.path.exists(sys_p):
            continue
        real_p = os.path.realpath(sys_p)
        slaves_d = os.path.join(real_p, "slaves")
        slaves = sorted(os.listdir(slaves_d)) if os.path.isdir(slaves_d) else []
        if slaves:
            for sl in slaves:
                sl_dev_f = os.path.join(slaves_d, sl, "dev")
                try:
                    with open(sl_dev_f, "r", encoding="utf-8") as f:
                        queue.append(f.read().strip())
                except OSError:
                    pass
            continue
        if os.path.exists(os.path.join(real_p, "partition")):
            roots.add(os.path.basename(os.path.dirname(real_p)))
        else:
            roots.add(os.path.basename(real_p))
    return roots


def _resolve_path_disks(path: str, dm: dict) -> set[str]:
    existing = _nearest_existing_dir(path)
    disks: set[str] = set()
    try:
        st = os.stat(existing)
        disks.update(_resolve_sysfs_root_disks(os.major(st.st_dev), os.minor(st.st_dev)))
    except OSError:
        pass
    if disks:
        return disks
    best_mp = ""
    best_disk = ""
    for v in dm.get("volumes") or ():
        mp = v.get("active_mp") or ""
        if mp and mp != "[SWAP]" and (existing == mp or existing.startswith(mp.rstrip("/") + "/")) and len(mp) > len(best_mp):
            best_mp = mp
            best_disk = str(v.get("disk") or "")
    if best_disk:
        disks.add(best_disk)
    return disks


def _dest_free_bytes(path: str) -> int:
    try:
        st = os.statvfs(_nearest_existing_dir(path))
        return int(st.f_frsize) * int(st.f_bavail)
    except OSError:
        return 0


def parse_ddrescue_mapfile(map_path: str, n_buckets: int = 180) -> dict | None:
    """Parse a GNU `ddrescue` mapfile into summary byte counts and `n_buckets` slices."""
    if not map_path or not os.path.isfile(map_path):
        return None
    extents: list[tuple[int, int, str]] = []
    try:
        with open(map_path, "r", encoding="utf-8", errors="ignore") as f:
            for raw in f:
                line = raw.strip()
                if not line or line.startswith("#"):
                    continue
                parts = line.split()
                if len(parts) == 2 and parts[0].startswith("0x") and parts[1] in _MAP_STATUS_PRIO:
                    continue
                if len(parts) >= 3 and parts[0].startswith("0x") and parts[1].startswith("0x"):
                    pos = int(parts[0], 16)
                    sz = int(parts[1], 16)
                    st_ch = parts[2][0] if parts[2] else "?"
                    if st_ch not in _MAP_STATUS_PRIO:
                        st_ch = "?"
                    if sz > 0:
                        extents.append((pos, pos + sz, st_ch))
    except OSError:
        return None
    if not extents:
        return None
    return _summarize_map_extents(extents, map_path, "", n_buckets)


def _summarize_map_extents(extents: list[tuple[int, int, str]], map_path: str, img_path: str, n_buckets: int = 180) -> dict:
    total_b = max(e[1] for e in extents)
    rescued_b = sum(e - s for s, e, st in extents if st == "+")
    bad_b = sum(e - s for s, e, st in extents if st == "-")
    retry_b = sum(e - s for s, e, st in extents if st in ("*", "/"))
    untried_b = max(0, total_b - rescued_b - bad_b - retry_b)
    rescued_pct = (rescued_b / float(max(1, total_b))) * 100.0

    buckets: list[tuple[str, float]] = []
    step = total_b / float(max(1, n_buckets))
    e_idx = 0
    n_ext = len(extents)
    for b in range(n_buckets):
        b_s = b * step
        b_e = (b + 1) * step
        while e_idx < n_ext and extents[e_idx][1] <= b_s:
            e_idx += 1
        worst_st = "?"
        worst_pr = 0
        j = e_idx
        while j < n_ext and extents[j][0] < b_e:
            st_ch = extents[j][2]
            pr = _MAP_STATUS_PRIO.get(st_ch, 1)
            if pr > worst_pr:
                worst_pr = pr
                worst_st = st_ch
            j += 1
        if not buckets or buckets[-1][0] != worst_st:
            buckets.append((worst_st, 1.0 / float(n_buckets)))
        else:
            buckets[-1] = (worst_st, buckets[-1][1] + (1.0 / float(n_buckets)))

    return {
        "map_path": map_path,
        "img_path": img_path,
        "total_b": total_b,
        "rescued_b": rescued_b,
        "bad_b": bad_b,
        "retry_b": retry_b,
        "untried_b": untried_b,
        "rescued_pct": rescued_pct,
        "buckets": buckets,
    }


def _count_recovered_files(sdir: str) -> int:
    if not sdir or not os.path.isdir(sdir):
        return 0
    tot = 0
    for sub in ("photorec_out", "foremost_out", "btrfs_out", "ntfs_out"):
        sp = os.path.join(sdir, sub)
        if not os.path.isdir(sp):
            continue
        for _root, _dirs, files in os.walk(sp):
            for fn in files:
                if fn not in ("report.xml", "audit.txt"):
                    tot += 1
            if tot >= 50000:
                return tot
    return tot


def _detect_loop_for_img(img_p: str) -> tuple[str, list[dict]]:
    if not (img_p and os.path.isfile(img_p) and probe.has_bin("losetup")):
        return "", []
    ok, out = probe.run_cmd(["losetup", "-j", img_p, "-O", "NAME", "--noheadings"], timeout=1.5)
    if not ok:
        return "", []
    loop_dev = next((ln.strip() for ln in out.splitlines() if _SAFE_LOOP_RE.match(ln.strip())), "")
    if not loop_dev:
        return "", []
    parts: list[dict] = []
    ok_j, jout = probe.run_cmd(["lsblk", "-J", "-b", "-o", "NAME,PATH,SIZE,FSTYPE,START,LOG-SEC", loop_dev], timeout=1.5)
    if ok_j and jout.strip():
        try:
            data = json.loads(jout) or {}
            bdevs = data.get("blockdevices") or []
            if bdevs:
                for ch in bdevs[0].get("children") or ():
                    csz = int(ch.get("size") or 0)
                    lsec = int(ch.get("log-sec") or 512)
                    raw_s = ch.get("start")
                    start_b = int(raw_s) * lsec if raw_s is not None else 0
                    parts.append({
                        "name": str(ch.get("name") or ""),
                        "dev": str(ch.get("path") or ""),
                        "fstype": str(ch.get("fstype") or "-").lower(),
                        "size_b": csz,
                        "size_h": format_bytes_short(csz) if csz > 0 else "-",
                        "start_b": start_b,
                    })
        except Exception:
            pass
    return loop_dev, parts


def _read_session_meta(sdir: str) -> dict:
    meta_p = os.path.join(sdir, "session.json")
    if os.path.isfile(meta_p):
        try:
            with open(meta_p, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    return data
        except Exception:
            pass
    return {}


def _write_session_meta(st: dict) -> None:
    sdir = st["session_dir"]
    try:
        os.makedirs(sdir, exist_ok=True)
    except OSError:
        return
    meta_p = os.path.join(sdir, "session.json")
    disk = st.get("disk") or {}
    part_seg = st.get("part_seg")
    payload = {
        "source_dev": st.get("hw_path") or "",
        "source_disk": disk.get("name") or "",
        "source_part": (part_seg.get("name") if part_seg else ""),
        "source_model": disk.get("model") or "",
        "source_serial": disk.get("serial") or "",
        "source_size_b": st.get("hw_size_b") or 0,
        "source_fstype": st.get("hw_fstype") or "",
        "is_whole_disk": part_seg is None,
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    try:
        with open(meta_p, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2)
    except OSError:
        pass


def _session_slug(disk: dict | None, part_seg: dict | None) -> str:
    dev_tag = os.path.basename(part_seg["path"]) if part_seg else (disk["name"] if disk else "disk")
    raw_tag = ""
    if disk is not None:
        ser = str(disk.get("serial") or "").strip()
        raw_tag = ser if (ser and ser != "-") else str(disk.get("model") or "")
    clean_tag = re.sub(r"[^A-Za-z0-9]+", "_", raw_tag).strip("_")[:14]
    date_s = time.strftime("%Y%m%d")
    parts = ["nc", dev_tag]
    if clean_tag:
        parts.append(clean_tag)
    parts.append(date_s)
    return "_".join(parts)


def _demo_session_and_map(out_dir: str) -> tuple[list[dict], dict]:
    tot = 14 * 1024 ** 3 + 900 * 1024 ** 2
    sdir = os.path.join(out_dir, "nc_sde_Cruzer_Blade_demo")
    img_p = os.path.join(sdir, "image.img")
    map_p = os.path.join(sdir, "rescue.map")
    segs = [
        (0.00, 0.34, "+"),
        (0.34, 0.352, "*"),
        (0.352, 0.61, "+"),
        (0.61, 0.618, "-"),
        (0.618, 0.78, "+"),
        (0.78, 0.796, "*"),
        (0.796, 0.985, "+"),
        (0.985, 1.00, "?"),
    ]
    extents = [(int(a * tot), int(b * tot), st) for a, b, st in segs]
    m_info = _summarize_map_extents(extents, map_p, img_p, n_buckets=180)
    sess = [{
        "id": "demo_0",
        "name": "image.img",
        "dir_name": os.path.basename(sdir),
        "session_dir": sdir,
        "img_path": img_p,
        "map_path": map_p,
        "size_b": tot,
        "size_h": format_bytes_short(tot),
        "mtime": time.time(),
        "map_info": m_info,
        "meta": {
            "source_dev": "/dev/sde",
            "source_disk": "sde",
            "source_fstype": "ntfs",
            "source_size_b": tot,
        },
        "recovered_count": 42,
        "loop_dev": "/dev/loop0",
        "loop_parts": [{
            "name": "loop0p1",
            "dev": "/dev/loop0p1",
            "fstype": "ntfs",
            "size_b": tot,
            "size_h": format_bytes_short(tot),
            "start_b": 1048576,
        }],
    }]
    return sess, m_info


def discover_recovery_sessions(out_dir: str) -> list[dict]:
    """Discover `.img` + `.map` sessions inside `out_dir` and immediate subdirs."""
    base = os.path.abspath(os.path.expanduser(str(out_dir or "~/Recovery")))
    if not os.path.isdir(base):
        return []
    pats = [os.path.join(base, "*.img"), os.path.join(base, "*", "*.img")]
    imgs: list[str] = []
    for pat in pats:
        imgs.extend(glob.glob(pat))
    out: list[dict] = []
    for idx, ip in enumerate(sorted(set(imgs), key=lambda p: os.path.getmtime(p) if os.path.exists(p) else 0.0, reverse=True)[:6]):
        sdir = os.path.dirname(ip)
        cand_maps = [
            os.path.splitext(ip)[0] + ".map",
            ip + ".map",
            ip + ".mapfile",
            os.path.join(sdir, "rescue.map"),
        ]
        map_p = next((m for m in cand_maps if os.path.isfile(m)), "")
        try:
            sz = os.path.getsize(ip)
            mt = os.path.getmtime(ip)
        except OSError:
            sz, mt = 0, 0.0
        loop_dev, loop_parts = _detect_loop_for_img(ip)
        out.append({
            "id": f"sess_{idx}",
            "name": os.path.basename(ip),
            "dir_name": os.path.basename(sdir),
            "session_dir": sdir,
            "img_path": ip,
            "map_path": map_p,
            "size_b": sz,
            "size_h": format_bytes_short(sz) if sz > 0 else "-",
            "mtime": mt,
            "map_info": parse_ddrescue_mapfile(map_p) if map_p else None,
            "meta": _read_session_meta(sdir),
            "recovered_count": _count_recovered_files(sdir),
            "loop_dev": loop_dev,
            "loop_parts": loop_parts,
        })
    return out


def _pick_default_rec_disk(disks: list[dict]) -> str:
    if not disks:
        return ""
    usb_free = next((d for d in disks if not d.get("is_protected") and d.get("tran") == "USB"), None)
    if usb_free is not None:
        return usb_free["name"]
    non_prot = next((d for d in disks if not d.get("is_protected")), None)
    return non_prot["name"] if non_prot is not None else disks[0]["name"]


def _build_safe_dest_candidates(sel_disk: str, dm: dict) -> list[dict]:
    cands: list[dict] = []
    seen_paths: set[str] = set()

    home_rec = os.path.abspath(os.path.expanduser("~/Recovery"))
    home_disks = _resolve_path_disks(home_rec, dm)
    if sel_disk not in home_disks:
        free_b = _dest_free_bytes(home_rec)
        cands.append({
            "id": "home",
            "label": "~/Recovery",
            "path": home_rec,
            "free_b": free_b,
            "free_h": format_bytes_short(free_b) if free_b > 0 else "-",
        })
        seen_paths.add(home_rec)

    for v in dm.get("volumes") or ():
        mp = str(v.get("active_mp") or "")
        if not mp or mp in ("/", "/home", "[SWAP]") or any(mp == p or mp.startswith(p + "/") for p in _SYS_DEST_PREFIXES):
            continue
        if v.get("rw_mode") == "ro" or str(v.get("disk") or "") == sel_disk:
            continue
        cand_dir = os.path.join(mp, "nc-recovery")
        if cand_dir in seen_paths:
            continue
        seen_paths.add(cand_dir)
        free_b = _dest_free_bytes(mp)
        mp_short = os.path.basename(mp.rstrip("/")) or mp
        cands.append({
            "id": f"mp_{len(cands)}",
            "label": f"{mp_short}/nc-recovery",
            "path": cand_dir,
            "free_b": free_b,
            "free_h": format_bytes_short(free_b) if free_b > 0 else "-",
        })
        if len(cands) >= 4:
            break
    return cands


def _recommended_stage(scenario: str, mode: str) -> int:
    if scenario == "failing" and mode != "img":
        return 1
    if scenario == "formatted":
        return 3
    return 2


def build_recovery_state(dm: dict | None = None) -> dict:
    """Build complete state for Scenario-Driven Forensics & Data Recovery Studio."""
    dm = dm if dm is not None else _collect_disks_data()
    disks = dm["physical_disks"]
    d_names = [d["name"] for d in disks]
    demo = (os.environ.get("NC_SHOT_RECOVERY_DEMO") == "1")

    sel_disk = str(STATE.get("system", "rec_target_disk", "") or "")
    if demo and "sde" in d_names:
        sel_disk = "sde"
    elif sel_disk not in d_names:
        sel_disk = _pick_default_rec_disk(disks)
        STATE.set("system", "rec_target_disk", sel_disk)
    disk = next((d for d in disks if d["name"] == sel_disk), None)

    segs = build_disk_strip_segments(disk, dm["volumes"])
    part_names = {s["id"] for s in segs if not s.get("is_unalloc")}
    sel_part = str(STATE.get("system", "rec_target_part", "") or "")
    if sel_part not in part_names or demo:
        sel_part = ""
        if not demo:
            STATE.set("system", "rec_target_part", "")
    part_seg = next((s for s in segs if s["id"] == sel_part), None)
    part_vol = next((v for v in dm["volumes"] if v["name"] == sel_part), None)

    out_dir_raw = str(STATE.get("system", "rec_out_dir", "~/Recovery") or "~/Recovery").strip()
    out_dir = os.path.abspath(os.path.expanduser(out_dir_raw))

    if demo:
        sessions, _demo_m = _demo_session_and_map(out_dir)
    else:
        sessions = discover_recovery_sessions(out_dir)

    mode = str(STATE.get("system", "rec_target_mode", "hw") or "hw").lower()
    if mode not in ("hw", "img"):
        mode = "hw"
    img_path = str(STATE.get("system", "rec_target_img", "") or "")
    if demo:
        mode = "img"
        img_path = sessions[0]["img_path"]
    elif mode == "img" and not os.path.isfile(img_path):
        mode = "hw"
        img_path = ""
        STATE.set("system", "rec_target_mode", "hw")
        STATE.set("system", "rec_target_img", "")

    active_sess = next((s for s in sessions if s["img_path"] == img_path), None)
    if active_sess is None and sessions:
        active_sess = next((s for s in sessions if s.get("map_info") is not None), sessions[0])

    # Selected exposed loop partition inside an active .img session
    loop_part_dev = str(STATE.get("system", "rec_loop_part", "") or "")
    if demo and active_sess and active_sess.get("loop_parts"):
        loop_part_dev = active_sess["loop_parts"][0]["dev"]
    active_loop_part = None
    if mode == "img" and active_sess:
        lps = active_sess.get("loop_parts") or []
        active_loop_part = next((lp for lp in lps if lp["dev"] == loop_part_dev), None)
        if active_loop_part is None and not demo:
            STATE.set("system", "rec_loop_part", "")

    # Hardware source vs active analysis target
    hw_path = (part_seg["path"] if part_seg else (disk["path"] if disk else ""))
    hw_size_b = int(part_seg["size"] if part_seg else (disk.get("size_b", 0) if disk else 0))
    hw_fstype = str(part_seg.get("fstype_low") or "") if part_seg else ""

    if mode == "img" and active_loop_part is not None:
        active_target = active_loop_part["dev"]
        active_fstype = str(active_loop_part.get("fstype") or "")
    elif mode == "img" and img_path:
        active_target = img_path
        active_fstype = str((active_sess.get("meta") or {}).get("source_fstype") or hw_fstype)
    else:
        active_target = hw_path
        active_fstype = hw_fstype

    # Session directory resolution
    if active_sess is not None and mode == "img":
        session_dir = active_sess["session_dir"]
        session_map = active_sess.get("map_path") or os.path.join(session_dir, "rescue.map")
        session_img = active_sess["img_path"]
    else:
        slug = _session_slug(disk, part_seg)
        session_dir = os.path.join(out_dir, slug)
        existing = next((s for s in sessions if s["session_dir"] == session_dir), None)
        if existing is None:
            # Also reuse latest matching same-source session if present
            existing = next(
                (s for s in sessions if (s.get("meta") or {}).get("source_dev") == hw_path and hw_path),
                None,
            )
            if existing is not None:
                session_dir = existing["session_dir"]
        session_img = existing["img_path"] if existing else os.path.join(session_dir, "image.img")
        session_map = (existing["map_path"] if (existing and existing.get("map_path")) else os.path.join(session_dir, "rescue.map"))

    # Scenario selection (smart default based on SMART state)
    smart_failing = bool(disk and (disk["smart"].get("passed") is False or (disk["smart"].get("bad_sectors") or 0) > 0))
    scenario = str(STATE.get("system", "rec_scenario", "") or "").lower()
    if demo:
        scenario = "failing"
    elif scenario not in _SCENARIO_IDS:
        scenario = "failing" if smart_failing else "deleted"
        STATE.set("system", "rec_scenario", scenario)

    profile = str(STATE.get("system", "rec_carve_profile", "photos") or "photos").lower()
    if profile not in CARVE_PROFILES:
        profile = "photos"
    scope = str(STATE.get("system", "rec_photorec_scope", "freespace") or "freespace").lower()
    if scope not in ("freespace", "whole"):
        scope = "freespace"
    btrfs_dry = bool(STATE.get("system", "rec_btrfs_dryrun", True))
    rec_stage_recommended = _recommended_stage(scenario, mode)
    raw_stage = int(STATE.get("system", "rec_stage", 0) or 0)
    active_stage = rec_stage_recommended if demo else (raw_stage if raw_stage in (1, 2, 3) else rec_stage_recommended)
    hide_missing = bool(STATE.get("system", "rec_hide_missing", dm["hide_missing"]))
    stage_defaults = {1: "ddrescue_p1", 2: "testdisk", 3: "photorec"}
    prev_tool = str(STATE.get("system", "rec_preview_tool", "") or "")
    if not prev_tool:
        prev_tool = stage_defaults[active_stage]

    # Guardrails: same-disk check split cleanly between hardware acquisition and .img analysis
    img_src_disk = str((active_sess.get("meta") or {}).get("source_disk") or "") if active_sess else ""
    dest_disks = _resolve_path_disks(out_dir, dm)
    hw_same_disk = bool(sel_disk and sel_disk in dest_disks)
    img_same_disk = bool(img_src_disk and img_src_disk in dest_disks)
    same_disk = (img_same_disk if mode == "img" else hw_same_disk)
    dest_free_b = _dest_free_bytes(out_dir)
    low_space = bool(mode == "hw" and hw_size_b > 0 and dest_free_b > 0 and dest_free_b < hw_size_b)

    # Mounted source detection (hardware mode)
    src_mounted_vols = [
        v for v in dm["volumes"]
        if v.get("mounted") and (v["name"] == sel_part if sel_part else v.get("disk") == sel_disk)
    ]
    src_mounted = bool(mode == "hw" and src_mounted_vols)
    src_protected = bool(
        mode == "hw" and (any(v.get("is_protected") for v in src_mounted_vols) or (disk and disk.get("is_protected") and not sel_part))
    )

    warnings: list[str] = []
    if smart_failing:
        warnings.append("smart_failing")
    if src_mounted:
        warnings.append("src_mounted")
    if disk and disk.get("media") in ("NVMe", "SSD") and scenario in ("deleted", "formatted") and mode == "hw":
        warnings.append("ssd_trim")
    if active_fstype == "crypto_luks" or (disk and not sel_part and any(v.get("disk") == sel_disk and v.get("fstype_low") == "crypto_luks" for v in dm["volumes"])):
        warnings.append("luks_encrypted")

    m_info = active_sess.get("map_info") if active_sess else None
    can_pass2 = bool(m_info and ((m_info.get("retry_b") or 0) + (m_info.get("untried_b") or 0)) > 0)
    can_findbad = bool(m_info and (m_info.get("bad_b") or 0) > 0)

    state_obj = {
        "disk": disk,
        "disks": disks,
        "segments": segs,
        "part_seg": part_seg,
        "part_vol": part_vol,
        "hw_path": hw_path,
        "hw_size_b": hw_size_b,
        "hw_size_h": format_bytes_short(hw_size_b) if hw_size_b > 0 else "-",
        "hw_fstype": hw_fstype,
        "active_target": active_target,
        "active_fstype": active_fstype,
        "active_loop_part": active_loop_part,
        "mode": mode,
        "img_path": img_path,
        "scenario": scenario,
        "smart_failing": smart_failing,
        "out_dir_raw": out_dir_raw,
        "out_dir": out_dir,
        "dest_candidates": _build_safe_dest_candidates(sel_disk, dm),
        "session_dir": session_dir,
        "session_img": session_img,
        "session_map": session_map,
        "sessions": sessions,
        "active_sess": active_sess,
        "active_map_info": m_info,
        "can_pass2": can_pass2,
        "can_findbad": can_findbad,
        "hw_same_disk": hw_same_disk,
        "same_disk": same_disk,
        "src_mounted": src_mounted,
        "src_protected": src_protected,
        "src_mounted_vols": src_mounted_vols,
        "warnings": warnings,
        "dest_free_b": dest_free_b,
        "dest_free_h": format_bytes_short(dest_free_b) if dest_free_b > 0 else "-",
        "low_space": low_space,
        "profile": profile,
        "scope": scope,
        "btrfs_dry": btrfs_dry,
        "preview_tool": prev_tool,
        "active_stage": active_stage,
        "rec_stage_recommended": rec_stage_recommended,
        "tools": _get_tool_inventory(),
        "hide_missing": hide_missing,
        "demo": demo,
    }
    state_obj["preview_cmd"] = build_recovery_command(state_obj, prev_tool)["display"]
    return state_obj


def _wrap_root_session_cmd(cmd: str, sdir: str, pause: bool = True) -> str:
    q_sdir = shlex.quote(sdir)
    out = f"({cmd}); _rc=$?; sudo chown -R \"$(id -u):$(id -g)\" {q_sdir} 2>/dev/null || true"
    if pause:
        out += "; echo; read -r -p 'Done. Press Enter to close...' _"
    return out


def build_recovery_command(st: dict, tool_id: str) -> dict:
    """Return `{'ok': bool, 'title': str, 'display': str, 'argv': list[str], 'needs_meta': bool}`."""
    hw = st["hw_path"]
    tgt = st["active_target"]
    sdir = st["session_dir"]
    img_p = st["session_img"]
    map_p = st["session_map"]
    tools = st["tools"]
    prof = CARVE_PROFILES.get(st["profile"], CARVE_PROFILES["photos"])
    is_part_target = bool(
        (st["mode"] == "hw" and st["part_seg"] is not None)
        or (st["mode"] == "img" and st["active_loop_part"] is not None)
    )

    q_hw = shlex.quote(hw or "<source>")
    q_tgt = shlex.quote(tgt or "<target>")
    q_sdir = shlex.quote(sdir)
    q_img = shlex.quote(img_p)
    q_map = shlex.quote(map_p)

    if tool_id == "ddrescue_p1":
        core = f"mkdir -p {q_sdir} && (sudo ddrescue -f -n -d {q_hw} {q_img} {q_map} || sudo ddrescue -f -n {q_hw} {q_img} {q_map})"
        disp = f"sudo ddrescue -f -n -d {q_hw} {q_img} {q_map}"
        return {"ok": bool(hw and tools["ddrescue"]["available"]), "title": "ddrescue Pass 1", "display": disp, "argv": ["bash", "-c", _wrap_root_session_cmd(core, sdir)], "needs_meta": True}

    if tool_id == "ddrescue_p2":
        core = f"mkdir -p {q_sdir} && (sudo ddrescue -f -d -r 3 -R {q_hw} {q_img} {q_map} || sudo ddrescue -f -r 3 -R {q_hw} {q_img} {q_map})"
        disp = f"sudo ddrescue -f -d -r 3 -R {q_hw} {q_img} {q_map}"
        return {"ok": bool(hw and tools["ddrescue"]["available"] and st.get("can_pass2")), "title": "ddrescue Pass 2", "display": disp, "argv": ["bash", "-c", _wrap_root_session_cmd(core, sdir)], "needs_meta": True}

    if tool_id == "ddru_ntfs":
        dmap = shlex.quote(os.path.join(sdir, "ntfs_domain.map"))
        core = f"mkdir -p {q_sdir} && sudo ddru_ntfsbitmap {q_hw} {dmap} && (sudo ddrescue -f -n -d -m {dmap} {q_hw} {q_img} {q_map} || sudo ddrescue -f -n -m {dmap} {q_hw} {q_img} {q_map})"
        ok = bool(hw and st["hw_fstype"].startswith("ntfs") and st["part_seg"] is not None and tools["ddrescue"]["available"] and probe.has_bin("ddru_ntfsbitmap"))
        return {"ok": ok, "title": "ddru_ntfsbitmap", "display": f"sudo ddru_ntfsbitmap {q_hw} {dmap} && sudo ddrescue -f -n -m {dmap} {q_hw} {q_img} {q_map}", "argv": ["bash", "-c", _wrap_root_session_cmd(core, sdir)], "needs_meta": True}

    if tool_id == "ddru_findbad":
        use_ntfs = st["active_fstype"].startswith("ntfs") and probe.has_bin("ddru_ntfsfindbad")
        fb_bin = "ddru_ntfsfindbad" if use_ntfs else "ddru_findbad"
        off_arg = ""
        if use_ntfs and st.get("active_loop_part") and (st["active_loop_part"].get("start_b") or 0) > 0:
            off_arg = f"-i {int(st['active_loop_part']['start_b'])} "
        rep_p = shlex.quote(os.path.join(sdir, "corrupted_files.txt"))
        disp = f"sudo {fb_bin} {off_arg}{q_img} {q_map}"
        core = f"mkdir -p {q_sdir} && {disp} | tee {rep_p}"
        ok = bool(tools["ddrutility"]["available"] and probe.has_bin(fb_bin) and st.get("can_findbad"))
        return {"ok": ok, "title": fb_bin, "display": disp, "argv": ["bash", "-c", _wrap_root_session_cmd(core, sdir)], "needs_meta": False}

    if tool_id == "testdisk":
        disp = f"cd {q_sdir} && sudo testdisk /log {q_tgt}"
        core = f"mkdir -p {q_sdir} && {disp}"
        return {"ok": bool(tgt and tools["testdisk"]["available"]), "title": "TestDisk", "display": disp, "argv": ["bash", "-c", _wrap_root_session_cmd(core, sdir, pause=False)], "needs_meta": False}

    if tool_id == "btrfs_restore":
        out_b = shlex.quote(os.path.join(sdir, "btrfs_out"))
        dry = "-D " if st["btrfs_dry"] else ""
        disp = f"sudo btrfs restore {dry}-v -i -m {q_tgt} {out_b}"
        core = f"mkdir -p {out_b} && {disp}"
        return {"ok": bool(tgt and tools["btrfs"]["available"]), "title": "btrfs restore", "display": disp, "argv": ["bash", "-c", _wrap_root_session_cmd(core, sdir)], "needs_meta": False}

    if tool_id == "rlinux":
        rl = tools["rlinux"]["bin"]
        return {"ok": bool(tools["rlinux"]["available"]), "title": "R-Linux", "display": f"pkexec {rl}", "argv": [rl], "needs_meta": False}

    if tool_id == "ntfsundelete":
        disp = f"sudo ntfsundelete -s {q_tgt}"
        return {"ok": bool(tgt and tools["ntfsundelete"]["available"]), "title": "ntfsundelete", "display": disp, "argv": ["bash", "-c", f"{disp}; echo; read -r -p 'Done. Press Enter to close...' _"], "needs_meta": False}

    if tool_id == "ntfsundelete_recover":
        out_n = shlex.quote(os.path.join(sdir, "ntfs_out"))
        glob_q = shlex.quote(prof["ntfs_glob"])
        disp = f"sudo ntfsundelete -u -p 80 -m {glob_q} -d {out_n} {q_tgt}"
        core = f"mkdir -p {out_n} && {disp}"
        return {"ok": bool(tgt and tools["ntfsundelete"]["available"]), "title": "ntfsundelete -u", "display": disp, "argv": ["bash", "-c", _wrap_root_session_cmd(core, sdir)], "needs_meta": False}

    if tool_id == "photorec":
        out_p = shlex.quote(os.path.join(sdir, "photorec_out"))
        p_exts = prof["photorec"]
        if p_exts == "everything":
            fspec = "fileopt,everything,enable"
        else:
            enables = ",".join(f"{e},enable" for e in p_exts.split(","))
            fspec = f"fileopt,everything,disable,{enables}"
        sc_pref = "freespace," if (st["scope"] == "freespace" and is_part_target) else ""
        disp = f"sudo photorec /log /d {out_p} /cmd {q_tgt} {sc_pref}{fspec},search"
        core = f"mkdir -p {out_p} && cd {q_sdir} && {disp}"
        return {"ok": bool(tgt and tools["photorec"]["available"]), "title": "PhotoRec", "display": disp, "argv": ["bash", "-c", _wrap_root_session_cmd(core, sdir, pause=False)], "needs_meta": False}

    if tool_id == "foremost":
        out_f = shlex.quote(os.path.join(sdir, "foremost_out"))
        disp = f"sudo foremost -v -T -t {prof['foremost']} -i {q_tgt} -o {out_f}"
        core = f"mkdir -p {out_f} && {disp}"
        return {"ok": bool(tgt and tools["foremost"]["available"]), "title": "Foremost", "display": disp, "argv": ["bash", "-c", _wrap_root_session_cmd(core, sdir)], "needs_meta": False}

    return {"ok": False, "title": tool_id, "display": "", "argv": [], "needs_meta": False}


def handle_cc_recovery_link(cc_panel, uri: str) -> bool:
    """Handle `cc_rec:*` UI links for Scenario-Driven Forensics Studio."""
    if not uri.startswith("cc_rec:"):
        return False
    act = uri[len("cc_rec:"):]

    if act.startswith("scen:"):
        sc = act.split(":", 1)[1].strip().lower()
        if sc in _SCENARIO_IDS:
            STATE.set("system", "rec_scenario", sc)
            cur_mode = str(STATE.get("system", "rec_target_mode", "hw") or "hw").lower()
            rec_stg = _recommended_stage(sc, cur_mode)
            STATE.set("system", "rec_stage", rec_stg)
            default_prev = {"failing": "ddrescue_p1", "deleted": "testdisk", "corrupt": "testdisk", "formatted": "photorec"}[sc]
            STATE.set("system", "rec_preview_tool", default_prev)
    elif act.startswith("stage:"):
        try:
            stg = int(act.split(":", 1)[1].strip())
        except ValueError:
            return True
        if stg in (1, 2, 3):
            STATE.set("system", "rec_stage", stg)
            STATE.set("system", "rec_preview_tool", {1: "ddrescue_p1", 2: "testdisk", 3: "photorec"}[stg])
    elif act == "toggle_missing":
        cur_hm = bool(STATE.get("system", "rec_hide_missing", False))
        STATE.set("system", "rec_hide_missing", not cur_hm)
    elif act.startswith("disk:"):
        dname = act.split(":", 1)[1].strip()
        if re.match(r"^[a-zA-Z0-9._-]{1,32}$", dname):
            STATE.set("system", "rec_target_disk", dname)
            STATE.set("system", "selected_disk", dname)
            STATE.set("system", "rec_target_part", "")
            STATE.set("system", "rec_target_mode", "hw")
            STATE.set("system", "rec_loop_part", "")
    elif act.startswith("part:"):
        seg_id = act.split(":", 1)[1].strip()
        if not seg_id.startswith("unalloc:") and re.match(r"^[a-zA-Z0-9._-]{1,32}$", seg_id):
            cur = str(STATE.get("system", "rec_target_part", "") or "")
            STATE.set("system", "rec_target_part", "" if cur == seg_id else seg_id)
            STATE.set("system", "rec_target_mode", "hw")
            STATE.set("system", "rec_loop_part", "")
    elif act == "whole":
        STATE.set("system", "rec_target_part", "")
        STATE.set("system", "rec_target_mode", "hw")
        STATE.set("system", "rec_loop_part", "")
    elif act.startswith("use_img:"):
        idx_s = act.split(":", 1)[1].strip()
        st = build_recovery_state()
        for idx, s in enumerate(st["sessions"]):
            if s["id"] == idx_s or str(idx) == idx_s:
                STATE.set("system", "rec_target_mode", "img")
                STATE.set("system", "rec_target_img", s["img_path"])
                STATE.set("system", "rec_loop_part", "")
                STATE.set("system", "rec_preview_tool", "testdisk")
                break
    elif act.startswith("use_loop:"):
        lp_dev = act.split(":", 1)[1].strip()
        if re.match(r"^/dev/loop\d+p\d+$", lp_dev):
            STATE.set("system", "rec_target_mode", "img")
            STATE.set("system", "rec_loop_part", lp_dev)
            STATE.set("system", "rec_preview_tool", "btrfs_restore")
    elif act.startswith("dest:"):
        did = act.split(":", 1)[1].strip()
        st = build_recovery_state()
        cand = next((c for c in st["dest_candidates"] if c["id"] == did), None)
        if cand:
            STATE.set("system", "rec_out_dir", cand["path"])
    elif act == "out_prompt":
        cur_o = str(STATE.get("system", "rec_out_dir", "~/Recovery") or "~/Recovery")
        cc_panel.request_prompt(
            "cc_rec_out_dir",
            t("cc_system.rec_out_prompt_lbl"),
            cur_o,
            title=t("cc_system.rec_out_prompt_title"),
            required=True,
        )
        return True
    elif act.startswith("profile:"):
        pid = act.split(":", 1)[1].strip().lower()
        if pid in CARVE_PROFILES:
            STATE.set("system", "rec_carve_profile", pid)
            STATE.set("system", "rec_preview_tool", "photorec")
    elif act.startswith("scope:"):
        sc = act.split(":", 1)[1].strip().lower()
        if sc in ("freespace", "whole"):
            STATE.set("system", "rec_photorec_scope", sc)
            STATE.set("system", "rec_preview_tool", "photorec")
    elif act.startswith("btrfs_dry:"):
        STATE.set("system", "rec_btrfs_dryrun", act.split(":", 1)[1].strip() == "1")
        STATE.set("system", "rec_preview_tool", "btrfs_restore")
    elif act.startswith("preview:"):
        tid = act.split(":", 1)[1].strip()
        STATE.set("system", "rec_preview_tool", tid)
        if cc_panel is not None:
            cc_panel.set_state("rec_cmd_open", True)
    elif act == "umount_src":
        st = build_recovery_state()
        for v in st["src_mounted_vols"]:
            if not v.get("is_protected"):
                return handle_cc_disks_link(cc_panel, f"cc_sys:vol_umount:{v['name']}")
        return True
    elif act.startswith("loop_attach:"):
        sid = act.split(":", 1)[1].strip()
        st = build_recovery_state()
        sess = next((s for s in st["sessions"] if s["id"] == sid), st.get("active_sess"))
        if sess and os.path.isfile(sess["img_path"]) and probe.has_bin("losetup"):
            q_img = shlex.quote(sess["img_path"])
            cmd = f"LDEV=$(sudo losetup --read-only --partscan --find --show {q_img}) && echo \"Attached: $LDEV\" && lsblk \"$LDEV\"; read -r -p 'Press Enter to continue...' _"
            from ui.embedded_tui import start_panel_terminal
            start_panel_terminal(
                cc_panel,
                t("common.term_title", p0=f"losetup {sess['name']}"),
                ["bash", "-c", cmd],
                on_exit=lambda _rc: cc_panel.shell.refresh_view() if (cc_panel and cc_panel.shell) else None,
            )
        return True
    elif act.startswith("loop_detach:"):
        ldev = act.split(":", 1)[1].strip()
        if _SAFE_LOOP_RE.match(ldev) and probe.has_bin("losetup"):
            cmd = f"sudo losetup -d {shlex.quote(ldev)} && echo 'Detached {ldev}'; read -r -p 'Press Enter to continue...' _"
            STATE.set("system", "rec_loop_part", "")
            from ui.embedded_tui import start_panel_terminal
            start_panel_terminal(
                cc_panel,
                t("common.term_title", p0=f"Detach {ldev}"),
                ["bash", "-c", cmd],
                on_exit=lambda _rc: cc_panel.shell.refresh_view() if (cc_panel and cc_panel.shell) else None,
            )
        return True
    elif act == "open_fm":
        st = build_recovery_state()
        tgt_dir = st["session_dir"] if os.path.isdir(st["session_dir"]) else _nearest_existing_dir(st["out_dir"])
        _open_detached(tgt_dir)
    elif act == "open_yazi":
        st = build_recovery_state()
        if probe.has_bin("yazi"):
            tgt_dir = st["session_dir"] if os.path.isdir(st["session_dir"]) else _nearest_existing_dir(st["out_dir"])
            from ui.embedded_tui import start_panel_terminal
            start_panel_terminal(
                cc_panel,
                t("common.term_title", p0=f"yazi {os.path.basename(tgt_dir)}"),
                ["yazi", tgt_dir],
                on_exit=lambda _rc: cc_panel.shell.refresh_view() if (cc_panel and cc_panel.shell) else None,
            )
        return True
    elif act == "copy_cmd":
        st = build_recovery_state()
        if st.get("preview_cmd") and probe.has_bin("wl-copy"):
            probe.copy_clipboard(st["preview_cmd"])
            _set_sys_fb(True, t("cc_system.rec_fb_cmd_copied"))
    elif act.startswith("run:"):
        tid = act.split(":", 1)[1].strip()
        STATE.set("system", "rec_preview_tool", tid)
        st = build_recovery_state()
        stage1_ops = {"ddrescue_p1", "ddrescue_p2", "ddru_ntfs"}
        if st["hw_same_disk"] and (tid in stage1_ops or (st["mode"] == "hw" and tid not in ("rlinux", "ntfsundelete"))):
            _set_sys_fb(False, t("cc_system.rec_same_disk_block"))
            return True
        if st["mode"] == "hw" and st["src_mounted"] and tid in (stage1_ops | {"testdisk", "photorec", "foremost", "ntfsundelete_recover"}):
            _set_sys_fb(False, t("cc_system.rec_warn_mounted"))
            return True
        spec = build_recovery_command(st, tid)
        if not spec["ok"]:
            return True
        if spec.get("needs_meta"):
            _write_session_meta(st)
        if tid == "rlinux":
            env_args = [
                f"DISPLAY={os.environ.get('DISPLAY', '')}",
                f"WAYLAND_DISPLAY={os.environ.get('WAYLAND_DISPLAY', '')}",
                f"XDG_RUNTIME_DIR={os.environ.get('XDG_RUNTIME_DIR', '')}",
            ]
            if probe.has_bin("pkexec"):
                subprocess.Popen(["pkexec", "env", *env_args, *spec["argv"]], start_new_session=True)
            else:
                from ui.embedded_tui import start_panel_terminal
                start_panel_terminal(cc_panel, t("common.term_title", p0="R-Linux"), ["sudo", "-E", *spec["argv"]])
            return True
        from ui.embedded_tui import start_panel_terminal
        start_panel_terminal(
            cc_panel,
            t("common.term_title", p0=spec["title"]),
            spec["argv"],
            on_exit=lambda _rc: cc_panel.shell.refresh_view() if (cc_panel and cc_panel.shell) else None,
        )
        return True
    elif act == "rescan":
        pass
    else:
        return False

    if cc_panel and cc_panel.shell:
        cc_panel.shell.refresh_view()
    return True


def handle_cc_recovery_prompt(cc_panel, action_id: str, text: str) -> bool:
    if action_id == "cc_rec_out_dir":
        clean = str(text or "").strip()
        if clean:
            STATE.set("system", "rec_out_dir", clean)
        if cc_panel and cc_panel.shell:
            cc_panel.shell.refresh_view()
        return True
    return False
