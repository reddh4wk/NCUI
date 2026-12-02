#!/usr/bin/env python3
"""NC-UI Windows Tools Engine — Windows 365 Cloud PC, Topology Map & Dedicated TTY (`panels/cc_engine_windows.py`)."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import tempfile
import time
from typing import Any

from core import probe
from core.i18n import t
from core.paths import find_bin, find_libexec_helper
from core.privileges import (
    SBIN_DST_DIR,
    get_privileged_action,
    request_privilege_modal,
)
from core.resilience import exec_priv_helper
from core.state import STATE
from ui.canvas import Canvas
from ui.kit import (
    get_semantic_palette,
    hex_to_rgba_f as _hex_rgba,
    rounded_rect_path as _rounded_rect_path,
    set_feedback,
    stroke_styled_frame as _stroke_styled_frame,
)

_XDG_CONFIG = Path(os.environ.get("XDG_CONFIG_HOME", "").strip() or "~/.config").expanduser()
_XDG_DATA = Path(os.environ.get("XDG_DATA_HOME", "").strip() or "~/.local/share").expanduser()
_XDG_RUNTIME = Path(os.environ.get("XDG_RUNTIME_DIR", "").strip() or f"/tmp/w365-{os.getuid()}").expanduser()
CONFIG_FILE = _XDG_CONFIG / "ncui" / "w365.json"
TOKEN_FILE = _XDG_DATA / "w365" / "tokens.json"
SSO_COOKIES_FILE = _XDG_DATA / "w365" / "sso_cookies.json"
SESSION_RDP_FILE = _XDG_DATA / "w365" / "rdp" / "session.rdp"
WEBKIT_DIR = _XDG_DATA / "w365" / "webkit"
RUNTIME_AUTH_DIR = _XDG_RUNTIME / "w365-auth"
TEAMS_PLUGIN_SO = Path("/usr/lib/freerdp3/libteams-redir-client.so")
TTY_STATE_FILE = Path("/run/nc-w365-tty.json")

WINDOW_PRESETS = ("1920x1080", "2540x1390", "3440x1400")
TEAMS_MODES = ("audio", "av", "off")
BG_PROFILES = ("auto", "quality", "fast")
CODEC_MODES = ("avc420", "avc444")
SCALE_MODES = (100, 125, 150, 200)
SEC_MODES = ("auto", "aad", "nla")
AUTH_PERSISTENCE_MODES = ("until_expired", "24h", "boot", "every_connect")
AUTH_24H_SECONDS = 24 * 3600
GLOW_STYLES = ("smart", "off")
TTY_RANGE = (1, 2, 3, 4, 5, 6)

RVM_RESNET50_URL = "https://github.com/PeterL1n/RobustVideoMatting/releases/download/v1.0.0/rvm_resnet50_fp32.onnx"
_CUDA_EP_SO = Path("/usr/lib/libonnxruntime_providers_cuda.so")
_SYS_MODEL_DIR = Path("/usr/share/ncui/w365")
_USER_MODEL_DIR = _XDG_DATA / "w365" / "models"

_OUTPUTS_CACHE: tuple[float, dict[str, dict]] = (0.0, {})


def default_cfg() -> dict[str, Any]:
    return {
        "layout_mode": "map",
        "window_size": "2540x1390",
        "primary": "",
        "outputs": {},
        "teams_mode": "audio",
        "bg_profile": "auto",
        "codec": "avc420",
        "scale": 100,
        "mic": False,
        "share_downloads": True,
        "share_dir": "",
        "sec_mode": "auto",
        "auth_persistence": "until_expired",
        "target": "",
        "tenant": "organizations",
        "tty_enabled": False,
        "tty_num": 0,
        "glow_style": "smart",
    }


def _config_path() -> Path:
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    if xdg:
        return Path(xdg).expanduser() / "ncui" / "w365.json"
    return CONFIG_FILE


def load_cfg() -> dict[str, Any]:
    cfg = default_cfg()
    try:
        raw = json.loads(_config_path().read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            for k in cfg:
                if k in raw:
                    cfg[k] = raw[k]
    except Exception:
        pass
    if cfg["layout_mode"] not in ("map", "tiled"):
        cfg["layout_mode"] = "map"
    if not re.fullmatch(r"\s*\d{3,5}[xX]\d{3,5}\s*", str(cfg.get("window_size") or "")):
        cfg["window_size"] = "2540x1390"
    if cfg["teams_mode"] not in TEAMS_MODES:
        cfg["teams_mode"] = "audio"
    if cfg["bg_profile"] not in BG_PROFILES:
        cfg["bg_profile"] = "auto"
    if cfg["codec"] not in CODEC_MODES:
        cfg["codec"] = "avc420"
    if cfg["scale"] not in SCALE_MODES:
        cfg["scale"] = 100
    if cfg["sec_mode"] not in SEC_MODES:
        cfg["sec_mode"] = "auto"
    if cfg["auth_persistence"] == "12h":
        cfg["auth_persistence"] = "24h"
    if cfg["auth_persistence"] not in AUTH_PERSISTENCE_MODES:
        cfg["auth_persistence"] = "until_expired"
    if not isinstance(cfg["outputs"], dict):
        cfg["outputs"] = {}
    if cfg["glow_style"] not in GLOW_STYLES:
        cfg["glow_style"] = "smart"
    try:
        tn = int(cfg.get("tty_num") or 0)
    except (TypeError, ValueError):
        tn = 0
    cfg["tty_num"] = tn if tn in TTY_RANGE else 0
    cfg["tty_enabled"] = bool(cfg.get("tty_enabled", False))
    cfg["share_dir"] = str(cfg.get("share_dir") or "").strip()
    cfg["target"] = str(cfg.get("target") or "").strip()
    cfg["tenant"] = str(cfg.get("tenant") or "organizations").strip() or "organizations"
    return cfg


def save_cfg(cfg: dict[str, Any]) -> None:
    target = _config_path()
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    merged = default_cfg()
    merged.update(cfg)
    payload = json.dumps(merged, indent=2) + "\n"
    fd, tmp_path = tempfile.mkstemp(prefix=".w365-", dir=target.parent)
    try:
        os.chmod(tmp_path, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
        os.replace(tmp_path, target)
    except Exception:
        Path(tmp_path).unlink(missing_ok=True)
        raise


def _has_model_file(name: str) -> bool:
    xdg = os.environ.get("XDG_DATA_HOME", "").strip()
    user_dir = (Path(xdg).expanduser() / "w365" / "models") if xdg else _USER_MODEL_DIR
    return (user_dir / name).is_file() or (_SYS_MODEL_DIR / name).is_file()


def detect_bg_capabilities() -> dict[str, Any]:
    has_plugin = TEAMS_PLUGIN_SO.is_file()
    has_cuda_ort = _CUDA_EP_SO.is_file()
    has_gpu_hw = Path("/dev/nvidia0").exists() or Path("/sys/module/nvidia").is_dir()
    has_resnet50 = _has_model_file("rvm_resnet50_fp32.onnx")
    cpu_cores = os.cpu_count() or 1
    can_choose = has_plugin and (has_cuda_ort or has_gpu_hw or has_resnet50 or cpu_cores >= 8)
    return {
        "has_plugin": has_plugin,
        "has_cuda_ort": has_cuda_ort,
        "has_gpu_hw": has_gpu_hw,
        "has_resnet50": has_resnet50,
        "cpu_cores": cpu_cores,
        "can_choose": can_choose,
    }


def effective_bg_profile(cfg: dict[str, Any], caps: dict[str, Any]) -> str:
    raw = str(cfg.get("bg_profile") or "auto")
    if raw in ("quality", "fast"):
        return raw
    return "quality" if caps.get("has_cuda_ort") else "fast"


def bg_status_hint(eff: str, caps: dict[str, Any]) -> str:
    if eff == "fast":
        return t("cc_w365.bg_hint_cpu_fast")
    if caps.get("has_cuda_ort"):
        return t("cc_w365.bg_hint_cuda_r50" if caps.get("has_resnet50") else "cc_w365.bg_hint_cuda_mb")
    if caps.get("has_resnet50"):
        return t("cc_w365.bg_hint_cpu_r50_cuda" if caps.get("has_gpu_hw") else "cc_w365.bg_hint_cpu_r50")
    return t("cc_w365.bg_hint_cpu_hq_cuda" if caps.get("has_gpu_hw") else "cc_w365.bg_hint_cpu_hq")


def download_resnet50_model() -> bool:
    xdg = os.environ.get("XDG_DATA_HOME", "").strip()
    dst_dir = (Path(xdg).expanduser() / "w365" / "models") if xdg else _USER_MODEL_DIR
    dst_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    dst = dst_dir / "rvm_resnet50_fp32.onnx"
    tmp = dst_dir / "rvm_resnet50_fp32.onnx.tmp"
    ok, _, _ = probe.run_cmd_full(["curl", "-fsSL", "--max-time", "120", "-o", str(tmp), RVM_RESNET50_URL], timeout=125.0)
    if ok and tmp.is_file() and tmp.stat().st_size > 80_000_000:
        os.chmod(tmp, 0o600)
        os.replace(tmp, dst)
        return True
    tmp.unlink(missing_ok=True)
    return False


def slice_widths(width: int, split: int) -> list[int]:
    if width < 600 or split <= 1:
        return [width]
    if split >= 3 and (width // 4) >= 200:
        wing = (width // 4) & ~1
        return [wing, width - (2 * wing), wing]
    left = (width // 2) & ~1
    return [left, width - left]


def slice_label(out_name: str, split: int, slice_idx: int) -> str:
    if split <= 1:
        return out_name
    if split == 2:
        return f"{out_name}{'L' if slice_idx == 0 else 'R'}"
    tags = ("L", "C", "R")
    return f"{out_name}{tags[slice_idx] if 0 <= slice_idx < 3 else slice_idx}"


def get_niri_outputs(force: bool = False) -> dict[str, dict]:
    global _OUTPUTS_CACHE
    now = time.monotonic()
    if not force and (now - _OUTPUTS_CACHE[0]) < 1.5 and _OUTPUTS_CACHE[1]:
        return _OUTPUTS_CACHE[1]
    try:
        from panels.cc_engine_display import get_niri_outputs_data

        data = {k: v for k, v in (get_niri_outputs_data() or {}).items() if isinstance(v, dict) and v.get("logical")}
    except Exception:
        data = {}
    _OUTPUTS_CACHE = (now, data)
    return data


def _auth_store_paths(mode: str) -> tuple[Path, Path, Path]:
    if mode == "boot":
        base = RUNTIME_AUTH_DIR
        return base / "tokens.json", base / "webkit", base / "sso_cookies.json"
    if mode == "every_connect":
        base = RUNTIME_AUTH_DIR / "ephemeral"
        return base / "tokens.json", base / "webkit", base / "sso_cookies.json"
    return TOKEN_FILE, WEBKIT_DIR, SSO_COOKIES_FILE


def _clear_auth_mode(mode: str) -> None:
    tok_f, wk_d, ck_f = _auth_store_paths(mode)
    tok_f.unlink(missing_ok=True)
    ck_f.unlink(missing_ok=True)
    if wk_d.exists():
        shutil.rmtree(wk_d, ignore_errors=True)


def _clear_disk_auth() -> None:
    _clear_auth_mode("until_expired")


def _clear_all_auth() -> None:
    for m in ("until_expired", "boot", "every_connect"):
        _clear_auth_mode(m)


def read_session_info(cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    cfg = cfg if cfg is not None else load_cfg()
    mode = str(cfg.get("auth_persistence") or "until_expired")
    tok_f, _, ck_f = _auth_store_paths(mode)
    upn = ""
    has_token = False
    try:
        tok = json.loads(tok_f.read_text(encoding="utf-8"))
        expired = False
        if mode == "24h":
            auth_ts = int(tok.get("auth_ts") or 0)
            if auth_ts <= 0 and tok_f.is_file():
                auth_ts = int(tok_f.stat().st_mtime)
            expired = auth_ts > 0 and (time.time() - auth_ts) >= AUTH_24H_SECONDS
        if not expired:
            upn = str(tok.get("upn") or "").strip()
            has_token = bool(tok.get("refresh_token"))
    except Exception:
        pass

    has_auth_data = False
    for m in ("until_expired", "boot", "every_connect"):
        tf, wd, cf = _auth_store_paths(m)
        if tf.exists() or cf.exists() or wd.exists():
            has_auth_data = True
            break

    host = ""
    try:
        raw = SESSION_RDP_FILE.read_bytes()
        text = raw.decode("utf-16" if b"\x00" in raw[:64] else "utf-8-sig", errors="replace")
        fallback_host = ""
        for ln in text.splitlines():
            low = ln.lower()
            if low.startswith("remotedesktopname:"):
                val = ln.split(":", 2)[-1].strip()
                host = val.split()[-1] if "vcpu/" in val.lower() else val
                break
            if low.startswith("full address:"):
                addr = ln.split(":", 2)[-1].strip().split(".", 1)[0]
                if not addr.lower().startswith(("rdgateway", "afdfp")):
                    fallback_host = addr
        if not host:
            host = fallback_host
    except Exception:
        pass

    return {"upn": upn, "has_token": has_token, "has_auth_data": has_auth_data, "host": host}


def find_active_pids() -> list[int]:
    pids: list[int] = []
    my_pid = os.getpid()
    for ent in Path("/proc").iterdir():
        if not ent.name.isdigit():
            continue
        pid = int(ent.name)
        if pid == my_pid:
            continue
        try:
            raw = (ent / "cmdline").read_bytes()
        except OSError:
            continue
        parts = [p for p in raw.decode("utf-8", errors="replace").split("\x00") if p]
        exe = Path(parts[0]).name if parts else ""
        if exe.startswith(("sdl-freerdp", "xfreerdp", "wlfreerdp")) and any(
            "w365/rdp/" in a or "cpc-" in a for a in parts[1:]
        ):
            pids.append(pid)
    return sorted(pids)


def _tty_helper_exists() -> bool:
    return bool(find_libexec_helper("nc-w365-tty") or os.path.isfile(os.path.join(SBIN_DST_DIR, "nc-w365-tty")))


def detect_tty_state(cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """Inspect active VTs via loginctl/sysfs without elevated privileges and resolve target TTY."""
    cfg = cfg if cfg is not None else load_cfg()
    used_ttys: dict[int, str] = {}
    ncui_tty = 0
    vtnr = str(os.environ.get("XDG_VTNR") or "").strip()
    if vtnr.isdigit() and 1 <= int(vtnr) <= 8:
        ncui_tty = int(vtnr)

    cur_user = os.environ.get("USER", "")
    ok_l, out_l, _ = probe.run_cmd_full(["loginctl", "list-sessions", "--no-legend", "--no-pager"], timeout=1.5)
    if ok_l and out_l:
        for ln in out_l.splitlines():
            parts = ln.split()
            if len(parts) < 3:
                continue
            usr = parts[2]
            tty_n = 0
            for tok in parts[3:]:
                if tok.startswith("tty") and tok[3:].isdigit():
                    tty_n = int(tok[3:])
                    break
            if tty_n:
                used_ttys[tty_n] = usr
                if ncui_tty == 0 and usr == cur_user and "seat0" in parts[3:]:
                    ncui_tty = tty_n

    if ncui_tty == 0:
        try:
            act = Path("/sys/class/tty/tty0/active").read_text(encoding="utf-8").strip()
            if act.startswith("tty") and act[3:].isdigit():
                ncui_tty = int(act[3:])
        except OSError:
            pass
    if ncui_tty == 0:
        ncui_tty = 1

    active_tty = 0
    tty_owner = ""
    unit_active = False
    try:
        st_data = json.loads(TTY_STATE_FILE.read_text(encoding="utf-8"))
        if isinstance(st_data, dict):
            ok_u, out_u, _ = probe.run_cmd_full(["systemctl", "is-active", "nc-w365-tty.service"], timeout=1.2)
            unit_active = ok_u and (out_u or "").strip() in ("active", "activating")
            if unit_active:
                active_tty = int(st_data.get("tty") or 0)
                tty_owner = str(st_data.get("user") or "")
    except Exception:
        pass

    order = [n for n in range(ncui_tty + 1, 7)] + [n for n in range(1, ncui_tty)]
    default_free_tty = next((n for n in order if n not in used_ttys or n == active_tty), 0)

    req_tty = int(cfg.get("tty_num") or 0)
    if req_tty in TTY_RANGE and req_tty != ncui_tty and (req_tty not in used_ttys or req_tty == active_tty):
        effective_tty = req_tty
    else:
        effective_tty = default_free_tty

    priv = get_privileged_action("w365_tty")
    priv_ok = bool(priv and priv.check_installed())
    return {
        "ncui_tty": ncui_tty,
        "used_ttys": used_ttys,
        "active_tty": active_tty,
        "tty_owner": tty_owner,
        "unit_active": unit_active,
        "default_free_tty": default_free_tty,
        "effective_tty": effective_tty,
        "helper_available": _tty_helper_exists(),
        "priv_ok": priv_ok,
    }


def resolve_topo(cfg: dict[str, Any], outputs_data: dict[str, dict]) -> dict[str, Any]:
    valid: list[dict[str, Any]] = []
    out_cfg = cfg.get("outputs") if isinstance(cfg.get("outputs"), dict) else {}
    for name, info in (outputs_data or {}).items():
        log_d = (info or {}).get("logical") or {}
        w, h = int(log_d.get("width") or 0), int(log_d.get("height") or 0)
        if w <= 0 or h <= 0:
            continue
        x, y = int(log_d.get("x") or 0), int(log_d.get("y") or 0)
        oc = out_cfg.get(name) if isinstance(out_cfg.get(name), dict) else {}
        enabled = bool(oc.get("enabled", True))
        req_sp = int(oc.get("split") or 1)
        widths = slice_widths(w, req_sp)
        valid.append({"name": name, "x": x, "y": y, "w": w, "h": h, "enabled": enabled, "widths": widths, "split": len(widths)})

    if not valid:
        return {
            "outputs": [],
            "slices": {},
            "primary": "",
            "primary_label": "",
            "virt_count": 0,
            "phys_count": 0,
            "span_w": 0,
            "span_h": 0,
        }

    valid.sort(key=lambda o: (o["y"], o["x"], o["name"]))
    enabled_list = [o for o in valid if o["enabled"]]
    if not enabled_list:
        largest = max(valid, key=lambda o: o["w"] * o["h"])
        largest["enabled"] = True
        enabled_list = [largest]

    largest_en = max(enabled_list, key=lambda o: o["w"] * o["h"])
    raw_prim = str(cfg.get("primary") or "").strip()
    prim_name, prim_slice = largest_en["name"], 0
    if raw_prim:
        parts = raw_prim.split(":", 1)
        cname = parts[0].strip()
        cslice = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
        m = next((o for o in enabled_list if o["name"] == cname), None)
        if m is not None and 0 <= cslice < m["split"]:
            prim_name, prim_slice = cname, cslice

    prim_obj = next(o for o in enabled_list if o["name"] == prim_name)
    anchor_x = prim_obj["x"] + sum(prim_obj["widths"][:prim_slice])
    anchor_y = prim_obj["y"]

    slices: dict[str, dict[str, Any]] = {}
    virt_list: list[dict[str, Any]] = []
    for o in valid:
        if not o["enabled"]:
            sid = f"{o['name']}:0"
            slices[sid] = {
                "id": sid,
                "label": o["name"],
                "output": o["name"],
                "slice": 0,
                "split": 1,
                "enabled": False,
                "primary": False,
                "lx": o["x"],
                "ly": o["y"],
                "lw": o["w"],
                "lh": o["h"],
                "rx": 0,
                "ry": 0,
            }
            continue
        off_x = 0
        for si, sw in enumerate(o["widths"]):
            sid = f"{o['name']}:{si}"
            is_p = (o["name"] == prim_name and si == prim_slice)
            entry = {
                "id": sid,
                "label": slice_label(o["name"], o["split"], si),
                "output": o["name"],
                "slice": si,
                "split": o["split"],
                "enabled": True,
                "primary": is_p,
                "lx": o["x"] + off_x,
                "ly": o["y"],
                "lw": sw,
                "lh": o["h"],
                "rx": (o["x"] + off_x) - anchor_x,
                "ry": o["y"] - anchor_y,
            }
            slices[sid] = entry
            virt_list.append(entry)
            off_x += sw

    min_x = min(v["rx"] for v in virt_list)
    min_y = min(v["ry"] for v in virt_list)
    max_x = max(v["rx"] + v["lw"] for v in virt_list)
    max_y = max(v["ry"] + v["lh"] for v in virt_list)
    return {
        "outputs": valid,
        "slices": slices,
        "primary": f"{prim_name}:{prim_slice}",
        "primary_label": slice_label(prim_name, prim_obj["split"], prim_slice),
        "virt_count": len(virt_list),
        "phys_count": len(enabled_list),
        "span_w": max_x - min_x,
        "span_h": max_y - min_y,
    }


def find_w365_bin() -> str | None:
    found = find_bin("w365")
    if found:
        return found
    local_w = Path.home() / ".local/bin/w365"
    if local_w.is_file() and os.access(local_w, os.X_OK):
        return str(local_w)
    repo_w = Path(__file__).resolve().parents[1] / "bin" / "w365"
    return str(repo_w) if repo_w.is_file() else None


def spawn_w365(subcmd: list[str]) -> bool:
    bin_path = find_w365_bin()
    if not bin_path:
        return False
    cmd = [bin_path, *subcmd] if os.access(bin_path, os.X_OK) else ["python3", bin_path, *subcmd]
    subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    return True


class _W365TopologyMapMixin:
    def __init__(
        self,
        outputs_data: dict[str, dict],
        topo: dict[str, Any],
        selected_id: str,
        *,
        on_select,
        on_primary,
        on_toggle_enabled,
        map_width: int = 480,
        inset_x: int = 12,
        padding: int = 14,
        fixed_height: int = 212,
        font_px: float = 11.0,
    ) -> None:
        super().__init__()
        self.outputs_data = outputs_data
        self.topo = topo
        self.selected_id = selected_id
        self.on_select = on_select
        self.on_primary = on_primary
        self.on_toggle_enabled = on_toggle_enabled
        self.map_width = max(200, int(map_width))
        self.inset_x = max(0, int(inset_x))
        self.padding = max(8, int(padding))
        self.map_h = max(140, int(fixed_height))
        self.font_px = max(8.5, float(font_px))
        self.footer_h = max(24, int(round(self.font_px * 2.15)))
        self._hovered_id: str | None = None
        self._slice_rects: dict[str, tuple[float, float, float, float]] = {}
        self._out_rects: dict[str, tuple[float, float, float, float]] = {}
        self._recompute(self.map_width)

        from gi.repository import Gdk

        self.set_hexpand(True)
        self.set_size_request(-1, self.map_h)
        self.add_events(
            Gdk.EventMask.BUTTON_PRESS_MASK
            | Gdk.EventMask.POINTER_MOTION_MASK
            | Gdk.EventMask.LEAVE_NOTIFY_MASK
        )
        self.connect("size-allocate", self._on_size_alloc)
        self.connect("draw", self._on_draw)
        self.connect("button-press-event", self._on_press)
        self.connect("motion-notify-event", self._on_motion)
        self.connect("leave-notify-event", self._on_leave)

    def _recompute(self, target_w: int) -> None:
        self._slice_rects = {}
        self._out_rects = {}
        outs = self.topo.get("outputs") or []
        if not outs:
            return
        min_x = min(o["x"] for o in outs)
        min_y = min(o["y"] for o in outs)
        max_x = max(o["x"] + o["w"] for o in outs)
        max_y = max(o["y"] + o["h"] for o in outs)
        span_w = max(1, max_x - min_x)
        span_h = max(1, max_y - min_y)

        inner_w = max(100, target_w - (2 * self.inset_x))
        canvas_h = max(80, self.map_h - self.footer_h)
        usable_w = max(60, inner_w - (self.padding * 2))
        usable_h = max(48, canvas_h - (self.padding * 2))
        scale = min(usable_w / float(span_w), usable_h / float(span_h)) * 0.92

        used_w = span_w * scale
        used_h = span_h * scale
        off_x = self.inset_x + (inner_w - used_w) / 2.0
        off_y = (canvas_h - used_h) / 2.0

        for o in outs:
            ox = off_x + (o["x"] - min_x) * scale
            oy = off_y + (o["y"] - min_y) * scale
            ow = max(24.0, o["w"] * scale)
            oh = max(24.0, o["h"] * scale)
            self._out_rects[o["name"]] = (ox, oy, ow, oh)
            if not o["enabled"]:
                self._slice_rects[f"{o['name']}:0"] = (ox, oy, ow, oh)
            else:
                sx = ox
                for si, sw in enumerate(o["widths"]):
                    pw = ow * (float(sw) / float(o["w"]))
                    self._slice_rects[f"{o['name']}:{si}"] = (sx, oy, pw, oh)
                    sx += pw

    def _on_size_alloc(self, _widget, alloc) -> None:
        if alloc.width > 120 and alloc.width != self.map_width:
            self.map_width = int(alloc.width)
            self._recompute(self.map_width)
            self.queue_draw()

    def _hit_test(self, px: float, py: float) -> str | None:
        for sid, (sx, sy, sw, sh) in self._slice_rects.items():
            if sx <= px <= sx + sw and sy <= py <= sy + sh:
                return sid
        return None

    def _set_cursor(self, name: str | None) -> None:
        try:
            win = self.get_window()
            if win is None:
                return
            from gi.repository import Gdk

            win.set_cursor(Gdk.Cursor.new_from_name(win.get_display(), name) if name else None)
        except Exception:
            pass

    def _on_motion(self, _widget, event) -> bool:
        hit = self._hit_test(event.x, event.y)
        if hit != self._hovered_id:
            self._hovered_id = hit
            self._set_cursor("pointer" if hit else None)
            self.queue_draw()
        return False

    def _on_leave(self, _widget, _event) -> bool:
        if self._hovered_id is not None:
            self._hovered_id = None
            self._set_cursor(None)
            self.queue_draw()
        return False

    def _on_press(self, _widget, event) -> bool:
        from gi.repository import Gdk

        hit = self._hit_test(event.x, event.y)
        if not hit:
            return False
        if event.button == 3:
            self.on_toggle_enabled(hit.split(":", 1)[0])
            return True
        if event.button == 1:
            if event.type == Gdk.EventType._2BUTTON_PRESS:
                self.on_primary(hit)
            else:
                self.on_select(hit)
            return True
        return False

    def _on_draw(self, _widget, cr) -> bool:
        from core.config import THEME
        from gi.repository import Pango, PangoCairo

        alloc = self.get_allocation()
        w = int(alloc.width) if alloc.width > 120 else self.map_width
        if w != self.map_width:
            self.map_width = w
            self._recompute(self.map_width)
        h = max(self.map_h, int(alloc.height))
        bx = float(self.inset_x)
        bw = max(80.0, float(w - 2 * self.inset_x))
        bh = float(h)
        canvas_h = float(h - self.footer_h)
        pal = get_semantic_palette()

        _rounded_rect_path(cr, bx + 0.5, 0.5, bw - 1.0, bh - 1.0, 6.0)
        cr.set_source_rgba(*_hex_rgba(pal["structure_bg"], 0.65))
        cr.fill()
        cr.set_source_rgba(*_hex_rgba(pal["structure"], 0.85))
        cr.set_line_width(1.0)
        _stroke_styled_frame(cr, bx + 0.5, 0.5, bw - 1.0, bh - 1.0, 6.0)

        cr.save()
        _rounded_rect_path(cr, bx + 1.0, 1.0, bw - 2.0, bh - 2.0, 5.5)
        cr.clip()

        font_family = str((THEME.get("typography") or {}).get("font_family", "monospace") or "monospace")
        base_pt = float((THEME.get("typography") or {}).get("font_size", 11) or 11)
        title_sz = int(round(base_pt * 0.94 * Pango.SCALE))
        sub_sz = int(round(base_pt * 0.80 * Pango.SCALE))
        coord_sz = int(round(base_pt * 0.72 * Pango.SCALE))

        slices = self.topo.get("slices") or {}
        for o in self.topo.get("outputs") or []:
            oname = o["name"]
            ox, oy, ow, oh = self._out_rects[oname]
            if not o["enabled"]:
                sid = f"{oname}:0"
                is_sel = sid == self.selected_id
                is_hov = sid == self._hovered_id
                _rounded_rect_path(cr, ox + 0.5, oy + 0.5, ow - 1.0, oh - 1.0, 5.0)
                cr.set_source_rgba(16 / 255.0, 19 / 255.0, 27 / 255.0, 0.62)
                cr.fill()
                cr.save()
                cr.set_source_rgba(*_hex_rgba(pal["intent"] if is_sel else (pal["focus"] if is_hov else pal["structure"]), 0.72))
                cr.set_line_width(1.4 if is_sel else 1.0)
                cr.set_dash([5.0, 4.0])
                _rounded_rect_path(cr, ox + 0.5, oy + 0.5, ow - 1.0, oh - 1.0, 5.0)
                cr.stroke()
                cr.restore()
                self._draw_slice_labels(cr, font_family, title_sz, sub_sz, coord_sz, pal, ox, oy, ow, oh, slices[sid], is_sel, False)
                continue

            cr.save()
            _rounded_rect_path(cr, ox + 1.0, oy + 1.0, ow - 2.0, oh - 2.0, 4.5)
            cr.clip()
            sp = o["split"]
            for si in range(sp):
                sid = f"{oname}:{si}"
                sx, sy, sw, sh = self._slice_rects[sid]
                sl = slices[sid]
                is_sel = sid == self.selected_id
                is_hov = sid == self._hovered_id
                if is_sel:
                    cr.set_source_rgba(*_hex_rgba(pal["intent_bg"], 0.86))
                elif is_hov:
                    cr.set_source_rgba(*_hex_rgba(pal["structure_bg"], 0.94))
                else:
                    cr.set_source_rgba(16 / 255.0, 19 / 255.0, 27 / 255.0, 0.88)
                cr.rectangle(sx, sy, sw, sh)
                cr.fill()

                if is_sel:
                    cr.set_source_rgba(*_hex_rgba(pal["intent"], 0.95))
                    cr.rectangle(sx + 0.5, sy + 1.0, sw - 1.0, 2.2)
                    cr.fill()

                if si > 0:
                    cr.save()
                    cr.set_source_rgba(*_hex_rgba(pal["focus"], 0.72))
                    cr.set_line_width(1.2)
                    cr.set_dash([4.0, 3.5])
                    cr.move_to(round(sx) + 0.5, sy + 3.0)
                    cr.line_to(round(sx) + 0.5, sy + sh - 3.0)
                    cr.stroke()
                    cr.restore()

                self._draw_slice_labels(cr, font_family, title_sz, sub_sz, coord_sz, pal, sx, sy, sw, sh, sl, is_sel, is_hov)
            cr.restore()

            has_sel = any(f"{oname}:{si}" == self.selected_id for si in range(sp))
            has_prim = any(slices[f"{oname}:{si}"]["primary"] for si in range(sp))
            brd_col = pal["intent"] if has_sel else (pal["vitality"] if has_prim else pal["structure"])
            cr.set_source_rgba(*_hex_rgba(brd_col, 0.95 if has_sel else 0.88))
            cr.set_line_width(1.5 if has_sel else 1.15)
            cr.new_path()
            _stroke_styled_frame(cr, ox + 0.5, oy + 0.5, ow - 1.0, oh - 1.0, 5.0)

        fy = canvas_h
        fh = bh - canvas_h
        cr.set_source_rgba(12 / 255.0, 15 / 255.0, 22 / 255.0, 0.58)
        cr.rectangle(bx + 1.0, fy, bw - 2.0, fh)
        cr.fill()
        cr.set_source_rgba(*_hex_rgba(pal["structure"], 0.72))
        cr.set_line_width(1.0)
        cr.move_to(bx + 1.0, fy + 0.5)
        cr.line_to(bx + bw - 1.0, fy + 0.5)
        cr.stroke()

        fdesc = Pango.FontDescription()
        fdesc.set_family(font_family)
        fdesc.set_size(sub_sz)

        right_txt = t(
            "cc_w365.map_footer",
            prim=self.topo.get("primary_label") or "-",
            n=self.topo.get("virt_count", 0),
            w=self.topo.get("span_w", 0),
            h=self.topo.get("span_h", 0),
        )
        fl_r = PangoCairo.create_layout(cr)
        fl_r.set_font_description(fdesc)
        fl_r.set_text(right_txt, -1)
        _, rr_ext = fl_r.get_pixel_extents()

        fpad = max(10.0, round(self.font_px * 0.85))
        fl_l = PangoCairo.create_layout(cr)
        fl_l.set_font_description(fdesc)
        fl_l.set_ellipsize(Pango.EllipsizeMode.END)
        fl_l.set_width(int(max(40.0, bw - (fpad * 3.0) - rr_ext.width) * Pango.SCALE))
        fl_l.set_text(t("cc_w365.map_hint"), -1)
        _, rl_ext = fl_l.get_pixel_extents()

        fty = fy + max(2.0, (fh - max(rl_ext.height, rr_ext.height)) / 2.0)
        cr.set_source_rgba(*_hex_rgba(pal["schema"], 0.88))
        cr.move_to(bx + fpad, fty)
        PangoCairo.show_layout(cr, fl_l)
        cr.set_source_rgba(*_hex_rgba(pal["focus_val"], 0.92))
        cr.move_to(bx + bw - fpad - rr_ext.width, fty)
        PangoCairo.show_layout(cr, fl_r)

        cr.restore()
        return False

    def _draw_slice_labels(
        self,
        cr,
        font_family: str,
        title_sz: int,
        sub_sz: int,
        coord_sz: int,
        pal: dict[str, str],
        sx: float,
        sy: float,
        sw: float,
        sh: float,
        sl: dict[str, Any],
        is_sel: bool,
        is_hov: bool,
    ) -> None:
        from gi.repository import Pango, PangoCairo

        pad_x = 3.5 if sw < 85 else max(5.0, round(self.font_px * 0.55))
        enabled = bool(sl["enabled"])
        is_prim = bool(sl["primary"])

        if enabled and is_prim and sw >= 54:
            star_dot_r = 2.6
            cr.set_source_rgba(*_hex_rgba(pal["vitality"], 0.98))
            cr.arc(sx + sw - pad_x - star_dot_r, sy + max(9.0, pad_x + 3.0), star_dot_r, 0.0, 6.28318530718)
            cr.fill()
            if sw >= 74:
                p_lay = PangoCairo.create_layout(cr)
                p_desc = Pango.FontDescription()
                p_desc.set_family(font_family)
                p_desc.set_weight(Pango.Weight.BOLD)
                p_desc.set_size(sub_sz)
                p_lay.set_font_description(p_desc)
                p_lay.set_text("★", -1)
                _, pe = p_lay.get_pixel_extents()
                cr.move_to(sx + sw - pad_x - star_dot_r * 2.5 - pe.width - 2.0, sy + pad_x - 2.0)
                PangoCairo.show_layout(cr, p_lay)

        l1_txt = f"▸ {sl['label']}" if is_sel else sl["label"]
        l2_txt = f"{sl['lw']}x{sl['lh']}" if enabled else t("cc_w365.badge_excluded")
        l3_txt = f"({sl['rx']},{sl['ry']})" if sw < 115 else f"({sl['rx']}, {sl['ry']})"

        t_col = pal["inactive"] if not enabled else (pal["intent"] if is_sel else (pal["focus"] if is_hov else pal["focus_val"]))
        s_col = pal["schema"] if enabled else pal["inactive"]
        c_col = pal["vitality"] if is_prim else pal["schema"]

        def _mk_lay(txt: str, sz: int, bold: bool = False):
            lay = PangoCairo.create_layout(cr)
            lay.set_ellipsize(Pango.EllipsizeMode.END)
            lay.set_width(int(max(18.0, sw - pad_x * 2.0) * Pango.SCALE))
            d = Pango.FontDescription()
            d.set_family(font_family)
            if bold:
                d.set_weight(Pango.Weight.BOLD)
            d.set_size(sz)
            lay.set_font_description(d)
            lay.set_text(txt, -1)
            _, ext = lay.get_pixel_extents()
            return lay, ext.height

        l1, h1 = _mk_lay(l1_txt, sub_sz if sw < 92 else title_sz, bold=True)
        l2, h2 = _mk_lay(l2_txt, coord_sz if sw < 92 else sub_sz)
        show_l3 = enabled and sw >= 86 and sh >= 56
        l3, h3 = _mk_lay(l3_txt, coord_sz) if show_l3 else (None, 0)

        total_h = h1 + 2.0 + h2 + ((2.0 + h3) if l3 is not None else 0.0)
        ty = sy + max(4.0, (sh - total_h) / 2.0)
        tx = sx + pad_x

        cr.set_source_rgba(*_hex_rgba(t_col, 1.0))
        cr.move_to(tx, ty)
        PangoCairo.show_layout(cr, l1)

        cr.set_source_rgba(*_hex_rgba(s_col, 0.90))
        cr.move_to(tx, ty + h1 + 2.0)
        PangoCairo.show_layout(cr, l2)

        if l3 is not None:
            cr.set_source_rgba(*_hex_rgba(c_col, 0.88 if is_prim else 0.72))
            cr.move_to(tx, ty + h1 + 2.0 + h2 + 2.0)
            PangoCairo.show_layout(cr, l3)


_TOPOLOGY_MAP_CLS = None


def make_topology_map(*args, **kwargs):
    global _TOPOLOGY_MAP_CLS
    if _TOPOLOGY_MAP_CLS is None:
        import gi

        gi.require_version("Gtk", "3.0")
        from gi.repository import Gtk

        class _W365TopologyMap(_W365TopologyMapMixin, Gtk.DrawingArea):
            pass

        _TOPOLOGY_MAP_CLS = _W365TopologyMap
    return _TOPOLOGY_MAP_CLS(*args, **kwargs)


def set_primary_slice(sid: str, notify=None) -> None:
    cfg = load_cfg()
    topo = resolve_topo(cfg, get_niri_outputs())
    sl = topo["slices"].get(sid)
    if not sl or not sl["enabled"]:
        return
    cfg["primary"] = sid
    save_cfg(cfg)
    STATE.set("windows", "selected_slice", sid)
    if notify:
        notify(True, t("cc_w365.fb_prim_set", lbl=sl["label"]))


def toggle_output_enabled(out_name: str, force_val: bool | None = None, notify=None) -> None:
    cfg = load_cfg()
    topo = resolve_topo(cfg, get_niri_outputs())
    oc = dict(cfg["outputs"].get(out_name) or {})
    cur = bool(oc.get("enabled", True))
    new_val = (not cur) if force_val is None else bool(force_val)
    if not new_val and not any(o["enabled"] and o["name"] != out_name for o in topo["outputs"]):
        if notify:
            notify(False, t("cc_w365.fb_last_out"))
        return
    oc["enabled"] = new_val
    cfg["outputs"][out_name] = oc
    save_cfg(cfg)
    STATE.set("windows", "selected_slice", f"{out_name}:0")


def apply_w365_action(act: str, cc_panel=None, notify_cb=None) -> bool:
    """Handle `w365:*` / `cc_w365:*` link actions shared between Control Center and bar popup."""
    def _notify(ok: bool, msg: str) -> None:
        set_feedback("w365", ok, msg)
        if notify_cb:
            notify_cb(ok, msg)

    cfg = load_cfg()
    tty_st = detect_tty_state(cfg)

    if act in ("connect", "reconnect"):
        if cfg["layout_mode"] == "map" and cfg["tty_enabled"] and not tty_st["priv_ok"]:
            if cc_panel is not None:
                request_privilege_modal(cc_panel, "w365_tty")
                return True
            _notify(False, t("cc_w365.fb_tty_auth_needed"))
            return True
        if act == "reconnect":
            for pid in find_active_pids():
                try:
                    os.kill(pid, signal.SIGTERM)
                except OSError:
                    pass
        if spawn_w365(["connect"]):
            if cfg["layout_mode"] == "map" and cfg["tty_enabled"] and tty_st["effective_tty"]:
                mode_lbl = t("cc_w365.mode_tty", n=tty_st["effective_tty"])
            else:
                mode_lbl = t("cc_w365.mode_map") if cfg["layout_mode"] == "map" else t("cc_w365.mode_tiled")
            msg = t("cc_w365.fb_reconnecting") if act == "reconnect" else t("cc_w365.fb_launching", mode=mode_lbl)
            _notify(True, msg)
        else:
            _notify(False, t("cc_w365.fb_no_bin"))
        return True

    if act == "disconnect":
        for pid in find_active_pids():
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass
        if tty_st["active_tty"]:
            opened, rc, out = exec_priv_helper(cc_panel, "nc-w365-tty", "w365_tty", ["stop"], timeout=8.0)
            if opened:
                return True
            if rc != 0 and out:
                _notify(False, out)
                return True
        _notify(False, t("cc_w365.fb_disconnected"))
        return True

    if act == "switch_tty":
        tgt = int(tty_st["active_tty"] or tty_st["effective_tty"] or 0)
        if not tgt:
            return False
        opened, rc, out = exec_priv_helper(cc_panel, "nc-w365-tty", "w365_tty", ["switch-stdin"], stdin_data=json.dumps({"tty": tgt}), timeout=5.0)
        if opened:
            return True
        _notify(rc == 0, t("cc_w365.fb_switched_tty", n=tgt) if rc == 0 else (out or t("cc_w365.fb_tty_auth_needed")))
        return True

    if act == "auth_tty":
        if cc_panel is not None:
            request_privilege_modal(cc_panel, "w365_tty")
            return True
        return False

    if act == "teams":
        if spawn_w365(["teams"]):
            _notify(True, t("cc_w365.fb_teams"))
        else:
            _notify(False, t("cc_w365.fb_no_bin"))
        return True

    if act == "logout":
        _clear_all_auth()
        _notify(False, t("cc_w365.fb_logout"))
        return True

    if act == "copy_bridge":
        cmd = r'powershell -ExecutionPolicy Bypass -File "\\tsclient\bridge\setup-teams-bridge.ps1"'
        if shutil.which("wl-copy"):
            subprocess.run(["wl-copy", "--type", "text/plain"], input=cmd, text=True, check=False)
            _notify(True, t("cc_w365.fb_bridge_copied"))
            return True
        return False

    if act.startswith("sel:"):
        STATE.set("windows", "selected_slice", act.split(":", 1)[1])
        return True

    if act.startswith("primary:"):
        set_primary_slice(act.split(":", 1)[1], notify=_notify)
        return True

    if act.startswith("out_en:"):
        _, out_name, flag = act.split(":", 2)
        toggle_output_enabled(out_name, force_val=(flag == "1"), notify=_notify)
        return True

    if act.startswith("split:"):
        _, out_name, raw_sp = act.split(":", 2)
        sp = max(1, min(3, int(raw_sp)))
        oc = dict(cfg["outputs"].get(out_name) or {})
        oc["enabled"] = True
        oc["split"] = sp
        cfg["outputs"][out_name] = oc
        save_cfg(cfg)
        STATE.set("windows", "selected_slice", f"{out_name}:0")
        return True

    if act.startswith("mode:"):
        val = act.split(":", 1)[1]
        if val in ("map", "tiled"):
            cfg["layout_mode"] = val
            save_cfg(cfg)
            return True
        return False

    if act.startswith("tty_en:"):
        cfg["tty_enabled"] = act.split(":", 1)[1] == "1"
        if cfg["tty_enabled"] and (cfg["tty_num"] == tty_st["ncui_tty"] or cfg["tty_num"] == 0):
            cfg["tty_num"] = tty_st["default_free_tty"]
        save_cfg(cfg)
        return True

    if act.startswith("tty_num:"):
        try:
            n = int(act.split(":", 1)[1])
        except ValueError:
            return False
        if n not in TTY_RANGE or n == tty_st["ncui_tty"]:
            _notify(False, t("cc_w365.fb_tty_reserved", n=n))
            return True
        if n in tty_st["used_ttys"] and n != tty_st["active_tty"]:
            _notify(False, t("cc_w365.fb_tty_busy", n=n, user=tty_st["used_ttys"][n]))
            return True
        cfg["tty_num"] = n
        cfg["tty_enabled"] = True
        save_cfg(cfg)
        return True

    if act.startswith("winsize:"):
        val = act.split(":", 1)[1]
        if re.fullmatch(r"\d{3,5}[xX]\d{3,5}", val):
            cfg["window_size"] = val.lower()
            save_cfg(cfg)
            return True
        return False

    if act.startswith("teams_mode:"):
        val = act.split(":", 1)[1]
        if val in TEAMS_MODES:
            cfg["teams_mode"] = val
            save_cfg(cfg)
            return True
        return False

    if act.startswith("bg_profile:"):
        val = act.split(":", 1)[1]
        if val in BG_PROFILES:
            cfg["bg_profile"] = val
            save_cfg(cfg)
            return True
        return False

    if act == "bg_dl_resnet50":
        import threading

        def _worker() -> None:
            ok = download_resnet50_model()
            msg = t("cc_w365.fb_bg_r50_ok") if ok else t("cc_w365.fb_bg_r50_fail")
            def _done() -> bool:
                _notify(ok, msg)
                if cc_panel and cc_panel.shell:
                    cc_panel.shell.refresh_view()
                return False
            try:
                from gi.repository import GLib
                GLib.idle_add(_done)
            except Exception:
                _done()

        threading.Thread(target=_worker, name="w365-dl-r50", daemon=True).start()
        return True

    if act.startswith("codec:"):
        val = act.split(":", 1)[1]
        if val in CODEC_MODES:
            cfg["codec"] = val
            save_cfg(cfg)
            return True
        return False

    if act.startswith("scale:"):
        try:
            val = int(act.split(":", 1)[1])
        except ValueError:
            return False
        if val in SCALE_MODES:
            cfg["scale"] = val
            save_cfg(cfg)
            return True
        return False

    if act.startswith("sec:"):
        val = act.split(":", 1)[1]
        if val in SEC_MODES:
            cfg["sec_mode"] = val
            save_cfg(cfg)
            return True
        return False

    if act.startswith("auth_persist:"):
        val = act.split(":", 1)[1]
        if val in AUTH_PERSISTENCE_MODES:
            cfg["auth_persistence"] = val
            save_cfg(cfg)
            if val in ("boot", "every_connect"):
                _clear_disk_auth()
            if val == "every_connect":
                _clear_auth_mode("every_connect")
            return True
        return False

    if act.startswith("mic:"):
        cfg["mic"] = act.split(":", 1)[1] == "1"
        save_cfg(cfg)
        return True

    if act.startswith("share:"):
        cfg["share_downloads"] = act.split(":", 1)[1] == "1"
        save_cfg(cfg)
        return True

    if act == "target_clear":
        cfg["target"] = ""
        save_cfg(cfg)
        return True

    if act == "share_dir_reset":
        cfg["share_dir"] = ""
        save_cfg(cfg)
        return True

    return False


def handle_cc_windows_link(cc_panel, uri: str) -> bool:
    if not isinstance(uri, str) or not uri.startswith("cc_w365:"):
        return False
    act = uri[len("cc_w365:"):]
    cfg = load_cfg()

    if act == "winsize_prompt" and cc_panel:
        cc_panel.request_prompt("cc_w365_winsize", t("cc_w365.prompt_winsize"), cfg["window_size"], title=t("cc_w365.prompt_winsize_title"), required=True)
        return True
    if act == "share_dir_prompt" and cc_panel:
        cur_dir = cfg["share_dir"] or str(Path.home() / "Downloads")
        cc_panel.request_prompt("cc_w365_sharedir", t("cc_w365.prompt_sharedir"), cur_dir, title=t("cc_w365.prompt_sharedir_title"), completion="dir")
        return True
    if act == "target_prompt" and cc_panel:
        cc_panel.request_prompt("cc_w365_target", t("cc_w365.prompt_target"), cfg["target"], title=t("cc_w365.prompt_target_title"))
        return True
    if act == "tenant_prompt" and cc_panel:
        cc_panel.request_prompt("cc_w365_tenant", t("cc_w365.prompt_tenant"), cfg["tenant"], title=t("cc_w365.prompt_tenant_title"), required=True)
        return True

    handled = apply_w365_action(act, cc_panel=cc_panel)
    if handled and cc_panel and cc_panel.shell:
        cc_panel.shell.refresh_view()
    return handled


def handle_cc_windows_prompt(cc_panel, action_id: str, text: str) -> bool:
    if not str(action_id or "").startswith("cc_w365_"):
        return False
    val = str(text or "").strip()
    cfg = load_cfg()
    if action_id == "cc_w365_winsize":
        m = re.fullmatch(r"(\d{3,5})\s*[xX]\s*(\d{3,5})", val)
        if not m:
            set_feedback("w365", False, t("cc_w365.fb_bad_winsize"))
        else:
            w = max(800, min(7680, int(m.group(1))))
            h = max(600, min(4320, int(m.group(2))))
            cfg["window_size"] = f"{w}x{h}"
            save_cfg(cfg)
            set_feedback("w365", True, t("cc_w365.fb_saved"))
    elif action_id == "cc_w365_sharedir":
        cfg["share_dir"] = os.path.expanduser(val) if val else ""
        cfg["share_downloads"] = True
        save_cfg(cfg)
        set_feedback("w365", True, t("cc_w365.fb_saved"))
    elif action_id == "cc_w365_target":
        cfg["target"] = val
        save_cfg(cfg)
        set_feedback("w365", True, t("cc_w365.fb_saved"))
    elif action_id == "cc_w365_tenant":
        if not re.fullmatch(r"[A-Za-z0-9._-]+", val):
            set_feedback("w365", False, t("cc_w365.fb_bad_tenant"))
        else:
            cfg["tenant"] = val
            save_cfg(cfg)
            set_feedback("w365", True, t("cc_w365.fb_saved"))
    else:
        return False
    if cc_panel and cc_panel.shell:
        cc_panel.shell.refresh_view()
    return True
