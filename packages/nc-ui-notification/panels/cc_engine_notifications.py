#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""NC-UI Notifications Engine (`panels/cc_engine_notifications.py`)."""

import datetime
import glob
import json
import math
import os
import re
import shlex
import shutil
import socket
import struct
import sys
import time
import wave
from core import probe
from core.config import (
    _xdg_base,
    get_cache_dir,
    get_config_dir,
    get_sys_notif_opacity,
    reload_active_bar,
    set_sys_notif_opacity_pct,
)
from core.i18n import t
from core.paths import atomic_write_text, find_bin
from core.state import STATE

_COMMON_APPS = ["discord", "slack", "firefox", "thunderbird", "spotify", "chromium", "steam"]
_POPUP_POSITIONS = ("top-left", "top-center", "top-right", "bottom-left", "bottom-center", "bottom-right")
_POPUP_EFFECTS = ("slide", "fade", "slide_fade", "none")
_SOUND_PRESETS = ("chime", "ping", "pulse", "bell", "custom")
_SOUND_EXTS = (".wav", ".ogg", ".oga", ".flac", ".mp3")
_GLOW_MODES = ("glow", "static")


def format_glow_sec(val: float) -> str:
    r = round(float(val), 1)
    return f"{int(r)}s" if r.is_integer() else f"{r:.1f}s"


def _parse_glow_sec(raw: str, lo: float, hi: float, allow_zero: bool = False) -> float | None:
    s = str(raw or "").strip().lower().rstrip("s").strip().replace(",", ".")
    if not s:
        return None
    try:
        v = float(s)
    except ValueError:
        return None
    if not math.isfinite(v):
        return None
    if allow_zero and v == 0.0:
        return 0.0
    if lo <= v <= hi:
        return round(v, 1)
    return None
_SWAYNC_MUTE_KEYS = (
    ("ncui-mute-low", "Low"),
    ("ncui-mute-normal", "Normal"),
    ("ncui-mute-critical", "Critical"),
)


def _swaync_config_path() -> str:
    return os.path.join(_xdg_base("XDG_CONFIG_HOME", "~/.config"), "swaync", "config.json")


def is_swaync_native_suppressed() -> bool:
    cfg_p = _swaync_config_path()
    if not os.path.isfile(cfg_p):
        return False
    try:
        data = json.load(open(cfg_p, "r", encoding="utf-8"))
        vis = data.get("notification-visibility") if isinstance(data, dict) else None
        if not isinstance(vis, dict):
            return False
        for key, _urg in _SWAYNC_MUTE_KEYS:
            entry = vis.get(key)
            if not isinstance(entry, dict) or entry.get("state") != "muted":
                return False
        scripts = data.get("scripts") if isinstance(data, dict) else None
        rec = scripts.get("nc-recorder") if isinstance(scripts, dict) else None
        return isinstance(rec, dict) and "nc-record-notification" in str(rec.get("exec") or "")
    except Exception:
        return False


def sync_swaync_config(suppress_native: bool = True) -> tuple[bool, str]:
    """Ensure SwayNC routes events to nc-record-notification without drawing native banners."""
    cfg_p = _swaync_config_path()
    data: dict = {}
    if os.path.isfile(cfg_p):
        try:
            loaded = json.load(open(cfg_p, "r", encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except Exception as e:
            return False, f"invalid swaync config: {e}"

    rec_bin = find_bin("nc-record-notification") or "/usr/bin/nc-record-notification"
    scripts = dict(data.get("scripts") or {}) if isinstance(data.get("scripts"), dict) else {}
    scripts["nc-recorder"] = {"exec": rec_bin, "app-name": ".*", "run-on": "receive"}
    data["scripts"] = scripts

    old_vis = dict(data.get("notification-visibility") or {}) if isinstance(data.get("notification-visibility"), dict) else {}
    mute_names = {k for k, _ in _SWAYNC_MUTE_KEYS}
    new_vis: dict = {}
    if suppress_native:
        for key, urg in _SWAYNC_MUTE_KEYS:
            new_vis[key] = {"state": "muted", "urgency": urg, "app-name": ".*"}
    for k, v in old_vis.items():
        if k not in mute_names:
            new_vis[k] = v
    if new_vis:
        data["notification-visibility"] = new_vis

    if not _atomic_write_text(cfg_p, json.dumps(data, indent=2, ensure_ascii=False) + "\n"):
        return False, t("cc_notifications.save_failed")

    if os.environ.get("DBUS_SESSION_BUS_ADDRESS") and probe.has_bin("swaync-client"):
        ok_live, _, _ = probe.run_cmd_full(["swaync-client", "-D"], timeout=0.6)
        if ok_live:
            ok_r, _, err_r = probe.run_cmd_full(["swaync-client", "-R"], timeout=1.5)
            if not ok_r:
                return False, err_r or "swaync-client -R failed"
    return True, ""


def _sounds_cache_dir() -> str:
    return os.path.join(get_cache_dir(), "sounds")


def _synth_samples(preset: str, sr: int = 44100) -> list[int]:
    """Synthesize clean click-free PCM16 notification tones using Python stdlib only."""
    # (start_s, dur_s, [(freq_hz, weight), ...], decay_rate)
    specs = {
        "chime": (
            0.32,
            [
                (0.00, 0.16, [(1046.50, 0.78), (2093.00, 0.22)], 18.0),
                (0.075, 0.24, [(1318.51, 0.80), (2637.02, 0.20)], 14.0),
            ],
        ),
        "ping": (
            0.25,
            [
                (0.00, 0.24, [(880.00, 0.76), (1760.00, 0.24)], 18.0),
            ],
        ),
        "pulse": (
            0.21,
            [
                (0.00, 0.068, [(1174.66, 0.86), (2349.32, 0.14)], 34.0),
                (0.095, 0.105, [(1567.98, 0.86), (3135.96, 0.14)], 26.0),
            ],
        ),
        "bell": (
            0.42,
            [
                (0.00, 0.41, [(783.99, 0.65), (1567.98, 0.24), (2349.32, 0.11)], 9.5),
            ],
        ),
    }
    total_s, notes = specs.get(preset, specs["chime"])
    n_total = int(sr * total_s)
    buf = [0.0] * n_total
    attack = 0.005
    for start_s, dur_s, partials, decay in notes:
        i0 = int(start_s * sr)
        i1 = min(n_total, int((start_s + dur_s) * sr))
        for i in range(i0, i1):
            lt = (i - i0) / sr
            env = math.exp(-decay * lt)
            if lt < attack:
                env *= 0.5 - 0.5 * math.cos(math.pi * lt / attack)
            tail = dur_s - lt
            if tail < 0.01:
                env *= max(0.0, tail / 0.01)
            val = sum(wt * math.sin(math.tau * freq * lt) for freq, wt in partials)
            buf[i] += val * env
    peak = max((abs(x) for x in buf), default=1.0) or 1.0
    scale = 23000.0 / max(1.0, peak)
    return [max(-32767, min(32767, int(x * scale))) for x in buf]


def _ensure_builtin_sound(preset: str) -> str:
    name = preset if preset in ("chime", "ping", "pulse", "bell") else "chime"
    sdir = _sounds_cache_dir()
    dst = os.path.join(sdir, f"ncui_{name}_v1.wav")
    if os.path.isfile(dst) and os.path.getsize(dst) > 44:
        return dst
    os.makedirs(sdir, exist_ok=True)
    tmp = f"{dst}.{os.getpid()}.tmp"
    samples = _synth_samples(name)
    try:
        with wave.open(tmp, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(44100)
            wf.writeframes(struct.pack(f"<{len(samples)}h", *samples))
        os.replace(tmp, dst)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        return ""
    return dst


def resolve_notification_sound(rules: dict, preset_override: str = "") -> tuple[str, bool]:
    preset = str(preset_override or rules.get("sound_preset") or "chime").strip().lower()
    if preset == "custom":
        raw = str(rules.get("sound_file") or "").strip()
        path = os.path.expanduser(raw) if raw else ""
        return path, bool(path and os.path.isfile(path))
    path = _ensure_builtin_sound(preset)
    return path, bool(path and os.path.isfile(path))


def play_notification_sound(rules: dict | None = None, force: bool = False, preset_override: str = "") -> tuple[bool, str]:
    """Play the configured notification sound non-blocking via PipeWire (`pw-play`) or `paplay`."""
    r = rules if rules is not None else _load_rules(check_swaync=False)
    if not force:
        if not r.get("sound_enabled"):
            return False, ""
        if r.get("dnd") or is_in_quiet_hours(r):
            return False, ""
    vol_pct = max(0, min(100, int(r.get("sound_volume", 70))))
    if vol_pct <= 0:
        return False, t("cc_notifications.sound_muted_vol")
    path, ok_f = resolve_notification_sound(r, preset_override=preset_override)
    if not ok_f:
        return False, t("cc_notifications.sound_file_missing")
    if probe.has_bin("pw-play"):
        probe.spawn_bg(["pw-play", "--media-role=Notification", f"--volume={vol_pct / 100.0:.2f}", path])
        return True, ""
    if probe.has_bin("paplay"):
        pa_vol = int(round((vol_pct / 100.0) * 65536))
        probe.spawn_bg(["paplay", "--property=media.role=event", f"--volume={pa_vol}", path])
        return True, ""
    return False, t("cc_notifications.sound_player_missing")


def _rules_file() -> str:
    return os.path.join(get_config_dir(), "notifications_rules.json")


def _addons_conf() -> str:
    return os.path.join(get_config_dir(), "nc-addons.conf")


def _hist_file() -> str:
    return os.path.join(get_cache_dir(), "nc_notifications.json")


def _legacy_hist_file() -> str:
    return os.path.join(_xdg_base("XDG_CACHE_HOME", "~/.cache"), "nc_notifications.json")


def _resolve_notify_bin() -> str:
    b = find_bin("nc-notify")
    return b if (b and os.path.isfile(b)) else ""


def _resolve_popup_bin() -> str:
    b = find_bin("nc-notify-popup")
    if b and os.path.isfile(b):
        return b
    local = os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))), "bin", "nc-notify-popup")
    return local if os.path.isfile(local) else ""


def _fb(ok: bool, msg: str) -> None:
    from ui.kit import set_feedback
    set_feedback("notifications", ok, msg)


def get_delivery_status() -> dict:
    has_dbus = bool(os.environ.get("DBUS_SESSION_BUS_ADDRESS"))
    has_notify_send = probe.has_bin("notify-send")
    has_swaync = probe.has_bin("swaync-client")
    swaync_live = bool(has_dbus and has_swaync and probe.run_cmd_full(["swaync-client", "-D"], timeout=0.6)[0])
    return {
        "has_dbus": has_dbus,
        "has_notify_send": has_notify_send,
        "has_swaync": has_swaync,
        "swaync_live": swaync_live,
        "swaync_suppressed": is_swaync_native_suppressed(),
        "has_notify_bin": bool(_resolve_notify_bin()),
    }


def _atomic_write_text(path: str, text: str) -> bool:
    try:
        atomic_write_text(path, text)
        return True
    except Exception:
        return False


def _get_app_icon(app_name: str) -> str:
    low = (app_name or "").lower()
    if "telegram" in low:
        return "\ue217"
    if "firefox" in low:
        return "\uf269"
    if "brave" in low or "chrome" in low or "chromium" in low:
        return "\uf268"
    if "discord" in low:
        return "\uf392"
    if "spotify" in low:
        return "\uf1bc"
    if "slack" in low:
        return "\uf198"
    if "thunderbird" in low or "mail" in low:
        return "\uf0e0"
    if "screenshot" in low or "satty" in low:
        return "\uf030"
    if "ghostty" in low or "kitty" in low or "terminal" in low:
        return "\uf120"
    return "\uf0f3"


def get_popup_socket_path() -> str:
    rt = os.environ.get("XDG_RUNTIME_DIR", "").strip()
    base = rt if (rt and os.path.isdir(rt)) else "/tmp"
    return os.path.join(base, f"nc_notify_popup_{os.getuid()}.sock")


def _valid_quiet_window(val: str) -> bool:
    m = re.match(r"^\s*(\d{2}):(\d{2})-(\d{2}):(\d{2})\s*$", str(val or ""))
    if not m:
        return False
    sh, sm, eh, em = (int(x) for x in m.groups())
    return 0 <= sh <= 23 and 0 <= eh <= 23 and 0 <= sm <= 59 and 0 <= em <= 59


def is_in_quiet_hours(rules: dict, now: datetime.datetime = None) -> bool:
    """Return True if quiet hours are enabled and current local time falls inside quiet_window."""
    if not rules or not rules.get("quiet_enabled"):
        return False
    m = re.match(r"^\s*(\d{2}):(\d{2})-(\d{2}):(\d{2})\s*$", str(rules.get("quiet_window") or ""))
    if not m:
        return False
    sh, sm, eh, em = (int(x) for x in m.groups())
    if sh > 23 or eh > 23 or sm > 59 or em > 59:
        return False
    cur_dt = now or datetime.datetime.now()
    cur_m = cur_dt.hour * 60 + cur_dt.minute
    start_m = sh * 60 + sm
    end_m = eh * 60 + em
    if start_m == end_m:
        return True
    if start_m > end_m:
        return cur_m >= start_m or cur_m < end_m
    return start_m <= cur_m < end_m


def spawn_notification_popup(notif: dict, force: bool = False) -> bool:
    """Dispatch a notification popup to the live Layer-Shell host or spawn one detached."""
    payload = {
        "id": notif.get("id", int(time.time() * 1000)),
        "app": str(notif.get("app_name") or notif.get("app") or "NC-UI").strip() or "NC-UI",
        "title": str(notif.get("title") or notif.get("summary") or "").strip(),
        "body": str(notif.get("body") or "").strip(),
        "urgency": str(notif.get("urgency") or "normal").strip().lower(),
        "time": str(notif.get("time") or time.strftime("%H:%M")).strip(),
        "preview": bool(force),
        "opacity": get_sys_notif_opacity(),
    }
    raw = json.dumps(payload, ensure_ascii=False)
    sock_path = get_popup_socket_path()
    if os.path.exists(sock_path):
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.settimeout(0.25)
                s.connect(sock_path)
                s.sendall((raw + "\n").encode("utf-8"))
            return True
        except Exception:
            pass
    popup_bin = _resolve_popup_bin()
    if popup_bin:
        probe.spawn_bg([sys.executable, popup_bin, "--payload", raw])
        return True
    return False


def load_notifs() -> list[dict]:
    path = _hist_file()
    if not os.path.exists(path):
        leg = _legacy_hist_file()
        path = leg if os.path.exists(leg) else ""
    if not path:
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return [n for n in data if isinstance(n, dict)] if isinstance(data, list) else []
    except Exception:
        return []


def save_notifs(notifs: list[dict]) -> bool:
    return _atomic_write_text(_hist_file(), json.dumps(notifs, ensure_ascii=False))


def get_active_notifs() -> list[dict]:
    return [n for n in load_notifs() if not n.get("deleted")]


def clear_all_notifs() -> bool:
    notifs = load_notifs()
    for n in notifs:
        n["deleted"] = True
    return save_notifs(notifs)


def delete_notif(target_id: str) -> bool:
    notifs = load_notifs()
    tgt = str(target_id)
    for n in notifs:
        nid = n.get("id")
        if str(0 if nid is None else nid) == tgt:
            n["deleted"] = True
    return save_notifs(notifs)


def clear_app_notifs(app_name: str) -> bool:
    notifs = load_notifs()
    tgt = str(app_name or "").strip().lower()
    for n in notifs:
        a = str(n.get("app_name") or n.get("app") or "").strip().lower()
        if a == tgt:
            n["deleted"] = True
    return save_notifs(notifs)


def _load_rules(check_swaync: bool = True) -> dict:
    base = {
        "dnd": False,
        "quiet_enabled": False,
        "quiet_window": "23:00-07:00",
        "min_urgency": "low",
        "muted_apps": [],
        "clickable_apps": {},
        "group_by_app": False,
        "popup_enabled": True,
        "popup_timeout": 5,
        "popup_position": "top-right",
        "popup_effect": "slide",
        "sound_enabled": False,
        "sound_preset": "chime",
        "sound_file": "",
        "sound_volume": 70,
        "bar_glow_mode": "glow",
        "bar_glow_duration": 2.4,
        "bar_glow_interval": 0.0,
    }
    rpath = _rules_file()
    if os.path.exists(rpath):
        try:
            with open(rpath, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    base.update(data)
        except Exception:
            pass
    if not isinstance(base.get("muted_apps"), list):
        base["muted_apps"] = []
    if not isinstance(base.get("clickable_apps"), dict):
        base["clickable_apps"] = {}
    base["quiet_enabled"] = bool(base.get("quiet_enabled", False))
    if not isinstance(base.get("quiet_window"), str) or not base.get("quiet_window"):
        base["quiet_window"] = "23:00-07:00"
    base["popup_enabled"] = bool(base.get("popup_enabled", True))
    try:
        base["popup_timeout"] = max(0, min(120, int(base.get("popup_timeout", 5))))
    except Exception:
        base["popup_timeout"] = 5
    if base.get("popup_position") not in _POPUP_POSITIONS:
        base["popup_position"] = "top-right"
    if base.get("popup_effect") not in _POPUP_EFFECTS:
        base["popup_effect"] = "slide"
    base["sound_enabled"] = bool(base.get("sound_enabled", False))
    if str(base.get("sound_preset") or "").strip().lower() not in _SOUND_PRESETS:
        base["sound_preset"] = "chime"
    else:
        base["sound_preset"] = str(base["sound_preset"]).strip().lower()
    base["sound_file"] = str(base.get("sound_file") or "").strip()
    try:
        base["sound_volume"] = max(0, min(100, int(base.get("sound_volume", 70))))
    except Exception:
        base["sound_volume"] = 70
    gm = str(base.get("bar_glow_mode") or "glow").strip().lower()
    base["bar_glow_mode"] = gm if gm in _GLOW_MODES else "glow"
    try:
        gd = float(base.get("bar_glow_duration", 2.4))
        base["bar_glow_duration"] = round(max(0.4, min(30.0, gd)), 1) if math.isfinite(gd) else 2.4
    except Exception:
        base["bar_glow_duration"] = 2.4
    try:
        gi = float(base.get("bar_glow_interval", 0.0))
        base["bar_glow_interval"] = 0.0 if (not math.isfinite(gi) or gi <= 0.0) else round(max(0.4, min(300.0, gi)), 1)
    except Exception:
        base["bar_glow_interval"] = 0.0
    if check_swaync and os.environ.get("DBUS_SESSION_BUS_ADDRESS") and probe.has_bin("swaync-client"):
        ok, out, _ = probe.run_cmd_full(["swaync-client", "-D"], timeout=0.8)
        if ok and out.strip().lower() in ("true", "false"):
            base["dnd"] = (out.strip().lower() == "true")
    return base


def _save_rules(rules: dict) -> bool:
    return _atomic_write_text(_rules_file(), json.dumps(rules, indent=2, ensure_ascii=False))


def _get_max_notifications() -> int:
    apath = _addons_conf()
    if os.path.exists(apath):
        try:
            with open(apath, "r", encoding="utf-8", errors="ignore") as f:
                for ln in f:
                    m = re.match(r"^\s*max_notifications\s*=\s*(\d+)", ln)
                    if m:
                        return int(m.group(1))
        except Exception:
            pass
    return 50


def _set_max_notifications(val: int) -> bool:
    apath = _addons_conf()
    lines = []
    found = False
    if os.path.exists(apath):
        try:
            with open(apath, "r", encoding="utf-8", errors="ignore") as f:
                lines = f.read().splitlines()
        except Exception:
            lines = []
    out = []
    for ln in lines:
        if re.match(r"^\s*max_notifications\s*=", ln):
            out.append(f"max_notifications={val}")
            found = True
        else:
            out.append(ln)
    if not found:
        out.append(f"max_notifications={val}")
    return _atomic_write_text(apath, "\n".join(out).rstrip() + "\n")


def _collected_apps(rules: dict) -> list[str]:
    seen = list(dict.fromkeys(_COMMON_APPS + [str(a).strip().lower() for a in (rules.get("muted_apps") or []) if a is not None and str(a).strip()]))
    for n in load_notifs()[:40]:
        a = str(n.get("app_name") or n.get("app") or "").strip().lower()
        if a and a not in seen:
            seen.append(a)
    return seen[:14]


def get_archive_unique_apps(rules: dict = None) -> list[str]:
    """Extract ordered unique application names recorded in the notification archive."""
    rules = rules if rules is not None else _load_rules()
    active_ordered, deleted_ordered = [], []
    seen_active, seen_deleted = set(), set()
    for n in load_notifs():
        raw = str(n.get("app_name") or n.get("app") or "").strip()
        if not raw:
            continue
        low = raw.lower()
        if n.get("deleted"):
            if low not in seen_deleted:
                seen_deleted.add(low)
                deleted_ordered.append(raw)
        else:
            if low not in seen_active:
                seen_active.add(low)
                active_ordered.append(raw)
    ordered = list(active_ordered)
    seen_all = set(seen_active)
    for raw in deleted_ordered:
        if raw.lower() not in seen_all:
            seen_all.add(raw.lower())
            ordered.append(raw)
    for k, v in (rules.get("clickable_apps") or {}).items():
        disp = str((v or {}).get("app") or k).strip() if isinstance(v, dict) else str(k).strip()
        if disp and k.lower() not in seen_all:
            seen_all.add(k.lower())
            ordered.append(disp)
    return ordered


def _resolve_app_meta(app_name: str) -> dict:
    """Resolve launch command and matching identifiers from .desktop entries or PATH."""
    raw = str(app_name or "").strip()
    if not raw:
        return {"cmd": "", "tokens": set(), "low": "", "slug": "", "first": ""}
    low = raw.lower()
    slug = re.sub(r"[^a-z0-9]+", "", low)
    first_word = low.split()[0] if low.split() else low
    tokens = {tok for tok in (low, slug) if tok}
    if len(first_word) >= 3:
        tokens.add(first_word)

    data_home = _xdg_base("XDG_DATA_HOME", "~/.local/share")
    dirs = (
        os.path.join(data_home, "applications"),
        os.path.join(data_home, "flatpak", "exports", "share", "applications"),
        "/usr/local/share/applications",
        "/usr/share/applications",
        "/var/lib/flatpak/exports/share/applications",
    )
    best = None
    for d in dirs:
        if not os.path.isdir(d):
            continue
        for path in glob.glob(os.path.join(d, "*.desktop")):
            stem = os.path.basename(path)[:-8].lower()
            if "url-handler" in stem:
                continue
            try:
                with open(path, "r", encoding="utf-8", errors="ignore") as f:
                    txt = f.read()
            except Exception:
                continue
            m_entry = re.search(r"^\[Desktop Entry\]\s*$", txt, re.M)
            entry_txt = txt[m_entry.end():].split("\n[", 1)[0] if m_entry else txt.split("\n[", 1)[0]
            if re.search(r"^NoDisplay\s*=\s*true", entry_txt, re.M | re.I):
                continue
            m_name = re.search(r"^Name\s*=\s*(.+)$", entry_txt, re.M)
            m_exec = re.search(r"^Exec\s*=\s*(.+)$", entry_txt, re.M)
            if not m_exec:
                continue
            m_wm = re.search(r"^StartupWMClass\s*=\s*(.+)$", entry_txt, re.M)
            d_name = m_name.group(1).strip().lower() if m_name else ""
            d_slug = re.sub(r"[^a-z0-9]+", "", d_name)
            wm_class = m_wm.group(1).strip().lower() if m_wm else ""
            wm_slug = re.sub(r"[^a-z0-9]+", "", wm_class)
            exec_clean = re.sub(r"\s+%[fFuUdDnNickvm]", "", m_exec.group(1).strip())
            exec_clean = re.sub(r"\s+--$", "", exec_clean).strip()
            score = 0
            if d_name == low or stem == low or wm_class == low:
                score = 100
            elif d_slug == slug or wm_slug == slug or (slug and slug in stem.replace(".", "")):
                score = 85
            elif first_word and (d_name.startswith(first_word) or first_word in stem or first_word in wm_class):
                score = 70
            if score > 0 and exec_clean and (best is None or score > best[0]):
                best = (score, exec_clean, stem, wm_class)

    cmd = ""
    if best:
        cmd, stem, wm_class = best[1], best[2], best[3]
        for cand in (stem, wm_class):
            if cand:
                tokens.add(cand)
                c_slug = re.sub(r"[^a-z0-9]+", "", cand)
                if c_slug:
                    tokens.add(c_slug)
        try:
            bin_tok = shlex.split(cmd)[0]
        except Exception:
            bin_tok = cmd.split()[0] if cmd.split() else ""
        if bin_tok:
            bin_base = os.path.basename(bin_tok).lower()
            tokens.add(bin_base)
            b_slug = re.sub(r"[^a-z0-9]+", "", bin_base)
            if b_slug:
                tokens.add(b_slug)
    else:
        for cand in (raw, low, first_word):
            if cand and shutil.which(cand):
                cmd = cand
                c_low = cand.lower()
                tokens.add(c_low)
                c_slug = re.sub(r"[^a-z0-9]+", "", c_low)
                if c_slug:
                    tokens.add(c_slug)
                break

    return {"cmd": cmd, "tokens": tokens, "low": low, "slug": slug, "first": first_word}


def resolve_app_launch_cmd(app_name: str) -> str:
    """Resolve default launch command for a notification's source application via .desktop or PATH."""
    return _resolve_app_meta(app_name)["cmd"]


def _focus_niri_app_window(app_name: str, notif: dict = None) -> tuple[bool, str]:
    """Find an open niri window matching app_name and focus it."""
    if not probe.has_bin("niri"):
        return False, ""
    if not os.environ.get("NIRI_SOCKET"):
        socks = sorted(glob.glob(f"/run/user/{os.getuid()}/niri*.sock"))
        if socks:
            os.environ["NIRI_SOCKET"] = socks[0]
    ok, out = probe.run_cmd(["niri", "msg", "-j", "windows"], timeout=0.8)
    if not ok or not out:
        return False, ""
    try:
        windows = json.loads(out)
    except Exception:
        return False, ""
    if not isinstance(windows, list) or not windows:
        return False, ""

    meta = _resolve_app_meta(app_name)
    tokens = meta["tokens"]
    n_title = str((notif or {}).get("title") or (notif or {}).get("summary") or "").strip().lower()
    n_body = str((notif or {}).get("body") or "").strip().lower()
    notif_words = [p for p in re.findall(r"[a-z0-9_-]+", f"{n_title} {n_body}") if len(p) >= 4]

    best_win = None
    best_score = 0
    for w in windows:
        if not isinstance(w, dict) or w.get("id") is None:
            continue
        app_id = str(w.get("app_id") or "").strip().lower()
        app_id_slug = re.sub(r"[^a-z0-9]+", "", app_id)
        w_title = str(w.get("title") or "").strip().lower()
        score = 0
        if app_id in tokens or (app_id_slug and app_id_slug in tokens):
            score = 100
        elif any(len(tok) >= 3 and (tok in app_id or tok in app_id_slug or (len(app_id_slug) >= 3 and app_id_slug in tok)) for tok in tokens):
            score = 85
        elif (len(meta["low"]) >= 3 and meta["low"] in w_title) or (len(meta["first"]) >= 4 and meta["first"] in w_title):
            score = 60
        if score == 0:
            continue
        if w.get("is_urgent"):
            score += 3
        if w_title and ((len(n_title) >= 3 and n_title in w_title) or any(part in w_title for part in notif_words)):
            score += 5
        if score > best_score:
            best_score = score
            best_win = w

    if not best_win:
        return False, ""
    wid = best_win["id"]
    ok_f, _, _ = probe.run_cmd_full(["niri", "msg", "action", "focus-window", "--id", str(wid)], timeout=1.0)
    if ok_f:
        return True, f"focus:{best_win.get('app_id') or app_name} (#{wid})"
    return False, ""


def get_app_click_config(app_name: str, rules: dict = None) -> dict | None:
    """Return click config dict if app_name is registered as clickable, else None."""
    key = str(app_name or "").strip().lower()
    if not key:
        return None
    rules = rules if rules is not None else _load_rules()
    cmap = rules.get("clickable_apps") or {}
    if key not in cmap:
        return None
    val = cmap[key]
    if isinstance(val, dict):
        return {"app": str(val.get("app") or app_name).strip(), "cmd": str(val.get("cmd") or "").strip()}
    return {"app": str(app_name).strip(), "cmd": ""}


def trigger_notification_click(notif_or_id, rules: dict = None) -> tuple[bool, str]:
    """Execute custom action, or focus open niri window / launch source program for a clickable notification."""
    rules = rules if rules is not None else _load_rules()
    notif = notif_or_id if isinstance(notif_or_id, dict) else None
    app_name = ""
    if notif is not None:
        app_name = str(notif.get("app_name") or notif.get("app") or "").strip()
    else:
        s_id = str(notif_or_id or "").strip()
        for n in load_notifs():
            nid = n.get("id")
            if str(0 if nid is None else nid) == s_id:
                notif = n
                app_name = str(n.get("app_name") or n.get("app") or "").strip()
                break
        if not app_name:
            app_name = s_id
    cfg = get_app_click_config(app_name, rules)
    if not cfg:
        return False, ""
    custom_cmd = str(cfg.get("cmd") or "").strip()
    if custom_cmd:
        probe.spawn_bg(["bash", "-c", custom_cmd])
        return True, custom_cmd
    # ponytail: focus existing niri window before spawning a new instance
    ok_focus, focus_desc = _focus_niri_app_window(app_name, notif)
    if ok_focus:
        return True, focus_desc
    cmd = resolve_app_launch_cmd(app_name)
    if not cmd:
        return False, ""
    probe.spawn_bg(["bash", "-c", cmd])
    return True, cmd


def handle_cc_notifications_link(cc_panel, uri: str) -> bool:
    if not uri.startswith("cc_notif:"):
        return False
    from ui.kit import start_inline_input
    parts = uri.split(":", 2)
    cmd = parts[1]
    arg = parts[2] if len(parts) > 2 else ""

    rules = _load_rules()
    if cmd == "dnd":
        dnd = (arg == "1")
        rules["dnd"] = dnd
        if not _save_rules(rules):
            _fb(False, t("cc_notifications.save_failed"))
        else:
            sw_active = bool(
                os.environ.get("DBUS_SESSION_BUS_ADDRESS")
                and probe.has_bin("swaync-client")
                and probe.run_cmd_full(["swaync-client", "-D"], timeout=0.6)[0]
            )
            if sw_active:
                ok_sw, _, err_sw = probe.run_cmd_full(["swaync-client", "-dn" if dnd else "-df"], timeout=1.0)
                if not ok_sw:
                    _fb(False, t("cc_notifications.swaync_failed", p0=err_sw or "swaync-client"))
                else:
                    ok_chk, out_chk, _ = probe.run_cmd_full(["swaync-client", "-D"], timeout=0.6)
                    if ok_chk and out_chk.strip().lower() in ("true", "false") and (out_chk.strip().lower() == "true") != dnd:
                        _fb(False, t("cc_notifications.swaync_failed", p0=f"DND={out_chk.strip()}"))
                    else:
                        _fb(True, t("cc_notifications.do_not_disturb_2", p0=t("common.enabled").lower() if dnd else t("common.disabled").lower()))
            else:
                _fb(True, t("cc_notifications.do_not_disturb_2", p0=t("common.enabled").lower() if dnd else t("common.disabled").lower()))
    elif cmd == "quiet_toggle":
        rules["quiet_enabled"] = not rules["quiet_enabled"]
        if _save_rules(rules):
            _fb(
                True,
                t(
                    "cc_notifications.quiet_hours_2",
                    p0=t("common.enabled").lower() if rules["quiet_enabled"] else t("common.disabled").lower(),
                    p1=rules["quiet_window"],
                ),
            )
        else:
            _fb(False, t("cc_notifications.save_failed"))
    elif cmd == "quiet_win" and arg:
        win = arg.strip()
        if not _valid_quiet_window(win):
            _fb(False, t("cc_notifications.invalid_format_use_hh_mm_hh_mm"))
        else:
            rules["quiet_window"] = win
            rules["quiet_enabled"] = True
            if _save_rules(rules):
                _fb(True, t("cc_notifications.quiet_schedule_set_to", p0=win))
            else:
                _fb(False, t("cc_notifications.save_failed"))
    elif cmd == "inline_quiet" and cc_panel:
        start_inline_input(
            "cc_notif_quiet",
            shell=cc_panel.shell,
            trigger_uri=uri,
            initial_text=rules["quiet_window"],
            max_len=13,
            validator=_valid_quiet_window,
            on_commit=lambda s: handle_cc_notifications_prompt(cc_panel, "cc_notif_quiet", s),
        )
        return True
    elif cmd == "app_pick_open" and cc_panel:
        cur_q = str(STATE.get("settings", "notif_app_query", "") or "")
        start_inline_input(
            "cc_notif_app_picker",
            shell=cc_panel.shell,
            trigger_uri=uri,
            initial_text=cur_q,
            max_len=36,
            is_picker=True,
            on_change=lambda s: STATE.set("settings", "notif_app_query", str(s or "")),
            on_cancel=lambda: STATE.set("settings", "notif_app_query", ""),
            on_commit=lambda s: (STATE.set("settings", "notif_app_query", ""), handle_cc_notifications_prompt(cc_panel, "cc_notif_mute_app", s)),
        )
        return True
    elif cmd == "app_pick_clear":
        STATE.set("settings", "notif_app_query", "")
    elif cmd == "max" and arg.isdigit():
        if _set_max_notifications(int(arg)):
            _fb(True, t("cc_notifications.set_max_notifications_in_nc_addons", p0=arg))
        else:
            _fb(False, t("cc_notifications.save_failed"))
    elif cmd == "urg" and arg in ("low", "normal", "critical"):
        rules["min_urgency"] = arg
        if _save_rules(rules):
            _fb(True, t("cc_notifications.minimum_notification_urgency_set_t", p0=arg))
        else:
            _fb(False, t("cc_notifications.save_failed"))
    elif cmd == "group_app":
        val = (arg == "1")
        rules["group_by_app"] = val
        if _save_rules(rules):
            _fb(True, t("cc_notifications.fb_group_on") if val else t("cc_notifications.fb_group_off"))
        else:
            _fb(False, t("cc_notifications.save_failed"))
    elif cmd == "swaync_mute":
        ok_s, err_s = sync_swaync_config(suppress_native=True)
        _fb(ok_s, t("cc_notifications.fb_swaync_muted") if ok_s else t("cc_notifications.swaync_failed", p0=err_s))
    elif cmd == "popup_en" and arg in ("0", "1"):
        val = (arg == "1")
        rules["popup_enabled"] = val
        if _save_rules(rules):
            if val and not is_swaync_native_suppressed():
                sync_swaync_config(suppress_native=True)
            _fb(True, t("cc_notifications.fb_popup_en", p0=t("common.enabled").lower() if val else t("common.disabled").lower()))
        else:
            _fb(False, t("cc_notifications.save_failed"))
    elif cmd == "popup_timeout" and arg.isdigit():
        sec = max(0, min(120, int(arg)))
        rules["popup_timeout"] = sec
        if _save_rules(rules):
            _fb(True, t("cc_notifications.fb_popup_timeout_sticky") if sec == 0 else t("cc_notifications.fb_popup_timeout_set", p0=sec))
        else:
            _fb(False, t("cc_notifications.save_failed"))
    elif cmd == "inline_popup_timeout" and cc_panel:
        start_inline_input(
            "cc_notif_popup_timeout",
            shell=cc_panel.shell,
            trigger_uri=uri,
            initial_text=str(rules.get("popup_timeout", 5)),
            max_len=4,
            validator=lambda s: s.strip().isdigit() and 0 <= int(s.strip()) <= 120,
            on_commit=lambda s: handle_cc_notifications_prompt(cc_panel, "cc_notif_popup_timeout", s),
        )
        return True
    elif cmd == "popup_pos" and arg in _POPUP_POSITIONS:
        rules["popup_position"] = arg
        if _save_rules(rules):
            _fb(True, t("cc_notifications.fb_popup_pos", p0=arg))
        else:
            _fb(False, t("cc_notifications.save_failed"))
    elif cmd == "popup_effect" and arg in _POPUP_EFFECTS:
        rules["popup_effect"] = arg
        if _save_rules(rules):
            _fb(True, t("cc_notifications.fb_popup_effect", p0=arg.replace("_", "+")))
        else:
            _fb(False, t("cc_notifications.save_failed"))
    elif cmd == "popup_op":
        try:
            set_sys_notif_opacity_pct(int(round(float(arg))))
        except Exception:
            pass
        if cc_panel:
            cc_panel.request_throttled_refresh()
        return True
    elif cmd == "popup_preview":
        ok_p = spawn_notification_popup(
            {
                "id": int(time.time() * 1000),
                "app": "NC-UI",
                "title": t("cc_notifications.preview_title"),
                "body": t("cc_notifications.preview_body"),
                "urgency": "normal",
                "time": time.strftime("%H:%M"),
            },
            force=True,
        )
        if ok_p:
            if rules.get("sound_enabled"):
                play_notification_sound(rules, force=True)
            _fb(True, t("cc_notifications.fb_popup_preview"))
        else:
            _fb(False, t("cc_notifications.popup_bin_missing"))
    elif cmd == "sound_en" and arg in ("0", "1"):
        val = (arg == "1")
        rules["sound_enabled"] = val
        if _save_rules(rules):
            _fb(True, t("cc_notifications.fb_sound_en", p0=t("common.enabled").lower() if val else t("common.disabled").lower()))
        else:
            _fb(False, t("cc_notifications.save_failed"))
    elif cmd == "sound_preset" and arg in ("chime", "ping", "pulse", "bell"):
        rules["sound_preset"] = arg
        rules["sound_enabled"] = True
        if _save_rules(rules):
            play_notification_sound(rules, force=True)
            _fb(True, t("cc_notifications.fb_sound_preset", p0=t(f"cc_notifications.sound_p_{arg}")))
        else:
            _fb(False, t("cc_notifications.save_failed"))
    elif cmd == "sound_pick_file" and cc_panel:
        cur_f = str(rules.get("sound_file") or "").strip() or "~/"
        cc_panel.request_prompt(
            "cc_notif_sound_file",
            t("cc_notifications.sound_file_placeholder"),
            cur_f,
            title=t("cc_notifications.sound_file_title"),
            required=True,
            completion=("path_ext", list(_SOUND_EXTS)),
        )
        return True
    elif cmd == "sound_vol":
        try:
            rules["sound_volume"] = max(0, min(100, int(round(float(arg)))))
            _save_rules(rules)
        except Exception:
            pass
        if cc_panel:
            cc_panel.request_throttled_refresh()
        return True
    elif cmd == "sound_test":
        ok_s, err_s = play_notification_sound(rules, force=True)
        _fb(ok_s, t("cc_notifications.fb_sound_test") if ok_s else err_s)
    elif cmd == "glow_mode" and arg in _GLOW_MODES:
        rules["bar_glow_mode"] = arg
        if _save_rules(rules):
            reload_active_bar(css_only=True)
            _fb(True, t("cc_notifications.fb_glow_mode", p0=t(f"cc_notifications.glow_mode_{arg}")))
        else:
            _fb(False, t("cc_notifications.save_failed"))
    elif cmd == "glow_dur":
        val_s = _parse_glow_sec(arg, 0.4, 30.0)
        if val_s is None:
            _fb(False, t("cc_notifications.fb_glow_dur_err"))
        else:
            rules["bar_glow_duration"] = val_s
            if _save_rules(rules):
                reload_active_bar(css_only=True)
                _fb(True, t("cc_notifications.fb_glow_dur_set", p0=format_glow_sec(val_s)))
            else:
                _fb(False, t("cc_notifications.save_failed"))
    elif cmd == "inline_glow_dur" and cc_panel:
        start_inline_input(
            "cc_notif_glow_dur",
            shell=cc_panel.shell,
            trigger_uri=uri,
            initial_text=format_glow_sec(rules.get("bar_glow_duration", 2.4)).rstrip("s"),
            max_len=6,
            validator=lambda s: _parse_glow_sec(s, 0.4, 30.0) is not None,
            on_commit=lambda s: handle_cc_notifications_prompt(cc_panel, "cc_notif_glow_dur", s),
        )
        return True
    elif cmd == "glow_int":
        val_s = _parse_glow_sec(arg, 0.4, 300.0, allow_zero=True)
        if val_s is None:
            _fb(False, t("cc_notifications.fb_glow_int_err"))
        else:
            rules["bar_glow_interval"] = val_s
            if _save_rules(rules):
                reload_active_bar(css_only=True)
                _fb(
                    True,
                    t("cc_notifications.fb_glow_int_cont")
                    if val_s == 0.0
                    else t("cc_notifications.fb_glow_int_set", p0=format_glow_sec(val_s)),
                )
            else:
                _fb(False, t("cc_notifications.save_failed"))
    elif cmd == "inline_glow_int" and cc_panel:
        cur_iv = float(rules.get("bar_glow_interval", 0.0))
        start_inline_input(
            "cc_notif_glow_int",
            shell=cc_panel.shell,
            trigger_uri=uri,
            initial_text="0" if cur_iv == 0.0 else format_glow_sec(cur_iv).rstrip("s"),
            max_len=6,
            validator=lambda s: _parse_glow_sec(s, 0.4, 300.0, allow_zero=True) is not None,
            on_commit=lambda s: handle_cc_notifications_prompt(cc_panel, "cc_notif_glow_int", s),
        )
        return True
    elif cmd == "del" and arg:
        if delete_notif(arg):
            _fb(True, t("cc_notifications.fb_notif_dismissed"))
        else:
            _fb(False, t("cc_notifications.save_failed"))
    elif cmd == "mute_app" and arg:
        STATE.set("settings", "notif_app_query", "")
        muted = {str(a).strip().lower() for a in (rules.get("muted_apps") or []) if a is not None and str(a).strip()}
        muted.add(arg.strip().lower())
        rules["muted_apps"] = sorted(muted)
        if _save_rules(rules):
            _fb(True, t("cc_notifications.muted_notifications_from", p0=arg))
        else:
            _fb(False, t("cc_notifications.save_failed"))
    elif cmd == "allow_app" and arg:
        muted = {str(a).strip().lower() for a in (rules.get("muted_apps") or []) if a is not None and str(a).strip()}
        muted.discard(arg.strip().lower())
        rules["muted_apps"] = sorted(muted)
        if _save_rules(rules):
            _fb(True, t("cc_notifications.allowed_notifications_from", p0=arg))
        else:
            _fb(False, t("cc_notifications.save_failed"))
    elif cmd == "click_toggle" and arg:
        cmap = dict(rules.get("clickable_apps") or {})
        key = arg.strip().lower()
        if key in cmap:
            cmap.pop(key, None)
            msg = t("cc_notifications.disabled_clickable_msg", p0=arg)
        else:
            cmap[key] = {"app": arg.strip(), "cmd": ""}
            msg = t("cc_notifications.enabled_clickable_msg", p0=arg)
        rules["clickable_apps"] = cmap
        if _save_rules(rules):
            _fb(True, msg)
        else:
            _fb(False, t("cc_notifications.save_failed"))
    elif cmd == "prompt_click_cmd" and arg:
        cmap = rules.get("clickable_apps") or {}
        cur_cmd = str((cmap.get(arg.strip().lower()) or {}).get("cmd", "")).strip()
        auto_cmd = resolve_app_launch_cmd(arg) or t("cc_notifications.no_cmd_found")
        if cc_panel:
            cc_panel.request_prompt(
                f"cc_notif_click_cmd|{arg.strip()}",
                t("cc_notifications.custom_action_placeholder", p0=auto_cmd),
                cur_cmd,
                title=t("cc_notifications.custom_action_title", p0=arg.strip()),
                completion="shell_cmd",
            )
        return True
    elif cmd == "trigger_click" and arg:
        ok, executed = trigger_notification_click(arg, rules)
        if ok:
            _fb(True, t("cc_notifications.triggered_click_msg", p0=executed))
        else:
            _fb(False, t("cc_notifications.triggered_click_err", p0=arg))
    elif cmd == "test":
        nscript = _resolve_notify_bin()
        title_s = t("cc_notifications.test_title")
        body_s = t("cc_notifications.test_body")
        if nscript:
            run_cmd = [nscript, "--title", title_s, "--body", body_s]
            ok_key = "cc_notifications.dispatched_test_notification_via_n"
        elif probe.has_bin("notify-send"):
            run_cmd = ["notify-send", title_s, body_s]
            ok_key = "cc_notifications.dispatched_test_notification_via_n_2"
        else:
            _fb(False, t("cc_notifications.neither_nc_notify_nor_notify_send"))
            if cc_panel and cc_panel.shell:
                cc_panel.shell.refresh_view()
            return True

        def _on_test_done(res):
            ok_t, _out_t, err_t = res
            if ok_t:
                _fb(True, t(ok_key))
            else:
                _fb(False, t("cc_notifications.test_failed", p0=err_t or "exit != 0"))
            if cc_panel and cc_panel.shell:
                cc_panel.shell.refresh_view()
            return False

        probe.run_async(lambda: probe.run_cmd_full(run_cmd, timeout=2.0), on_done=_on_test_done)
        return True
    elif cmd == "clear":
        if clear_all_notifs():
            _fb(True, t("cc_notifications.cleared_notification_archive"))
        else:
            _fb(False, t("cc_notifications.save_failed"))
    else:
        return False

    if cc_panel and cc_panel.shell:
        cc_panel.shell.refresh_view()
    return True


def handle_cc_notifications_prompt(cc_panel, action_id: str, text: str) -> bool:
    if action_id == "cc_notif_quiet" and text.strip():
        win = text.strip()
        if _valid_quiet_window(win):
            rules = _load_rules()
            rules["quiet_window"] = win
            rules["quiet_enabled"] = True
            if _save_rules(rules):
                _fb(True, t("cc_notifications.quiet_window_updated_to", p0=win))
            else:
                _fb(False, t("cc_notifications.save_failed"))
        else:
            _fb(False, t("cc_notifications.invalid_format_use_hh_mm_hh_mm"))
    elif action_id == "cc_notif_popup_timeout":
        raw = text.strip()
        if raw.isdigit() and 0 <= int(raw) <= 120:
            sec = int(raw)
            rules = _load_rules()
            rules["popup_timeout"] = sec
            if _save_rules(rules):
                _fb(True, t("cc_notifications.fb_popup_timeout_sticky") if sec == 0 else t("cc_notifications.fb_popup_timeout_set", p0=sec))
            else:
                _fb(False, t("cc_notifications.save_failed"))
        else:
            _fb(False, t("cc_notifications.fb_popup_timeout_err"))
    elif action_id == "cc_notif_mute_app":
        app = text.strip().lower()
        if not app:
            return True
        rules = _load_rules()
        muted = {str(a).strip().lower() for a in (rules.get("muted_apps") or []) if a is not None and str(a).strip()}
        muted.add(app)
        rules["muted_apps"] = sorted(muted)
        if _save_rules(rules):
            _fb(True, t("cc_notifications.added_suppression_rule_for", p0=app))
        else:
            _fb(False, t("cc_notifications.save_failed"))
    elif action_id == "cc_notif_glow_dur":
        val_s = _parse_glow_sec(text, 0.4, 30.0)
        if val_s is not None:
            rules = _load_rules(check_swaync=False)
            rules["bar_glow_duration"] = val_s
            if _save_rules(rules):
                reload_active_bar(css_only=True)
                _fb(True, t("cc_notifications.fb_glow_dur_set", p0=format_glow_sec(val_s)))
            else:
                _fb(False, t("cc_notifications.save_failed"))
        else:
            _fb(False, t("cc_notifications.fb_glow_dur_err"))
    elif action_id == "cc_notif_glow_int":
        val_s = _parse_glow_sec(text, 0.4, 300.0, allow_zero=True)
        if val_s is not None:
            rules = _load_rules(check_swaync=False)
            rules["bar_glow_interval"] = val_s
            if _save_rules(rules):
                reload_active_bar(css_only=True)
                _fb(
                    True,
                    t("cc_notifications.fb_glow_int_cont")
                    if val_s == 0.0
                    else t("cc_notifications.fb_glow_int_set", p0=format_glow_sec(val_s)),
                )
            else:
                _fb(False, t("cc_notifications.save_failed"))
        else:
            _fb(False, t("cc_notifications.fb_glow_int_err"))
    elif action_id == "cc_notif_sound_file":
        raw = text.strip()
        exp = os.path.expanduser(raw)
        if not exp or not os.path.isfile(exp):
            _fb(False, t("cc_notifications.sound_file_missing"))
        elif os.path.splitext(exp)[1].lower() not in _SOUND_EXTS:
            _fb(False, t("cc_notifications.sound_file_bad_ext", p0=", ".join(_SOUND_EXTS)))
        else:
            rules = _load_rules(check_swaync=False)
            rules["sound_file"] = raw
            rules["sound_preset"] = "custom"
            rules["sound_enabled"] = True
            if _save_rules(rules):
                play_notification_sound(rules, force=True)
                _fb(True, t("cc_notifications.fb_sound_file_set", p0=os.path.basename(exp)))
            else:
                _fb(False, t("cc_notifications.save_failed"))
    elif action_id.startswith("cc_notif_click_cmd|"):
        app_name = action_id.split("|", 1)[1].strip()
        custom_cmd = str(text or "").strip()
        rules = _load_rules()
        cmap = dict(rules.get("clickable_apps") or {})
        key = app_name.lower()
        entry = cmap.get(key) if isinstance(cmap.get(key), dict) else {"app": app_name, "cmd": ""}
        entry["cmd"] = custom_cmd
        cmap[key] = entry
        rules["clickable_apps"] = cmap
        if _save_rules(rules):
            _fb(True, t("cc_notifications.custom_action_saved", p0=app_name) if custom_cmd else t("cc_notifications.custom_action_cleared", p0=app_name))
        else:
            _fb(False, t("cc_notifications.save_failed"))
    else:
        return False
    if cc_panel and cc_panel.shell:
        cc_panel.shell.refresh_view()
    return True


