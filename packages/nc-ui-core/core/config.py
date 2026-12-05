#!/usr/bin/env python3
import ast
import copy
import json
import math
import os
import re
import shutil
import socket
import subprocess
import threading

try:
    import tomllib
except ImportError:
    tomllib = None

from core.paths import (
    CORE_ROOT,
    bootstrap_sys_path,
    find_bin,
    find_package_file,
    iter_plugin_dirs,
)

bootstrap_sys_path(__file__)

ROOT_DIR = CORE_ROOT


def _xdg_base(env_var: str, default_rel: str) -> str:
    val = os.environ.get(env_var, "").strip()
    return os.path.expanduser(val) if val else os.path.expanduser(default_rel)


def get_config_dir() -> str:
    base = _xdg_base("XDG_CONFIG_HOME", "~/.config")
    ncui = os.path.join(base, "ncui")
    legacy = os.path.join(base, "nc-ui")
    if not os.path.exists(ncui) and os.path.isdir(legacy) and not os.path.islink(legacy):
        return legacy
    return ncui


def get_cache_dir() -> str:
    return os.path.join(_xdg_base("XDG_CACHE_HOME", "~/.cache"), "ncui")


def _load_waybar_compat():
    """Load optional legacy Waybar compatibility module, or None if unavailable."""
    try:
        from core import waybar_compat
        return waybar_compat
    except ImportError:
        return None


def get_bar_config_dir() -> str:
    """Return native NC-Bar configuration directory (`~/.config/ncui/bar`)."""
    return os.path.join(get_config_dir(), "bar")


def is_waybar_compat_available() -> bool:
    """Return True if the optional `core.waybar_compat` module is present."""
    return _load_waybar_compat() is not None


def get_waybar_compat_enabled() -> bool:
    """Return True if Waybar `custom/*`/CSS compatibility is available and enabled."""
    if not is_waybar_compat_available():
        return False
    return bool((CONFIG.get("bar") or {}).get("waybar_compat", True))


def set_waybar_compat_enabled(enabled: bool) -> bool:
    """Enable or disable optional Waybar module/CSS compatibility."""
    val = bool(enabled) and is_waybar_compat_available()
    CONFIG.setdefault("bar", {})["waybar_compat"] = val
    _update_toml_key_in_section("bar", "waybar_compat", "true" if val else "false")
    return val


def get_bar_backend() -> str:
    """Return active status bar backend (`nc-bar` native default or `waybar` legacy)."""
    raw = str((CONFIG.get("bar") or {}).get("backend", "nc-bar") or "nc-bar").strip().lower()
    if raw == "waybar" and is_waybar_compat_available():
        return "waybar"
    return "nc-bar"


def set_bar_backend(backend: str) -> str:
    """Persist active status bar backend (`nc-bar` or `waybar` when compat available)."""
    clean = str(backend or "nc-bar").strip().lower()
    if clean != "waybar" or not is_waybar_compat_available():
        clean = "nc-bar"
    CONFIG.setdefault("bar", {})["backend"] = clean
    _update_toml_key_in_section("bar", "backend", f'"{clean}"')
    return clean


def get_bar_center_mode() -> str:
    """Return center alignment mode: `'calendar'` (calendar dead-center) or `'block'`."""
    _ensure_config_fresh()
    raw = (CONFIG.get("bar") or {}).get("center_mode", "calendar")
    return "block" if str(raw or "").strip().lower() == "block" else "calendar"


def set_bar_center_mode(mode: str) -> str:
    """Persist bar center alignment mode (`'calendar'` or `'block'`)."""
    clean = "block" if str(mode or "").strip().lower() == "block" else "calendar"
    CONFIG.setdefault("bar", {})["center_mode"] = clean
    _update_toml_key_in_section("bar", "center_mode", f'"{clean}"')
    return clean


def get_bar_workspace_count() -> int:
    """Return configured virtual desktop selector count clamped to `1..10` (default `2`)."""
    _ensure_config_fresh()
    raw = (CONFIG.get("bar") or {}).get("workspace_count", 2)
    try:
        return max(1, min(10, int(raw)))
    except Exception:
        return 2


def set_bar_workspace_count(count: int) -> int:
    """Persist virtual desktop selector count (`1..10`)."""
    try:
        clamped = max(1, min(10, int(count)))
    except Exception:
        clamped = 2
    CONFIG.setdefault("bar", {})["workspace_count"] = clamped
    _update_toml_key_in_section("bar", "workspace_count", str(clamped))
    return clamped


def get_bar_workspace_style() -> str:
    """Return workspace selector style: `'multi'` (1 per desktop) or `'single'` (LMB/RMB)."""
    _ensure_config_fresh()
    raw = (CONFIG.get("bar") or {}).get("workspace_style", "multi")
    return "single" if str(raw or "").strip().lower() == "single" else "multi"


def set_bar_workspace_style(style: str) -> str:
    """Persist workspace selector style (`'multi'` or `'single'`)."""
    clean = "single" if str(style or "").strip().lower() == "single" else "multi"
    CONFIG.setdefault("bar", {})["workspace_style"] = clean
    _update_toml_key_in_section("bar", "workspace_style", f'"{clean}"')
    return clean


def get_primary_display() -> str:
    """Return the configured primary display output name (e.g. 'DP-1'), or ''."""
    from core.state import STATE
    st_val = STATE.get("display", "primary_output", None)
    if isinstance(st_val, str) and st_val.strip():
        return st_val.strip()
    return str((CONFIG.get("display") or {}).get("primary_output", "") or "").strip()


def set_primary_display(output_name: str) -> str:
    """Persist primary display output name to STATE, CONFIG['display'], and config.toml."""
    from core.state import STATE
    clean = str(output_name or "").strip()
    STATE.set("display", "primary_output", clean)
    CONFIG.setdefault("display", {})["primary_output"] = clean
    _update_toml_key_in_section("display", "primary_output", f'"{clean}"')
    return clean


def get_bar_style_opt(key: str, default=None):
    """Read a persisted bar aesthetic option directly from `CONFIG['bar']` (`config.toml`)."""
    _ensure_config_fresh()
    return (CONFIG.get("bar") or {}).get(key, default)


def set_bar_style_opt(key: str, value):
    """Persist a bar aesthetic option to `CONFIG['bar']` and `config.toml`."""
    CONFIG.setdefault("bar", {})[key] = value
    if isinstance(value, bool):
        raw_toml = "true" if value else "false"
    elif isinstance(value, int):
        raw_toml = str(value)
    else:
        raw_toml = f'"{value}"'
    _update_toml_key_in_section("bar", key, raw_toml)
    return value


def get_bar_layout_style() -> str:
    return "docked" if str(get_bar_style_opt("layout_style", "floating") or "").strip().lower() == "docked" else "floating"


def set_bar_layout_style(val: str) -> str:
    clean = "docked" if str(val or "").strip().lower() == "docked" else "floating"
    return str(set_bar_style_opt("layout_style", clean))


def get_bar_pill_style() -> str:
    raw = str(get_bar_style_opt("pill_style", "pill") or "").strip().lower()
    return raw if raw in ("pill", "rounded", "sharp", "flat") else "pill"


def set_bar_pill_style(val: str) -> str:
    raw = str(val or "").strip().lower()
    return str(set_bar_style_opt("pill_style", raw if raw in ("pill", "rounded", "sharp", "flat") else "pill"))


def get_bar_bg_opacity_pct() -> int:
    try:
        return max(5, min(100, int(get_bar_style_opt("bar_bg_opacity", 80))))
    except Exception:
        return 80


def set_bar_bg_opacity_pct(pct: int) -> int:
    return int(set_bar_style_opt("bar_bg_opacity", max(5, min(100, int(pct)))))


def get_bar_pill_opacity_pct() -> int:
    try:
        return max(0, min(100, int(get_bar_style_opt("bar_pill_opacity", 62))))
    except Exception:
        return 62


def set_bar_pill_opacity_pct(pct: int) -> int:
    return int(set_bar_style_opt("bar_pill_opacity", max(0, min(100, int(pct)))))


def get_bar_hover_brightness_pct() -> int:
    try:
        return max(0, min(100, int(get_bar_style_opt("bar_hover_brightness", 35))))
    except Exception:
        return 35


def set_bar_hover_brightness_pct(pct: int) -> int:
    return int(set_bar_style_opt("bar_hover_brightness", max(0, min(100, int(pct)))))


def get_bar_hover_tint_pct() -> int:
    try:
        return max(0, min(100, int(get_bar_style_opt("bar_hover_tint", 35))))
    except Exception:
        return 35


def set_bar_hover_tint_pct(pct: int) -> int:
    return int(set_bar_style_opt("bar_hover_tint", max(0, min(100, int(pct)))))


def get_bar_window_bg_opacity_pct() -> int:
    try:
        return max(0, min(100, int(get_bar_style_opt("window_bg_opacity", 0))))
    except Exception:
        return 0


def set_bar_window_bg_opacity_pct(pct: int) -> int:
    return int(set_bar_style_opt("window_bg_opacity", max(0, min(100, int(pct)))))


def get_bar_media_bg_opacity_pct() -> int:
    try:
        return max(0, min(100, int(get_bar_style_opt("media_bg_opacity", 0))))
    except Exception:
        return 0


def set_bar_media_bg_opacity_pct(pct: int) -> int:
    return int(set_bar_style_opt("media_bg_opacity", max(0, min(100, int(pct)))))


def get_bar_font_sync_ui() -> bool:
    return bool(get_bar_style_opt("font_sync_ui", True))


def set_bar_font_sync_ui(val: bool) -> bool:
    return bool(set_bar_style_opt("font_sync_ui", bool(val)))


def get_bar_font_size_px() -> int:
    try:
        return max(10, min(18, int(get_bar_style_opt("font_size_px", 13))))
    except Exception:
        return 13


def set_bar_font_size_px(px: int) -> int:
    return int(set_bar_style_opt("font_size_px", max(10, min(18, int(px)))))


def get_bar_icon_size_pct() -> int:
    try:
        return max(70, min(160, int(get_bar_style_opt("icon_size_pct", 100))))
    except Exception:
        return 100


def set_bar_icon_size_pct(pct: int) -> int:
    return int(set_bar_style_opt("icon_size_pct", max(70, min(160, int(pct)))))


def get_bar_popup_icon_size_pct() -> int:
    try:
        return max(70, min(160, int(get_bar_style_opt("popup_icon_size_pct", 100))))
    except Exception:
        return 100


def set_bar_popup_icon_size_pct(pct: int) -> int:
    return int(set_bar_style_opt("popup_icon_size_pct", max(70, min(160, int(pct)))))


def get_bar_focus_ring_style() -> str:
    raw = str(get_bar_style_opt("focus_ring_style", "glow") or "").strip().lower()
    return raw if raw in ("glow", "border", "solid") else "glow"


def set_bar_focus_ring_style(val: str) -> str:
    raw = str(val or "").strip().lower()
    return str(set_bar_style_opt("focus_ring_style", raw if raw in ("glow", "border", "solid") else "glow"))


def get_bar_animations_enabled() -> bool:
    return bool(get_bar_style_opt("animations", True))


def set_bar_animations_enabled(val: bool) -> bool:
    return bool(set_bar_style_opt("animations", bool(val)))


def get_bar_workspace_icon_style() -> str:
    raw = str(get_bar_style_opt("workspace_icon_style", "dots") or "").strip().lower()
    return raw if raw in ("dots", "numbers", "bars") else "dots"


def set_bar_workspace_icon_style(val: str) -> str:
    raw = str(val or "").strip().lower()
    return str(set_bar_style_opt("workspace_icon_style", raw if raw in ("dots", "numbers", "bars") else "dots"))


_WS_BLOCK_BEGIN = "// ncui-workspaces:begin"
_WS_BLOCK_END = "// ncui-workspaces:end"
_WS_BINDS_BEGIN = "// ncui-workspaces-binds:begin"
_WS_BINDS_END = "// ncui-workspaces-binds:end"


def render_niri_workspace_parts(existing_config_kdl: str, count: int) -> tuple[list[str], list[str]]:
    """Return `(workspace_decl_lines, bind_lines)` skipping user overrides in `existing_config_kdl`."""
    n = max(1, min(10, int(count)))
    src = str(existing_config_kdl or "")
    decls: list[str] = []
    for i in range(1, n + 1):
        if not re.search(rf'(?m)^\s*workspace\s+"{i}"\b', src):
            decls.append(f'workspace "{i}"')
    binds: list[str] = []
    for i in range(1, n + 1):
        key = str(i % 10)
        has_combo = bool(re.search(rf"(?m)^\s*(?:Mod|Super)\+{key}\b", src))
        has_act = bool(re.search(rf'\bfocus-workspace\s+(?:{i}|"{i}")\b', src))
        if not has_combo and not has_act:
            binds.append(f"    Mod+{key} {{ focus-workspace {i}; }}")
    return decls, binds


def render_niri_workspaces_block(existing_config_kdl: str, count: int, include_binds: bool = False) -> str:
    """Build delimited `workspace` KDL block (single-`binds` safe for Niri 26.04+)."""
    decls, binds = render_niri_workspace_parts(existing_config_kdl, count)
    lines = [_WS_BLOCK_BEGIN, *decls]
    if include_binds and binds:
        lines.append("binds {")
        lines.append(f"    {_WS_BINDS_BEGIN}")
        lines.extend(binds)
        lines.append(f"    {_WS_BINDS_END}")
        lines.append("}")
    lines.append(_WS_BLOCK_END)
    return "\n".join(lines)


def _merge_niri_ws_into_ncui(ncui_txt: str, cfg_txt: str, ws_cnt: int) -> str:
    """Update workspace declarations & single-`binds` workspace entries inside `ncui.kdl`."""
    decls, binds = render_niri_workspace_parts(cfg_txt, ws_cnt)
    ws_decl_blk = "\n".join([_WS_BLOCK_BEGIN, *decls, _WS_BLOCK_END])
    blk_re = re.compile(rf"(?ms)^{re.escape(_WS_BLOCK_BEGIN)}\b.*?^{re.escape(_WS_BLOCK_END)}[ \t]*\n?")
    # Strip legacy top-level workspace block (which may have contained a duplicate `binds { ... }`)
    if blk_re.search(ncui_txt):
        out = blk_re.sub(ws_decl_blk + "\n", ncui_txt, count=1)
    else:
        out = ncui_txt.rstrip() + "\n\n" + ws_decl_blk + "\n"

    binds_inner = "\n".join([f"    {_WS_BINDS_BEGIN}", *binds, f"    {_WS_BINDS_END}"]) if binds else ""
    b_re = re.compile(rf"(?ms)^[ \t]*{re.escape(_WS_BINDS_BEGIN)}\b.*?^[ \t]*{re.escape(_WS_BINDS_END)}[ \t]*\n?")
    if b_re.search(out):
        out = b_re.sub((binds_inner + "\n") if binds_inner else "", out, count=1)
    elif binds_inner:
        m_binds = re.search(r"(?ms)^binds\s*\{(.*?)^\}", out)
        if m_binds:
            ins_at = m_binds.end(1)
            prefix = "" if out[:ins_at].endswith("\n") else "\n"
            out = out[:ins_at] + prefix + binds_inner + "\n" + out[ins_at:]
        else:
            out = out.rstrip() + "\n\nbinds {\n" + binds_inner + "\n}\n"
    return out


def sync_niri_workspaces_config(count: int | None = None, niri_dir_override: str | None = None) -> bool:
    """Update `ncui.kdl` workspace declarations & `Mod+1..0` binds safely with rollback."""
    if os.environ.get("NC_UI_OFFSCREEN") == "1" and niri_dir_override is None:
        return False
    ndir = os.path.expanduser(niri_dir_override) if niri_dir_override else os.path.join(_xdg_base("XDG_CONFIG_HOME", "~/.config"), "niri")
    cfg_p = os.path.join(ndir, "config.kdl")
    ncui_p = os.path.join(ndir, "ncui.kdl")
    if not os.path.isfile(cfg_p) and not os.path.isfile(ncui_p):
        return False

    ws_cnt = get_bar_workspace_count() if count is None else max(1, min(10, int(count)))
    cfg_txt = ""
    if os.path.isfile(cfg_p):
        try:
            cfg_txt = open(cfg_p, "r", encoding="utf-8").read()
        except OSError:
            cfg_txt = ""

    ncui_existed = os.path.isfile(ncui_p)
    ncui_txt = ""
    if ncui_existed:
        try:
            ncui_txt = open(ncui_p, "r", encoding="utf-8").read()
        except OSError:
            return False
        if not ncui_txt.lstrip().startswith("// managed-by: nc-ui"):
            return False
    else:
        ncui_txt = "// managed-by: nc-ui\n// Generated by 'nc-ctl setup'. Safe to regenerate with '--force'.\n"

    new_txt = _merge_niri_ws_into_ncui(ncui_txt, cfg_txt, ws_cnt)

    if new_txt == ncui_txt and ncui_existed:
        return True

    bak = f"{ncui_p}.ws_bak.{os.getpid()}"
    try:
        os.makedirs(ndir, exist_ok=True)
        if ncui_existed:
            shutil.copy2(ncui_p, bak)
        with open(ncui_p, "w", encoding="utf-8") as f:
            f.write(new_txt)
        if os.path.isfile(cfg_p) and shutil.which("niri"):
            res = subprocess.run(["niri", "validate", "-c", cfg_p], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=2.5, check=False)
            if res.returncode != 0:
                if ncui_existed and os.path.exists(bak):
                    shutil.copy2(bak, ncui_p)
                elif not ncui_existed and os.path.exists(ncui_p):
                    os.unlink(ncui_p)
                return False
        if niri_dir_override is None and shutil.which("niri"):
            subprocess.run(["niri", "msg", "action", "load-config-file"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=1.5, check=False)
        return True
    except OSError:
        return False
    finally:
        try:
            if os.path.exists(bak):
                os.unlink(bak)
        except OSError:
            pass


def _discover_installed_default_bar_plugins() -> list[dict]:
    """Scan installed plugin_*.py files via AST for PLUGIN_META entries declaring `default_zone`."""
    found: dict[str, dict] = {}
    for d in iter_plugin_dirs():
        if not os.path.isdir(d):
            continue
        try:
            fnames = sorted(os.listdir(d))
        except OSError:
            continue
        for fname in fnames:
            if not (fname.startswith("plugin_") and fname.endswith(".py")):
                continue
            fpath = os.path.join(d, fname)
            if not os.path.isfile(fpath):
                continue
            try:
                tree = ast.parse(open(fpath, "r", encoding="utf-8").read(), filename=fpath)
            except Exception:
                continue
            for node in tree.body:
                if isinstance(node, ast.Assign) and any(
                    isinstance(tgt, ast.Name) and tgt.id == "PLUGIN_META" for tgt in node.targets
                ):
                    try:
                        meta = ast.literal_eval(node.value)
                    except Exception:
                        meta = None
                    if isinstance(meta, dict) and meta.get("default_zone") and meta.get("module_id"):
                        mod_id = str(meta["module_id"]).strip()
                        if mod_id not in found:
                            found[mod_id] = meta
                    break
    return list(found.values())


def seed_bar_config_from_template(tpl_path: str, dst_path: str) -> bool:
    """Seed `config.jsonc` from core bar template + ONLY installed optional packages' bar plugins."""
    try:
        with open(tpl_path, "r", encoding="utf-8") as f:
            data = json.loads(strip_jsonc_comments(f.read()))
        if not isinstance(data, dict):
            return False
    except Exception:
        return False

    plugins = _discover_installed_default_bar_plugins()
    # Two passes so chained `default_after` anchors (e.g. notifications after calendar) resolve cleanly
    pending = list(plugins)
    for _pass in range(2):
        next_pending = []
        for meta in pending:
            mod_id = str(meta.get("module_id") or "").strip()
            zone = str(meta.get("default_zone") or "").strip()
            after = str(meta.get("default_after") or "").strip()
            bdef = meta.get("bar")
            if not mod_id or zone not in ("modules-left", "modules-center", "modules-right"):
                continue
            arr = data.setdefault(zone, [])
            if not isinstance(arr, list):
                continue
            if mod_id not in arr:
                if after and after in arr:
                    arr.insert(arr.index(after) + 1, mod_id)
                elif after and _pass == 0:
                    next_pending.append(meta)
                    continue
                else:
                    arr.append(mod_id)
            if isinstance(bdef, dict) and mod_id not in data:
                data[mod_id] = dict(bdef)
        pending = next_pending

    os.makedirs(os.path.dirname(dst_path), exist_ok=True)
    with open(dst_path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=4, ensure_ascii=False)
        f.write("\n")
    return True


def ensure_bar_config_seeded() -> str:
    """Ensure native `~/.config/ncui/bar/{config.jsonc,style.css}` exist and return the dir."""
    bar_dir = get_bar_config_dir()
    cfg_dst = os.path.join(bar_dir, "config.jsonc")
    css_dst = os.path.join(bar_dir, "style.css")
    if os.path.isfile(cfg_dst) and os.path.isfile(css_dst):
        return bar_dir

    wb = _load_waybar_compat() if get_waybar_compat_enabled() else None
    if wb is not None and wb.has_waybar_user_config() and not os.path.exists(cfg_dst):
        wb.import_from_waybar(bar_dir)

    if not os.path.isfile(cfg_dst):
        tpl = find_package_file("config", "bar", "config.jsonc")
        if tpl and os.path.isfile(tpl):
            try:
                seed_bar_config_from_template(tpl, cfg_dst)
            except OSError:
                pass
    if not os.path.isfile(css_dst):
        tpl = find_package_file("config", "bar", "style.css")
        if tpl and os.path.isfile(tpl):
            try:
                os.makedirs(bar_dir, exist_ok=True)
                shutil.copy2(tpl, css_dst)
            except OSError:
                pass
    return bar_dir


def resolve_bar_file(filename: str) -> str:
    """Locate a bar file across `~/.config/ncui/bar`, optional legacy Waybar dir, and defaults."""
    primary = os.path.join(get_bar_config_dir(), filename)
    if os.path.isfile(primary):
        return primary
    if get_waybar_compat_enabled():
        wb = _load_waybar_compat()
        if wb is not None:
            legacy = os.path.join(wb.get_waybar_config_dir(), filename)
            if os.path.isfile(legacy):
                return legacy
    tpl = find_package_file("config", "bar", filename)
    return tpl if (tpl and os.path.isfile(tpl)) else ""


def is_live_bar_backend() -> bool:
    """Return True when active bar (`nc-bar`) supports real-time IPC updates without restarts."""
    return get_bar_backend() == "nc-bar"


def reload_config_in_place() -> dict:
    """Reload `CONFIG` in-place from disk so existing module references see fresh values."""
    fresh = load_config()
    CONFIG.clear()
    CONFIG.update(fresh)
    return CONFIG


def reload_theme_in_place() -> dict:
    """Reload `THEME` in-place from disk so existing module references see fresh values."""
    fresh = load_theme()
    THEME.clear()
    THEME.update(fresh)
    in_pad, out_mar = get_layout_margins()
    THEME.setdefault("geometry", {})["panel_padding"] = in_pad
    THEME["geometry"]["screen_margin"] = out_mar
    THEME["geometry"]["popup_gap_top"] = out_mar
    return THEME


def reload_active_bar(css_only: bool = False) -> bool:
    """Reload whichever bar backend (`nc-bar` or legacy `waybar`) is active."""
    if os.environ.get("NC_UI_OFFSCREEN") == "1":
        return True
    if get_bar_backend() == "waybar":
        wb = _load_waybar_compat()
        if wb is not None:
            wb.sync_to_waybar(get_bar_config_dir())
            return wb.reload_waybar()
        return False
    try:
        from bar.ipc import send_bar_ipc
        resp = send_bar_ipc({"cmd": "reload-css" if css_only else "reload"}, timeout=0.35)
        return bool(resp and resp.get("ok"))
    except Exception:
        return False


def refresh_bar_modules(mod_ids: list[str] | None = None) -> bool:
    """Immediately wake matching `nc-bar` modules in-place (no-op on legacy Waybar/offscreen)."""
    if os.environ.get("NC_UI_OFFSCREEN") == "1" or not is_live_bar_backend():
        return False
    try:
        from bar.ipc import send_bar_ipc
        resp = send_bar_ipc({"cmd": "refresh", "modules": list(mod_ids or [])}, timeout=0.25)
        return bool(resp and resp.get("ok"))
    except Exception:
        return False


def schedule_live_bar_css(force_palette: bool = False, sync_radius: bool = False, debounce_ms: int = 0) -> None:
    """Apply bar CSS updates immediately or debounced when `nc-bar` live mode is active."""
    if os.environ.get("NC_UI_OFFSCREEN") == "1" or not is_live_bar_backend():
        return
    if debounce_ms > 0:
        from core import probe
        probe.enqueue_latest(
            "ncbar_live_css",
            lambda fp=force_palette, sr=sync_radius: apply_bar_palette(force_palette=fp, sync_radius=sr),
            debounce_ms=debounce_ms,
        )
    else:
        apply_bar_palette(force_palette=force_palette, sync_radius=sync_radius)


def notify_nc_ai_theme_reload() -> None:
    """Notify a running `nc-ai` UI process to reload `theme.toml` live (non-blocking)."""
    if os.environ.get("NC_UI_OFFSCREEN") == "1":
        return
    rt_base = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    sock_p = os.path.join(rt_base, "ncui-ai", "ui.sock")
    if not os.path.exists(sock_p):
        return

    def _send() -> None:
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.settimeout(0.25)
                s.connect(sock_p)
                s.sendall(b'{"action":"reload_theme"}\n')
        except OSError:
            pass

    threading.Thread(target=_send, daemon=True).start()


def _update_niri_bar_spawn(path: str, target_bin: str, validate: bool = False) -> None:
    if not os.path.isfile(path):
        return
    try:
        orig = open(path, "r", encoding="utf-8").read()
    except OSError:
        return
    pat = re.compile(r'(?m)^(\s*spawn-at-startup\s+)"(?:nc-bar|waybar)"')
    if not pat.search(orig):
        return
    new_txt = pat.sub(lambda m: f'{m.group(1)}"{target_bin}"', orig)
    if new_txt == orig:
        return
    bak = f"{path}.bar_bak.{os.getpid()}"
    try:
        shutil.copy2(path, bak)
        with open(path, "w", encoding="utf-8") as f:
            f.write(new_txt)
        if validate and shutil.which("niri"):
            res = subprocess.run(["niri", "validate", "-c", path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=2.5, check=False)
            if res.returncode != 0:
                shutil.copy2(bak, path)
    except OSError:
        pass
    finally:
        try:
            if os.path.exists(bak):
                os.unlink(bak)
        except OSError:
            pass


def _stop_ncbar_processes() -> None:
    """Stop all running user-owned `nc-bar` instances (matching both `comm` and script path)."""
    import signal
    import time
    from core import probe

    uid = str(os.getuid())
    my_pid = os.getpid()

    def _find_pids() -> list[int]:
        pids: set[int] = set()
        for pat in (["-u", uid, "-x", "nc-bar"], ["-u", uid, "-f", r"(^|/)nc-bar([[:space:]]|$)"]):
            ok, out = probe.run_cmd(["pgrep", *pat], timeout=1.0)
            if ok and out:
                for tok in out.split():
                    if tok.isdigit() and int(tok) != my_pid:
                        pids.add(int(tok))
        return sorted(pids)

    targets = _find_pids()
    if not targets:
        return
    for pid in targets:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    deadline = time.monotonic() + 0.6
    while time.monotonic() < deadline and _find_pids():
        time.sleep(0.05)


def switch_bar_backend(target: str) -> tuple[bool, str]:
    """Switch active bar backend (`nc-bar` or `waybar`), update Niri autostart, and restart daemon."""
    clean = str(target or "").strip().lower()
    if clean not in ("nc-bar", "waybar"):
        return False, f"Unsupported bar backend: {target}"
    wb = _load_waybar_compat()
    if clean == "waybar":
        if wb is None:
            return False, "Waybar compatibility module is not installed."
        if not wb.is_waybar_installed():
            return False, "waybar binary not found in PATH."

    set_bar_backend(clean)
    bar_dir = ensure_bar_config_seeded()
    niri_dir_p = os.path.join(_xdg_base("XDG_CONFIG_HOME", "~/.config"), "niri")
    _update_niri_bar_spawn(os.path.join(niri_dir_p, "ncui.kdl"), clean, validate=False)
    _update_niri_bar_spawn(os.path.join(niri_dir_p, "config.kdl"), clean, validate=True)

    if os.environ.get("NC_UI_OFFSCREEN") == "1":
        return True, clean

    from core import probe
    if clean == "waybar":
        _stop_ncbar_processes()
        wb.sync_to_waybar(bar_dir)
        wb.start_waybar()
    else:
        if wb is not None:
            wb.stop_waybar()
        _stop_ncbar_processes()
        ncbar_bin = find_bin("nc-bar")
        if ncbar_bin:
            probe.spawn_bg([ncbar_bin])
    return True, clean


def _config_path() -> str:
    return os.path.join(get_config_dir(), "config.toml")


def _theme_path() -> str:
    return os.path.join(get_config_dir(), "theme.toml")


CONFIG_DIR = get_config_dir()
THEME_PATH = _theme_path()
CONFIG_PATH = _config_path()

# MEMENTO ARCHITETTURALE (Golden Standard §5.1 / §5.2):
# Sono ammessi SOLO stili di cornice a cella singola con metriche verticali continue.
# Stili a mezzo-blocco ("block" ▛▀▜) o puntinati sugli angoli ("dotted") sono vietati
# perché spezzano le protrusioni Cairo sul titolo e l'allineamento dei montanti verticali.
BOX_STYLES = {
    "rounded": {
        "tl": "\u256d", "tr": "\u256e", "bl": "\u2570", "br": "\u256f",
        "h": "\u2500", "v": "\u2502", "ml": "\u251c", "mr": "\u2524",
        "mt": "\u252c", "mb": "\u2534", "mc": "\u253c",
    },
    "hybrid": {
        "tl": "\u250c", "tr": "\u2510", "bl": "\u2514", "br": "\u2518",
        "h": "\u2500", "v": "\u2502", "ml": "\u251c", "mr": "\u2524",
        "mt": "\u252c", "mb": "\u2534", "mc": "\u253c",
    },
    "sharp": {
        "tl": "\u250c", "tr": "\u2510", "bl": "\u2514", "br": "\u2518",
        "h": "\u2500", "v": "\u2502", "ml": "\u251c", "mr": "\u2524",
        "mt": "\u252c", "mb": "\u2534", "mc": "\u253c",
    },
    "dashed": {
        "tl": "\u256d", "tr": "\u256e", "bl": "\u2570", "br": "\u256f",
        "h": "\u2500", "v": "\u2502", "ml": "\u251c", "mr": "\u2524",
        "mt": "\u252c", "mb": "\u2534", "mc": "\u253c",
    },
    "double": {
        "tl": "\u2554", "tr": "\u2557", "bl": "\u255a", "br": "\u255d",
        "h": "\u2550", "v": "\u2551", "ml": "\u2560", "mr": "\u2563",
        "mt": "\u2566", "mb": "\u2569", "mc": "\u256c",
    },
}

# MEMENTO MORFOLOGICO (Golden Standard §2 — Canale 1):
# Whitelist tassative per impedire che modifiche manuali a theme.toml o preset futuri
# introducano collisioni semantiche tra delimitatori (es. "(btn)" vs conteggi "(N)",
# "▸/·" su SelectPill vs InspectorCell, "-/+" su sezioni vs steppers Slider, "│" su KV vs bordi).
VALID_TITLE_BRACKETS = (("[ ", " ]"), (":: ", " ::"), ("\u2039 ", " \u203a"), ("\u00ab ", " \u00bb"))
VALID_SLIDER_BRACKETS = (("[", "]"), ("\u2590", "\u258c"))
VALID_SLIDER_GLYPHS = (("#", "-"), ("\u2588", "\u2591"), ("\u2501", "\u2500"), ("=", "\u00b7"))
VALID_PILL_DOTS = (("\u25cf", "\u25cb"), ("\u25c6", "\u25c7"), ("\u25a0", "\u25a1"))
VALID_TAB_CAPS = (("\u258f", "\u2595"), ("\u2590", "\u258c"), ("\u2039", "\u203a"))
VALID_COLLAPSIBLE_ICONS = (("\u25bc", "\u25b6"), ("\uf078", "\uf054"), ("\u229f", "\u229e"))
VALID_TABLE_RULES = ("\u2500", "\u2501", "\u2550", "\u2504")
VALID_KV_SEPARATORS = (":", "\u203a", "\u2237")
NOTIF_STYLES = ("tactical", "classic", "clean", "cyberpunk")
HOVER_HELP_STYLES = NOTIF_STYLES
VOLUME_OVERDRIVE_STYLES = ("reverse_sweep", "split_scale", "thermal_core")
_NOTIF_STYLE_ALIASES = {
    "micro_tag": "tactical",
    "slim_ascii": "classic",
    "hud_strip": "clean",
    "blueprint_callout": "cyberpunk",
}


def _norm_notif_style(val, default: str = "tactical") -> str:
    s = str(val or "").strip().lower()
    s = _NOTIF_STYLE_ALIASES.get(s, s)
    return s if s in NOTIF_STYLES else default

# =====================================================================
# TEMA CAPOSTIPITE: NC-UI CYBERDECK (Riferimento Canonico NC-UI)
# =====================================================================
DEFAULT_THEME = {
    "typography": {
        "font_family": "Courier",
        "font_size": 12,
        "font_weight": "bold",
        "cursor_theme": "NCUI Cursor",
        "cursor_size": 16,
        "cursor_archive": "",
    },
    "geometry": {
        "compact_cols": 44,
        "expanded_cols": 96,
        "sidebar_nav_cols": 24,
        "popup_gap_top": 4,
        "popup_max_height": 900,
        "window_border_width": 1,
        "window_border_radius": 16,
        "panel_padding": 10,
        "card_spacing": 6,
        "screen_margin": 4,
        "default_key_width": 20,
        "row_gap": 2,
    },
    "ascii": {
        "box_style": "rounded",
        "title_brackets": ["[ ", " ]"],
        # INVARIANTE ASSOLUTO (§2.1): i controlli cliccabili discreti usano SEMPRE '[' e ']'.
        "button_brackets": ["[", "]"],
        "slider_brackets": ["▐", "▌"],
        "slider_fill": "█",
        "slider_empty": "░",
        "sparkline_chars": "\u2581\u2582\u2583\u2584\u2585\u2586\u2587\u2588",
        "pill_dots": ["◆", "◇"],
        "tab_caps": ["\u258f", "\u2595"],
        "collapsible_icons": ["\u25bc", "\u25b6"],
        "table_rule": "\u2500",
        "kv_separator": ":",
        "search_prefix": "/ >",
        "search_brackets": ["\u258f", "\u2595"],
        "search_cursor": "\u2502",
        "sys_notif_style": "tactical",
        "toast_style": "clean",
        "hover_help_style": "cyberpunk",
        "volume_overdrive_style": "reverse_sweep",
    },
    "colors": {
        "surface_bg": "#080a09",
        "window_opacity": 0.6,
        "box_opacity": 0.8,
        "toast_opacity": 0.8,
        "sys_notif_opacity": 0.8,
        "hover_help_opacity": 1.0,
        "bar_sync_opacity": True,
        "bar_sync_color": True,
        "window_bg": "rgba(8, 10, 9, 0.60)",
        "window_border": "#3c4540",
        "background": "#06080c",
        # Asse 1 — Structure (cornici, griglie, parentesi a riposo)
        "structure": "#3c4540",
        "structure_bg": "#131715",
        # Asse 3 — Inactive (opzioni non scelte, standby, hint)
        "inactive": "#59665f",
        # Asse 2 — Schema (chiavi KV, header tabelle, azioni neutre)
        "schema": "#8f9e96",
        # Asse 4 — Focus & Readout (titoli e valori di lettura)
        "focus": "#f5f7f6",
        "focus_val": "#dce3df",
        # Asse 5 — Intent (selezione/navigazione/focus)
        "intent": "#00ff73",
        "intent_soft": "#24c96e",
        "intent_bg": "#002611",
        # Asse 6 — Vitality (salute attiva OS e comandi costruttivi)
        "vitality": "#00e5c3",
        "vitality_soft": "#26b39e",
        "vitality_bg": "#002b26",
        # Asse 7a — Attention (modifiche staged/dirty, warning, cautela/reset)
        "attention": "#ffd026",
        "attention_soft": "#c7a324",
        "attention_bg": "#332800",
        # Asse 7b — Interrupt (stop, disabilita, rimuovi, [x])
        "interrupt": "#ff3355",
        "interrupt_rest": "#c9495b",
        "interrupt_bg": "#38060e",
        # Asse 7c — Fault (errore critico, offline, timeout, DROP)
        "fault": "#ff1e38",
        "fault_soft": "#c73849",
        "fault_bg": "#3b050c",
        # Status Bar Color Palette (sincronizzata su bar/style.css)
        "bar_bg": "#080a09",
        "bar_pill_bg": "#131715",
        "bar_fg": "#dce3df",
        "bar_accent": "#00ff73",
        "bar_active": "#00e5c3",
        "bar_warn": "#ffd026",
        "bar_crit": "#ff1e38",
        # Alias legacy sincronizzati automaticamente da sanitize_theme_dict()
        "primary": "#f5f7f6",
        "secondary": "#8f9e96",
        "muted": "#59665f",
        "accent": "#00ff73",
        "info": "#00ff73",
        "box_inactive": "#3c4540",
        "box_elected": "#3c4540",
        "box_highlight": "#f5f7f6",
        "box_selected": "#f5f7f6",
        "input_bg": "#0b0e15",
        "input_fg": "#ffffff",
        "input_placeholder": "#596278",
        "input_border": "#3c4540",
        "input_border_focus": "#00ff73",
        "thresholds": {
            "normal": "#00e5c3",
            "warning": "#ffd026",
            "alert": "#ff3355",
            "critical": "#ff1e38",
        },
    },
}

DEFAULT_CONFIG = {
    "general": {
        "language": "en",
        "log_file": "/tmp/nc-ui.log",
        "log_level": 3,
        "enable_hover_tooltips": True,
        "hover_tooltip_delay": 0.7,
        "show_hotkeys_at_startup": True,
        "super_bar_focus_enabled": True,
        "super_focus_target": "custom/settings",
        "esc_returns_to_bar": False,
        "terminal": "auto",
        "pkg_manager": "auto",
    },
    "control_center": {
        "width_px": 960,
        "ui_scale": "auto",
        "side": "right",
        "push_niri": False,
        "panel_style": "standard",
        "hide_unavailable_settings": False,
        "inner_padding": 10,
        "outer_margin": 4,
    },
    "capture": {
        "action": "clipboard",
    },
    "bar": {
        "backend": "nc-bar",
        "center_mode": "calendar",
        "workspace_count": 2,
        "workspace_style": "multi",
        "layout_style": "floating",
        "pill_style": "pill",
        "bar_bg_opacity": 80,
        "bar_pill_opacity": 62,
        "bar_hover_brightness": 35,
        "bar_hover_tint": 35,
        "window_bg_opacity": 0,
        "media_bg_opacity": 0,
        "font_sync_ui": True,
        "font_size_px": 13,
        "icon_size_pct": 100,
        "popup_icon_size_pct": 100,
        "focus_ring_style": "glow",
        "animations": True,
        "workspace_icon_style": "dots",
        "waybar_compat": True,
        "window_width_pct": 40,
        "media_width_pct": 60,
        "lock_cmd": "",
    },
    "wallpaper": {
        "nc_matrix_bin": "",
    },
    "panels": {
        "refresh_ms": {
            "calendar":      0,
            "notifications": 1500,
            "ram":           1000,
            "cpu":           1000,
            "gpu":           1000,
            "network":       1500,
            "audio":         1500,
            "capture":       0,
            "display":       2000,
            "clipboard":     1500,
            "power":         3000,
            "ups":           3000,
            "kb_layout":     2000,
            "storage":       5000,
            "session":       0,
        }
    },
    "network": {
        "monitored_interfaces": "auto",
        "default_speed_unit": "bytes",
        "show_bar_speed": False,
        "wan": {"primary_ip": "", "primary_label": "Primary WAN", "failover_label": "Failover WAN"},
        "watchdog": [],
    },
    "power": {
        "nut": {
            "enabled": False,
            "host": "127.0.0.1",
            "port": 3493,
            "ups_name": "",
            "poll_interval": 5,
            "low_pct": 20,
        }
    },
    "storage": {"nas": {"enabled": False, "host": "", "ssh_user": ""}},
}


def _unique_existing_paths(*paths: str) -> list[str]:
    seen, out = set(), []
    for p in paths:
        if p and os.path.exists(p):
            rp = os.path.realpath(p)
            if rp not in seen:
                seen.add(rp)
                out.append(rp)
    return out


def _deep_merge(base: dict, override: dict) -> dict:
    res = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(res.get(k), dict):
            res[k] = _deep_merge(res[k], v)
        else:
            res[k] = copy.deepcopy(v)
    return res


def _load_toml(path: str) -> dict:
    if not os.path.exists(path) or tomllib is None:
        return {}
    try:
        with open(path, "rb") as f:
            return tomllib.load(f)
    except Exception:
        return {}


def _norm_hex_color(val, default: str = "#080a0f") -> str:
    s = str(val or "").strip()
    if re.match(r"^#[0-9a-fA-F]{6}$", s):
        return s.lower()
    return default


def _blend_hex(fg_hex: str, bg_hex: str, fg_weight: float) -> str:
    """Miscela linearmente `fg_hex` e `bg_hex` in RGB per derivare capsule `*_bg` e toni `*_soft` coerenti."""
    fg = _norm_hex_color(fg_hex, "#ffffff")
    bg = _norm_hex_color(bg_hex, "#080a0f")
    w = max(0.0, min(1.0, float(fg_weight)))
    r = int(round(int(fg[1:3], 16) * w + int(bg[1:3], 16) * (1.0 - w)))
    g = int(round(int(fg[3:5], 16) * w + int(bg[3:5], 16) * (1.0 - w)))
    b = int(round(int(fg[5:7], 16) * w + int(bg[5:7], 16) * (1.0 - w)))
    return f"#{max(0, min(255, r)):02x}{max(0, min(255, g)):02x}{max(0, min(255, b)):02x}"


def derive_axis_companions(axis_key: str, hex_val: str, surface_hex: str = "#080a0f") -> dict[str, str]:
    """
    MEMENTO CROMATICO (Golden Standard §4.1):
    Quando un utente personalizza il colore primario di un singolo asse semantico, i relativi
    sotto-toni (`*_bg`, `*_soft`, `interrupt_rest`, `focus_val`, `structure_bg`) DEVONO essere
    ricalcolati armonicamente rispetto a `surface_hex`, evitando che rimangano orfani su vecchie tinte.
    """
    hx = _norm_hex_color(hex_val, DEFAULT_THEME["colors"].get(axis_key, "#ffffff"))
    surf = _norm_hex_color(surface_hex, "#080a0f")
    out: dict[str, str] = {axis_key: hx}
    if axis_key == "structure":
        out["structure_bg"] = _blend_hex(hx, surf, 0.24)
    elif axis_key == "focus":
        out["focus_val"] = _blend_hex(hx, "#9cb4dc", 0.78)
    elif axis_key == "intent":
        out["intent_soft"] = _blend_hex(hx, "#60708a", 0.68)
        out["intent_bg"] = _blend_hex(hx, surf, 0.17)
    elif axis_key == "vitality":
        out["vitality_soft"] = _blend_hex(hx, "#507060", 0.68)
        out["vitality_bg"] = _blend_hex(hx, surf, 0.16)
    elif axis_key == "attention":
        out["attention_soft"] = _blend_hex(hx, "#605c40", 0.72)
        out["attention_bg"] = _blend_hex(hx, surf, 0.17)
    elif axis_key == "interrupt":
        out["interrupt_rest"] = _blend_hex(hx, "#685870", 0.66)
        out["interrupt_bg"] = _blend_hex(hx, surf, 0.18)
    elif axis_key == "fault":
        out["fault_soft"] = _blend_hex(hx, "#684850", 0.70)
        out["fault_bg"] = _blend_hex(hx, surf, 0.19)
    return out


def sanitize_theme_dict(theme_dict: dict) -> dict:
    """
    MEMENTO DI GUARDIA (Golden Standard §2, §4, §5):
    Sanitizza in-place qualsiasi dizionario tema (caricato da disco, importato da `.toml` esterno
    o applicato da preset), bloccando qualsiasi tentativo di:
      1. sostituire `button_brackets = ["[", "]"]` con `(...)`, `<...>`, `{...}` o stringhe vuote;
      2. usare glifi ambigui/collidenti su `pill_dots`, `slider_fill`, `tab_caps`, `collapsible_icons`, `kv_separator`;
      3. usare `box_style` fuori metrica o lasciare disallineati `thresholds` e alias colore legacy.
    """
    theme_dict.setdefault("typography", {}).pop("notif_font_scale", None)

    asc = theme_dict.setdefault("ascii", {})
    st_name = str(asc.get("box_style", "rounded") or "rounded").strip().lower()
    if st_name == "heavy":
        st_name = "hybrid"
    elif st_name == "ascii":
        st_name = "sharp"
    if st_name not in BOX_STYLES:
        st_name = "rounded"
    asc["box_style"] = st_name
    asc["chars"] = dict(BOX_STYLES[st_name])

    # Invariante morfologico assoluto: tutti i controlli cliccabili discreti usano '[' e ']'
    asc["button_brackets"] = ["[", "]"]
    asc["search_brackets"] = ["\u258f", "\u2595"]

    def _norm_pair(raw, valid_pairs: tuple, default_pair: tuple[str, str]) -> list[str]:
        if isinstance(raw, (list, tuple)) and len(raw) >= 2:
            cand = (str(raw[0] or ""), str(raw[1] or ""))
            if cand in valid_pairs:
                return [cand[0], cand[1]]
        return [default_pair[0], default_pair[1]]

    asc["title_brackets"] = _norm_pair(asc.get("title_brackets"), VALID_TITLE_BRACKETS, ("[ ", " ]"))
    asc["slider_brackets"] = _norm_pair(asc.get("slider_brackets"), VALID_SLIDER_BRACKETS, ("[", "]"))
    asc["pill_dots"] = _norm_pair(asc.get("pill_dots"), VALID_PILL_DOTS, ("\u25cf", "\u25cb"))
    asc["tab_caps"] = _norm_pair(asc.get("tab_caps"), VALID_TAB_CAPS, ("\u258f", "\u2595"))
    asc["collapsible_icons"] = _norm_pair(asc.get("collapsible_icons"), VALID_COLLAPSIBLE_ICONS, ("\u25bc", "\u25b6"))

    sl_pair = (str(asc.get("slider_fill") or "#")[:1], str(asc.get("slider_empty") or "-")[:1])
    if sl_pair not in VALID_SLIDER_GLYPHS:
        sl_pair = ("#", "-")
    asc["slider_fill"], asc["slider_empty"] = sl_pair[0], sl_pair[1]

    tr = str(asc.get("table_rule") or "\u2500")[:1]
    asc["table_rule"] = tr if tr in VALID_TABLE_RULES else "\u2500"

    kvs = str(asc.get("kv_separator") or ":")[:2].strip()
    asc["kv_separator"] = kvs if kvs in VALID_KV_SEPARATORS else ":"

    sp_chars = str(asc.get("sparkline_chars") or "")
    if len(sp_chars) < 2:
        asc["sparkline_chars"] = DEFAULT_THEME["ascii"]["sparkline_chars"]

    scur = str(asc.get("search_cursor") or "\u2502")[:1]
    if scur in ("\u2588", "|"):
        scur = "\u2502"
    asc["search_cursor"] = scur if scur in ("\u2502", "_") else "\u2502"
    spref = str(asc.get("search_prefix") or "\uf002 >").strip()
    asc["search_prefix"] = spref if spref in ("\uf002 >", "/ >", "\u203a", "? >") else "\uf002 >"
    asc["sys_notif_style"] = _norm_notif_style(asc.get("sys_notif_style"), "clean")
    asc["toast_style"] = _norm_notif_style(asc.get("toast_style"), "tactical")
    asc["hover_help_style"] = _norm_notif_style(asc.get("hover_help_style"), "cyberpunk")

    colors = theme_dict.setdefault("colors", {})
    def_c = DEFAULT_THEME["colors"]
    surf_hex = _norm_hex_color(colors.get("surface_bg"), def_c["surface_bg"])
    colors["surface_bg"] = surf_hex
    try:
        win_op = max(0.05, min(1.0, float(colors.get("window_opacity", def_c["window_opacity"]))))
    except Exception:
        win_op = def_c["window_opacity"]
    colors["window_opacity"] = win_op
    try:
        box_op = max(0.0, min(1.0, float(colors.get("box_opacity", def_c["box_opacity"]))))
    except Exception:
        box_op = def_c["box_opacity"]
    colors["box_opacity"] = box_op
    try:
        toast_op = max(0.0, min(1.0, float(colors.get("toast_opacity", def_c["toast_opacity"]))))
    except Exception:
        toast_op = def_c["toast_opacity"]
    colors["toast_opacity"] = toast_op
    try:
        sys_notif_op = max(0.0, min(1.0, float(colors.get("sys_notif_opacity", def_c["sys_notif_opacity"]))))
    except Exception:
        sys_notif_op = def_c["sys_notif_opacity"]
    colors["sys_notif_opacity"] = sys_notif_op
    try:
        hover_op = max(0.0, min(1.0, float(colors.get("hover_help_opacity", def_c["hover_help_opacity"]))))
    except Exception:
        hover_op = def_c["hover_help_opacity"]
    colors["hover_help_opacity"] = hover_op
    colors["bar_sync_opacity"] = bool(colors.get("bar_sync_opacity", colors.get("waybar_sync_opacity", True)))
    colors["bar_sync_color"] = bool(colors.get("bar_sync_color", colors.get("waybar_sync_color", True)))

    for ck in (
        "structure", "structure_bg", "inactive", "schema", "focus", "focus_val",
        "intent", "intent_soft", "intent_bg", "vitality", "vitality_soft", "vitality_bg",
        "attention", "attention_soft", "attention_bg", "interrupt", "interrupt_rest", "interrupt_bg",
        "fault", "fault_soft", "fault_bg",
    ):
        colors[ck] = _norm_hex_color(colors.get(ck), def_c[ck])

    bar_fallbacks = {
        "bar_bg": ("wb_bg", surf_hex),
        "bar_pill_bg": ("wb_pill_bg", colors["structure_bg"]),
        "bar_fg": ("wb_fg", colors["focus_val"]),
        "bar_accent": ("wb_accent", colors["intent"]),
        "bar_active": ("wb_active", colors["vitality"]),
        "bar_warn": ("wb_warn", colors["attention"]),
        "bar_crit": ("wb_crit", colors["fault"]),
    }
    for bk, (legacy_wk, bdef) in bar_fallbacks.items():
        colors[bk] = _norm_hex_color(colors.get(bk) or colors.get(legacy_wk), bdef)

    r, g, b = int(surf_hex[1:3], 16), int(surf_hex[3:5], 16), int(surf_hex[5:7], 16)
    colors["window_bg"] = f"rgba({r}, {g}, {b}, {win_op:.2f})"
    colors["primary"] = colors["focus"]
    colors["secondary"] = colors["schema"]
    colors["muted"] = colors["inactive"]
    colors["accent"] = colors["intent"]
    colors["info"] = colors["intent"]
    colors["window_border"] = colors["structure"]
    colors["box_inactive"] = colors["structure"]
    colors["box_elected"] = colors["structure"]
    colors["box_highlight"] = colors["focus"]
    colors["box_selected"] = colors["focus"]
    colors["input_border"] = colors["structure"]
    colors["input_border_focus"] = colors["intent"]

    th = colors.setdefault("thresholds", {})
    th["normal"] = colors["vitality"]
    th["warning"] = colors["attention"]
    th["alert"] = colors["interrupt"]
    th["critical"] = colors["fault"]

    geom = theme_dict.setdefault("geometry", {})
    default_rad = 16 if st_name in ("rounded", "hybrid", "dashed") else 0
    try:
        raw_rad = geom.get("window_border_radius")
        geom["window_border_radius"] = max(0, min(32, int(raw_rad))) if raw_rad is not None else default_rad
    except Exception:
        geom["window_border_radius"] = default_rad
    try:
        geom["window_border_width"] = max(0, min(3, int(geom.get("window_border_width", 1))))
    except Exception:
        geom["window_border_width"] = 1
    try:
        geom["row_gap"] = max(0, min(6, int(geom.get("row_gap", 2))))
    except Exception:
        geom["row_gap"] = 2
    return theme_dict


_JSONC_COMMENT_RE = re.compile(r'("(?:\\.|[^"\\])*")|//[^\n]*|/\*[\s\S]*?\*/')
_TRAILING_COMMA_RE = re.compile(r",(\s*[}\]])")


def strip_jsonc_comments(text: str, strip_trailing_commas: bool = True) -> str:
    cleaned = _JSONC_COMMENT_RE.sub(lambda m: m.group(1) or "", str(text or ""))
    return _TRAILING_COMMA_RE.sub(r"\1", cleaned) if strip_trailing_commas else cleaned


_LEGACY_THEME_BAR_KEYS = {
    "waybar_sync_opacity": "bar_sync_opacity",
    "waybar_sync_color": "bar_sync_color",
    "wb_bg": "bar_bg",
    "wb_pill_bg": "bar_pill_bg",
    "wb_fg": "bar_fg",
    "wb_accent": "bar_accent",
    "wb_active": "bar_active",
    "wb_warn": "bar_warn",
    "wb_crit": "bar_crit",
}


def load_theme() -> dict:
    repo_theme = find_package_file("config", "ncui", "theme.toml")
    user_raw = _load_toml(_theme_path())
    merged = _deep_merge(DEFAULT_THEME, _load_toml(repo_theme) if repo_theme else {})
    merged = _deep_merge(merged, user_raw)
    u_cols = user_raw.get("colors") if isinstance(user_raw.get("colors"), dict) else {}
    m_cols = merged.setdefault("colors", {})
    for old_k, new_k in _LEGACY_THEME_BAR_KEYS.items():
        if old_k in u_cols and new_k not in u_cols:
            m_cols[new_k] = u_cols[old_k]
    return sanitize_theme_dict(merged)


_CONFIG_FILE_SIG: tuple[str, int, int] | None = None


def _stat_config_sig(path: str) -> tuple[str, int, int]:
    try:
        st = os.stat(path)
        return (path, st.st_mtime_ns, st.st_size)
    except OSError:
        return (path, 0, 0)


def _ensure_config_fresh() -> None:
    """Auto-reload `CONFIG` in-place when `config.toml` changed on disk."""
    if _CONFIG_FILE_SIG is None:
        return
    if _stat_config_sig(_config_path()) != _CONFIG_FILE_SIG:
        reload_config_in_place()


def load_config() -> dict:
    global _CONFIG_FILE_SIG
    cfg_p = _config_path()
    repo_cfg = find_package_file("config", "ncui", "config.toml")
    user_raw = _load_toml(cfg_p)
    _CONFIG_FILE_SIG = _stat_config_sig(cfg_p)
    merged = _deep_merge(DEFAULT_CONFIG, _load_toml(repo_cfg) if repo_cfg else {})
    merged = _deep_merge(merged, user_raw)
    u_bar = user_raw.get("bar") if isinstance(user_raw.get("bar"), dict) else {}
    bar_sec = merged.setdefault("bar", {})
    for leg_sec in ("waybar_widgets", "waybar_plugins"):
        leg_d = merged.pop(leg_sec, None)
        if isinstance(leg_d, dict):
            for k, v in leg_d.items():
                if k not in u_bar:
                    bar_sec[k] = v
    return merged


UI_SCALE_MODES = ("auto", "85", "90", "100", "115", "130", "145")
_ACTIVE_DISPLAY_METRICS = {"w": 1920, "h": 1080, "w_mm": 0, "h_mm": 0, "initialized": False}


def compute_auto_ui_scale(
    logical_w: int,
    logical_h: int,
    width_mm: int = 0,
    height_mm: int = 0,
) -> float:
    """Compute Wayland-aware cell scale preserving NC-UI column proportions across 720p..4K."""
    w = max(320, int(logical_w or 1920))
    h = max(240, int(logical_h or 1080))

    if h <= 740 or w <= 1000:
        return 0.875
    if h <= 800 or w <= 1150:
        return 0.915
    if h <= 920 or w <= 1380:
        return 0.955

    diag_in = 0.0
    lppi = 0.0
    if width_mm >= 180 and height_mm >= 120:
        diag_in = math.hypot(float(width_mm), float(height_mm)) / 25.4
        eff_lppi = math.hypot(float(w), float(h)) / max(1.0, diag_in)
        if 45.0 <= eff_lppi <= 360.0:
            lppi = eff_lppi

    if h <= 1520 and (lppi == 0.0 or lppi < 135.0):
        return 1.0

    max_vp_scale = max(1.0, (float(h) / 1080.0) ** 0.55)
    if lppi >= 135.0:
        ppi_scale = (lppi / 108.0) ** 0.78
        return round(max(1.0, min(1.55, ppi_scale, max_vp_scale)), 3)

    vh_scale = (float(h) / 1080.0) ** 0.30
    if diag_in >= 44.0:
        vh_scale = max(vh_scale, min(1.30, 1.0 + (diag_in - 32.0) * 0.013))
    return round(max(1.0, min(1.35, vh_scale, max_vp_scale)), 3)


def get_ui_scale_mode() -> str:
    from core.state import STATE
    st_val = STATE.get("control_center", "ui_scale", None)
    raw = st_val if st_val is not None else (CONFIG.get("control_center") or {}).get("ui_scale", "auto")
    s = str(raw or "auto").strip().lower().rstrip("%")
    if s in ("off", "manual", "1:1"):
        s = "100"
    return s if s in UI_SCALE_MODES else "auto"


def set_ui_scale_mode(mode: str) -> str:
    from core.state import STATE
    s = str(mode or "auto").strip().lower().rstrip("%")
    if s in ("off", "manual", "1:1"):
        s = "100"
    if s not in UI_SCALE_MODES:
        s = "auto"
    STATE.set("control_center", "ui_scale", s)
    CONFIG.setdefault("control_center", {})["ui_scale"] = s
    _update_toml_key_in_section("control_center", "ui_scale", f'"{s}"')
    notify_nc_ai_theme_reload()
    return s


def update_active_display_metrics(
    mon_w: int,
    mon_h: int,
    width_mm: int = 0,
    height_mm: int = 0,
) -> float:
    _ACTIVE_DISPLAY_METRICS["w"] = max(320, int(mon_w or 1920))
    _ACTIVE_DISPLAY_METRICS["h"] = max(240, int(mon_h or 1080))
    _ACTIVE_DISPLAY_METRICS["w_mm"] = max(0, int(width_mm or 0))
    _ACTIVE_DISPLAY_METRICS["h_mm"] = max(0, int(height_mm or 0))
    _ACTIVE_DISPLAY_METRICS["initialized"] = True
    return get_effective_ui_scale()


def get_active_display_metrics() -> dict:
    return dict(_ACTIVE_DISPLAY_METRICS)


def get_effective_ui_scale(
    mon_w: int | None = None,
    mon_h: int | None = None,
    width_mm: int | None = None,
    height_mm: int | None = None,
) -> float:
    mode = get_ui_scale_mode()
    if mode != "auto":
        try:
            return max(0.75, min(1.75, float(int(mode)) / 100.0))
        except Exception:
            return 1.0
    w = _ACTIVE_DISPLAY_METRICS["w"] if mon_w is None else int(mon_w)
    h = _ACTIVE_DISPLAY_METRICS["h"] if mon_h is None else int(mon_h)
    wm = _ACTIVE_DISPLAY_METRICS["w_mm"] if width_mm is None else int(width_mm)
    hm = _ACTIVE_DISPLAY_METRICS["h_mm"] if height_mm is None else int(height_mm)
    return compute_auto_ui_scale(w, h, wm, hm)


def get_effective_font_size_pt(scale: float | None = None) -> float:
    try:
        raw_fs = float((THEME.get("typography") or {}).get("font_size", 12) or 12)
    except Exception:
        raw_fs = 12.0
    sc = get_effective_ui_scale() if scale is None else float(scale)
    if abs(sc - 1.0) < 0.01:
        return raw_fs
    return round(max(8.5, min(20.0, raw_fs * sc)) * 2.0) / 2.0


def get_effective_layout_margins(scale: float | None = None) -> tuple[int, int]:
    in_pad, out_mar = get_layout_margins()
    sc = get_effective_ui_scale() if scale is None else float(scale)
    if abs(sc - 1.0) < 0.01:
        return in_pad, out_mar
    in_mul = 0.72 if sc < 0.90 else (0.82 if sc < 0.94 else sc)
    eff_in = max(4, min(64, int(round(in_pad * in_mul))))
    eff_out = 0 if out_mar == 0 else max(2, min(64, int(round(out_mar * sc))))
    return eff_in, eff_out


def get_effective_card_spacing(scale: float | None = None) -> int:
    try:
        raw_sp = max(0, min(24, int((THEME.get("geometry") or {}).get("card_spacing", 6))))
    except Exception:
        raw_sp = 6
    sc = get_effective_ui_scale() if scale is None else float(scale)
    if abs(sc - 1.0) < 0.01 or raw_sp == 0:
        return raw_sp
    mul = 0.68 if sc < 0.92 else sc
    return max(2, min(24, int(round(raw_sp * mul))))


def get_effective_row_gap(scale: float | None = None) -> int:
    rg = get_row_gap()
    sc = get_effective_ui_scale() if scale is None else float(scale)
    if abs(sc - 1.0) < 0.01 or rg == 0:
        return rg
    if sc < 0.92:
        return max(0, rg - 1)
    return max(0, min(8, int(round(rg * sc))))


def get_effective_bar_metrics(
    mon_w: int | None = None,
    mon_h: int | None = None,
    width_mm: int | None = None,
    height_mm: int | None = None,
    base_height: int = 36,
    base_spacing: int = 2,
) -> dict:
    w = _ACTIVE_DISPLAY_METRICS["w"] if mon_w is None else max(320, int(mon_w))
    h = _ACTIVE_DISPLAY_METRICS["h"] if mon_h is None else max(240, int(mon_h))
    sc = get_effective_ui_scale(w, h, width_mm, height_mm)
    bh = max(20, min(64, int(base_height or 36)))
    sp = max(0, min(24, int(base_spacing if base_spacing is not None else 2)))
    font_px = get_bar_font_size_px()
    _, eff_out_mar = get_effective_layout_margins(sc)

    if w < 1100 or sc <= 0.88:
        density = "bar-tight"
        eff_h = max(24, int(round(bh * min(sc, 0.84))))
        eff_sp = min(sp, 1)
        eff_font = max(10, int(round(font_px * min(sc, 0.85))))
        css_box_extra = 16.0
    elif w < 1420 or sc <= 0.94:
        density = "bar-compact"
        eff_h = max(26, int(round(bh * min(sc, 0.90))))
        eff_sp = min(sp, 2)
        eff_font = max(11, int(round(font_px * min(sc, 0.92))))
        css_box_extra = 24.0
    elif sc >= 1.30:
        density = "bar-uhd-hi"
        eff_h = min(64, int(round(bh * sc)))
        eff_sp = max(sp, int(round(sp * sc)))
        eff_font = min(24, int(round(font_px * sc)))
        css_box_extra = 48.0
    elif sc >= 1.14:
        density = "bar-uhd"
        eff_h = min(60, int(round(bh * sc)))
        eff_sp = max(sp, int(round(sp * sc)))
        eff_font = min(22, int(round(font_px * sc)))
        css_box_extra = 44.0
    else:
        density = ""
        eff_h = bh if abs(sc - 1.0) < 0.03 else max(24, min(64, int(round(bh * sc))))
        eff_sp = sp
        eff_font = font_px if abs(sc - 1.0) < 0.03 else max(10, min(22, int(round(font_px * sc))))
        css_box_extra = 40.0

    return {
        "scale": sc,
        "density": density,
        "height": eff_h,
        "spacing": eff_sp,
        "font_px": eff_font,
        "outer_margin": 0 if get_bar_layout_style() == "docked" else eff_out_mar,
        "css_box_extra": css_box_extra,
    }


def get_bar_look(
    mon_w: int | None = None,
    mon_h: int | None = None,
    width_mm: int | None = None,
    height_mm: int | None = None,
) -> dict:
    res = {"top": 34, "bg": None, "rad": None}
    h = 30
    mt = 0
    has_mt = False
    bar_conf = resolve_bar_file("config.jsonc")
    if bar_conf and os.path.exists(bar_conf):
        try:
            with open(bar_conf, "r", encoding="utf-8") as f:
                c = f.read()
                m_h = re.search(r'"height"\s*:\s*(\d+)', c)
                if m_h:
                    h = int(m_h.group(1))
                m_mt = re.search(r'"margin-top"\s*:\s*(\d+)', c)
                if m_mt:
                    mt = int(m_mt.group(1))
                    has_mt = True
        except Exception:
            pass

    bm = get_effective_bar_metrics(mon_w, mon_h, width_mm, height_mm, base_height=h)
    eff_h = int(bm["height"])
    eff_mt = 0 if get_bar_layout_style() == "docked" else (int(bm["outer_margin"]) if has_mt and mt > 0 else mt)
    res["top"] = eff_h + eff_mt

    bar_css = resolve_bar_file("style.css")
    if bar_css and os.path.exists(bar_css):
        try:
            with open(bar_css, "r", encoding="utf-8") as f:
                c = f.read()
                m_blk = re.search(r"window#(?:nc-bar|waybar)\s*\{([^}]+)\}", c)
                if m_blk:
                    blk = m_blk.group(1)
                    m_bg = re.search(r"background-color\s*:\s*([^;]+);", blk)
                    if m_bg:
                        res["bg"] = m_bg.group(1).strip()
                    m_rad = re.search(r"border-radius\s*:\s*(\d+)", blk)
                    if m_rad:
                        res["rad"] = min(int(m_rad.group(1)), eff_h // 2)
        except Exception:
            pass
    return res


def get_layout_margins() -> tuple[int, int]:
    ctrl = CONFIG.get("control_center", {})
    geom = THEME.get("geometry", {})
    inner_raw = ctrl.get("inner_padding", geom.get("panel_padding", 10))
    outer_raw = ctrl.get("outer_margin", geom.get("screen_margin", 4))
    try:
        inner_i = max(2, min(64, int(inner_raw)))
    except Exception:
        inner_i = 10
    try:
        outer_i = max(0, min(64, int(outer_raw)))
    except Exception:
        outer_i = 4
    return inner_i, outer_i


def sync_bar_outer_margin(outer_margin: int, reload_bar: bool = False) -> None:
    val = 0 if get_bar_layout_style() == "docked" else max(0, min(64, int(outer_margin)))
    bar_dir = ensure_bar_config_seeded()
    bar_conf = os.path.join(bar_dir, "config.jsonc")
    changed = False
    for rp in _unique_existing_paths(bar_conf):
        try:
            with open(rp, "r", encoding="utf-8") as f:
                content = f.read()
            new_c = content
            try:
                parsed = json.loads(strip_jsonc_comments(content))
            except Exception:
                parsed = None
            if isinstance(parsed, dict):
                pos = str(parsed.get("position") or "top").strip().lower()
                parsed["margin-top"] = 0 if pos == "bottom" else val
                parsed["margin-bottom"] = val if pos == "bottom" else 0
                parsed["margin-left"] = val
                parsed["margin-right"] = val
                new_c = json.dumps(parsed, indent=4, ensure_ascii=False) + "\n"
            else:
                new_c = re.sub(
                    r'("margin-(?:top|left|right)"\s*:\s*)\d+',
                    lambda m: f"{m.group(1)}{val}",
                    content,
                )
            if new_c != content:
                with open(rp, "w", encoding="utf-8") as f:
                    f.write(new_c)
                changed = True
        except Exception:
            pass
    if reload_bar and changed:
        reload_active_bar()


def set_layout_margins(
    inner_padding: int = None,
    outer_margin: int = None,
    sync_bar: bool = True,
    reload_bar: bool = False,
) -> tuple[int, int]:
    cur_inner, cur_outer = get_layout_margins()
    new_inner = max(2, min(64, int(inner_padding))) if inner_padding is not None else cur_inner
    new_outer = max(0, min(64, int(outer_margin))) if outer_margin is not None else cur_outer

    theme_targets = (_theme_path(),)

    if inner_padding is not None:
        CONFIG.setdefault("control_center", {})["inner_padding"] = new_inner
        THEME.setdefault("geometry", {})["panel_padding"] = new_inner
        _update_toml_key_in_section("control_center", "inner_padding", str(new_inner))
        _update_toml_key_in_section(
            "geometry", "panel_padding", str(new_inner),
            target_files=theme_targets, create_fallback=True,
        )

    if outer_margin is not None:
        CONFIG.setdefault("control_center", {})["outer_margin"] = new_outer
        THEME.setdefault("geometry", {})["screen_margin"] = new_outer
        THEME.setdefault("geometry", {})["popup_gap_top"] = new_outer
        _update_toml_key_in_section("control_center", "outer_margin", str(new_outer))
        _update_toml_key_in_section(
            "geometry", "screen_margin", str(new_outer),
            target_files=theme_targets, create_fallback=True,
        )
        _update_toml_key_in_section(
            "geometry", "popup_gap_top", str(new_outer),
            target_files=theme_targets, create_fallback=True,
        )
        if sync_bar:
            sync_bar_outer_margin(new_outer, reload_bar=reload_bar)
            try:
                from panels.cc_engine_ecosystem import sync_ecosystem_themes_if_enabled
                sync_ecosystem_themes_if_enabled(force_niri=True)
            except Exception:
                pass

    notify_nc_ai_theme_reload()
    return new_inner, new_outer


THEME = load_theme()
CONFIG = load_config()
_init_in_pad, _init_out_mar = get_layout_margins()
THEME.setdefault("geometry", {})["panel_padding"] = _init_in_pad
THEME["geometry"]["screen_margin"] = _init_out_mar
THEME["geometry"]["popup_gap_top"] = _init_out_mar

VALID_CAPTURE_ACTIONS = ("clipboard", "satty", "save", "clipboard_satty")


def _update_toml_key_in_section(
    section: str, key: str, raw_toml_val: str, target_files: tuple = None, create_fallback: bool = True
) -> None:
    global _CONFIG_FILE_SIG
    cfg_primary = _config_path()
    if target_files is None:
        target_files = (cfg_primary,)
    sec_hdr_re = re.compile(rf"^\[{re.escape(section)}\]\s*$", flags=re.MULTILINE)
    key_in_sec_re = re.compile(
        rf"(^\[{re.escape(section)}\]\s*\n(?:(?!^\[)[^\n]*\n)*?^\s*{re.escape(key)}\s*=\s*)(?:\"[^\n\"]*\"|\[[^\n\]]*\]|[^\n#]+?)([ \t]*(?:#.*)?$)",
        flags=re.MULTILINE,
    )
    updated_any = False

    for rp in _unique_existing_paths(*target_files):
        try:
            with open(rp, "r", encoding="utf-8") as f:
                content = f.read()
            if sec_hdr_re.search(content):
                if key_in_sec_re.search(content):
                    def _sub_kv(m):
                        tail = m.group(2)
                        if tail.startswith("#"):
                            tail = " " + tail
                        return m.group(1) + raw_toml_val + tail

                    new_c = key_in_sec_re.sub(_sub_kv, content, count=1)
                else:
                    new_c = sec_hdr_re.sub(lambda _m: f"[{section}]\n{key} = {raw_toml_val}", content, count=1)
            else:
                new_c = content.rstrip() + f"\n\n[{section}]\n{key} = {raw_toml_val}\n"
            with open(rp, "w", encoding="utf-8") as f:
                f.write(new_c)
            updated_any = True
        except Exception:
            pass

    if not updated_any and create_fallback:
        fallback_path = target_files[0] if target_files else cfg_primary
        try:
            os.makedirs(os.path.dirname(fallback_path), exist_ok=True)
            with open(fallback_path, "w", encoding="utf-8") as f:
                f.write(f"[{section}]\n{key} = {raw_toml_val}\n")
        except Exception:
            pass
    if cfg_primary in target_files:
        _CONFIG_FILE_SIG = _stat_config_sig(cfg_primary)


def get_hide_unavailable_settings() -> bool:
    from core.state import STATE
    st_val = STATE.get("control_center", "hide_unavailable_settings", None)
    if st_val is not None:
        return bool(st_val)
    return bool(CONFIG.get("control_center", {}).get("hide_unavailable_settings", False))


def set_hide_unavailable_settings(val: bool) -> bool:
    from core.state import STATE
    STATE.set("control_center", "hide_unavailable_settings", bool(val))
    CONFIG.setdefault("control_center", {})["hide_unavailable_settings"] = bool(val)
    _update_toml_key_in_section("control_center", "hide_unavailable_settings", "true" if val else "false")
    return bool(val)


def get_hover_tooltips_enabled() -> bool:
    from core.state import STATE
    st_val = STATE.get("general", "enable_hover_tooltips", None)
    if st_val is not None:
        return bool(st_val)
    return bool(CONFIG.get("general", {}).get("enable_hover_tooltips", True))


def set_hover_tooltips_enabled(val: bool) -> bool:
    from core.state import STATE
    b = bool(val)
    STATE.set("general", "enable_hover_tooltips", b)
    CONFIG.setdefault("general", {})["enable_hover_tooltips"] = b
    _update_toml_key_in_section("general", "enable_hover_tooltips", "true" if b else "false")
    return b


def get_show_hotkeys_at_startup() -> bool:
    from core.state import STATE
    st_val = STATE.get("general", "show_hotkeys_at_startup", None)
    if st_val is not None:
        return bool(st_val)
    return bool(CONFIG.get("general", {}).get("show_hotkeys_at_startup", True))


def set_show_hotkeys_at_startup(val: bool) -> bool:
    from core.state import STATE
    b = bool(val)
    STATE.set("general", "show_hotkeys_at_startup", b)
    CONFIG.setdefault("general", {})["show_hotkeys_at_startup"] = b
    _update_toml_key_in_section("general", "show_hotkeys_at_startup", "true" if b else "false")
    return b


def get_tiled_push_niri(fresh: bool = False) -> bool:
    """Return unified Tiled Push (Niri exclusive-zone) mode for Control Center and NC-AI."""
    if fresh and tomllib is not None and os.path.isfile(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "rb") as f:
                data = tomllib.load(f) or {}
            cc = data.get("control_center") or {}
            if "push_niri" in cc:
                val = bool(cc.get("push_niri", False))
                CONFIG.setdefault("control_center", {})["push_niri"] = val
                return val
        except Exception:
            pass
    return bool(CONFIG.get("control_center", {}).get("push_niri", False))


def set_tiled_push_niri(val: bool) -> bool:
    """Persist unified Tiled Push mode to `[control_center] push_niri` and notify live NC-AI."""
    b = bool(val)
    CONFIG.setdefault("control_center", {})["push_niri"] = b
    _update_toml_key_in_section("control_center", "push_niri", "true" if b else "false")

    rt_dir = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    sock_p = os.path.join(rt_dir, "ncui-ai", "ui.sock")
    if os.path.exists(sock_p):
        def _notify() -> None:
            try:
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                    s.settimeout(0.35)
                    s.connect(sock_p)
                    s.sendall(b'{"action":"reload_layout"}\n')
            except OSError:
                pass

        threading.Thread(target=_notify, daemon=True).start()
    return b


def get_super_bar_focus_enabled() -> bool:
    from core.state import STATE
    st_val = STATE.get("general", "super_bar_focus_enabled", None)
    if st_val is not None:
        return bool(st_val)
    return bool(CONFIG.get("general", {}).get("super_bar_focus_enabled", True))


def set_super_bar_focus_enabled(val: bool) -> bool:
    from core.state import STATE
    b = bool(val)
    STATE.set("general", "super_bar_focus_enabled", b)
    CONFIG.setdefault("general", {})["super_bar_focus_enabled"] = b
    _update_toml_key_in_section("general", "super_bar_focus_enabled", "true" if b else "false")
    return b


def get_super_focus_target() -> str:
    from core.state import STATE
    st_val = STATE.get("general", "super_focus_target", None)
    if st_val is not None:
        s = str(st_val).strip()
        if s:
            return s
    return str(CONFIG.get("general", {}).get("super_focus_target", "custom/settings") or "custom/settings").strip()


def set_super_focus_target(val: str) -> str:
    from core.state import STATE
    s = str(val or "custom/settings").strip() or "custom/settings"
    STATE.set("general", "super_focus_target", s)
    CONFIG.setdefault("general", {})["super_focus_target"] = s
    _update_toml_key_in_section("general", "super_focus_target", f'"{s}"')
    return s


def get_esc_returns_to_bar() -> bool:
    from core.state import STATE
    st_val = STATE.get("general", "esc_returns_to_bar", None)
    if st_val is not None:
        return bool(st_val)
    return bool(CONFIG.get("general", {}).get("esc_returns_to_bar", False))


def set_esc_returns_to_bar(val: bool) -> bool:
    from core.state import STATE
    b = bool(val)
    STATE.set("general", "esc_returns_to_bar", b)
    CONFIG.setdefault("general", {})["esc_returns_to_bar"] = b
    _update_toml_key_in_section("general", "esc_returns_to_bar", "true" if b else "false")
    return b


def get_hover_tooltip_delay() -> float:
    from core.state import STATE
    st_val = STATE.get("general", "hover_tooltip_delay", None)
    raw = st_val if st_val is not None else CONFIG.get("general", {}).get("hover_tooltip_delay", 0.7)
    try:
        v = float(raw)
    except (TypeError, ValueError):
        v = 0.7
    return round(max(0.2, min(3.0, v)), 1)


def set_hover_tooltip_delay(val: float) -> float:
    from core.state import STATE
    try:
        v = float(val)
    except (TypeError, ValueError):
        v = 0.7
    v = round(max(0.2, min(3.0, v)), 1)
    STATE.set("general", "hover_tooltip_delay", v)
    CONFIG.setdefault("general", {})["hover_tooltip_delay"] = v
    _update_toml_key_in_section("general", "hover_tooltip_delay", f"{v:.1f}")
    return v


def _get_notif_style(key: str, default: str) -> str:
    return _norm_notif_style((THEME.get("ascii") or {}).get(key), default)


def _set_notif_style(key: str, style: str, default: str) -> str:
    clean = _norm_notif_style(style, default)
    THEME.setdefault("ascii", {})[key] = clean
    _update_toml_key_in_section("ascii", key, f'"{clean}"', target_files=_theme_toml_targets(), create_fallback=True)
    return clean


def get_sys_notif_style() -> str:
    return _get_notif_style("sys_notif_style", "tactical")


def set_sys_notif_style(style: str) -> str:
    return _set_notif_style("sys_notif_style", style, "tactical")


def get_toast_style() -> str:
    return _get_notif_style("toast_style", "clean")


def set_toast_style(style: str) -> str:
    return _set_notif_style("toast_style", style, "clean")


def get_hover_help_style() -> str:
    return _get_notif_style("hover_help_style", "cyberpunk")


def set_hover_help_style(style: str) -> str:
    return _set_notif_style("hover_help_style", style, "cyberpunk")


def get_volume_overdrive_style() -> str:
    s = str((THEME.get("ascii") or {}).get("volume_overdrive_style") or "reverse_sweep").strip().lower()
    return s if s in VOLUME_OVERDRIVE_STYLES else "reverse_sweep"


def set_volume_overdrive_style(style: str) -> str:
    clean = str(style or "").strip().lower()
    if clean not in VOLUME_OVERDRIVE_STYLES:
        clean = "reverse_sweep"
    THEME.setdefault("ascii", {})["volume_overdrive_style"] = clean
    _update_toml_key_in_section("ascii", "volume_overdrive_style", f'"{clean}"', target_files=_theme_toml_targets(), create_fallback=True)
    return clean


def get_capture_action() -> str:
    act = str(CONFIG.get("capture", {}).get("action", "clipboard")).strip().lower()
    return act if act in VALID_CAPTURE_ACTIONS else "clipboard"


def set_capture_action(action: str) -> str:
    clean = str(action or "").strip().lower()
    if clean not in VALID_CAPTURE_ACTIONS:
        clean = "clipboard"
    CONFIG.setdefault("capture", {})["action"] = clean
    _update_toml_key_in_section("capture", "action", f'"{clean}"')
    return clean


def get_network_show_bar_speed() -> bool:
    from core.state import STATE
    st_val = STATE.get("network", "show_bar_speed", None)
    if st_val is not None:
        return bool(st_val)
    return bool(CONFIG.get("network", {}).get("show_bar_speed", False))


def set_network_show_bar_speed(enabled: bool) -> bool:
    from core.state import STATE
    val = bool(enabled)
    STATE.set("network", "show_bar_speed", val)
    CONFIG.setdefault("network", {})["show_bar_speed"] = val
    _update_toml_key_in_section("network", "show_bar_speed", "true" if val else "false")
    return val


def get_bar_width_pcts() -> tuple[int, int]:
    _ensure_config_fresh()
    b_cfg = CONFIG.get("bar", {})
    win_pct = b_cfg.get("window_width_pct", 40)
    med_pct = b_cfg.get("media_width_pct", 60)
    try:
        win_i = max(5, min(100, int(win_pct)))
    except Exception:
        win_i = 40
    try:
        med_i = max(5, min(100, int(med_pct)))
    except Exception:
        med_i = 60
    return win_i, med_i


def set_bar_width_pct(target: str, pct: int, both_active_on_bar: bool = True) -> tuple[int, int]:
    win_i, med_i = get_bar_width_pcts()
    clamped = max(5, min(100, int(pct)))
    if target == "window":
        win_i = clamped
        if both_active_on_bar and (win_i + med_i > 100):
            med_i = max(5, 100 - win_i)
    elif target == "media":
        med_i = clamped
        if both_active_on_bar and (win_i + med_i > 100):
            win_i = max(5, 100 - med_i)

    CONFIG.setdefault("bar", {})["window_width_pct"] = win_i
    CONFIG.setdefault("bar", {})["media_width_pct"] = med_i
    _update_toml_key_in_section("bar", "window_width_pct", str(win_i))
    _update_toml_key_in_section("bar", "media_width_pct", str(med_i))
    return win_i, med_i


def get_screen_lock_cmd() -> str:
    _ensure_config_fresh()
    return str((CONFIG.get("bar") or {}).get("lock_cmd", "")).strip()


def set_screen_lock_cmd(cmd_str: str) -> str:
    clean = str(cmd_str or "").strip()
    CONFIG.setdefault("bar", {})["lock_cmd"] = clean
    escaped = clean.replace("\\", "\\\\").replace('"', '\\"')
    _update_toml_key_in_section("bar", "lock_cmd", f'"{escaped}"')
    return clean


def _detect_bar_monitor_width() -> int:
    for env_k in ("NC_BAR_MON_W", "NC_SHOT_MON_W"):
        ev = os.environ.get(env_k, "").strip()
        if ev.isdigit() and int(ev) >= 320:
            return int(ev)
    if _ACTIVE_DISPLAY_METRICS.get("initialized") and int(_ACTIVE_DISPLAY_METRICS.get("w", 0)) >= 320:
        return int(_ACTIVE_DISPLAY_METRICS["w"])
    try:
        import gi
        gi.require_version("Gdk", "3.0")
        from gi.repository import Gdk
        disp = Gdk.Display.get_default()
        if disp is not None and disp.get_n_monitors() > 0:
            mon = disp.get_primary_monitor() or disp.get_monitor(0)
            if mon is not None:
                gw = int(mon.get_geometry().width)
                if gw >= 320:
                    return gw
    except Exception:
        pass
    try:
        from core.compositors import create_backend
        bk = create_backend()
        outs = bk.get_outputs() or {}
        foc = bk.get_focused_output()
        info = outs.get(foc) if foc and foc in outs else (next(iter(outs.values())) if outs else None)
        if isinstance(info, dict):
            lw = int((info.get("logical") or {}).get("width") or 0)
            if lw >= 320:
                return lw
    except Exception:
        pass
    return 1920


def estimate_bar_free_chars_budget(mon_w: int | None = None) -> dict:
    eff_mon_w = max(320, int(mon_w)) if (mon_w is not None and int(mon_w) >= 320) else _detect_bar_monitor_width()

    bar_conf = resolve_bar_file("config.jsonc")
    active_mods = []
    if bar_conf and os.path.exists(bar_conf):
        try:
            with open(bar_conf, "r", encoding="utf-8") as f:
                d = json.loads(strip_jsonc_comments(f.read()))
            if isinstance(d, dict):
                active_mods = (
                    list(d.get("modules-left", []) or [])
                    + list(d.get("modules-center", []) or [])
                    + list(d.get("modules-right", []) or [])
                )
        except Exception:
            pass

    if not active_mods:
        active_mods = [
            "niri/workspaces", "niri/window", "custom/settings", "custom/calendar",
            "custom/desktop", "custom/cliphist", "custom/screenshot", "custom/audio",
            "custom/netcycle", "custom/cpu", "custom/ram", "custom/gpu", "custom/notifications",
        ]

    from core.disk_sync import get_disk_sync_bar_mode, get_disk_sync_btn_width
    from core.state import STATE
    bm = get_effective_bar_metrics(mon_w=eff_mon_w)
    dens = bm["density"]
    pill_scale = 0.56 if dens == "bar-tight" else (0.76 if dens == "bar-compact" else float(bm["scale"]))
    fixed_px = int(round(24 * pill_scale))
    show_spd = get_network_show_bar_speed()
    prn_mode = STATE.get("bar", "printers_bar_mode", STATE.get("waybar", "printers_bar_mode", "auto"))
    ds_mode = get_disk_sync_bar_mode()
    mod_px_estimates = {
        "niri/workspaces": 135,
        "hyprland/workspaces": 135,
        "sway/workspaces": 135,
        "i3/workspaces": 135,
        "river/tags": 135,
        "custom/settings": 52,
        "custom/calendar": 240,
        "custom/desktop": 52,
        "custom/cliphist": 52,
        "custom/screenshot": 52,
        "custom/audio": 54,
        "custom/netcycle": 270 if show_spd else 108,
        "custom/cpu": 88,
        "custom/ram": 88,
        "custom/gpu": 88,
        "custom/notifications": 54,
        "custom/printers": 76 if prn_mode == "always" else 0,
        "custom/disk_sync": (get_disk_sync_btn_width() + 8) if ds_mode == "always" else 0,
        "custom/ups": 115,
        "custom/kb_layout": 68,
        "custom/telegram": 52,
        "custom/session": 52,
        "custom/nc-spacer-l": 0,
        "custom/nc-spacer-r": 0,
        "tray": 0,
    }
    win_mods = {"niri/window", "hyprland/window", "sway/window", "i3/window", "river/window"}
    for m in active_mods:
        if m in win_mods or m == "custom/media":
            fixed_px += int(bm["css_box_extra"])
        else:
            fixed_px += int(round(mod_px_estimates.get(m, 64) * pill_scale))

    min_free_px = 96 if eff_mon_w < 1100 else (160 if eff_mon_w < 1420 else 240)
    free_px = max(min_free_px, int((eff_mon_w - fixed_px) * 0.88))
    char_px = max(5.5, float(bm["font_px"]) * 0.62)
    min_chars = 14 if eff_mon_w < 1100 else (22 if eff_mon_w < 1420 else 30)
    total_free_chars = max(min_chars, int(round(free_px / char_px)))

    has_window = any(m in win_mods for m in active_mods)
    has_media = ("custom/media" in active_mods)
    win_pct, med_pct = get_bar_width_pcts()

    if has_window and has_media and (win_pct + med_pct > 100):
        tot_p = float(win_pct + med_pct)
        eff_win_pct = int(round((win_pct / tot_p) * 100.0))
        eff_med_pct = max(5, 100 - eff_win_pct)
    else:
        eff_win_pct = win_pct
        eff_med_pct = med_pct

    floor_c = 8 if eff_mon_w < 1100 else 10
    win_chars = max(floor_c, int(round(total_free_chars * (eff_win_pct / 100.0))))
    med_chars = max(floor_c, int(round(total_free_chars * (eff_med_pct / 100.0))))

    return {
        "mon_w": eff_mon_w,
        "free_px": free_px,
        "total_free_chars": total_free_chars,
        "has_window": has_window,
        "has_media": has_media,
        "window_pct": win_pct,
        "media_pct": med_pct,
        "window_chars": win_chars,
        "media_chars": med_chars,
    }


def _parse_rgba_components(color_str: str) -> tuple[int, int, int, float]:
    s = str(color_str or "").strip()
    m_rgba = re.match(
        r"rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*(?:,\s*([0-9.]+)\s*)?\)",
        s,
        flags=re.IGNORECASE,
    )
    if m_rgba:
        r = max(0, min(255, int(m_rgba.group(1))))
        g = max(0, min(255, int(m_rgba.group(2))))
        b = max(0, min(255, int(m_rgba.group(3))))
        a = float(m_rgba.group(4)) if m_rgba.group(4) is not None else 0.88
        return r, g, b, max(0.0, min(1.0, a))
    m_hex = re.match(r"^#([0-9a-fA-F]{6})$", s)
    if m_hex:
        hx = m_hex.group(1)
        return int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16), 0.88
    return 13, 13, 15, 0.88


def _theme_toml_targets() -> tuple[str, ...]:
    return (_theme_path(),)


def get_surface_bg_hex() -> str:
    return _norm_hex_color(THEME.get("colors", {}).get("surface_bg"), "#080a0f")


def get_surface_bg_rgb() -> tuple[int, int, int]:
    return _hex_to_rgb(get_surface_bg_hex())


def _get_theme_opacity(key: str, default: float, lo: float = 0.0) -> float:
    try:
        return max(lo, min(1.0, float(THEME.get("colors", {}).get(key, default))))
    except Exception:
        return default


def _get_theme_opacity_pct(key: str, default: float, lo_pct: int = 0) -> int:
    return max(lo_pct, min(100, int(round(_get_theme_opacity(key, default) * 100.0))))


def get_window_opacity() -> float:
    return _get_theme_opacity("window_opacity", 0.60)


def get_ui_transparency_pct() -> int:
    return _get_theme_opacity_pct("window_opacity", 0.60, lo_pct=5)


def get_box_opacity() -> float:
    return _get_theme_opacity("box_opacity", 0.80)


def get_box_opacity_pct() -> int:
    return _get_theme_opacity_pct("box_opacity", 0.80)


def get_toast_opacity() -> float:
    return _get_theme_opacity("toast_opacity", 0.80)


def get_toast_opacity_pct() -> int:
    return _get_theme_opacity_pct("toast_opacity", 0.80)


def get_sys_notif_opacity() -> float:
    return _get_theme_opacity("sys_notif_opacity", 0.80)


def get_sys_notif_opacity_pct() -> int:
    return _get_theme_opacity_pct("sys_notif_opacity", 0.80)


def get_hover_help_opacity() -> float:
    return _get_theme_opacity("hover_help_opacity", 1.0)


def get_hover_help_opacity_pct() -> int:
    return _get_theme_opacity_pct("hover_help_opacity", 1.0)


def get_bar_sync_opacity() -> bool:
    return bool(THEME.get("colors", {}).get("bar_sync_opacity", True))


def get_bar_sync_color() -> bool:
    return bool(THEME.get("colors", {}).get("bar_sync_color", True))


def sync_bar_colors_from_theme(colors_dict: dict = None) -> dict:
    """Deriva i 7 canali cromatici della barra dalla palette corrente del tema NC-UI."""
    c = colors_dict if isinstance(colors_dict, dict) else THEME.setdefault("colors", {})
    c["bar_bg"] = _norm_hex_color(c.get("surface_bg"), "#080a09")
    c["bar_pill_bg"] = _norm_hex_color(c.get("structure_bg"), "#131715")
    c["bar_fg"] = _norm_hex_color(c.get("focus_val"), "#dce3df")
    c["bar_accent"] = _norm_hex_color(c.get("intent"), "#00ff73")
    c["bar_active"] = _norm_hex_color(c.get("vitality"), "#00e5c3")
    c["bar_warn"] = _norm_hex_color(c.get("attention"), "#ffd026")
    c["bar_crit"] = _norm_hex_color(c.get("fault"), "#ff1e38")
    return c


def hex_to_rgba_f(hx: str, alpha: float = 1.0, fallback: tuple = (1.0, 1.0, 1.0)) -> tuple[float, float, float, float]:
    s = str(hx or "").strip()
    if s.lower().startswith("rgb"):
        r, g, b, _ = _parse_rgba_components(s)
        return (r / 255.0, g / 255.0, b / 255.0, float(alpha))
    clean = s.lstrip("#")
    if len(clean) == 8:
        clean = clean[2:]
    if len(clean) == 6:
        try:
            return (int(clean[0:2], 16) / 255.0, int(clean[2:4], 16) / 255.0, int(clean[4:6], 16) / 255.0, float(alpha))
        except ValueError:
            pass
    fb_a = float(fallback[3]) if len(fallback) > 3 else float(alpha)
    return (float(fallback[0]), float(fallback[1]), float(fallback[2]), fb_a)


def _hex_to_rgb(hx: str) -> tuple[int, int, int]:
    clean = _norm_hex_color(hx, "#080a0f")
    return int(clean[1:3], 16), int(clean[3:5], 16), int(clean[5:7], 16)


def apply_bar_palette(
    sync_opacity: bool = None,
    sync_color: bool = None,
    force_palette: bool = False,
    css_targets: tuple = None,
    sync_radius: bool = False,
    reload_bar: bool = True,
) -> bool:
    if sync_opacity is None:
        sync_opacity = get_bar_sync_opacity()
    if sync_color is None:
        sync_color = get_bar_sync_color()
    if not force_palette and not sync_opacity and not sync_color and not sync_radius:
        return False

    c = THEME.get("colors", {})
    surf_hex = get_surface_bg_hex()
    bar_bg = _norm_hex_color(c.get("bar_bg"), surf_hex) if force_palette else surf_hex
    bar_pill = _norm_hex_color(c.get("bar_pill_bg"), c.get("structure_bg", "#141824"))
    bar_fg = _norm_hex_color(c.get("bar_fg"), c.get("focus_val", "#dce6f7"))
    bar_acc = _norm_hex_color(c.get("bar_accent"), c.get("intent", "#00f0ff"))
    bar_act = _norm_hex_color(c.get("bar_active"), c.get("vitality", "#00f57a"))
    bar_warn = _norm_hex_color(c.get("bar_warn"), c.get("attention", "#ffe619"))
    bar_crit = _norm_hex_color(c.get("bar_crit"), c.get("fault", "#ff2442"))
    focus_hex = _norm_hex_color(c.get("focus"), "#ffffff")
    schema_hex = _norm_hex_color(c.get("schema"), "#8b9bb8")

    bg_r, bg_g, bg_b = _hex_to_rgb(bar_bg)
    pr, pg, pb = _hex_to_rgb(bar_pill)
    ar, ag, ab = _hex_to_rgb(bar_acc)
    vr, vg, vb = _hex_to_rgb(bar_act)
    wr, wg, wb_c = _hex_to_rgb(bar_warn)
    cr, cg, cb = _hex_to_rgb(bar_crit)
    tw_r = round(255 * 0.70 + ar * 0.30)
    tw_g = round(255 * 0.70 + ag * 0.30)
    tw_b = round(255 * 0.70 + ab * 0.30)
    hr = round(pr * 0.86 + tw_r * 0.14)
    hg = round(pg * 0.86 + tw_g * 0.14)
    hb = round(pb * 0.86 + tw_b * 0.14)
    win_alpha = max(0.05, min(1.0, get_window_opacity()))

    def _set_css_prop(block: str, prop: str, val: str) -> str:
        return re.sub(rf"((?<![\w-]){prop}\s*:\s*)[^;]+(;)", lambda m: m.group(1) + val + m.group(2), block, count=1)

    def _sub_block(src: str, header_pat: str, updates: dict[str, str]) -> str:
        pat = rf"(^{header_pat}\s*\{{)([^}}]*)(\}})"

        def _repl(m):
            body = m.group(2)
            for k, v in updates.items():
                body = _set_css_prop(body, k, v)
            return m.group(1) + body + m.group(3)

        return re.sub(pat, _repl, src, count=1, flags=re.MULTILINE)

    def _sub_keyframes(src: str, kf_name: str, transform) -> str:
        pat = rf"(@keyframes\s+{re.escape(kf_name)}\s*\{{)([\s\S]*?)(\n\}})"
        return re.sub(pat, lambda m: m.group(1) + transform(m.group(2)) + m.group(3), src, count=1)

    if css_targets is not None:
        paths = _unique_existing_paths(*css_targets)
    else:
        bar_dir = ensure_bar_config_seeded()
        paths = _unique_existing_paths(os.path.join(bar_dir, "style.css"))

    for rp in paths:
        try:
            with open(rp, "r", encoding="utf-8") as f:
                css_content = f.read()

            bar_is_rnd = is_rounded_box_style()
            bar_pill_rad = "50px" if bar_is_rnd else "0px"
            bar_ws_rad = "999px" if bar_is_rnd else "0px"

            def _repl_bar(m):
                block = m.group(0)
                m_bg = re.search(r"background-color\s*:\s*([^;]+);", block)
                cur_r, cur_g, cur_b, cur_a = _parse_rgba_components(m_bg.group(1)) if m_bg else (11, 11, 14, 0.88)
                r = bg_r if (force_palette or sync_color) else cur_r
                g = bg_g if (force_palette or sync_color) else cur_g
                b = bg_b if (force_palette or sync_color) else cur_b
                a = win_alpha if (force_palette or sync_opacity) else cur_a
                out = _set_css_prop(block, "background-color", f"rgba({r}, {g}, {b}, {a:.2f})")
                out = _set_css_prop(out, "border-radius", bar_pill_rad)
                if force_palette:
                    out = _set_css_prop(out, "color", bar_fg)
                return out

            new_css = re.sub(r"window#(?:nc-bar|waybar)\s*\{[^}]+\}", _repl_bar, css_content, count=1)
            for rad_pat, rad_val in (
                (r"#workspaces", bar_ws_rad),
                (r"#workspaces\s+button", bar_ws_rad),
                (r"#clock,[\s\S]*?\.module-nc", bar_pill_rad),
                (r"#window", bar_pill_rad),
            ):
                new_css = _sub_block(new_css, rad_pat, {"border-radius": rad_val})
            if force_palette:
                new_css = re.sub(r"(?:eventbox|widget):hover\s*>", "widget > box:hover >", new_css)
                new_css = _sub_keyframes(
                    new_css,
                    "nc-glow-pulse",
                    lambda _body: (
                        f"\n    0% {{\n"
                        f"        background-color: rgba({pr}, {pg}, {pb}, 0.62);\n"
                        f"        background-image: radial-gradient(ellipse closest-side at center, rgba({ar}, {ag}, {ab}, 0.0) 0%, rgba({ar}, {ag}, {ab}, 0.0) 65%, rgba({ar}, {ag}, {ab}, 0.0) 100%);\n"
                        f"        box-shadow:\n"
                        f"            0 0 0 0 rgba({ar}, {ag}, {ab}, 0.0),\n"
                        f"            inset 0 0 0 0 rgba({ar}, {ag}, {ab}, 0.0);\n"
                        f"        text-shadow: 0 0 0 rgba({ar}, {ag}, {ab}, 0.0);\n"
                        f"    }}\n"
                        f"    50% {{\n"
                        f"        background-color: rgba({ar}, {ag}, {ab}, 0.58);\n"
                        f"        background-image: radial-gradient(ellipse closest-side at center, rgba({ar}, {ag}, {ab}, 0.90) 0%, rgba({ar}, {ag}, {ab}, 0.50) 65%, rgba({ar}, {ag}, {ab}, 0.12) 100%);\n"
                        f"        box-shadow:\n"
                        f"            0 0 2px 0 rgba({ar}, {ag}, {ab}, 0.70),\n"
                        f"            inset 0 0 8px 0 rgba({ar}, {ag}, {ab}, 0.78);\n"
                        f"        text-shadow: 0 0 8px rgba({ar}, {ag}, {ab}, 1.0);\n"
                        f"    }}\n"
                        f"    100% {{\n"
                        f"        background-color: rgba({pr}, {pg}, {pb}, 0.62);\n"
                        f"        background-image: radial-gradient(ellipse closest-side at center, rgba({ar}, {ag}, {ab}, 0.0) 0%, rgba({ar}, {ag}, {ab}, 0.0) 65%, rgba({ar}, {ag}, {ab}, 0.0) 100%);\n"
                        f"        box-shadow:\n"
                        f"            0 0 0 0 rgba({ar}, {ag}, {ab}, 0.0),\n"
                        f"            inset 0 0 0 0 rgba({ar}, {ag}, {ab}, 0.0);\n"
                        f"        text-shadow: 0 0 0 rgba({ar}, {ag}, {ab}, 0.0);\n"
                        f"    }}"
                    ),
                )
                new_css = _sub_keyframes(
                    new_css,
                    "nc-glow-crit",
                    lambda body: re.sub(
                        r"rgba\(\s*\d+\s*,\s*\d+\s*,\s*\d+\s*,\s*(?:0\.08|0\.62)\)",
                        f"rgba({pr}, {pg}, {pb}, 0.62)",
                        re.sub(
                            r"rgba\(\s*\d+\s*,\s*\d+\s*,\s*\d+\s*,\s*(?!(?:0\.08|0\.62)\))",
                            f"rgba({cr}, {cg}, {cb}, ",
                            body,
                        ),
                    ),
                )
                block_rules = [
                    (r"#workspaces", {"background-color": f"rgba({pr}, {pg}, {pb}, 0.85)"}),
                    (r"#workspaces\s+button", {"color": schema_hex}),
                    (r"#workspaces\s+button:hover", {
                        "background-color": f"rgba({hr}, {hg}, {hb}, 0.71)",
                        "color": focus_hex,
                        "box-shadow": f"inset 0 0 0 1px rgba({tw_r}, {tw_g}, {tw_b}, 0.11)",
                    }),
                    (r"#clock,[\s\S]*?\.module-nc", {"color": bar_fg, "background-color": f"rgba({pr}, {pg}, {pb}, 0.62)"}),
                    (r"#clock:hover,[\s\S]*?(?:eventbox|widget|box):hover\s*>\s*\.module-nc", {
                        "background-color": f"rgba({hr}, {hg}, {hb}, 0.71)",
                        "color": focus_hex,
                        "box-shadow": f"inset 0 0 0 1px rgba({tw_r}, {tw_g}, {tw_b}, 0.11)",
                    }),
                    (r"#window", {"color": bar_fg}),
                    (r"#custom-media", {"color": bar_fg}),
                    (r"#wireplumber\.muted", {"color": bar_crit, "background-color": f"rgba({cr}, {cg}, {cb}, 0.15)"}),
                    (r"#workspaces\s+button\.active,\s*#workspaces\s+button\.focused", {
                        "color": focus_hex,
                        "background-color": f"rgba({ar}, {ag}, {ab}, 0.58)",
                        "background-image": f"radial-gradient(ellipse closest-side at center, rgba({ar}, {ag}, {ab}, 0.90) 0%, rgba({ar}, {ag}, {ab}, 0.52) 65%, rgba({ar}, {ag}, {ab}, 0.14) 100%)",
                        "box-shadow": f"0 0 2px 0 rgba({ar}, {ag}, {ab}, 0.70), inset 0 0 8px 0 rgba({ar}, {ag}, {ab}, 0.75)",
                        "text-shadow": f"0 0 8px rgba({ar}, {ag}, {ab}, 1.0)",
                    }),
                    (r"\.nc-glow,\s*#custom-notifications\.nc-glow,\s*\.module-nc-alert,\s*#custom-notifications\.module-nc-alert", {
                        "color": focus_hex,
                        "background-color": f"rgba({ar}, {ag}, {ab}, 0.45)",
                        "background-image": f"radial-gradient(ellipse closest-side at center, rgba({ar}, {ag}, {ab}, 0.78) 0%, rgba({ar}, {ag}, {ab}, 0.38) 65%, rgba({ar}, {ag}, {ab}, 0.10) 100%)",
                        "box-shadow": f"0 0 2px 0 rgba({ar}, {ag}, {ab}, 0.60), inset 0 0 6px 0 rgba({ar}, {ag}, {ab}, 0.65)",
                        "text-shadow": f"0 0 8px rgba({ar}, {ag}, {ab}, 0.95)",
                    }),
                    (r"#custom-ups\.online", {"color": "#00e65c"}),
                    (r"#custom-ups\.on-battery", {
                        "color": bar_warn,
                        "background-color": f"rgba({wr}, {wg}, {wb_c}, 0.18)",
                        "box-shadow": f"inset 0 0 4px rgba({wr}, {wg}, {wb_c}, 0.45)",
                    }),
                    (r"\.nc-glow-crit,\s*#custom-cpu\.nc-glow-crit,\s*#custom-ram\.nc-glow-crit,\s*#custom-gpu\.nc-glow-crit,\s*#custom-ups\.low-battery", {
                        "color": focus_hex,
                        "background-color": f"rgba({cr}, {cg}, {cb}, 0.24)",
                        "background-image": f"radial-gradient(ellipse closest-side at center, rgba({cr}, {cg}, {cb}, 0.42) 0%, rgba({cr}, {cg}, {cb}, 0.16) 65%, rgba({cr}, {cg}, {cb}, 0.0) 100%)",
                        "box-shadow": f"0 0 2.5px 0 rgba({cr}, {cg}, {cb}, 0.45), inset 0 0 5px 0 rgba({cr}, {cg}, {cb}, 0.45)",
                        "text-shadow": f"0 0 6px rgba({cr}, {cg}, {cb}, 0.85)",
                    }),
                    (r"#custom-ups\.offline", {"color": bar_crit, "background-color": f"rgba({cr}, {cg}, {cb}, 0.14)"}),
                    (r"#custom-printers\.printing", {"color": bar_acc}),
                    (r"#custom-printers\.warn", {
                        "color": bar_warn,
                        "background-color": f"rgba({wr}, {wg}, {wb_c}, 0.18)",
                        "box-shadow": f"inset 0 0 4px rgba({wr}, {wg}, {wb_c}, 0.45)",
                    }),
                    (r"#custom-printers\.crit,\s*#custom-printers\.offline", {
                        "color": bar_crit,
                        "background-color": f"rgba({cr}, {cg}, {cb}, 0.14)",
                    }),
                ]
                for hdr_pat, upd in block_rules:
                    new_css = _sub_block(new_css, hdr_pat, upd)

            if new_css != css_content:
                with open(rp, "w", encoding="utf-8") as f:
                    f.write(new_css)
        except Exception:
            pass

    if css_targets is not None or os.environ.get("NC_UI_OFFSCREEN") == "1" or not reload_bar:
        return True
    return reload_active_bar(css_only=True)


def apply_bar_transparency(
    sync_opacity: bool = None,
    sync_color: bool = None,
    sync_radius: bool = False,
    reload_bar: bool = True,
) -> bool:
    return apply_bar_palette(
        sync_opacity=sync_opacity,
        sync_color=sync_color,
        force_palette=False,
        sync_radius=sync_radius,
        reload_bar=reload_bar,
    )


def _set_theme_opacity_pct(key: str, opacity_pct: int, save_key: str, lo_pct: int = 0) -> int:
    from core import probe
    clamped = max(lo_pct, min(100, int(opacity_pct)))
    op = round(clamped / 100.0, 2)
    THEME.setdefault("colors", {})[key] = op
    targets = _theme_toml_targets()
    def _persist(v=op, k=key, tgts=targets) -> None:
        _update_toml_key_in_section("colors", k, f"{v:.2f}", target_files=tgts, create_fallback=True)
        notify_nc_ai_theme_reload()

    probe.enqueue_latest(save_key, _persist, debounce_ms=150)
    return clamped


def set_ui_transparency_pct(opacity_pct: int, sync_bar: bool = False) -> int:
    from core import probe
    from core.state import STATE
    clamped = max(5, min(100, int(opacity_pct)))
    STATE.set("appearance", "transparency_pct", clamped)
    alpha = round(max(0.05, min(1.0, clamped / 100.0)), 2)
    r, g, b = get_surface_bg_rgb()
    new_rgba = f"rgba({r}, {g}, {b}, {alpha:.2f})"
    colors = THEME.setdefault("colors", {})
    colors["window_opacity"] = alpha
    colors["window_bg"] = new_rgba

    targets = _theme_toml_targets()

    def _persist(a=alpha, rgba=new_rgba, tgts=targets) -> None:
        _update_toml_key_in_section("colors", "window_opacity", f"{a:.2f}", target_files=tgts, create_fallback=True)
        _update_toml_key_in_section("colors", "window_bg", f'"{rgba}"', target_files=tgts, create_fallback=True)
        notify_nc_ai_theme_reload()

    probe.enqueue_latest("theme_window_op_save", _persist, debounce_ms=150)

    if sync_bar is True:
        apply_bar_transparency(sync_opacity=True, sync_color=get_bar_sync_color())
    return clamped


def set_box_opacity_pct(opacity_pct: int) -> int:
    return _set_theme_opacity_pct("box_opacity", opacity_pct, "theme_box_op_save")


def set_toast_opacity_pct(opacity_pct: int) -> int:
    return _set_theme_opacity_pct("toast_opacity", opacity_pct, "theme_toast_op_save")


def set_sys_notif_opacity_pct(opacity_pct: int) -> int:
    return _set_theme_opacity_pct("sys_notif_opacity", opacity_pct, "theme_sys_notif_op_save")


def set_hover_help_opacity_pct(opacity_pct: int) -> int:
    return _set_theme_opacity_pct("hover_help_opacity", opacity_pct, "theme_hover_help_op_save")


def set_surface_bg(hex_color: str, sync_bar: bool = False) -> str:
    norm_hex = _norm_hex_color(hex_color, get_surface_bg_hex())
    r, g, b = _hex_to_rgb(norm_hex)
    alpha = get_window_opacity()
    new_rgba = f"rgba({r}, {g}, {b}, {alpha:.2f})"
    colors = THEME.setdefault("colors", {})
    colors["surface_bg"] = norm_hex
    colors["window_bg"] = new_rgba

    targets = _theme_toml_targets()
    _update_toml_key_in_section("colors", "surface_bg", f'"{norm_hex}"', target_files=targets, create_fallback=True)
    _update_toml_key_in_section("colors", "window_bg", f'"{new_rgba}"', target_files=targets, create_fallback=True)
    notify_nc_ai_theme_reload()

    if sync_bar is True:
        apply_bar_transparency(sync_opacity=get_bar_sync_opacity(), sync_color=True)
    return norm_hex


def set_bar_sync_opacity(enabled: bool, sync_bar: bool = False) -> bool:
    val = bool(enabled)
    THEME.setdefault("colors", {})["bar_sync_opacity"] = val
    _update_toml_key_in_section("colors", "bar_sync_opacity", "true" if val else "false", target_files=_theme_toml_targets(), create_fallback=True)
    if val and sync_bar is True:
        apply_bar_transparency(sync_opacity=True, sync_color=get_bar_sync_color())
    return val


def set_bar_sync_color(enabled: bool, sync_bar: bool = False) -> bool:
    val = bool(enabled)
    THEME.setdefault("colors", {})["bar_sync_color"] = val
    _update_toml_key_in_section("colors", "bar_sync_color", "true" if val else "false", target_files=_theme_toml_targets(), create_fallback=True)
    if val and sync_bar is True:
        apply_bar_transparency(sync_opacity=get_bar_sync_opacity(), sync_color=True)
    return val


def get_row_gap() -> int:
    try:
        return max(0, min(6, int(THEME.get("geometry", {}).get("row_gap", 2))))
    except Exception:
        return 2


def set_row_gap(val: int) -> int:
    clamped = max(0, min(6, int(val)))
    THEME.setdefault("geometry", {})["row_gap"] = clamped
    _update_toml_key_in_section("geometry", "row_gap", str(clamped), target_files=_theme_toml_targets(), create_fallback=True)
    return clamped


def get_effective_window_bg(wb_look_bg: str = None) -> str:
    r, g, b = get_surface_bg_rgb()
    alpha = max(0.05, min(1.0, get_window_opacity()))
    return f"rgba({r}, {g}, {b}, {alpha:.2f})"


def is_rounded_box_style(box_style: str = None) -> bool:
    st = str(box_style if box_style is not None else THEME.get("ascii", {}).get("box_style", "rounded") or "rounded").strip().lower()
    return st in ("rounded", "hybrid", "dashed")


def is_inner_rounded_box_style(box_style: str = None) -> bool:
    st = str(box_style if box_style is not None else THEME.get("ascii", {}).get("box_style", "rounded") or "rounded").strip().lower()
    return st in ("rounded", "dashed")


def get_effective_window_radius() -> int:
    default_rad = 16 if is_rounded_box_style() else 0
    try:
        raw_rad = max(0, min(32, int((THEME.get("geometry") or {}).get("window_border_radius", default_rad))))
    except Exception:
        raw_rad = default_rad
    sc = get_effective_ui_scale()
    if raw_rad == 0 or abs(sc - 1.0) < 0.01:
        return raw_rad
    return max(2, min(44, int(round(raw_rad * sc))))


def get_concentric_inner_radius(inner_pad: int | None = None) -> float:
    """Compute inner box corner radius concentric with the outer window border radius."""
    r_out = float(get_effective_window_radius())
    if r_out <= 0.5:
        return 0.0
    pad = float(get_effective_layout_margins()[0] if inner_pad is None else inner_pad)
    bw = float((THEME.get("geometry") or {}).get("window_border_width", 1))
    return max(0.0, r_out - bw - pad)


def color_for_pct(pct: float) -> str:
    """
    MEMENTO SOGLIE TELEMETRICHE (Golden Standard §4.1 / §4.3):
    Soglie unificate in tutto il sistema: <50% vitality, <75% attention, <90% interrupt, >=90% fault.
    """
    c = THEME.get("colors", {})
    th = c.get("thresholds", {})
    p = float(pct)
    if p < 50.0:
        return _norm_hex_color(c.get("vitality", th.get("normal")), "#00f57a")
    if p < 75.0:
        return _norm_hex_color(c.get("attention", th.get("warning")), "#ffe619")
    if p < 90.0:
        return _norm_hex_color(c.get("interrupt", th.get("alert")), "#ff2a9d")
    return _norm_hex_color(c.get("fault", th.get("critical")), "#ff2442")


def resolve_ncmatrix_bin() -> str:
    """Resolve optional `nc-matrix` binary via explicit config path or PATH."""
    wp = CONFIG.get("wallpaper") or {}
    raw = str(wp.get("nc_matrix_bin") or wp.get("ncmatrix_bin") or "").strip()
    if raw:
        p = os.path.expanduser(raw)
        return p if (os.path.isfile(p) and os.access(p, os.X_OK)) else ""
    return find_bin("nc-matrix")


def is_ncmatrix_available() -> bool:
    return bool(resolve_ncmatrix_bin())
