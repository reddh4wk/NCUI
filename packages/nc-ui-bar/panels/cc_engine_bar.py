#!/usr/bin/env python3
"""NC-UI Control Center — Status Bar Engine (`panels/cc_engine_bar.py`)."""

import ast
import copy
import json
import os
import re
from core.config import (
    CONFIG,
    _load_waybar_compat,
    _update_toml_key_in_section,
    apply_bar_transparency,
    ensure_bar_config_seeded,
    estimate_bar_free_chars_budget,
    get_bar_config_dir,
    get_bar_media_bg_opacity_pct,
    get_bar_window_bg_opacity_pct,
    get_bar_workspace_count,
    get_network_show_bar_speed,
    get_screen_lock_cmd,
    get_waybar_compat_enabled,
    is_live_bar_backend,
    is_waybar_compat_available,
    refresh_bar_modules,
    reload_active_bar,
    set_bar_media_bg_opacity_pct,
    set_bar_width_pct,
    set_bar_window_bg_opacity_pct,
    set_bar_workspace_count,
    set_bar_workspace_style,
    set_network_show_bar_speed,
    set_screen_lock_cmd,
    set_waybar_compat_enabled,
    strip_jsonc_comments,
    switch_bar_backend,
    sync_niri_workspaces_config,
)
from core.disk_sync import (
    get_disk_sync_bar_width,
    get_disk_sync_btn_width,
    set_disk_sync_bar_mode,
    set_disk_sync_bar_width,
    set_disk_sync_btn_width,
    set_disk_sync_show_text,
    set_disk_sync_threshold_mb,
)
from core.paths import find_package_file, iter_plugin_dirs
from core.state import STATE
from core.i18n import get_active_language, t
from ui.kit import feedback_cards, handle_scroll_action, set_feedback

REPO_BAR_CONF = find_package_file("config", "bar", "config.jsonc")
_LEGACY_SPACERS = frozenset({"custom/nc-spacer-l", "custom/nc-spacer-r"})


def _strip_legacy_spacers(data: dict) -> dict:
    """Remove legacy Waybar layout spacer tokens when storing native `nc-bar` config."""
    for sec in ("modules-left", "modules-center", "modules-right"):
        if isinstance(data.get(sec), list):
            data[sec] = [m for m in data[sec] if m not in _LEGACY_SPACERS]
    for sp in _LEGACY_SPACERS:
        data.pop(sp, None)
    return data


def _user_bar_conf() -> str:
    return os.path.join(ensure_bar_config_seeded(), "config.jsonc")


KNOWN_BAR_PLUGINS = {
    "niri/workspaces":      {"icon": "\uf111"},
    "niri/window":          {"icon": "\uf2d0"},
    "custom/media":         {"icon": "\uf001"},
    "custom/settings":      {"icon": "\uf013"},
    "custom/desktop":       {"icon": "\uf108"},
    "custom/cliphist":      {"icon": "\uf0ea"},
    "custom/screenshot":    {"icon": "\uf030"},
    "custom/disk_sync":     {"icon": "\uf0a0"},
    "custom/audio":         {"icon": "\uf028"},
    "custom/netcycle":      {"icon": "\uf6ff"},
    "custom/cpu":           {"icon": "\uf2db"},
    "custom/ram":           {"icon": "\uf538"},
    "custom/gpu":           {"icon": "\U000f08ae"},
    "custom/kb_layout":     {"icon": "\uf11c"},
    "custom/telegram":      {"icon": "\ue217"},
    "custom/session":       {"icon": "\uf011"},
}


def is_waybar_installed() -> bool:
    """Return True if optional legacy Waybar binary is available."""
    wb = _load_waybar_compat()
    return bool(wb is not None and wb.is_waybar_installed())


def _pick_meta_text(val, lang: str) -> str:
    """Resolve optional third-party plugin fallback text (str or {'en': ..., 'it': ...})."""
    if isinstance(val, dict):
        return str(val.get(lang) or val.get("en") or next(iter(val.values()), "")).strip()
    return str(val or "").strip()


def _normalize_user_plugin_meta(meta: dict, panel_id: str, fpath: str, has_options: bool = False) -> dict:
    out = dict(meta)
    out["_panel_id"] = panel_id
    out["_path"] = fpath
    out["_realpath"] = os.path.realpath(fpath)
    out["_has_options"] = bool(has_options)

    raw_def = meta.get("bar")
    if not isinstance(raw_def, dict) and get_waybar_compat_enabled():
        raw_def = meta.get("waybar")
    bdef = dict(raw_def) if isinstance(raw_def, dict) else {}
    bdef.setdefault("class", "module-nc")
    if not bdef.get("exec"):
        bdef.setdefault("panel", panel_id)
    bdef.setdefault("interval", 2)
    bdef.setdefault("on-click", f"nc-ctl popup {panel_id}")
    bdef.setdefault("tooltip", True)
    out["bar"] = bdef
    return out


_CUSTOM_SLUG_RE = re.compile(r"^[a-z0-9_]{1,15}$")


def _inspect_plugin_ast(fpath: str) -> tuple[bool, dict | str]:
    """Validate and inspect an external bar plugin file strictly via AST (zero execution)."""
    try:
        with open(fpath, "r", encoding="utf-8") as f:
            tree = ast.parse(f.read(), filename=fpath)
    except (OSError, SyntaxError, UnicodeDecodeError):
        return False, t("cc_bar.err_plugin_syntax")

    meta_raw = None
    has_panel = False
    has_options = False
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(tgt, ast.Name) and tgt.id == "PLUGIN_META"
            for tgt in node.targets
        ):
            try:
                val = ast.literal_eval(node.value)
                if isinstance(val, dict):
                    meta_raw = val
            except Exception:
                meta_raw = None
        elif isinstance(node, ast.ClassDef) and node.name == "Panel":
            has_panel = True
            for member in node.body:
                if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)) and member.name == "build_options_card":
                    has_options = True
        elif isinstance(node, ast.FunctionDef) and node.name == "create_panel":
            has_panel = True
        elif isinstance(node, ast.FunctionDef) and node.name == "build_options_card":
            has_options = True

    if meta_raw is None:
        return False, t("cc_bar.err_plugin_no_meta")
    mod_id = str(meta_raw.get("module_id") or "").strip()
    if not mod_id.startswith("custom/") or len(mod_id) <= len("custom/"):
        return False, t("cc_bar.err_plugin_bad_mod_id")
    mod_slug = mod_id[len("custom/"):]
    if not _CUSTOM_SLUG_RE.fullmatch(mod_slug):
        return False, t("cc_bar.err_plugin_slug_len")
    if mod_id in KNOWN_BAR_PLUGINS:
        return False, t("cc_bar.err_plugin_builtin_collision", p0=mod_id)
    for k_sec in ("bar", "waybar"):
        if k_sec in meta_raw and meta_raw[k_sec] is not None and not isinstance(meta_raw[k_sec], dict):
            return False, t("cc_bar.err_plugin_bad_bar_meta")
    if not has_panel:
        return False, t("cc_bar.err_plugin_no_panel")

    raw_pid = str(meta_raw.get("panel_id") or "").strip()
    fname = os.path.basename(fpath)
    if raw_pid:
        if not _CUSTOM_SLUG_RE.fullmatch(raw_pid):
            return False, t("cc_bar.err_plugin_slug_len")
        panel_id = raw_pid
    elif fname.startswith("plugin_") and fname.endswith(".py") and _CUSTOM_SLUG_RE.fullmatch(fname[len("plugin_"):-3]):
        panel_id = fname[len("plugin_"):-3]
    else:
        panel_id = mod_slug

    return True, _normalize_user_plugin_meta(meta_raw, panel_id, fpath, has_options=has_options)


_USER_PLUGINS_CACHE: tuple | None = None
_USER_OPT_PANEL_CACHE: dict[str, tuple[str, int, object]] = {}
_BAR_JSONC_CACHE: dict[str, tuple[tuple[int, int], dict]] = {}


def _discover_user_bar_plugins() -> dict[str, dict]:
    """Discover custom plugins across user and system drop-in directories via AST inspection."""
    global _USER_PLUGINS_CACHE
    sig_parts: list[tuple] = []
    entries: list[tuple[str, str]] = []
    for d in iter_plugin_dirs():
        if not os.path.isdir(d):
            continue
        try:
            fnames = sorted(os.listdir(d))
        except OSError:
            continue
        dir_sigs: list[tuple] = []
        for fname in fnames:
            if not (fname.startswith("plugin_") and fname.endswith(".py")):
                continue
            fpath = os.path.join(d, fname)
            try:
                st = os.stat(fpath)
            except OSError:
                continue
            if not os.path.isfile(fpath):
                continue
            dir_sigs.append((fname, os.path.realpath(fpath), st.st_mtime_ns, st.st_size))
            entries.append((fname, fpath))
        sig_parts.append((d, tuple(dir_sigs)))
    sig = tuple(sig_parts)
    if _USER_PLUGINS_CACHE is not None and _USER_PLUGINS_CACHE[0] == sig:
        return dict(_USER_PLUGINS_CACHE[1])

    out: dict[str, dict] = {}
    for _fname, fpath in entries:
        ok, meta = _inspect_plugin_ast(fpath)
        if ok and isinstance(meta, dict):
            mod_id = str(meta.get("module_id") or "").strip()
            if mod_id and mod_id not in out:
                out[mod_id] = meta
    _USER_PLUGINS_CACHE = (sig, out)
    return dict(out)


def _get_user_options_panel(panel_id: str, meta: dict, shell=None):
    """Load and mtime-cache a custom plugin Panel instance for Plug-in Options."""
    rp = str(meta.get("_realpath") or meta.get("_path") or "")
    try:
        mt = os.stat(rp).st_mtime_ns if rp else 0
    except OSError:
        mt = 0
    cached = _USER_OPT_PANEL_CACHE.get(panel_id)
    if cached is not None and cached[0] == rp and cached[1] == mt:
        panel = cached[2]
        if shell is not None:
            panel.shell = shell
        return panel
    from panels.base import BasePanel, load_panel

    panel = load_panel(panel_id, shell=shell, mode="popup")
    if type(panel) is BasePanel:
        return None
    _USER_OPT_PANEL_CACHE[panel_id] = (rp, mt, panel)
    return panel


def iter_user_plugin_option_cards(cc_panel, canvas) -> list:
    """Collect optional configuration cards exposed by drop-in custom bar plugins."""
    cards = []
    shell = getattr(cc_panel, "shell", None)
    for _mod_id, meta in sorted(_discover_user_bar_plugins().items()):
        if not meta.get("_has_options"):
            continue
        panel_id = str(meta.get("_panel_id") or "").strip()
        if not panel_id:
            continue
        try:
            panel = _get_user_options_panel(panel_id, meta, shell=shell)
            if panel is None:
                continue
            built = panel.build_options_card(cc_panel, canvas)
            if isinstance(built, (list, tuple)):
                cards.extend(c for c in built if c is not None)
            elif built is not None:
                cards.append(built)
        except Exception:
            continue
    return cards


def _bar_plugin_meta(m_id: str) -> tuple[str, str, str]:
    slug = m_id.replace("/", "_")
    icon = KNOWN_BAR_PLUGINS.get(m_id, {}).get("icon", "\uf12e")
    if m_id in KNOWN_BAR_PLUGINS:
        return icon, t(f"cc_bar.p_{slug}_lbl"), t(f"cc_bar.p_{slug}_desc")
    user_meta = _discover_user_bar_plugins().get(m_id)
    if user_meta:
        lang = get_active_language()
        u_icon = str(user_meta.get("icon") or "\uf12e")
        fb_lbl = _pick_meta_text(user_meta.get("label"), lang) or m_id
        fb_desc = _pick_meta_text(user_meta.get("desc"), lang) or fb_lbl
        u_lbl = t(user_meta["label_key"], default=fb_lbl) if user_meta.get("label_key") else fb_lbl
        u_desc = t(user_meta["desc_key"], default=fb_desc) if user_meta.get("desc_key") else fb_desc
        return u_icon, u_lbl, u_desc
    return icon, m_id, m_id


def _load_bar_jsonc(path: str) -> dict:
    if not path or not os.path.exists(path):
        return {}
    try:
        st = os.stat(path)
        sig = (st.st_mtime_ns, st.st_size)
        cached = _BAR_JSONC_CACHE.get(path)
        if cached is not None and cached[0] == sig:
            return copy.deepcopy(cached[1])
        with open(path, "r", encoding="utf-8") as f:
            data = json.loads(strip_jsonc_comments(f.read()))
        parsed = data if isinstance(data, dict) else {}
        _BAR_JSONC_CACHE[path] = (sig, copy.deepcopy(parsed))
        return parsed
    except Exception:
        return {}


def _backfill_bar_modules(data: dict) -> dict:
    base = _load_bar_jsonc(REPO_BAR_CONF)
    for k, v in base.items():
        if k in _LEGACY_SPACERS:
            continue
        if isinstance(v, dict) and (k.startswith("custom/") or k.startswith("niri/")):
            if not isinstance(data.get(k), dict):
                data[k] = dict(v)
            else:
                for sub_k, sub_v in v.items():
                    if sub_k != "max-length":
                        data[k][sub_k] = sub_v
                if "panel" in v and "exec" in data[k]:
                    data[k].pop("exec", None)
                    data[k].pop("return-type", None)
    active_mods = set(
        (data.get("modules-left") or [])
        + (data.get("modules-center") or [])
        + (data.get("modules-right") or [])
    )
    discovered = _discover_user_bar_plugins()
    for mod_id, meta in discovered.items():
        b_def = meta.get("bar")
        if mod_id in active_mods and isinstance(b_def, dict):
            if not isinstance(data.get(mod_id), dict):
                data[mod_id] = dict(b_def)
            else:
                for sub_k, sub_v in b_def.items():
                    if sub_k != "max-length":
                        data[mod_id][sub_k] = sub_v
        elif mod_id not in active_mods and mod_id in data:
            data.pop(mod_id, None)
    for k, val in list(data.items()):
        if isinstance(val, dict) and k.startswith("custom/") and k not in _LEGACY_SPACERS:
            if k == "custom/media" or val.get("panel") == "media":
                val.setdefault("class", "module-nc-media")
            else:
                val.setdefault("class", "module-nc")
        if k.startswith("custom/") and k not in KNOWN_BAR_PLUGINS and k not in discovered and k not in active_mods:
            v = data.get(k)
            if isinstance(v, dict) and v.get("panel"):
                data.pop(k, None)
    return data


def _read_bar_config() -> dict:
    data = _load_bar_jsonc(_user_bar_conf()) or _load_bar_jsonc(REPO_BAR_CONF)
    if not data:
        data = {"modules-left": [], "modules-center": [], "modules-right": []}
    wb = _load_waybar_compat()
    if wb is not None:
        wb.unpack_waybar_spacers(data)
    _strip_legacy_spacers(data)
    return _backfill_bar_modules(data)


def _write_bar_config(data: dict, reload_bar: bool = False) -> None:
    from core.config import get_bar_layout_style, get_layout_margins
    _strip_legacy_spacers(data)
    _backfill_bar_modules(data)
    _, outer_m = get_layout_margins()
    eff_m = 0 if get_bar_layout_style() == "docked" else outer_m
    pos = str(data.get("position") or "top").strip().lower()
    data["margin-top"] = 0 if pos == "bottom" else eff_m
    data["margin-bottom"] = eff_m if pos == "bottom" else 0
    data["margin-left"] = eff_m
    data["margin-right"] = eff_m
    budget = estimate_bar_free_chars_budget()
    data.setdefault("niri/window", {})["max-length"] = int(budget["window_chars"])

    user_conf = os.path.join(get_bar_config_dir(), "config.jsonc")
    _BAR_JSONC_CACHE.pop(user_conf, None)
    try:
        os.makedirs(os.path.dirname(user_conf), exist_ok=True)
        with open(user_conf, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=4, ensure_ascii=False)
            f.write("\n")
    except Exception:
        pass

    if reload_bar:
        apply_bar_transparency(reload_bar=False)
        reload_active_bar(css_only=False)


def _set_bar_fb(ok: bool, msg: str) -> None:
    set_feedback("bar", ok, msg)


def get_bar_feedback_cards() -> list:
    return feedback_cards("bar", "cc_bar.status_title")


def is_bar_module_active(mod_id: str) -> bool:
    """Return True if `mod_id` is currently placed in any bar section."""
    data = _read_bar_config()
    mods = (
        list(data.get("modules-left", []) or [])
        + list(data.get("modules-center", []) or [])
        + list(data.get("modules-right", []) or [])
    )
    return mod_id in mods


def _ensure_bar_module_placed(mod_id: str, before_mod: str = "custom/audio") -> bool:
    """Insert `mod_id` into `modules-right` if missing; return True if bar config changed."""
    data = _read_bar_config()
    left = list(data.get("modules-left", []) or [])
    center = list(data.get("modules-center", []) or [])
    right = list(data.get("modules-right", []) or [])
    if mod_id in (left + center + right):
        return False
    idx = right.index(before_mod) if before_mod in right else len(right)
    right.insert(idx, mod_id)
    data["modules-right"] = right
    _write_bar_config(data, reload_bar=is_live_bar_backend())
    return True


def handle_cc_bar_link(cc_panel, uri: str) -> bool:
    if not uri.startswith("cc_bar:"):
        return False
    if handle_scroll_action(uri, "cc_bar:guide_scroll", "bar", "plugin_guide_scroll", step=3, anchor="top", panel=cc_panel):
        return True
    act = uri[len("cc_bar:"):]

    data = _read_bar_config()
    sec_map = {
        "left": list(data.get("modules-left", []) or []),
        "center": list(data.get("modules-center", []) or []),
        "right": list(data.get("modules-right", []) or []),
    }

    if act == "apply":
        if cc_panel.shell:
            cc_panel.shell.bump_leave_guard(1.5)
        _write_bar_config(data, reload_bar=True)
        _set_bar_fb(True, t("cc_bar.fb_applied"))
        if cc_panel.shell:
            cc_panel.shell.refresh_view()
        return True

    if act.startswith("plugopt:"):
        parts = act.split(":", 2)
        if len(parts) != 3:
            return False
        panel_id, sub_act = parts[1].strip(), parts[2]
        if not _CUSTOM_SLUG_RE.fullmatch(panel_id):
            return False
        shell = getattr(cc_panel, "shell", None)
        for mod_id, meta in _discover_user_bar_plugins().items():
            if meta.get("_panel_id") == panel_id:
                panel = _get_user_options_panel(panel_id, meta, shell=shell)
                if panel is None:
                    return False
                try:
                    handled = bool(panel.on_options_link(sub_act, cc_panel))
                except Exception:
                    return False
                if handled:
                    refresh_bar_modules([mod_id, panel_id])
                    if shell:
                        shell.refresh_view()
                    elif cc_panel:
                        cc_panel.request_throttled_refresh()
                return handled
        return False

    if act.startswith("backend:"):
        if not is_waybar_compat_available():
            return False
        target = act.split(":", 1)[1].strip()
        if cc_panel.shell:
            cc_panel.shell.bump_leave_guard(2.0)
        ok_b, msg_b = switch_bar_backend(target)
        _set_bar_fb(ok_b, t("cc_bar.fb_backend_set", p0=msg_b) if ok_b else msg_b)
        if cc_panel.shell:
            cc_panel.shell.refresh_view()
        return True

    if act.startswith("wb_compat:"):
        if not is_waybar_compat_available():
            return False
        val = (act.split(":", 1)[1].strip() == "1")
        set_waybar_compat_enabled(val)
        reload_active_bar()
        _set_bar_fb(True, t("cc_bar.fb_wb_compat", p0=t("common.on") if val else t("common.off")))
        if cc_panel.shell:
            cc_panel.shell.refresh_view()
        return True

    if act == "wb_import":
        wb = _load_waybar_compat()
        if wb is None:
            return False
        ok_i, info_i = wb.import_from_waybar(get_bar_config_dir())
        if ok_i:
            _BAR_JSONC_CACHE.clear()
            reload_active_bar()
            _set_bar_fb(True, t("cc_bar.fb_wb_imported"))
        else:
            _set_bar_fb(False, t("cc_bar.fb_wb_import_err", p0=info_i))
        if cc_panel.shell:
            cc_panel.shell.refresh_view()
        return True

    if act == "wb_sync":
        wb = _load_waybar_compat()
        if wb is None:
            return False
        ok_s, info_s = wb.sync_to_waybar(get_bar_config_dir())
        if ok_s:
            wb.reload_waybar()
            _set_bar_fb(True, t("cc_bar.fb_wb_synced"))
        else:
            _set_bar_fb(False, info_s)
        if cc_panel.shell:
            cc_panel.shell.refresh_view()
        return True

    if act == "prompt_lock_cmd":
        cur = get_screen_lock_cmd()
        ph = t("cc_bar.screen_lock_command_e_g_swaylock_f")
        cc_panel.request_prompt("cc_bar_lock_cmd", ph, cur, title=t("cc_bar.screen_lock_command"), completion="shell_cmd")
        return True

    if act.startswith("ws_count:") or act.startswith("ws_count_scroll:"):
        if act.startswith("ws_count:"):
            try:
                cnt = max(1, min(10, int(round(float(act.split(":", 1)[1])))))
            except (TypeError, ValueError):
                return False
        else:
            step = 1 if act.rsplit(":", 1)[1] == "up" else -1
            cnt = max(1, min(10, get_bar_workspace_count() + step))
        cnt = set_bar_workspace_count(cnt)
        from core import probe
        probe.enqueue_latest(
            "bar_ws_sync",
            lambda n=cnt: (
                sync_niri_workspaces_config(n),
                reload_active_bar(css_only=False),
                refresh_bar_modules(["niri/workspaces", "hyprland/workspaces", "sway/workspaces", "i3/workspaces", "river/tags"]),
            ),
            debounce_ms=100,
        )
        if cc_panel:
            cc_panel.request_throttled_refresh()
        return True

    if act.startswith("ws_style:"):
        style = act.split(":", 1)[1].strip().lower()
        if style not in ("multi", "single"):
            return False
        chosen = set_bar_workspace_style(style)
        reload_active_bar(css_only=False)
        refresh_bar_modules(["niri/workspaces", "hyprland/workspaces", "sway/workspaces", "i3/workspaces", "river/tags"])
        _set_bar_fb(True, t("cc_bar.fb_ws_style", p0=t(f"cc_bar.ws_style_{chosen}")))
        if cc_panel.shell:
            cc_panel.shell.refresh_view()
        return True

    if act.startswith("set_lock:"):
        cmd_val = act.split(":", 1)[1]
        set_screen_lock_cmd(cmd_val)
        _set_bar_fb(True, t("cc_bar.fb_lock_set") if cmd_val.strip() else t("cc_bar.fb_lock_cleared"))
        if cc_panel.shell:
            cc_panel.shell.refresh_view()
        return True

    if act.startswith("net_spd:"):
        val = (act.split(":", 1)[1] == "on")
        set_network_show_bar_speed(val)
        refresh_bar_modules(["custom/netcycle"])
        _set_bar_fb(True, t("cc_bar.fb_net_speed"))
        if cc_panel.shell:
            cc_panel.shell.refresh_view()
        return True

    if act.startswith("net_unit:"):
        u_val = act.split(":", 1)[1]
        if u_val in ("bytes", "bits"):
            STATE.set("network", "speed_unit", u_val)
            CONFIG.setdefault("network", {})["default_speed_unit"] = u_val
            _update_toml_key_in_section("network", "default_speed_unit", f'"{u_val}"')
            refresh_bar_modules(["custom/netcycle"])
            _set_bar_fb(True, t("cc_bar.fb_net_unit", p0=u_val.upper()))
        if cc_panel.shell:
            cc_panel.shell.refresh_view()
        return True

    if act.startswith("net_if:"):
        if_val = act.split(":", 1)[1]
        STATE.set("network", "monitored_iface", if_val)
        CONFIG.setdefault("network", {})["monitored_interfaces"] = if_val
        _update_toml_key_in_section("network", "monitored_interfaces", f'"{if_val}"')
        refresh_bar_modules(["custom/netcycle"])
        _set_bar_fb(True, t("cc_bar.fb_net_if", p0=if_val))
        if cc_panel.shell:
            cc_panel.shell.refresh_view()
        return True

    if act.startswith("win_pct:") or act.startswith("med_pct:"):
        kind, val_s = act.split(":", 1)
        target = "window" if kind == "win_pct" else "media"
        active_all = set(sec_map["left"] + sec_map["center"] + sec_map["right"])
        both_active = ("niri/window" in active_all and "custom/media" in active_all)
        try:
            set_bar_width_pct(target, int(round(float(val_s))), both_active_on_bar=both_active)
            from core import probe
            snap = json.loads(json.dumps(data))
            live = is_live_bar_backend()
            probe.enqueue_latest("bar_width_write", lambda d=snap, rl=live: _write_bar_config(d, reload_bar=rl), debounce_ms=100)
            if target == "media":
                refresh_bar_modules(["custom/media"])
        except Exception:
            pass
        if cc_panel:
            cc_panel.request_throttled_refresh()
        return True

    if act.startswith("win_bg_op:") or act.startswith("win_bg_op_scroll:") or act.startswith("med_bg_op:") or act.startswith("med_bg_op_scroll:"):
        is_win = act.startswith("win_bg_op")
        if act.startswith(("win_bg_op:", "med_bg_op:")):
            try:
                pct = max(0, min(100, int(round(float(act.split(":", 1)[1])))))
            except (TypeError, ValueError):
                return False
        else:
            cur = get_bar_window_bg_opacity_pct() if is_win else get_bar_media_bg_opacity_pct()
            pct = max(0, min(100, cur + (5 if act.rsplit(":", 1)[1] == "up" else -5)))
        if is_win:
            set_bar_window_bg_opacity_pct(pct)
        else:
            set_bar_media_bg_opacity_pct(pct)
        if is_live_bar_backend():
            from core import probe
            probe.enqueue_latest("ncbar_win_med_op_css", lambda: reload_active_bar(css_only=True), debounce_ms=60)
        if cc_panel:
            cc_panel.request_throttled_refresh()
        return True

    if act.startswith("sys_glow:"):
        STATE.set("bar", "sys_glow_enabled", act.split(":", 1)[1] == "1")
        refresh_bar_modules(["custom/cpu", "custom/ram", "custom/gpu"])
        if cc_panel:
            cc_panel.request_throttled_refresh()
        return True

    if act.startswith("sys_glow_thresh:"):
        try:
            v = max(50, min(95, int(round(float(act.split(":", 1)[1])))))
            STATE.set("bar", "sys_glow_threshold", v)
            refresh_bar_modules(["custom/cpu", "custom/ram", "custom/gpu"])
        except Exception:
            pass
        if cc_panel:
            cc_panel.request_throttled_refresh()
        return True

    if act.startswith("prn_vis:"):
        val = act.split(":", 1)[1]
        if val in ("auto", "always"):
            STATE.set("bar", "printers_bar_mode", val)
            if val == "always":
                data = _read_bar_config()
                if "custom/printers" not in (sec_map["left"] + sec_map["center"] + sec_map["right"]):
                    r_list = sec_map["right"]
                    idx = r_list.index("custom/audio") if "custom/audio" in r_list else len(r_list)
                    r_list.insert(idx, "custom/printers")
                    data["modules-right"] = r_list
                    _write_bar_config(data, reload_bar=is_live_bar_backend())
            refresh_bar_modules(["custom/printers"])
            _set_bar_fb(True, t("cc_bar.fb_prn_vis", p0=val.upper()))
        if cc_panel.shell:
            cc_panel.shell.refresh_view()
        return True

    if act == "ds_add_bar":
        added = _ensure_bar_module_placed("custom/disk_sync", before_mod="custom/kb_layout")
        refresh_bar_modules(["custom/disk_sync"])
        if added:
            _set_bar_fb(True, t("cc_bar.fb_ds_added"))
        if cc_panel.shell:
            cc_panel.shell.refresh_view()
        return True

    if act.startswith("ds_vis:"):
        val = act.split(":", 1)[1]
        if val in ("auto", "always"):
            set_disk_sync_bar_mode(val)
            if val == "always":
                _ensure_bar_module_placed("custom/disk_sync", before_mod="custom/kb_layout")
            refresh_bar_modules(["custom/disk_sync"])
            _set_bar_fb(True, t("cc_bar.fb_ds_vis", p0=val.upper()))
        if cc_panel.shell:
            cc_panel.shell.refresh_view()
        return True

    if act.startswith("ds_btn_w:") or act.startswith("ds_btn_w_scroll:"):
        if act.startswith("ds_btn_w:"):
            try:
                px = int(round(float(act.split(":", 1)[1])))
            except (TypeError, ValueError):
                return False
        else:
            step = 8 if act.rsplit(":", 1)[1] == "up" else -8
            px = get_disk_sync_btn_width() + step
        set_disk_sync_btn_width(px)
        refresh_bar_modules(["custom/disk_sync"])
        if cc_panel:
            cc_panel.request_throttled_refresh()
        return True

    if act.startswith("ds_bar_w:") or act.startswith("ds_bar_w_scroll:"):
        if act.startswith("ds_bar_w:"):
            try:
                px = int(round(float(act.split(":", 1)[1])))
            except (TypeError, ValueError):
                return False
        else:
            step = 4 if act.rsplit(":", 1)[1] == "up" else -4
            px = get_disk_sync_bar_width() + step
        set_disk_sync_bar_width(px)
        refresh_bar_modules(["custom/disk_sync"])
        if cc_panel:
            cc_panel.request_throttled_refresh()
        return True

    if act.startswith("ds_text:"):
        set_disk_sync_show_text(act.split(":", 1)[1] == "1")
        refresh_bar_modules(["custom/disk_sync"])
        if cc_panel:
            cc_panel.request_throttled_refresh()
        return True

    if act.startswith("ds_thresh:"):
        try:
            mb = int(act.split(":", 1)[1])
            set_disk_sync_threshold_mb(mb)
            refresh_bar_modules(["custom/disk_sync"])
        except (TypeError, ValueError):
            return False
        if cc_panel:
            cc_panel.request_throttled_refresh()
        return True

    if act.startswith("up:") or act.startswith("down:"):
        direction, sec_k, idx_s = act.split(":", 2)
        idx = int(idx_s)
        lst = sec_map.get(sec_k, [])
        swap_idx = idx - 1 if direction == "up" else idx + 1
        if 0 <= idx < len(lst) and 0 <= swap_idx < len(lst):
            lst[idx], lst[swap_idx] = lst[swap_idx], lst[idx]

    elif act.startswith("move:") or act.startswith("add:"):
        _, mod_id, dest_sec = act.split(":", 2)
        for k in ("left", "center", "right"):
            if mod_id in sec_map[k]:
                sec_map[k].remove(mod_id)
        if dest_sec in sec_map:
            sec_map[dest_sec].append(mod_id)

    elif act.startswith("remove:"):
        mod_id = act.split(":", 1)[1]
        for k in ("left", "center", "right"):
            if mod_id in sec_map[k]:
                sec_map[k].remove(mod_id)
        if mod_id not in KNOWN_BAR_PLUGINS and mod_id not in _discover_user_bar_plugins():
            mod_def = data.get(mod_id)
            if isinstance(mod_def, dict) and mod_def.get("panel"):
                data.pop(mod_id, None)

    data["modules-left"] = sec_map["left"]
    data["modules-center"] = sec_map["center"]
    data["modules-right"] = sec_map["right"]
    _write_bar_config(data, reload_bar=is_live_bar_backend())
    _set_bar_fb(True, t("cc_bar.fb_layout_updated"))
    if cc_panel.shell:
        cc_panel.shell.refresh_view()
    return True


def handle_cc_bar_prompt(cc_panel, action_id: str, text: str) -> bool:
    if action_id == "cc_bar_lock_cmd":
        set_screen_lock_cmd(text)
        _set_bar_fb(True, t("cc_bar.fb_lock_set") if str(text or "").strip() else t("cc_bar.fb_lock_cleared"))
        return True
    return False
