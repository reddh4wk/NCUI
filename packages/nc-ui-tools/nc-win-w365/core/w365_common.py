#!/usr/bin/env python3
"""Shared stdlib-only Windows 365 schema, auth-store, topology and VT helpers (`core/w365_common.py`)."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
from typing import Any

CONFIG_HOME = Path(os.environ.get("XDG_CONFIG_HOME", "").strip() or (Path.home() / ".config")).expanduser()
DATA_HOME = Path(os.environ.get("XDG_DATA_HOME", "").strip() or (Path.home() / ".local/share")).expanduser()
RUNTIME_HOME = Path(os.environ.get("XDG_RUNTIME_DIR", "").strip() or f"/tmp/w365-{os.getuid()}").expanduser()

NCUI_CONFIG_FILE = CONFIG_HOME / "ncui" / "w365.json"
DATA_DIR = DATA_HOME / "w365"
TOKEN_FILE = DATA_DIR / "tokens.json"
WEBKIT_DIR = DATA_DIR / "webkit"
SSO_COOKIES_FILE = DATA_DIR / "sso_cookies.json"
RUNTIME_AUTH_DIR = RUNTIME_HOME / "w365-auth"
NLA_META_FILE = DATA_DIR / "nla_meta.json"
PENDING_NLA_FILE = RUNTIME_AUTH_DIR / ".pending_nla"
NLA_KEYRING_SERVICE = "ncui-w365"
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

_AUTH_STORES = ("until_expired", "boot", "every_connect")
_WINSIZE_RE = re.compile(r"\s*\d{3,5}[xX]\d{3,5}\s*")


def config_file_path() -> Path:
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    return (Path(xdg).expanduser() / "ncui" / "w365.json") if xdg else NCUI_CONFIG_FILE


def default_w365_config() -> dict[str, Any]:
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


def load_w365_config(path: Path | None = None) -> dict[str, Any]:
    cfg = default_w365_config()
    target = path or config_file_path()
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            for k in cfg:
                if k in raw:
                    cfg[k] = raw[k]
    except (OSError, ValueError):
        pass
    if cfg.get("auth_persistence") == "12h":
        cfg["auth_persistence"] = "24h"
    for key, allowed, default in (
        ("layout_mode", ("map", "tiled"), "map"),
        ("teams_mode", TEAMS_MODES, "audio"),
        ("bg_profile", BG_PROFILES, "auto"),
        ("codec", CODEC_MODES, "avc420"),
        ("scale", SCALE_MODES, 100),
        ("sec_mode", SEC_MODES, "auto"),
        ("auth_persistence", AUTH_PERSISTENCE_MODES, "until_expired"),
        ("glow_style", GLOW_STYLES, "smart"),
    ):
        if cfg.get(key) not in allowed:
            cfg[key] = default
    if not _WINSIZE_RE.fullmatch(str(cfg.get("window_size") or "")):
        cfg["window_size"] = "2540x1390"
    if not isinstance(cfg.get("outputs"), dict):
        cfg["outputs"] = {}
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


def resolve_auth_paths(mode: str = "until_expired") -> tuple[Path, Path, Path]:
    """Return `(token_file, webkit_dir, cookie_file)` for the configured persistence policy."""
    if mode == "boot":
        base = RUNTIME_AUTH_DIR
        return base / "tokens.json", base / "webkit", base / "sso_cookies.json"
    if mode == "every_connect":
        base = RUNTIME_AUTH_DIR / "ephemeral"
        return base / "tokens.json", base / "webkit", base / "sso_cookies.json"
    return TOKEN_FILE, WEBKIT_DIR, SSO_COOKIES_FILE


def clear_auth_store(mode: str = "until_expired") -> None:
    tok_f, wk_d, ck_f = resolve_auth_paths(mode)
    tok_f.unlink(missing_ok=True)
    ck_f.unlink(missing_ok=True)
    if wk_d.exists():
        shutil.rmtree(wk_d, ignore_errors=True)
    if mode == "every_connect":
        PENDING_NLA_FILE.unlink(missing_ok=True)


def clear_all_auth_stores() -> None:
    for m in _AUTH_STORES:
        clear_auth_store(m)
    clear_nla_passwords()


def _current_boot_id() -> str:
    try:
        return Path("/proc/sys/kernel/random/boot_id").read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _nla_account_key(account: str) -> str:
    return (account or "").strip().lower() or "default"


def nla_keyring_available() -> bool:
    """Return True when `secret-tool` is installed and FreeDesktop Secret Service responds."""
    if not shutil.which("secret-tool"):
        return False
    try:
        res = subprocess.run(
            ["secret-tool", "lookup", "service", NLA_KEYRING_SERVICE, "scope", "probe"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            timeout=2.0,
            check=False,
        )
        # rc 0 = found, rc 1 = unlocked keyring responded "not found"; stderr error = daemon unavailable
        return res.returncode in (0, 1) and not (res.stderr or "").strip()
    except (OSError, subprocess.TimeoutExpired):
        return False


def _read_nla_meta() -> dict[str, Any]:
    try:
        raw = json.loads(NLA_META_FILE.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_nla_meta(data: dict[str, Any]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(DATA_DIR, 0o700)
    fd = os.open(NLA_META_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh)


def load_nla_password(account: str, mode: str = "until_expired") -> str | None:
    """Load cached NLA password from FreeDesktop Secret Service respecting `auth_persistence`."""
    if mode == "every_connect" or not shutil.which("secret-tool"):
        return None
    acct = _nla_account_key(account)
    if mode == "24h":
        meta = _read_nla_meta()
        ts = int(meta.get("nla_ts") or 0) if meta.get("account") == acct else 0
        if ts <= 0 or (time.time() - ts) >= AUTH_24H_SECONDS:
            clear_nla_passwords(acct)
            return None
    args = ["secret-tool", "lookup", "service", NLA_KEYRING_SERVICE, "account", acct, "scope", "nla"]
    if mode == "boot":
        bid = _current_boot_id()
        if not bid:
            return None
        args += ["boot_id", bid]
    try:
        res = subprocess.run(
            args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=3.0,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if res.returncode != 0:
        return None
    pw = res.stdout.rstrip("\r\n")
    return pw if pw else None


def save_nla_password(account: str, password: str, mode: str = "until_expired") -> bool:
    """Store NLA password in encrypted Secret Service keyring (never plaintext on disk)."""
    if mode == "every_connect" or not password or not shutil.which("secret-tool"):
        return False
    acct = _nla_account_key(account)
    # Remove any prior entry under different policy/boot_id for this account.
    clear_nla_passwords(acct, clear_pending=False)
    label = f"NC-UI Windows 365 ({account or acct})"
    args = [
        "secret-tool",
        "store",
        f"--label={label}",
        "service",
        NLA_KEYRING_SERVICE,
        "account",
        acct,
        "scope",
        "nla",
        "policy",
        mode,
    ]
    if mode == "boot":
        bid = _current_boot_id()
        if not bid:
            return False
        args += ["boot_id", bid]
    try:
        res = subprocess.run(
            args,
            input=password,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=4.0,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    if res.returncode != 0:
        return False
    if mode == "24h":
        try:
            _write_nla_meta({"account": acct, "nla_ts": int(time.time())})
        except OSError:
            pass
    else:
        NLA_META_FILE.unlink(missing_ok=True)
    return True


def clear_nla_passwords(account: str = "", clear_pending: bool = True) -> None:
    """Purge cached NLA password(s) from Secret Service and optional ephemeral handoff."""
    if clear_pending:
        PENDING_NLA_FILE.unlink(missing_ok=True)
    if not account:
        NLA_META_FILE.unlink(missing_ok=True)
    elif _read_nla_meta().get("account") == _nla_account_key(account):
        NLA_META_FILE.unlink(missing_ok=True)
    if not shutil.which("secret-tool"):
        return
    args = ["secret-tool", "clear", "service", NLA_KEYRING_SERVICE, "scope", "nla"]
    if account:
        args += ["account", _nla_account_key(account)]
    try:
        subprocess.run(
            args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=3.0,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        pass


def write_pending_nla(account: str, password: str, save: bool, mode: str) -> None:
    """Write a short-lived 0600 tmpfs handoff for TTY1 -> TTY2 launch (deleted on read)."""
    RUNTIME_AUTH_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(RUNTIME_AUTH_DIR, 0o700)
    payload = {
        "account": _nla_account_key(account),
        "password": password,
        "save": bool(save),
        "mode": mode,
        "ts": int(time.time()),
    }
    fd = os.open(PENDING_NLA_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(payload, fh)


def consume_pending_nla(account: str, max_age_s: float = 60.0) -> tuple[str | None, bool]:
    """Read and immediately delete the one-shot TTY handoff password."""
    if not PENDING_NLA_FILE.is_file():
        return None, False
    try:
        raw = json.loads(PENDING_NLA_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = None
    finally:
        PENDING_NLA_FILE.unlink(missing_ok=True)
    if not isinstance(raw, dict):
        return None, False
    ts = int(raw.get("ts") or 0)
    if ts <= 0 or (time.time() - ts) > max_age_s:
        return None, False
    if account and raw.get("account") and raw.get("account") != _nla_account_key(account):
        return None, False
    pw = str(raw.get("password") or "")
    return (pw if pw else None), bool(raw.get("save", False))


def is_auth_expired(mode: str, saved: dict, token_file: Path, cookie_file: Path | None = None) -> bool:
    if mode != "24h":
        return False
    auth_ts = int(saved.get("auth_ts") or 0) if isinstance(saved, dict) else 0
    if auth_ts <= 0:
        for cand in (token_file, cookie_file):
            if cand is not None and cand.is_file():
                try:
                    auth_ts = int(cand.stat().st_mtime)
                    break
                except OSError:
                    pass
    return auth_ts > 0 and (time.time() - auth_ts) >= AUTH_24H_SECONDS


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
    return f"{out_name}{tags[min(2, max(0, slice_idx))]}"


def resolve_topology(cfg: dict[str, Any], outputs_data: dict[str, dict]) -> dict[str, Any]:
    """Resolve enabled physical outputs, ultrawide virtual slices, primary anchor, and env string."""
    valid: list[dict[str, Any]] = []
    out_cfg = cfg.get("outputs") if isinstance(cfg.get("outputs"), dict) else {}
    for name, info in (outputs_data or {}).items():
        log_d = (info or {}).get("logical") if isinstance(info, dict) else None
        if not isinstance(log_d, dict):
            continue
        w, h = int(log_d.get("width") or 0), int(log_d.get("height") or 0)
        if w <= 0 or h <= 0:
            continue
        oc = out_cfg.get(name) if isinstance(out_cfg.get(name), dict) else {}
        widths = slice_widths(w, int(oc.get("split") or 1))
        valid.append(
            {
                "name": name,
                "x": int(log_d.get("x") or 0),
                "y": int(log_d.get("y") or 0),
                "w": w,
                "h": h,
                "enabled": bool(oc.get("enabled", True)),
                "widths": widths,
                "split": len(widths),
            }
        )

    if not valid:
        return {
            "outputs": [],
            "slices": {},
            "primary": "",
            "primary_label": "",
            "topology_env": "",
            "virtual_monitors": [],
            "physical_count": 0,
            "virtual_count": 0,
            "phys_count": 0,
            "virt_count": 0,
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
        cslice = int(parts[1]) if len(parts) > 1 and parts[1].strip().isdigit() else 0
        m = next((o for o in enabled_list if o["name"] == cname), None)
        if m is not None and 0 <= cslice < m["split"]:
            prim_name, prim_slice = cname, cslice

    prim_obj = next(o for o in enabled_list if o["name"] == prim_name)
    anchor_x = prim_obj["x"] + sum(prim_obj["widths"][:prim_slice])
    anchor_y = prim_obj["y"]

    slices: dict[str, dict[str, Any]] = {}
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
            slices[sid] = {
                "id": sid,
                "label": slice_label(o["name"], o["split"], si),
                "output": o["name"],
                "slice": si,
                "split": o["split"],
                "enabled": True,
                "primary": (o["name"] == prim_name and si == prim_slice),
                "lx": o["x"] + off_x,
                "ly": o["y"],
                "lw": sw,
                "lh": o["h"],
                "rx": (o["x"] + off_x) - anchor_x,
                "ry": o["y"] - anchor_y,
            }
            off_x += sw

    phys_order = [prim_obj] + [o for o in enabled_list if o["name"] != prim_name]
    topo_parts = [f"{o['name']}:{o['split']}:{prim_slice if o['name'] == prim_name else -1}" for o in phys_order]
    virts = [
        {
            "id": sl["id"],
            "label": sl["label"],
            "output": sl["output"],
            "slice": sl["slice"],
            "x": sl["rx"],
            "y": sl["ry"],
            "w": sl["lw"],
            "h": sl["lh"],
            "primary": sl["primary"],
        }
        for o in phys_order
        for si in range(o["split"])
        for sl in (slices[f"{o['name']}:{si}"],)
    ]

    min_x = min(v["x"] for v in virts)
    min_y = min(v["y"] for v in virts)
    max_x = max(v["x"] + v["w"] for v in virts)
    max_y = max(v["y"] + v["h"] for v in virts)
    n_phys, n_virt = len(phys_order), len(virts)
    return {
        "outputs": valid,
        "slices": slices,
        "primary": f"{prim_name}:{prim_slice}",
        "primary_label": slice_label(prim_name, prim_obj["split"], prim_slice),
        "topology_env": ";".join(topo_parts),
        "virtual_monitors": virts,
        "physical_count": n_phys,
        "virtual_count": n_virt,
        "phys_count": n_phys,
        "virt_count": n_virt,
        "span_w": max_x - min_x,
        "span_h": max_y - min_y,
    }


def find_active_w365_pids() -> list[int]:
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
        if not raw:
            continue
        parts = [p for p in raw.decode("utf-8", errors="replace").split("\x00") if p]
        exe = Path(parts[0]).name if parts else ""
        if exe.startswith(("sdl-freerdp", "xfreerdp", "wlfreerdp")) and any(
            "w365/rdp/" in a or "cpc-" in a for a in parts[1:]
        ):
            pids.append(pid)
    return sorted(pids)


def detect_tty_context() -> dict[str, Any]:
    """Return active VT layout and `nc-w365-tty.service` state without elevated privileges."""
    used: dict[int, str] = {}
    ncui_tty = 0
    vtnr = str(os.environ.get("XDG_VTNR") or "").strip()
    if vtnr.isdigit() and 1 <= int(vtnr) <= 8:
        ncui_tty = int(vtnr)
    cur_user = os.environ.get("USER", "")
    try:
        res = subprocess.run(
            ["loginctl", "list-sessions", "--no-legend", "--no-pager"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=1.5,
            check=False,
        )
        if res.returncode == 0 and res.stdout:
            for ln in res.stdout.splitlines():
                parts = ln.split()
                if len(parts) < 3:
                    continue
                usr = parts[2]
                tty_n = next((int(tok[3:]) for tok in parts[3:] if tok.startswith("tty") and tok[3:].isdigit()), 0)
                if tty_n:
                    used[tty_n] = usr
                    if ncui_tty == 0 and usr == cur_user and "seat0" in parts[3:]:
                        ncui_tty = tty_n
    except (OSError, subprocess.TimeoutExpired):
        pass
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
            ust = subprocess.run(
                ["systemctl", "is-active", "nc-w365-tty.service"],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=1.2,
                check=False,
            )
            unit_active = (ust.stdout or "").strip() in ("active", "activating")
            if unit_active:
                active_tty = int(st_data.get("tty") or 0)
                tty_owner = str(st_data.get("user") or "")
    except Exception:
        pass
    return {
        "ncui_tty": ncui_tty,
        "used_ttys": used,
        "active_tty": active_tty,
        "tty_owner": tty_owner,
        "unit_active": unit_active,
    }
