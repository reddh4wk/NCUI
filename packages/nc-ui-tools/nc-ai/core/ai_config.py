#!/usr/bin/env python3
"""Configuration, 0600 secrets, SSH host discovery, skills loader, and JSONL chat store for `nc-ai`."""

from __future__ import annotations

import copy
import json
import os
import re
import secrets
import tempfile
import time
import tomllib
from pathlib import Path
from typing import Any

from core.paths import find_all_package_files, find_package_file

CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config")) / "ncui"
DATA_DIR = Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local/share")) / "ncui" / "ai"
RUNTIME_DIR = Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}") / "ncui-ai"

AI_CONFIG_PATH = CONFIG_DIR / "ai.toml"
AI_SECRETS_PATH = CONFIG_DIR / "ai_secrets.json"
AI_SKILLS_USER_DIR = CONFIG_DIR / "ai" / "skills"
AI_CONTEXT_MD_PATH = CONFIG_DIR / "ai" / "context.md"
AI_MEMORY_DIR = CONFIG_DIR / "ai" / "memory"
AI_PROVIDERS_USER_DIR = DATA_DIR.parent / "ai_providers"
AI_CHATS_DIR = DATA_DIR / "chats"
AI_STATUS_PATH = RUNTIME_DIR / "status.json"
AI_WORKER_SOCK = RUNTIME_DIR / "worker.sock"
AI_TMUX_SOCK = RUNTIME_DIR / "tmux.sock"

BAR_ICON_MAP: dict[str, str] = {
    "sparkles": "\U000f0674",
    "robot": "\U000f06a9",
    "brain": "\uf5dc",
}

THINKING_LEVELS: tuple[str, ...] = ("off", "low", "medium", "high")
THINKING_VIS_MODES: tuple[str, ...] = ("hidden", "collapsed", "expanded")
WINDOW_MODES: tuple[str, ...] = ("column", "popup")
COLUMN_SIDES: tuple[str, ...] = ("right", "left")
TMUX_MODES: tuple[str, ...] = ("lateral", "bar")
TMUX_ANCHORS: tuple[str, ...] = (
    "under_icon",
    "top_left",
    "top_center",
    "top_right",
    "bottom_left",
    "bottom_right",
)
TMUX_LAYOUTS: tuple[str, ...] = ("split", "tabs")
PERM_LEVELS: tuple[str, ...] = ("off", "ask", "ro_auto", "auto")
BAR_GLOW_MODES: tuple[str, ...] = ("smart", "off")
PINNED_MODES: tuple[str, ...] = ("auto", "manual")

DEFAULT_CFG: dict[str, Any] = {
    "provider": {
        "active": "gemini",
        "default_model": "",
        "pinned_models": [],
        "pinned_mode": "auto",
        "auto_sync_models": True,
        "sync_interval_h": 24,
        "cached_models": [],
        "thinking_level": "medium",
        "image_model": "",
        "voice_model": "",
        "deep_research_agent": "",
        "auto_failover_429": True,
    },
    "providers": {},
    "ui": {
        "window_mode": "column",
        "column_side": "right",
        "column_width_px": 540,
        "column_push_niri": False,
        "composer_max_height_px": 220,
        "popup_width_px": 560,
        "popup_height_px": 680,
        "thinking_visibility": "collapsed",
        "bar_icon": "sparkles",
        "bar_glow": "smart",
        "auto_close_popup": False,
        "ephemeral_default": False,
    },
    "tmux_drawer": {
        "mode": "lateral",
        "anchor": "under_icon",
        "width_px": 660,
        "height_pct": 55,
        "layout": "split",
        "auto_open_on_exec": True,
        "wing_push_niri": False,
        "font_size_pt": 9.0,
    },
    "tools": {
        "default_google_search": False,
        "default_url_context": True,
        "default_code_exec": False,
        "default_guided_learning": False,
        "voice_enabled": True,
        "save_images_dir": "~/Pictures/nc-ai",
        "save_research_dir": "~/Documents/nc-ai-research",
    },
    "context": {
        "enabled_skills": ["nightcity_system"],
        "extra_skill_dirs": [],
        "custom_system_prompt": "",
        "enable_ncui_deeplinks": True,
    },
    "permissions": {
        "local": "off",
        "use_bwrap": True,
        "use_cgroup": True,
        "allow_display_in_lanes": False,
        "max_parallel_lanes": 4,
        "command_timeout_s": 120,
        "idle_timeout_s": 45,
        "ssh_hosts": {},
    },
}

DEFAULT_PROVIDER_ENTRY: dict[str, Any] = {
    "default_model": "",
    "pinned_models": [],
    "pinned_mode": "auto",
    "thinking_level": "medium",
    "auto_failover_429": True,
    "image_model": "",
    "voice_model": "",
    "deep_research_agent": "",
    "tool_defaults": {},
    "options": {},
}


def ensure_runtime_dir() -> Path:
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(RUNTIME_DIR, 0o700)
    except OSError:
        pass
    return RUNTIME_DIR


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def _toml_val(val: Any) -> str:
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, int):
        return str(val)
    if isinstance(val, float):
        return f"{val:.2f}".rstrip("0").rstrip(".") if "." in f"{val:.2f}" else str(val)
    if isinstance(val, str):
        return json.dumps(val, ensure_ascii=False)
    if isinstance(val, list):
        return "[" + ", ".join(_toml_val(x) for x in val) + "]"
    if isinstance(val, dict):
        items = ", ".join(f"{json.dumps(str(k))} = {_toml_val(v)}" for k, v in val.items())
        return "{ " + items + " }"
    return json.dumps(str(val), ensure_ascii=False)


def _toml_key(k: str) -> str:
    s = str(k)
    return s if re.fullmatch(r"[A-Za-z0-9_-]+", s) else json.dumps(s, ensure_ascii=False)


def _emit_toml_table(path_parts: list[str], body: dict[str, Any], lines: list[str]) -> None:
    scalars: list[tuple[str, Any]] = []
    subtables: list[tuple[str, dict[str, Any]]] = []
    for k, v in body.items():
        if isinstance(v, dict):
            subtables.append((str(k), v))
        else:
            scalars.append((str(k), v))

    if len(path_parts) == 1 or scalars or not subtables:
        header = ".".join(_toml_key(p) for p in path_parts)
        lines.append(f"\n[{header}]")
        for k, v in scalars:
            kk = _toml_key(k)
            if isinstance(v, list) and v and all(isinstance(x, dict) for x in v):
                lines.append(f"{kk} = {json.dumps(v, ensure_ascii=False)}")
            else:
                lines.append(f"{kk} = {_toml_val(v)}")

    for sk, sv in subtables:
        _emit_toml_table([*path_parts, sk], sv, lines)


def _dump_toml(data: dict[str, Any]) -> str:
    lines: list[str] = ["# NC-UI AI Assistant Configuration (auto-managed)"]
    for sec, body in data.items():
        if isinstance(body, dict):
            _emit_toml_table([str(sec)], body, lines)
    return "\n".join(lines).strip() + "\n"


def _atomic_write_text(path: Path, text: str, mode: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    try:
        if mode is not None:
            os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp_name, path)
        if mode is not None:
            os.chmod(path, mode)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def load_ai_cfg() -> dict[str, Any]:
    raw: dict[str, Any] = {}
    if AI_CONFIG_PATH.is_file():
        try:
            raw = tomllib.loads(AI_CONFIG_PATH.read_text(encoding="utf-8"))
        except Exception:
            raw = {}
    cfg = _deep_merge(DEFAULT_CFG, raw)
    # Normalize cached_models (stored as JSON string or list of dicts)
    cm = cfg["provider"].get("cached_models")
    if isinstance(cm, str):
        try:
            cm = json.loads(cm)
        except Exception:
            cm = []
    if not isinstance(cm, list):
        cm = []
    cfg["provider"]["cached_models"] = [m for m in cm if isinstance(m, dict) and m.get("id")]

    # Clamp critical values
    ui = cfg["ui"]
    if ui.get("window_mode") not in WINDOW_MODES:
        ui["window_mode"] = "column"
    if ui.get("column_side") not in COLUMN_SIDES:
        ui["column_side"] = "right"
    ui["column_width_px"] = max(380, min(1100, int(ui.get("column_width_px", 540))))
    ui["composer_max_height_px"] = max(80, min(480, int(ui.get("composer_max_height_px", 220))))
    ui["popup_width_px"] = max(420, min(900, int(ui.get("popup_width_px", 560))))
    ui["popup_height_px"] = max(420, min(1100, int(ui.get("popup_height_px", 680))))
    if ui.get("thinking_visibility") not in THINKING_VIS_MODES:
        ui["thinking_visibility"] = "collapsed"
    if ui.get("bar_icon") not in BAR_ICON_MAP:
        ui["bar_icon"] = "sparkles"
    if ui.get("bar_glow") not in BAR_GLOW_MODES:
        ui["bar_glow"] = "smart"

    td = cfg["tmux_drawer"]
    if td.get("mode") not in TMUX_MODES:
        td["mode"] = "lateral"
    if td.get("anchor") not in TMUX_ANCHORS:
        td["anchor"] = "under_icon"
    td["width_px"] = max(320, min(1400, int(td.get("width_px", 660))))
    td["height_pct"] = max(25, min(95, int(td.get("height_pct", 55))))
    if td.get("layout") not in TMUX_LAYOUTS:
        td["layout"] = "split"
    td["font_size_pt"] = max(7.5, min(14.0, float(td.get("font_size_pt", 9.0))))

    pr = cfg["provider"]
    if pr.get("thinking_level") not in THINKING_LEVELS:
        pr["thinking_level"] = "medium"
    if pr.get("pinned_mode") not in PINNED_MODES:
        pr["pinned_mode"] = "auto"
    pr["auto_sync_models"] = bool(pr.get("auto_sync_models", True))
    pr["sync_interval_h"] = max(1, min(168, int(pr.get("sync_interval_h", 24))))

    # Transparent migration from legacy flat [provider] / [tools] into per-provider [providers.<pid>]
    provs_map = cfg.setdefault("providers", {})
    if not isinstance(provs_map, dict):
        provs_map = {}
        cfg["providers"] = provs_map
    active_pid = str(pr.get("active") or "gemini").strip() or "gemini"
    raw_provs = raw.get("providers") if isinstance(raw.get("providers"), dict) else {}
    if active_pid not in raw_provs:
        legacy_tools = cfg.get("tools", {})
        provs_map[active_pid] = {
            "default_model": str(pr.get("default_model") or ""),
            "pinned_models": list(pr.get("pinned_models") or []),
            "pinned_mode": str(pr.get("pinned_mode") or "auto"),
            "thinking_level": str(pr.get("thinking_level") or "medium"),
            "auto_failover_429": bool(pr.get("auto_failover_429", True)),
            "image_model": str(pr.get("image_model") or ""),
            "voice_model": str(pr.get("voice_model") or ""),
            "deep_research_agent": str(pr.get("deep_research_agent") or ""),
            "tool_defaults": {
                "google_search": bool(legacy_tools.get("default_google_search", False)),
                "url_context": bool(legacy_tools.get("default_url_context", True)),
                "code_execution": bool(legacy_tools.get("default_code_exec", False)),
            },
            "options": {},
        }
    for pid in list(provs_map.keys()):
        get_provider_cfg(cfg, pid)

    pm = cfg["permissions"]
    if pm.get("local") not in PERM_LEVELS:
        pm["local"] = "off"
    pm["max_parallel_lanes"] = max(1, min(6, int(pm.get("max_parallel_lanes", 4))))
    pm["command_timeout_s"] = max(15, min(900, int(pm.get("command_timeout_s", 120))))
    raw_idle = int(pm.get("idle_timeout_s", 45))
    pm["idle_timeout_s"] = 0 if raw_idle <= 0 else max(5, min(300, raw_idle))
    return cfg


def get_provider_cfg(cfg: dict[str, Any], provider_id: str = "") -> dict[str, Any]:
    """Return normalized mutable `[providers.<id>]` dict inside `cfg`, preserving dict identity."""
    pid = str(provider_id or cfg.get("provider", {}).get("active") or "gemini").strip() or "gemini"
    provs_map = cfg.setdefault("providers", {})
    raw_entry = provs_map.get(pid)
    if isinstance(raw_entry, dict):
        entry = raw_entry
        for k, dv in DEFAULT_PROVIDER_ENTRY.items():
            if k not in entry or entry[k] is None:
                entry[k] = copy.deepcopy(dv)
    else:
        entry = copy.deepcopy(DEFAULT_PROVIDER_ENTRY)
        provs_map[pid] = entry
    if entry.get("thinking_level") not in THINKING_LEVELS:
        entry["thinking_level"] = "medium"
    if entry.get("pinned_mode") not in PINNED_MODES:
        entry["pinned_mode"] = "auto"
    entry["pinned_models"] = [str(x) for x in (entry.get("pinned_models") or []) if str(x).strip()]
    entry["auto_failover_429"] = bool(entry.get("auto_failover_429", True))
    if not isinstance(entry.get("tool_defaults"), dict):
        entry["tool_defaults"] = {}
    if not isinstance(entry.get("options"), dict):
        entry["options"] = {}
    return entry


def get_provider_tool_default(cfg: dict[str, Any], prov: Any, tool_id: str) -> bool:
    """Resolve default toggle state for a provider's native tool (`tool_defaults[id]` -> spec default)."""
    pid = str(getattr(prov, "id", "") or cfg.get("provider", {}).get("active") or "gemini")
    p_cfg = get_provider_cfg(cfg, pid)
    td = p_cfg.get("tool_defaults") or {}
    if tool_id in td:
        return bool(td[tool_id])
    if prov is not None:
        for item in getattr(prov, "native_tools", ()) or ():
            if item.get("id") == tool_id:
                return bool(item.get("default", False))
    return False


def set_provider_tool_default(cfg: dict[str, Any], provider_id: str, tool_id: str, enabled: bool) -> None:
    p_cfg = get_provider_cfg(cfg, provider_id)
    p_cfg.setdefault("tool_defaults", {})[str(tool_id)] = bool(enabled)


def is_provider_ready(cfg: dict[str, Any], prov: Any) -> bool:
    """Return True if the provider plugin has valid auth/endpoint configuration."""
    if prov is None:
        return False
    am = str(getattr(prov, "auth_mode", "api_key") or "api_key")
    if am == "none":
        return True
    if am == "endpoint":
        opts = get_provider_cfg(cfg, prov.id).get("options") or {}
        return bool(str(opts.get("base_url") or getattr(prov, "default_base_url", "") or "").strip())
    return bool(resolve_api_keys_for_request(prov.id))


def save_ai_cfg(cfg: dict[str, Any]) -> None:
    to_save = copy.deepcopy(cfg)
    active_pid = str(to_save.get("provider", {}).get("active") or "gemini").strip() or "gemini"
    p_cfg = get_provider_cfg(to_save, active_pid)
    # Mirror active provider entry into [provider] for legacy readers while [providers.<id>] stays authoritative
    pr = to_save.setdefault("provider", {})
    for k in ("default_model", "pinned_models", "pinned_mode", "thinking_level", "auto_failover_429", "image_model", "voice_model", "deep_research_agent"):
        pr[k] = copy.deepcopy(p_cfg.get(k))
    # Encode cached_models cleanly as JSON string inside TOML to keep TOML simple & flat
    cm = pr.get("cached_models", [])
    if isinstance(cm, list):
        pr["cached_models"] = json.dumps(cm, ensure_ascii=False)
    _atomic_write_text(AI_CONFIG_PATH, _dump_toml(to_save), mode=0o644)


def get_bar_icon_glyph(cfg: dict[str, Any] | None = None) -> str:
    c = cfg if cfg is not None else load_ai_cfg()
    return BAR_ICON_MAP.get(str(c.get("ui", {}).get("bar_icon", "sparkles")), BAR_ICON_MAP["sparkles"])


# ---------------------------------------------------------------------------
# Secrets Store (0600, separate from ai.toml)
# ---------------------------------------------------------------------------

def load_secrets() -> dict[str, Any]:
    if not AI_SECRETS_PATH.is_file():
        return {"keys": []}
    try:
        data = json.loads(AI_SECRETS_PATH.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("keys"), list):
            return data
    except Exception:
        pass
    return {"keys": []}


def save_secrets(data: dict[str, Any]) -> None:
    payload = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    _atomic_write_text(AI_SECRETS_PATH, payload, mode=0o600)


def mask_api_key(key: str) -> str:
    s = str(key or "").strip()
    if len(s) <= 8:
        return "*" * len(s)
    return f"{s[:4]}...{s[-4:]}"


def list_api_keys(provider_id: str = "") -> list[dict[str, Any]]:
    keys = load_secrets().get("keys", [])
    out: list[dict[str, Any]] = []
    for k in keys:
        if not isinstance(k, dict) or not k.get("key"):
            continue
        if provider_id and str(k.get("provider", "gemini")) != provider_id:
            continue
        out.append(dict(k))
    return out


def add_api_key(label: str, key: str, provider_id: str = "gemini") -> dict[str, Any]:
    clean_key = str(key or "").strip()
    if not clean_key:
        raise ValueError("Empty API key")
    sec = load_secrets()
    keys = [k for k in sec.get("keys", []) if isinstance(k, dict)]
    lbl = str(label or "").strip() or f"{provider_id.title()} #{len(keys) + 1}"
    rec = {
        "id": secrets.token_hex(4),
        "provider": str(provider_id or "gemini").strip(),
        "label": lbl,
        "key": clean_key,
        "enabled": True,
        "primary": not any(k.get("provider") == provider_id and k.get("primary") for k in keys),
        "created_ts": int(time.time()),
        "last_429_ts": 0,
    }
    keys.append(rec)
    save_secrets({"keys": keys})
    try:
        from core.ai_security import record_audit_event
        record_audit_event("secrets", "api_key_add", f"{rec['provider']}:{lbl} ({mask_api_key(clean_key)})", "added")
    except Exception:
        pass
    return rec


def remove_api_key(key_id: str) -> bool:
    sec = load_secrets()
    keys = [k for k in sec.get("keys", []) if isinstance(k, dict)]
    new_keys = [k for k in keys if str(k.get("id")) != str(key_id)]
    if len(new_keys) == len(keys):
        return False
    if new_keys and not any(k.get("primary") for k in new_keys):
        new_keys[0]["primary"] = True
    save_secrets({"keys": new_keys})
    try:
        from core.ai_security import record_audit_event
        record_audit_event("secrets", "api_key_remove", f"id={key_id}", "removed")
    except Exception:
        pass
    return True


def set_primary_api_key(key_id: str) -> bool:
    sec = load_secrets()
    keys = [k for k in sec.get("keys", []) if isinstance(k, dict)]
    target = next((k for k in keys if str(k.get("id")) == str(key_id)), None)
    if not target:
        return False
    prov = target.get("provider", "gemini")
    for k in keys:
        if k.get("provider", "gemini") == prov:
            k["primary"] = (str(k.get("id")) == str(key_id))
            if k["primary"]:
                k["enabled"] = True
    save_secrets({"keys": keys})
    return True


def toggle_api_key_enabled(key_id: str) -> bool:
    sec = load_secrets()
    keys = [k for k in sec.get("keys", []) if isinstance(k, dict)]
    for k in keys:
        if str(k.get("id")) == str(key_id):
            k["enabled"] = not bool(k.get("enabled", True))
            save_secrets({"keys": keys})
            return True
    return False


def mark_api_key_429(key_id: str) -> None:
    sec = load_secrets()
    keys = [k for k in sec.get("keys", []) if isinstance(k, dict)]
    changed = False
    for k in keys:
        if str(k.get("id")) == str(key_id):
            k["last_429_ts"] = int(time.time())
            changed = True
    if changed:
        save_secrets({"keys": keys})


def resolve_api_keys_for_request(provider_id: str = "gemini", allow_failover: bool = True) -> list[dict[str, str]]:
    """Return ordered list of active {'id', 'label', 'key'} candidates (primary first, cooling down 429 keys last)."""
    now = time.time()
    stored = [k for k in list_api_keys(provider_id) if k.get("enabled", True)]
    if stored:
        stored.sort(
            key=lambda k: (
                1 if (now - float(k.get("last_429_ts", 0))) < 90.0 else 0,
                0 if k.get("primary") else 1,
                int(k.get("created_ts", 0)),
            )
        )
        out = [{"id": str(k["id"]), "label": str(k.get("label", "")), "key": str(k["key"])} for k in stored]
        return out if allow_failover else out[:1]

    env_names: tuple[str, ...] = ()
    try:
        from core.ai_providers import get_provider_optional
        prov = get_provider_optional(provider_id)
        if prov is not None and prov.id == provider_id and getattr(prov, "env_vars", None):
            env_names = tuple(prov.env_vars)
    except Exception:
        pass
    if not env_names:
        env_names = (f"{provider_id.upper()}_API_KEY",)
    for en in env_names:
        val = str(os.environ.get(en) or "").strip()
        if val:
            return [{"id": f"env:{en}", "label": f"${en}", "key": val}]
    return []


# ---------------------------------------------------------------------------
# Dynamic Per-Provider Model Catalog & Auto-Sync Engine
# ---------------------------------------------------------------------------

def get_models_synced_ts(provider_id: str = "", *, db_path: Path | None = None) -> float:
    pid = str(provider_id or load_ai_cfg()["provider"].get("active") or "").strip()
    if not pid:
        return 0.0
    from core.ai_store import load_provider_models_db
    _, ts = load_provider_models_db(pid, db_path=db_path)
    return ts


def get_available_models(
    cfg: dict[str, Any] | None = None,
    provider_id: str = "",
    *,
    db_path: Path | None = None,
) -> list[dict[str, Any]]:
    c = cfg if cfg is not None else load_ai_cfg()
    pid = str(provider_id or c.get("provider", {}).get("active") or "").strip()
    from core.ai_store import load_provider_models_db
    db_models, _ = load_provider_models_db(pid, db_path=db_path)
    if db_models:
        return db_models

    # Legacy fallback if cached_models was saved in ai.toml before SQLite catalog
    legacy = c.get("provider", {}).get("cached_models") or []
    if legacy and pid == str(c.get("provider", {}).get("active") or ""):
        return [dict(m) for m in legacy if isinstance(m, dict) and m.get("id")]

    # Offline bootstrap fallback supplied by the active provider plugin (never hardcoded in nc-ai core)
    try:
        from core.ai_providers import get_provider_optional
        prov = get_provider_optional(pid)
        if prov is not None and (not pid or prov.id == pid):
            return prov.fallback_models()
    except Exception:
        pass
    return []


def get_effective_model_prefs(
    cfg: dict[str, Any] | None = None,
    provider_id: str = "",
    *,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Resolve active default/pinned/specialized models dynamically from provider catalog."""
    c = cfg if cfg is not None else load_ai_cfg()
    pr = c.get("provider", {})
    pid = str(provider_id or pr.get("active") or "").strip()
    p_cfg = get_provider_cfg(c, pid)
    avail = get_available_models(c, provider_id=pid, db_path=db_path)
    rec: dict[str, Any] = {
        "default_model": "",
        "pinned_models": [],
        "image_model": "",
        "voice_model": "",
        "deep_research_agent": "",
    }
    try:
        from core.ai_providers import get_provider_optional
        prov = get_provider_optional(pid)
        if prov is not None and avail:
            rec.update(prov.pick_recommended_models(avail))
    except Exception:
        pass

    avail_ids = {m["id"] for m in avail}
    pinned_mode = str(p_cfg.get("pinned_mode") or "auto")
    raw_pinned = [str(x) for x in (p_cfg.get("pinned_models") or []) if str(x).strip()]
    if pinned_mode == "auto" or not raw_pinned:
        pinned = list(rec.get("pinned_models") or raw_pinned)
    else:
        pinned = [m for m in raw_pinned if (not avail_ids or m in avail_ids)] or list(rec.get("pinned_models") or raw_pinned)

    def_m = str(p_cfg.get("default_model") or "").strip()
    if not def_m or (avail_ids and def_m not in avail_ids):
        def_m = str(rec.get("default_model") or (pinned[0] if pinned else ""))
    if def_m and def_m not in pinned:
        pinned.insert(0, def_m)

    img_m = str(p_cfg.get("image_model") or "").strip()
    if not img_m or (avail_ids and img_m not in avail_ids):
        img_m = str(rec.get("image_model") or "")
    voice_m = str(p_cfg.get("voice_model") or "").strip()
    if not voice_m or (avail_ids and voice_m not in avail_ids):
        voice_m = str(rec.get("voice_model") or def_m)
    dr_agent = str(p_cfg.get("deep_research_agent") or "").strip() or str(rec.get("deep_research_agent") or "")
    return {
        "default_model": def_m,
        "pinned_models": pinned,
        "image_model": img_m,
        "voice_model": voice_m,
        "deep_research_agent": dr_agent,
    }


def sync_provider_models(
    provider_id: str = "",
    cfg: dict[str, Any] | None = None,
    *,
    force: bool = False,
    api_key: str = "",
    db_path: Path | None = None,
    save_cfg_changes: bool = True,
) -> dict[str, Any]:
    """Fetch live model catalog from active provider with TTL check & smart auto-pin curation."""
    c = copy.deepcopy(cfg) if cfg is not None else load_ai_cfg()
    pr = c.get("provider", {})
    pid = str(provider_id or pr.get("active") or "").strip()

    from core.ai_providers import get_provider_optional
    prov = get_provider_optional(pid)
    if prov is None:
        return {"ok": False, "synced": False, "error": "No AI provider plugin installed."}
    pid = prov.id
    p_cfg = get_provider_cfg(c, pid)

    from core.ai_store import load_provider_models_db, save_provider_models_db
    cached, last_ts = load_provider_models_db(pid, db_path=db_path)
    ttl_s = max(3600.0, float(pr.get("sync_interval_h", 24)) * 3600.0)
    if not force and cached and (time.time() - last_ts) < ttl_s:
        return {"ok": True, "synced": False, "stale": False, "count": len(cached), "provider": pid, "models": cached}

    key_to_use = str(api_key or "").strip()
    auth_mode = str(getattr(prov, "auth_mode", "api_key") or "api_key")
    if not key_to_use and auth_mode == "api_key":
        keys = resolve_api_keys_for_request(pid, allow_failover=True)
        if not keys:
            return {"ok": False, "synced": False, "error": "No API key configured for provider."}
        key_to_use = keys[0]["key"]

    models = prov.list_models(key_to_use)
    ts = save_provider_models_db(pid, models, db_path=db_path)
    rec = prov.pick_recommended_models(models)
    live_ids = {m["id"] for m in models}

    changed = False
    if not pr.get("active"):
        pr["active"] = pid
        changed = True

    is_auto = str(p_cfg.get("pinned_mode") or "auto") == "auto"
    if is_auto or not p_cfg.get("pinned_models"):
        if rec.get("pinned_models") and p_cfg.get("pinned_models") != rec["pinned_models"]:
            p_cfg["pinned_models"] = list(rec["pinned_models"])
            changed = True
    else:
        # Manual mode: prune retired IDs that vanished from the live API
        kept = [m for m in p_cfg.get("pinned_models", []) if m in live_ids]
        if not kept and rec.get("pinned_models"):
            kept = list(rec["pinned_models"])
        if kept != p_cfg.get("pinned_models"):
            p_cfg["pinned_models"] = kept
            changed = True

    # In Auto mode, also advance default/specialized models when they fall behind the current generation lineup
    cur_def = str(p_cfg.get("default_model") or "").strip()
    rec_def = str(rec.get("default_model") or "").strip()
    if rec_def and (not cur_def or (live_ids and cur_def not in live_ids) or (is_auto and cur_def not in p_cfg.get("pinned_models", []))):
        p_cfg["default_model"] = rec_def
        changed = True
    for field in ("image_model", "voice_model", "deep_research_agent"):
        cur_v = str(p_cfg.get(field) or "").strip()
        rec_v = str(rec.get(field) or "").strip()
        if rec_v and (not cur_v or (live_ids and cur_v not in live_ids) or (is_auto and cur_v != rec_v)):
            p_cfg[field] = rec_v
            changed = True

    if changed and save_cfg_changes and cfg is None:
        save_ai_cfg(c)

    return {
        "ok": True,
        "synced": True,
        "count": len(models),
        "synced_ts": ts,
        "provider": pid,
        "models": models,
        "recommended": rec,
        "cfg_updated": changed,
    }


def short_model_name(model_id: str, cfg: dict[str, Any] | None = None, provider_id: str = "") -> str:
    mid = str(model_id or "").strip()
    if not mid:
        return "—"
    for m in get_available_models(cfg, provider_id=provider_id):
        if m["id"] == mid and m.get("short"):
            return str(m["short"])
    s = re.sub(r"^models/", "", mid)
    s = re.sub(r"^(gemini|claude|gpt)-", "", s)
    s = re.sub(r"-preview(-\d{2}-\d{4})?$", "", s)
    return " ".join(w.capitalize() if not w[0].isdigit() else w for w in s.split("-")[:3]) or mid


# ---------------------------------------------------------------------------
# SSH Host Discovery (~/.ssh/config + saved permissions)
# ---------------------------------------------------------------------------

def discover_ssh_hosts(cfg: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    c = cfg if cfg is not None else load_ai_cfg()
    saved_map: dict[str, dict[str, Any]] = dict(c.get("permissions", {}).get("ssh_hosts") or {})
    parsed: dict[str, dict[str, Any]] = {}

    ssh_cfg = Path.home() / ".ssh" / "config"
    if ssh_cfg.is_file():
        cur_aliases: list[str] = []
        try:
            for raw_ln in ssh_cfg.read_text(encoding="utf-8", errors="ignore").splitlines():
                ln = raw_ln.split("#", 1)[0].strip()
                if not ln:
                    continue
                parts = ln.split(None, 1)
                if len(parts) < 2:
                    continue
                key, val = parts[0].lower(), parts[1].strip()
                if key == "host":
                    cur_aliases = [a for a in val.split() if a and not any(ch in a for ch in "*?!")]
                    for a in cur_aliases:
                        parsed.setdefault(a, {"alias": a, "hostname": a, "user": "", "port": 22, "source": "ssh_config"})
                elif cur_aliases:
                    for a in cur_aliases:
                        if key == "hostname":
                            parsed[a]["hostname"] = val
                        elif key == "user":
                            parsed[a]["user"] = val
                        elif key == "port":
                            try:
                                parsed[a]["port"] = int(val)
                            except ValueError:
                                pass
        except OSError:
            pass

    all_aliases = sorted(set(parsed.keys()) | set(saved_map.keys()))
    out: list[dict[str, Any]] = []
    for alias in all_aliases:
        base = dict(parsed.get(alias) or {"alias": alias, "hostname": alias, "user": "", "port": 22, "source": "custom"})
        sv = saved_map.get(alias) if isinstance(saved_map.get(alias), dict) else {}
        perm = str(sv.get("perm") or "off")
        if perm not in PERM_LEVELS:
            perm = "off"
        base["perm"] = perm
        if sv.get("hostname"):
            base["hostname"] = str(sv["hostname"])
        if sv.get("user"):
            base["user"] = str(sv["user"])
        if sv.get("port"):
            try:
                base["port"] = int(sv["port"])
            except (TypeError, ValueError):
                pass
        base["custom"] = alias not in parsed
        out.append(base)
    return out


# ---------------------------------------------------------------------------
# Skills & Contexts Loader (.md files)
# ---------------------------------------------------------------------------

def _iter_skill_dirs(cfg: dict[str, Any]) -> list[tuple[Path, str]]:
    dirs: list[tuple[Path, str]] = []
    for p in find_all_package_files("share", "ai", "skills"):
        dirs.append((Path(p), "builtin"))
    sys_dir = Path("/usr/share/ncui/ai/skills")
    if sys_dir.is_dir():
        dirs.append((sys_dir, "builtin"))
    dirs.append((AI_SKILLS_USER_DIR, "user"))
    for extra in cfg.get("context", {}).get("extra_skill_dirs") or []:
        ep = Path(os.path.expanduser(str(extra)))
        if ep.is_dir():
            dirs.append((ep, "extra"))
    return dirs


def _parse_skill_file(fpath: Path, source: str) -> dict[str, Any] | None:
    try:
        raw = fpath.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return None
    sid = fpath.stem
    title = sid.replace("_", " ").replace("-", " ").title()
    desc = ""
    body = raw.strip()
    if raw.startswith("---"):
        parts = raw.split("---", 2)
        if len(parts) == 3:
            fm, body = parts[1], parts[2].strip()
            for ln in fm.splitlines():
                if ":" in ln:
                    k, v = ln.split(":", 1)
                    kl = k.strip().lower()
                    vl = v.strip().strip('"').strip("'")
                    if kl == "name" and vl:
                        title = vl
                    elif kl == "description" and vl:
                        desc = vl
                    elif kl == "id" and vl:
                        sid = vl
    if not desc:
        for ln in body.splitlines():
            s = ln.strip().lstrip("#").strip()
            if s:
                desc = s[:110]
                break
    return {
        "id": sid,
        "title": title,
        "desc": desc,
        "path": str(fpath),
        "source": source,
        "content": body,
    }


_SKILLS_CACHE: dict[str, Any] = {"sig": None, "items": []}


def list_skills(cfg: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    c = cfg if cfg is not None else load_ai_cfg()
    enabled = set(c.get("context", {}).get("enabled_skills") or [])
    dirs = _iter_skill_dirs(c)
    sig_parts: list[tuple[str, str, float]] = []
    for sdir, src in dirs:
        mt = 0.0
        if sdir.is_dir():
            try:
                mt = sdir.stat().st_mtime
            except OSError:
                mt = 0.0
        sig_parts.append((str(sdir), src, mt))
    sig = tuple(sig_parts)

    if _SKILLS_CACHE["sig"] == sig:
        base_items = _SKILLS_CACHE["items"]
    else:
        by_id: dict[str, dict[str, Any]] = {}
        for sdir, src in dirs:
            if not sdir.is_dir():
                continue
            for f in sorted(sdir.glob("*.md")):
                sk = _parse_skill_file(f, src)
                if sk:
                    by_id[sk["id"]] = sk
            # Also support nested <name>/SKILL.md convention
            for sub_md in sorted(sdir.glob("*/SKILL.md")):
                sk = _parse_skill_file(sub_md, src)
                if sk:
                    if sk["id"] == "SKILL":
                        sk["id"] = sub_md.parent.name
                    by_id[sk["id"]] = sk
        base_items = list(by_id.values())
        _SKILLS_CACHE["sig"] = sig
        _SKILLS_CACHE["items"] = base_items

    out: list[dict[str, Any]] = []
    for item in base_items:
        rec = dict(item)
        rec["enabled"] = rec["id"] in enabled
        out.append(rec)
    return out


_LIVE_CONTEXT_CACHE: dict[str, Any] = {"mtime": 0.0, "text": ""}


def read_live_context_md(max_bytes: int = 32_768, path: Path | None = None) -> str:
    """Read live `~/.config/ncui/ai/context.md` (bounded, last-good cache fallback on transient read errors)."""
    p = path or AI_CONTEXT_MD_PATH
    if not p.is_file():
        return ""
    try:
        st = p.stat()
        if path is None and st.st_mtime == _LIVE_CONTEXT_CACHE["mtime"] and _LIVE_CONTEXT_CACHE["text"]:
            return str(_LIVE_CONTEXT_CACHE["text"])
        with p.open("rb") as fh:
            raw = fh.read(max_bytes)
        txt = raw.decode("utf-8", errors="replace").strip()
        if st.st_size > max_bytes:
            txt += "\n...[context.md truncated at 32 KiB]"
        if path is None:
            _LIVE_CONTEXT_CACHE["mtime"] = st.st_mtime
            _LIVE_CONTEXT_CACHE["text"] = txt
        return txt
    except OSError:
        return str(_LIVE_CONTEXT_CACHE["text"]) if path is None else ""


def compose_system_prompt(
    cfg: dict[str, Any],
    guided_learning: bool = False,
    progressive_skills: bool = True,
) -> str:
    """Compose a strictly deterministic, byte-stable systemInstruction for Gemini prompt caching."""
    parts: list[str] = [
        "You are NC-AI, the native system assistant integrated into NC-UI on Arch Linux.",
        "Respond concisely, clearly, and in the user's language (Italian or English matching the prompt).",
    ]
    if cfg.get("context", {}).get("enable_ncui_deeplinks", True):
        parts.append(
            "When directing the user to an NC-UI Control Center page, you may emit clickable deep-links using "
            "the exact format `[Open <Label>](ncui:open_cc:<section>:<subtab>)`, e.g. "
            "`[Open Firewall Rules](ncui:open_cc:firewall:rules)`, `[Open Snapshots](ncui:open_cc:telemetry:snapshots)`, "
            "`[Open Displays](ncui:open_cc:display:monitors)`, `[Open AI Assistant](ncui:open_cc:windows:ai)`."
        )

    skills = sorted(list_skills(cfg), key=lambda s: str(s.get("id") or ""))
    if progressive_skills:
        catalog_lines: list[str] = []
        for sk in skills:
            if guided_learning and sk["id"] == "guided_learning":
                parts.append(f"\n## Skill: {sk['title']}\n{sk['content']}")
            elif sk["enabled"]:
                desc = str(sk.get("desc") or "").strip()
                catalog_lines.append(f"- `{sk['id']}` ({sk['title']}): {desc}")
        if catalog_lines:
            parts.append(
                "\n## Available System Skills (Progressive Disclosure)\n"
                "Call `load_skill(name)` when a request matches one of these guides:\n"
                + "\n".join(catalog_lines)
            )
    else:
        for sk in skills:
            if sk["enabled"] or (guided_learning and sk["id"] == "guided_learning"):
                parts.append(f"\n## Skill: {sk['title']}\n{sk['content']}")

    custom = str(cfg.get("context", {}).get("custom_system_prompt") or "").strip()
    if custom:
        parts.append(f"\n## User Instructions\n{custom}")

    perms = cfg.get("permissions", {})
    local_p = perms.get("local", "off")
    ssh_enabled = sorted(
        [h for h in discover_ssh_hosts(cfg) if h["perm"] != "off"],
        key=lambda h: str(h.get("alias") or ""),
    )
    if local_p != "off" or ssh_enabled:
        tgt_desc = []
        if local_p != "off":
            tgt_desc.append(f"- `local` (host machine, permission={local_p})")
        for h in ssh_enabled:
            tgt_desc.append(f"- `ssh:{h['alias']}` ({h['hostname']}, permission={h['perm']})")
        parts.append(
            "\n## Observable Tmux Execution Policy\n"
            "You have access to the `run_in_tmux` tool. Every command executes strictly inside an isolated, "
            "user-observable tmux lane (`tmux -S ncui-ai`). Never attempt to spawn external GUI terminals, "
            "escape into other tmux servers, or detach background daemons. Available targets:\n"
            + "\n".join(tgt_desc)
        )
    return "\n\n".join(parts)


# ---------------------------------------------------------------------------
# Lightweight Markdown Memory Store (`~/.config/ncui/ai/memory/*.md`, 0600)
# ---------------------------------------------------------------------------

_MEM_CAT_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
_MEM_MAX_BYTES = 32_768


def _memory_path(category: str, memory_dir: Path | None = None) -> Path | None:
    cat = str(category or "").strip().lower()
    if not _MEM_CAT_RE.fullmatch(cat):
        return None
    root = (memory_dir or AI_MEMORY_DIR).resolve()
    cand = (root / f"{cat}.md").resolve()
    try:
        cand.relative_to(root)
    except ValueError:
        return None
    return cand


def list_memory_files(memory_dir: Path | None = None) -> list[str]:
    root = memory_dir or AI_MEMORY_DIR
    if not root.is_dir():
        return []
    return sorted(p.stem for p in root.glob("*.md") if _MEM_CAT_RE.fullmatch(p.stem))


def read_memory_file(category: str, memory_dir: Path | None = None) -> str | None:
    p = _memory_path(category, memory_dir)
    if p is None or not p.is_file():
        return None
    try:
        return p.read_bytes()[:_MEM_MAX_BYTES].decode("utf-8", errors="replace").strip()
    except OSError:
        return None


def save_memory_file(category: str, note: str, *, append: bool = True, memory_dir: Path | None = None) -> tuple[bool, str]:
    p = _memory_path(category, memory_dir)
    if p is None:
        return False, "Invalid memory category (allowed: lowercase [a-z0-9_-], max 32 chars)."
    body = str(note or "").strip()
    if not body:
        return False, "Empty memory note."
    p.parent.mkdir(parents=True, exist_ok=True)
    if append and p.is_file():
        old = p.read_text(encoding="utf-8", errors="replace").strip()
        combined = f"{old}\n- {body}\n" if old else f"- {body}\n"
    else:
        combined = body + "\n"
    if len(combined.encode("utf-8")) > _MEM_MAX_BYTES:
        return False, "Memory file exceeds 32 KiB cap."
    _atomic_write_text(p, combined, mode=0o600)
    return True, str(p)


def delete_memory_file(category: str, memory_dir: Path | None = None) -> bool:
    p = _memory_path(category, memory_dir)
    if p is None or not p.is_file():
        return False
    try:
        p.unlink()
        return True
    except OSError:
        return False


# ---------------------------------------------------------------------------
# Chat Session Store (Unified SQLite WAL + FTS5 via `core.ai_store`)
# ---------------------------------------------------------------------------

def create_session(title: str = "", ephemeral: bool = False) -> dict[str, Any]:
    sid = f"s_{int(time.time())}_{secrets.token_hex(3)}"
    meta = {
        "id": sid,
        "title": title or "New Chat",
        "created_ts": int(time.time()),
        "updated_ts": int(time.time()),
        "ephemeral": bool(ephemeral),
        "messages": [],
    }
    if not ephemeral:
        save_session(meta)
    return meta


def save_session(sess: dict[str, Any]) -> None:
    if sess.get("ephemeral"):
        return
    from core.ai_store import save_session_db
    save_session_db(sess)


def load_session(session_id: str) -> dict[str, Any] | None:
    from core.ai_store import load_session_db
    return load_session_db(session_id)


def list_sessions(limit: int = 30) -> list[dict[str, Any]]:
    from core.ai_store import list_sessions_db
    return list_sessions_db(limit=limit)


def delete_session(session_id: str) -> bool:
    from core.ai_store import delete_session_db
    return delete_session_db(session_id)


# ---------------------------------------------------------------------------
# Status Snapshot (shared between worker, nc-bar pill, CC panel, and UI)
# ---------------------------------------------------------------------------

def read_runtime_status() -> dict[str, Any]:
    if not AI_STATUS_PATH.is_file():
        return {}
    try:
        data = json.loads(AI_STATUS_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def write_runtime_status(data: dict[str, Any]) -> None:
    ensure_runtime_dir()
    payload = dict(data)
    payload["ts"] = time.time()
    _atomic_write_text(AI_STATUS_PATH, json.dumps(payload, ensure_ascii=False), mode=0o600)


def find_ai_share_dir() -> Path:
    hit = find_package_file("share", "ai")
    if hit:
        return Path(hit)
    return Path("/usr/share/ncui/ai")
