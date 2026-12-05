#!/usr/bin/env python3
"""Control Center Engine for `TOOLS & UTILITIES -> AI Assistant` (`cc_engine_ai.py`)."""

from __future__ import annotations

import os
import re
import shlex
import socket
import subprocess
import threading
from pathlib import Path
from typing import Any

from core import probe
from core.ai_config import (
    AI_CONTEXT_MD_PATH,
    AI_MEMORY_DIR,
    AI_SKILLS_USER_DIR,
    BAR_GLOW_MODES,
    BAR_ICON_MAP,
    COLUMN_SIDES,
    PERM_LEVELS,
    PINNED_MODES,
    RUNTIME_DIR,
    THINKING_LEVELS,
    THINKING_VIS_MODES,
    TMUX_ANCHORS,
    TMUX_LAYOUTS,
    TMUX_MODES,
    WINDOW_MODES,
    add_api_key,
    discover_ssh_hosts,
    get_effective_model_prefs,
    get_provider_cfg,
    get_provider_tool_default,
    list_api_keys,
    list_skills,
    load_ai_cfg,
    remove_api_key,
    resolve_api_keys_for_request,
    save_ai_cfg,
    set_primary_api_key,
    set_provider_tool_default,
    sync_provider_models,
    toggle_api_key_enabled,
)
from core.ai_providers import discover_providers, get_provider_optional
from core.ai_security import (
    clear_saved_permissions,
    record_audit_event,
    remove_saved_permission,
    verify_audit_chain,
)
from core.ai_tmux import get_tmux_broker, probe_isolation_caps
from core.ai_worker import is_worker_alive, worker_request
from core.config import refresh_bar_modules
from core.i18n import t
from core.paths import find_bin
from core.state import STATE
from ui.kit import set_feedback, set_slider_meta_value


def _set_fb(ok: bool, msg: str) -> None:
    set_feedback("cc_ai", ok, msg)


def _refresh_panel(cc_panel) -> None:
    if cc_panel and cc_panel.shell:
        cc_panel.shell.refresh_view()


def _spawn_nc_ai(*args: str) -> bool:
    nc_ai = find_bin("nc-ai")
    if not nc_ai:
        return False
    probe.spawn_bg([nc_ai, *args])
    return True


def _notify_ai_ui_reload() -> None:
    """Ask a running nc-ai window (if open) to reload geometry/layout live."""
    sock_p = RUNTIME_DIR / "ui.sock"
    if not sock_p.exists():
        return

    def _bg() -> None:
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.settimeout(0.35)
                s.connect(str(sock_p))
                s.sendall(b'{"action":"reload_layout"}\n')
        except OSError:
            pass

    threading.Thread(target=_bg, daemon=True).start()


def _save_debounced(cfg: dict[str, Any]) -> None:
    def _commit() -> None:
        save_ai_cfg(cfg)
        _notify_ai_ui_reload()

    probe.enqueue_latest("cc_ai_save_cfg", _commit, debounce_ms=130)


def handle_cc_ai_link(cc_panel, uri: str) -> bool:
    res = _dispatch_cc_ai_link(cc_panel, uri)
    if res is False:
        return False
    if res is True:
        _refresh_panel(cc_panel)
    return True


def _dispatch_cc_ai_link(cc_panel, uri: str) -> str | bool:
    if not uri.startswith("cc_ai:"):
        return False
    act = uri[len("cc_ai:"):]
    cfg = load_ai_cfg()

    # --- Quick launches ---
    if act == "open_chat":
        if not _spawn_nc_ai("open"):
            _set_fb(False, t("cc_ai.fb_no_bin"))
        else:
            _set_fb(True, t("cc_ai.fb_chat_opened"))
        return True

    if act == "toggle_tmux":
        if not _spawn_nc_ai("tmux"):
            _set_fb(False, t("cc_ai.fb_no_bin"))
        return True

    # --- Provider & Models (per-provider [providers.<id>]) ---
    active_pid = str(cfg["provider"].get("active") or "gemini").strip() or "gemini"
    p_cfg = get_provider_cfg(cfg, active_pid)

    if act.startswith("provider:"):
        pid = act.split(":", 1)[1].strip()
        if pid in discover_providers():
            cfg["provider"]["active"] = pid
            get_provider_cfg(cfg, pid)
            save_ai_cfg(cfg)
            _notify_ai_ui_reload()
            _set_fb(True, t("cc_ai.fb_saved"))
        return True

    if act.startswith("model:"):
        mid = act.split(":", 1)[1].strip()
        p_cfg["default_model"] = mid
        if mid not in p_cfg["pinned_models"]:
            p_cfg["pinned_models"].append(mid)
        save_ai_cfg(cfg)
        _notify_ai_ui_reload()
        _set_fb(True, t("cc_ai.fb_model_set", p0=mid))
        return True

    if act.startswith("pin_model:"):
        mid = act.split(":", 1)[1].strip()
        prefs = get_effective_model_prefs(cfg, active_pid)
        p_cfg = get_provider_cfg(cfg, active_pid)
        pinned = list(prefs.get("pinned_models") or [])
        if mid in pinned:
            if len(pinned) <= 1:
                _set_fb(False, t("cc_ai.fb_pin_min_one"))
                return True
            pinned.remove(mid)
            if p_cfg.get("default_model") == mid:
                p_cfg["default_model"] = pinned[0]
            _set_fb(True, t("cc_ai.fb_model_unpinned", p0=mid))
        else:
            pinned.append(mid)
            _set_fb(True, t("cc_ai.fb_model_pinned", p0=mid))
        p_cfg["pinned_models"] = pinned
        p_cfg["pinned_mode"] = "manual"
        save_ai_cfg(cfg)
        _notify_ai_ui_reload()
        return True

    if act.startswith("auto_sync:"):
        cfg["provider"]["auto_sync_models"] = (act.split(":", 1)[1] == "1")
        save_ai_cfg(cfg)
        return True

    if act.startswith("pin_mode:"):
        pm = act.split(":", 1)[1].strip()
        if pm in PINNED_MODES:
            prefs = get_effective_model_prefs(cfg, active_pid)
            p_cfg = get_provider_cfg(cfg, active_pid)
            p_cfg["pinned_mode"] = pm
            if pm == "auto":
                p_cfg["pinned_models"] = list(prefs.get("pinned_models") or [])
                if prefs.get("default_model"):
                    p_cfg["default_model"] = str(prefs["default_model"])
                _set_fb(True, t("cc_ai.fb_pin_mode_auto"))
            elif not p_cfg.get("pinned_models"):
                p_cfg["pinned_models"] = list(prefs.get("pinned_models") or [])
            save_ai_cfg(cfg)
            _notify_ai_ui_reload()
        return True

    if act.startswith("think_lvl:"):
        lvl = act.split(":", 1)[1].strip()
        if lvl in THINKING_LEVELS:
            p_cfg["thinking_level"] = lvl
            save_ai_cfg(cfg)
            _notify_ai_ui_reload()
        return True

    if act.startswith("failover429:"):
        p_cfg["auto_failover_429"] = (act.split(":", 1)[1] == "1")
        save_ai_cfg(cfg)
        return True

    if act.startswith("prov_tool:"):
        tid = act.split(":", 1)[1].strip()
        prov = get_provider_optional(active_pid)
        cur_v = get_provider_tool_default(cfg, prov, tid)
        set_provider_tool_default(cfg, active_pid, tid, not cur_v)
        save_ai_cfg(cfg)
        _notify_ai_ui_reload()
        return True

    if act.startswith("prov_opt:"):
        rest = act.split(":", 1)[1]
        if ":" in rest:
            okey, oval = rest.split(":", 1)
            p_cfg.setdefault("options", {})[okey] = oval
            save_ai_cfg(cfg)
            _notify_ai_ui_reload()
        return True

    if act.startswith("prov_opt_prompt:"):
        okey = act.split(":", 1)[1].strip()
        prov = get_provider_optional(active_pid)
        meta = next((o for o in (getattr(prov, "extra_settings", ()) or ()) if o.get("key") == okey), {})
        olbl = t(str(meta["label_key"])) if meta.get("label_key") else str(meta.get("label") or okey)
        cc_panel.request_prompt(
            f"cc_ai:prov_opt:{okey}",
            str(meta.get("placeholder") or t("cc_ai.ph_provider_opt", p0=olbl)),
            initial_text=str((p_cfg.get("options") or {}).get(okey) or meta.get("default") or ""),
            title=olbl,
        )
        return "prompt"

    if act == "sync_models":
        prov_id = active_pid
        prov = get_provider_optional(prov_id)
        if prov is None:
            _set_fb(False, t("cc_ai.fb_no_provider"))
            return True
        if getattr(prov, "auth_mode", "api_key") == "api_key":
            keys = resolve_api_keys_for_request(prov_id)
            if not keys:
                _set_fb(False, t("cc_ai.fb_no_key"))
                return True
        _set_fb(True, t("cc_ai.fb_syncing_models"))

        def _bg_sync() -> None:
            try:
                res = sync_provider_models(prov_id, force=True)
                if res.get("ok"):
                    _set_fb(True, t("cc_ai.fb_models_synced", p0=int(res.get("count") or 0)))
                else:
                    _set_fb(False, str(res.get("error") or "sync failed")[:180])
            except Exception as exc:
                _set_fb(False, str(exc)[:180])
            from gi.repository import GLib
            GLib.idle_add(lambda: (_refresh_panel(cc_panel), False)[1])

        threading.Thread(target=_bg_sync, daemon=True).start()
        return True

    if act == "key_add_prompt":
        cc_panel.request_prompt(
            "cc_ai:key_add_label",
            t("cc_ai.ph_key_label"),
            initial_text="",
            title=t("cc_ai.prompt_key_label_title"),
        )
        return "prompt"

    if act.startswith("key_primary:"):
        kid = act.split(":", 1)[1]
        if set_primary_api_key(kid):
            _set_fb(True, t("cc_ai.fb_key_primary"))
        return True

    if act.startswith("key_toggle:"):
        kid = act.split(":", 1)[1]
        toggle_api_key_enabled(kid)
        return True

    if act.startswith("key_rm:"):
        kid = act.split(":", 1)[1]
        if remove_api_key(kid):
            _set_fb(True, t("cc_ai.fb_key_removed"))
        return True

    if act.startswith("spec_prompt:") or act in ("img_model_prompt", "voice_model_prompt", "dr_agent_prompt"):
        legacy_map = {
            "img_model_prompt": "image_model",
            "voice_model_prompt": "voice_model",
            "dr_agent_prompt": "deep_research_agent",
        }
        skey = legacy_map.get(act) or act.split(":", 1)[1].strip()
        prov = get_provider_optional(active_pid)
        slots = prov.get_specialized_slots() if prov else []
        meta = next((s for s in slots if s.get("key") == skey), {})
        slbl = t(str(meta["label_key"])) if meta.get("label_key") else str(meta.get("label") or skey)
        ph = str(meta.get("placeholder") or "")
        cc_panel.request_prompt(
            f"cc_ai:spec_slot:{skey}",
            ph,
            initial_text=str(p_cfg.get(skey, "")),
            title=slbl,
        )
        return "prompt"

    # --- Interface & Window Behavior ---
    if act.startswith("win_mode:"):
        m = act.split(":", 1)[1]
        if m in WINDOW_MODES:
            cfg["ui"]["window_mode"] = m
            save_ai_cfg(cfg)
            _notify_ai_ui_reload()
        return True

    if act.startswith("col_side:"):
        s = act.split(":", 1)[1]
        if s in COLUMN_SIDES:
            cfg["ui"]["column_side"] = s
            save_ai_cfg(cfg)
            _notify_ai_ui_reload()
        return True

    if act.startswith("col_width:"):
        try:
            v = max(380, min(1100, int(act.split(":", 1)[1])))
        except ValueError:
            return True
        cfg["ui"]["column_width_px"] = v
        STATE.set("cc_ai", "column_width_px", v, immediate=False)
        set_slider_meta_value("cc_ai:col_width", v)
        _save_debounced(cfg)
        cc_panel.request_throttled_refresh()
        return "throttled"

    if act.startswith("pop_width:"):
        try:
            v = max(420, min(900, int(act.split(":", 1)[1])))
        except ValueError:
            return "throttled"
        cfg["ui"]["popup_width_px"] = v
        STATE.set("cc_ai", "popup_width_px", v, immediate=False)
        set_slider_meta_value("cc_ai:pop_width", v)
        _save_debounced(cfg)
        cc_panel.request_throttled_refresh()
        return "throttled"

    if act.startswith("pop_height:"):
        try:
            v = max(420, min(1100, int(act.split(":", 1)[1])))
        except ValueError:
            return "throttled"
        cfg["ui"]["popup_height_px"] = v
        STATE.set("cc_ai", "popup_height_px", v, immediate=False)
        set_slider_meta_value("cc_ai:pop_height", v)
        _save_debounced(cfg)
        cc_panel.request_throttled_refresh()
        return "throttled"

    if act.startswith("composer_max_h:"):
        try:
            v = max(80, min(480, int(act.split(":", 1)[1])))
        except ValueError:
            return "throttled"
        cfg["ui"]["composer_max_height_px"] = v
        STATE.set("cc_ai", "composer_max_height_px", v, immediate=False)
        set_slider_meta_value("cc_ai:composer_max_h", v)
        _save_debounced(cfg)
        cc_panel.request_throttled_refresh()
        return "throttled"

    if act.startswith("think_vis:"):
        v = act.split(":", 1)[1]
        if v in THINKING_VIS_MODES:
            cfg["ui"]["thinking_visibility"] = v
            save_ai_cfg(cfg)
            _notify_ai_ui_reload()
        return True

    if act.startswith("bar_icon:"):
        ic = act.split(":", 1)[1]
        if ic in BAR_ICON_MAP:
            cfg["ui"]["bar_icon"] = ic
            save_ai_cfg(cfg)
            refresh_bar_modules(["custom/ai"])
        return True

    if act.startswith("bar_glow:"):
        g = act.split(":", 1)[1]
        if g in BAR_GLOW_MODES:
            cfg["ui"]["bar_glow"] = g
            save_ai_cfg(cfg)
            refresh_bar_modules(["custom/ai"])
        return True

    if act.startswith("ephemeral:"):
        cfg["ui"]["ephemeral_default"] = (act.split(":", 1)[1] == "1")
        save_ai_cfg(cfg)
        return True

    if act.startswith("voice_en:"):
        cfg["tools"]["voice_enabled"] = (act.split(":", 1)[1] == "1")
        save_ai_cfg(cfg)
        _notify_ai_ui_reload()
        return True

    if act.startswith("guided_def:"):
        cfg["tools"]["default_guided_learning"] = (act.split(":", 1)[1] == "1")
        save_ai_cfg(cfg)
        _notify_ai_ui_reload()
        return True

    if act.startswith("def_tool:"):
        tk = act.split(":", 1)[1]
        key_map = {
            "search": "default_google_search",
            "url": "default_url_context",
            "code": "default_code_exec",
            "guided": "default_guided_learning",
        }
        if tk in key_map:
            cfg["tools"][key_map[tk]] = not bool(cfg["tools"].get(key_map[tk], False))
            save_ai_cfg(cfg)
            _notify_ai_ui_reload()
        return True

    # --- Retractable Tmux Drawer ---
    if act.startswith("tmux_mode:"):
        m = act.split(":", 1)[1]
        if m in TMUX_MODES:
            cfg["tmux_drawer"]["mode"] = m
            save_ai_cfg(cfg)
            _notify_ai_ui_reload()
        return True

    if act.startswith("tmux_anchor:"):
        a = act.split(":", 1)[1]
        if a in TMUX_ANCHORS:
            cfg["tmux_drawer"]["anchor"] = a
            save_ai_cfg(cfg)
            _notify_ai_ui_reload()
        return True

    if act.startswith("tmux_layout:"):
        ly = act.split(":", 1)[1]
        if ly in TMUX_LAYOUTS:
            cfg["tmux_drawer"]["layout"] = ly
            save_ai_cfg(cfg)
        return True

    if act.startswith("tmux_auto_open:"):
        cfg["tmux_drawer"]["auto_open_on_exec"] = (act.split(":", 1)[1] == "1")
        save_ai_cfg(cfg)
        return True

    if act.startswith("tmux_font:"):
        try:
            fpt = max(7.5, min(14.0, float(act.split(":", 1)[1])))
        except ValueError:
            return True
        cfg["tmux_drawer"]["font_size_pt"] = fpt
        save_ai_cfg(cfg)
        _notify_ai_ui_reload()
        return True

    if act.startswith("tmux_width:"):
        try:
            v = max(320, min(1380, int(act.split(":", 1)[1])))
        except ValueError:
            return True
        cfg["tmux_drawer"]["width_px"] = v
        STATE.set("cc_ai", "tmux_width_px", v, immediate=False)
        set_slider_meta_value("cc_ai:tmux_width", v)
        _save_debounced(cfg)
        cc_panel.request_throttled_refresh()
        return "throttled"

    if act.startswith("tmux_height:"):
        try:
            v = max(25, min(95, int(act.split(":", 1)[1])))
        except ValueError:
            return "throttled"
        cfg["tmux_drawer"]["height_pct"] = v
        STATE.set("cc_ai", "tmux_height_pct", v, immediate=False)
        set_slider_meta_value("cc_ai:tmux_height", v)
        _save_debounced(cfg)
        cc_panel.request_throttled_refresh()
        return "throttled"

    # --- Skills & Contexts ---
    if act.startswith("deeplinks:"):
        cfg["context"]["enable_ncui_deeplinks"] = (act.split(":", 1)[1] == "1")
        save_ai_cfg(cfg)
        return True

    if act == "custom_prompt_edit":
        cc_panel.request_prompt(
            "cc_ai:custom_prompt",
            t("cc_ai.ph_custom_prompt"),
            initial_text=str(cfg["context"].get("custom_system_prompt", "")),
            title=t("cc_ai.kv_custom_prompt"),
        )
        return "prompt"

    if act == "custom_prompt_clear":
        cfg["context"]["custom_system_prompt"] = ""
        save_ai_cfg(cfg)
        return True

    if act.startswith("skill_toggle:"):
        sid = act.split(":", 1)[1]
        en = list(cfg["context"].get("enabled_skills") or [])
        if sid in en:
            en.remove(sid)
        else:
            en.append(sid)
        cfg["context"]["enabled_skills"] = en
        save_ai_cfg(cfg)
        return True

    if act == "skill_new_prompt":
        cc_panel.request_prompt(
            "cc_ai:skill_new",
            t("cc_ai.ph_skill_new"),
            initial_text="",
            title=t("cc_ai.prompt_skill_new_title"),
        )
        return "prompt"

    if act.startswith("skill_open:"):
        sid = act.split(":", 1)[1]
        sk = next((s for s in list_skills(cfg) if s["id"] == sid), None)
        if sk and os.path.isfile(sk["path"]):
            probe.spawn_bg(["xdg-open", sk["path"]])
        return True

    if act.startswith("skill_rm:"):
        sid = act.split(":", 1)[1]
        sk = next((s for s in list_skills(cfg) if s["id"] == sid and s["source"] == "user"), None)
        if sk:
            try:
                Path(sk["path"]).unlink(missing_ok=True)
                en = [x for x in (cfg["context"].get("enabled_skills") or []) if x != sid]
                cfg["context"]["enabled_skills"] = en
                save_ai_cfg(cfg)
                _set_fb(True, t("cc_ai.fb_skill_removed", p0=sid))
            except OSError as exc:
                _set_fb(False, str(exc))
        return True

    if act == "open_skills_dir":
        AI_SKILLS_USER_DIR.mkdir(parents=True, exist_ok=True)
        probe.spawn_bg(["xdg-open", str(AI_SKILLS_USER_DIR)])
        return True

    if act == "open_context_md":
        AI_CONTEXT_MD_PATH.parent.mkdir(parents=True, exist_ok=True)
        if not AI_CONTEXT_MD_PATH.is_file():
            AI_CONTEXT_MD_PATH.write_text(
                "# NC-AI Live Context\n"
                "# Updated automatically or manually; injected at turn-time without breaking Gemini prompt cache.\n",
                encoding="utf-8",
            )
        probe.spawn_bg(["xdg-open", str(AI_CONTEXT_MD_PATH)])
        return True

    if act == "open_memory_dir":
        AI_MEMORY_DIR.mkdir(parents=True, exist_ok=True)
        probe.spawn_bg(["xdg-open", str(AI_MEMORY_DIR)])
        return True

    if act == "audit_verify":
        ok_c, cnt, brk = verify_audit_chain()
        if ok_c:
            _set_fb(True, t("cc_ai.fb_audit_valid", p0=cnt))
        else:
            _set_fb(False, t("cc_ai.fb_audit_broken", p0=brk))
        return True

    if act.startswith("saved_perm_rm:"):
        try:
            rid = int(act.split(":", 1)[1])
        except ValueError:
            return True
        if remove_saved_permission(rid):
            _set_fb(True, t("cc_ai.fb_perm_removed"))
        return True

    if act == "saved_perms_clear":
        n = clear_saved_permissions()
        _set_fb(True, t("cc_ai.fb_perms_cleared", p0=n))
        return True

    if act == "img_dir_prompt":
        cc_panel.request_prompt(
            "cc_ai:img_dir",
            "~/Pictures/nc-ai",
            initial_text=str(cfg["tools"].get("save_images_dir", "~/Pictures/nc-ai")),
            title=t("cc_ai.kv_images_dir"),
        )
        return "prompt"

    if act == "dr_dir_prompt":
        cc_panel.request_prompt(
            "cc_ai:dr_dir",
            "~/Documents/nc-ai-research",
            initial_text=str(cfg["tools"].get("save_research_dir", "~/Documents/nc-ai-research")),
            title=t("cc_ai.kv_research_dir"),
        )
        return "prompt"

    # --- Permissions, Sandbox & SSH ---
    if act.startswith("perm_local:"):
        p = act.split(":", 1)[1]
        if p in PERM_LEVELS:
            old_p = str(cfg["permissions"].get("local", "off"))
            cfg["permissions"]["local"] = p
            save_ai_cfg(cfg)
            try:
                record_audit_event("local", "perm_change", f"{old_p} -> {p}", "changed")
            except Exception:
                pass
            _set_fb(True, t("cc_ai.fb_local_perm", p0=p.upper()))
        return True

    if act.startswith("use_bwrap:"):
        cfg["permissions"]["use_bwrap"] = (act.split(":", 1)[1] == "1")
        save_ai_cfg(cfg)
        return True

    if act.startswith("use_cgroup:"):
        cfg["permissions"]["use_cgroup"] = (act.split(":", 1)[1] == "1")
        save_ai_cfg(cfg)
        return True

    if act.startswith("allow_display:"):
        cfg["permissions"]["allow_display_in_lanes"] = (act.split(":", 1)[1] == "1")
        save_ai_cfg(cfg)
        return True

    if act.startswith("cmd_timeout:"):
        try:
            cfg["permissions"]["command_timeout_s"] = max(15, min(900, int(act.split(":", 1)[1])))
            save_ai_cfg(cfg)
        except ValueError:
            pass
        return True

    if act.startswith("idle_timeout:"):
        try:
            raw_v = int(act.split(":", 1)[1])
            cfg["permissions"]["idle_timeout_s"] = 0 if raw_v <= 0 else max(5, min(300, raw_v))
            save_ai_cfg(cfg)
        except ValueError:
            pass
        return True

    if act.startswith("max_lanes:"):
        try:
            cfg["permissions"]["max_parallel_lanes"] = max(1, min(6, int(act.split(":", 1)[1])))
            save_ai_cfg(cfg)
        except ValueError:
            pass
        return True

    if act == "lanes_stop_all":
        n = get_tmux_broker().interrupt_all()
        _set_fb(True, t("cc_ai.fb_lanes_stopped", p0=n))
        return True

    if act == "lanes_kill_all":
        n = get_tmux_broker().kill_all_lanes()
        _set_fb(True, t("cc_ai.fb_lanes_killed", p0=n))
        return True

    if act.startswith("lane_kill:"):
        lid = act.split(":", 1)[1]
        get_tmux_broker().kill_lane(lid)
        return True

    if act.startswith("lane_stop:"):
        lid = act.split(":", 1)[1]
        get_tmux_broker().interrupt_lane(lid)
        return True

    if act.startswith("ssh_cycle:"):
        alias = act.split(":", 1)[1]
        hosts = {h["alias"]: h for h in discover_ssh_hosts(cfg)}
        cur_p = hosts.get(alias, {}).get("perm", "off")
        nxt = PERM_LEVELS[(PERM_LEVELS.index(cur_p) + 1) % len(PERM_LEVELS)] if cur_p in PERM_LEVELS else "off"
        ssh_map = dict(cfg["permissions"].get("ssh_hosts") or {})
        entry = dict(ssh_map.get(alias) or {})
        entry["perm"] = nxt
        ssh_map[alias] = entry
        cfg["permissions"]["ssh_hosts"] = ssh_map
        save_ai_cfg(cfg)
        try:
            record_audit_event(f"ssh:{alias}", "perm_change", f"{cur_p} -> {nxt}", "changed")
        except Exception:
            pass
        return True

    if act == "ssh_add_prompt":
        cc_panel.request_prompt(
            "cc_ai:ssh_add",
            t("cc_ai.ph_ssh_add"),
            initial_text="",
            title=t("cc_ai.prompt_ssh_add_title"),
        )
        return "prompt"

    if act.startswith("ssh_rm:"):
        alias = act.split(":", 1)[1]
        ssh_map = dict(cfg["permissions"].get("ssh_hosts") or {})
        if alias in ssh_map:
            del ssh_map[alias]
            cfg["permissions"]["ssh_hosts"] = ssh_map
            save_ai_cfg(cfg)
            _set_fb(True, t("cc_ai.fb_ssh_removed", p0=alias))
        return True

    if act.startswith("ssh_test:"):
        alias = act.split(":", 1)[1]
        hosts = {h["alias"]: h for h in discover_ssh_hosts(cfg)}
        hinfo = hosts.get(alias)
        if not hinfo:
            _set_fb(False, t("cc_ai.fb_ssh_unknown", p0=alias))
            return True
        _set_fb(True, t("cc_ai.fb_ssh_testing", p0=alias))

        def _bg_test() -> None:
            ssh_cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5"]
            if hinfo.get("custom"):
                if int(hinfo.get("port", 22)) != 22:
                    ssh_cmd.extend(["-p", str(hinfo["port"])])
                dest = f"{hinfo['user']}@{hinfo['hostname']}" if hinfo.get("user") else hinfo["hostname"]
                ssh_cmd.append(dest)
            else:
                ssh_cmd.append(alias)
            ssh_cmd.extend(["--", "hostname"])
            ok, out, err = probe.run_cmd_full(ssh_cmd, timeout=7.0)
            if ok:
                _set_fb(True, t("cc_ai.fb_ssh_ok", p0=alias, p1=(out or "").strip()))
            else:
                _set_fb(False, t("cc_ai.fb_ssh_fail", p0=alias, p1=(err or out or "failed").strip()[:120]))
            from gi.repository import GLib
            GLib.idle_add(lambda: (_refresh_panel(cc_panel), False)[1])

        threading.Thread(target=_bg_test, daemon=True).start()
        return True

    if act == "worker_restart":
        if is_worker_alive():
            worker_request({"cmd": "shutdown"}, timeout=1.5, auto_start=False)
        probe.spawn_bg([find_bin("nc-ai") or "nc-ai", "worker"])
        _set_fb(True, t("cc_ai.fb_worker_restarted"))
        return True

    return False


def handle_cc_ai_prompt(cc_panel, action_id: str, text: str) -> bool:
    res = _dispatch_cc_ai_prompt(cc_panel, action_id, text)
    if res is False:
        return False
    if res is True:
        _refresh_panel(cc_panel)
    return True


def _dispatch_cc_ai_prompt(cc_panel, action_id: str, text: str) -> str | bool:
    if not action_id.startswith("cc_ai:"):
        return False
    sub = action_id[len("cc_ai:"):]
    val = str(text or "").strip()
    cfg = load_ai_cfg()

    if sub == "key_add_label":
        STATE.set("cc_ai", "_pending_key_label", val or "Gemini", immediate=False)
        cc_panel.request_prompt(
            "cc_ai:key_add_secret",
            t("cc_ai.ph_key_secret"),
            initial_text="",
            secret=True,
            title=t("cc_ai.prompt_key_secret_title"),
            required=True,
        )
        return "prompt"

    if sub == "key_add_secret":
        if not val:
            _set_fb(False, t("cc_ai.fb_key_empty"))
            return True
        lbl = str(STATE.get("cc_ai", "_pending_key_label", "AI") or "AI")
        STATE.set("cc_ai", "_pending_key_label", "", immediate=False)
        prov_id = str(cfg["provider"].get("active") or "gemini")
        add_api_key(lbl, val, provider_id=prov_id)
        _set_fb(True, t("cc_ai.fb_key_added", p0=lbl))
        # Immediately auto-sync live model catalog in background when a new key is saved
        if bool(cfg["provider"].get("auto_sync_models", True)):
            threading.Thread(target=lambda: sync_provider_models(prov_id, force=True), daemon=True).start()
        return True

    active_pid = str(cfg["provider"].get("active") or "gemini").strip() or "gemini"
    p_cfg = get_provider_cfg(cfg, active_pid)

    if sub.startswith("spec_slot:") and val:
        skey = sub.split(":", 1)[1].strip()
        if skey in ("image_model", "voice_model", "deep_research_agent"):
            p_cfg[skey] = val
            save_ai_cfg(cfg)
            _set_fb(True, t("cc_ai.fb_saved"))
        return True

    if sub.startswith("prov_opt:") and val:
        okey = sub.split(":", 1)[1].strip()
        if okey:
            p_cfg.setdefault("options", {})[okey] = val
            save_ai_cfg(cfg)
            _notify_ai_ui_reload()
            _set_fb(True, t("cc_ai.fb_saved"))
        return True

    if sub == "img_model" and val:
        p_cfg["image_model"] = val
        save_ai_cfg(cfg)
        _set_fb(True, t("cc_ai.fb_saved"))
        return True

    if sub == "voice_model" and val:
        p_cfg["voice_model"] = val
        save_ai_cfg(cfg)
        _set_fb(True, t("cc_ai.fb_saved"))
        return True

    if sub == "dr_agent" and val:
        p_cfg["deep_research_agent"] = val
        save_ai_cfg(cfg)
        _set_fb(True, t("cc_ai.fb_saved"))
        return True

    if sub == "custom_prompt":
        cfg["context"]["custom_system_prompt"] = val
        save_ai_cfg(cfg)
        _set_fb(True, t("cc_ai.fb_saved"))
        return True

    if sub == "skill_new" and val:
        slug = re.sub(r"[^a-z0-9_-]+", "_", val.lower()).strip("_") or "custom_skill"
        AI_SKILLS_USER_DIR.mkdir(parents=True, exist_ok=True)
        fpath = AI_SKILLS_USER_DIR / f"{slug}.md"
        if not fpath.exists():
            fpath.write_text(
                f"---\nid: {slug}\nname: {val}\ndescription: Custom NC-AI context skill.\n---\n"
                f"Add domain instructions and preferred workflows for {val} here.\n",
                encoding="utf-8",
            )
        en = list(cfg["context"].get("enabled_skills") or [])
        if slug not in en:
            en.append(slug)
            cfg["context"]["enabled_skills"] = en
            save_ai_cfg(cfg)
        probe.spawn_bg(["xdg-open", str(fpath)])
        _set_fb(True, t("cc_ai.fb_skill_created", p0=slug))
        return True

    if sub == "img_dir" and val:
        cfg["tools"]["save_images_dir"] = val
        save_ai_cfg(cfg)
        _set_fb(True, t("cc_ai.fb_saved"))
        return True

    if sub == "dr_dir" and val:
        cfg["tools"]["save_research_dir"] = val
        save_ai_cfg(cfg)
        _set_fb(True, t("cc_ai.fb_saved"))
        return True

    if sub == "ssh_add" and val:
        # Format: `alias user@host:port` or `user@host` or `host`
        parts = val.split()
        if len(parts) >= 2:
            alias, target = parts[0], parts[1]
        else:
            target = parts[0]
            alias = target.split("@")[-1].split(":")[0]
        user = ""
        host_port = target
        if "@" in host_port:
            user, host_port = host_port.split("@", 1)
        port = 22
        hostname = host_port
        if ":" in host_port:
            hostname, p_str = host_port.rsplit(":", 1)
            try:
                port = int(p_str)
            except ValueError:
                port = 22
        safe_alias = re.sub(r"[^a-zA-Z0-9._-]+", "", alias)
        if not safe_alias or not hostname:
            _set_fb(False, t("cc_ai.fb_ssh_invalid"))
            return True
        ssh_map = dict(cfg["permissions"].get("ssh_hosts") or {})
        ssh_map[safe_alias] = {"hostname": hostname, "user": user, "port": port, "perm": "off"}
        cfg["permissions"]["ssh_hosts"] = ssh_map
        save_ai_cfg(cfg)
        _set_fb(True, t("cc_ai.fb_ssh_added", p0=safe_alias))
        return True

    return False
