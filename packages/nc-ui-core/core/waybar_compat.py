#!/usr/bin/env python3
"""Optional legacy Waybar compatibility layer for NC-UI.

Deleting this module cleanly disables external Waybar legacy support without
affecting native `nc-bar`, Control Center panels, or popups.
"""

from __future__ import annotations

import copy
import json
import os
import re
import shutil

from core import probe
from core.config import _xdg_base, strip_jsonc_comments
from core.paths import atomic_write_text

SPACER_LEFT_MOD = "custom/nc-spacer-l"
SPACER_RIGHT_MOD = "custom/nc-spacer-r"
INTERNAL_SPACER_MODS = (SPACER_LEFT_MOD, SPACER_RIGHT_MOD)
CENTER_ANCHOR_MOD = "custom/calendar"
_SPACER_DEF = {"format": "\u200b", "expand": True, "tooltip": False}

_AGENT_EXEC_RE = re.compile(r"^(?:.*/)?nc-bar-agent\s+([a-zA-Z0-9_-]+)\s*$")


def get_waybar_config_dir() -> str:
    """Return external Waybar config directory (`~/.config/waybar`)."""
    return os.path.join(_xdg_base("XDG_CONFIG_HOME", "~/.config"), "waybar")


def is_waybar_installed() -> bool:
    """Return True if the external `waybar` binary is installed."""
    return bool(shutil.which("waybar"))


def is_waybar_running() -> bool:
    """Return True if an external `waybar` process is running for this user."""
    if not probe.has_bin("pgrep"):
        return False
    ok, _ = probe.run_cmd(["pgrep", "-u", str(os.getuid()), "-x", "waybar"], timeout=1.0)
    return bool(ok)


def has_waybar_user_config() -> bool:
    """Return True if `~/.config/waybar/config.jsonc` or `config` exists."""
    wdir = get_waybar_config_dir()
    return any(os.path.isfile(os.path.join(wdir, fn)) for fn in ("config.jsonc", "config"))


def reload_waybar() -> bool:
    """Signal running external `waybar` via SIGUSR2."""
    if os.environ.get("NC_UI_OFFSCREEN") == "1" or not is_waybar_running():
        return False
    probe.spawn_bg(["pkill", "-SIGUSR2", "waybar"])
    return True


def stop_waybar() -> None:
    """Stop running external `waybar` instances for the current user."""
    if os.environ.get("NC_UI_OFFSCREEN") == "1":
        return
    probe.run_cmd(["pkill", "-u", str(os.getuid()), "-x", "waybar"], timeout=1.5)


def start_waybar() -> bool:
    """Launch external `waybar` detached if installed."""
    if os.environ.get("NC_UI_OFFSCREEN") == "1" or not is_waybar_installed():
        return False
    return bool(probe.spawn_bg(["waybar"]))


def adapt_waybar_css_for_ncbar(css: str) -> str:
    """Rewrite Waybar root CSS selectors to native `nc-bar` selectors."""
    out = re.sub(r"window#waybar\b", "window#nc-bar", css or "")
    out = re.sub(r"#waybar\b", "#nc-bar", out)
    return out


def adapt_ncbar_css_for_waybar(css: str) -> str:
    """Rewrite native `nc-bar` root CSS selectors to Waybar selectors."""
    out = re.sub(r"window#nc-bar\b", "window#waybar", css or "")
    out = re.sub(r"#nc-bar\b", "#waybar", out)
    return out


def unpack_waybar_spacers(data: dict) -> dict:
    """Convert physical Waybar spacer-packed lists back into logical left/center/right lists."""
    left = list(data.get("modules-left", []) or [])
    center = list(data.get("modules-center", []) or [])
    right = list(data.get("modules-right", []) or [])
    pre_center: list[str] = []
    post_center: list[str] = []

    if SPACER_LEFT_MOD in left:
        idx = left.index(SPACER_LEFT_MOD)
        pre_center = [m for m in left[idx + 1:] if m not in INTERNAL_SPACER_MODS]
        left = [m for m in left[:idx] if m not in INTERNAL_SPACER_MODS]
    else:
        left = [m for m in left if m not in INTERNAL_SPACER_MODS]

    if SPACER_RIGHT_MOD in right:
        idx = right.index(SPACER_RIGHT_MOD)
        post_center = [m for m in right[:idx] if m not in INTERNAL_SPACER_MODS]
        right = [m for m in right[idx + 1:] if m not in INTERNAL_SPACER_MODS]
    else:
        right = [m for m in right if m not in INTERNAL_SPACER_MODS]

    center = [m for m in center if m not in INTERNAL_SPACER_MODS]
    data["modules-left"] = left
    data["modules-center"] = pre_center + center + post_center
    data["modules-right"] = right
    for sp in INTERNAL_SPACER_MODS:
        data.pop(sp, None)
    return data


def pack_waybar_spacers(data: dict, center_mode: str = "calendar") -> dict:
    """Pack logical center modules around `custom/calendar` using invisible Waybar flex spacers."""
    left = [m for m in (data.get("modules-left", []) or []) if m not in INTERNAL_SPACER_MODS]
    center = [m for m in (data.get("modules-center", []) or []) if m not in INTERNAL_SPACER_MODS]
    right = [m for m in (data.get("modules-right", []) or []) if m not in INTERNAL_SPACER_MODS]

    if center_mode != "block" and CENTER_ANCHOR_MOD in center:
        cal_idx = center.index(CENTER_ANCHOR_MOD)
        pre_c = center[:cal_idx]
        post_c = center[cal_idx + 1:]
        data["modules-left"] = left + ([SPACER_LEFT_MOD] + pre_c if pre_c else [])
        data["modules-center"] = [CENTER_ANCHOR_MOD]
        data["modules-right"] = (post_c + [SPACER_RIGHT_MOD] if post_c else []) + right
        data["fixed-center"] = True
        data["expand-left"] = bool(pre_c)
        data["expand-right"] = bool(post_c)
        if pre_c:
            data[SPACER_LEFT_MOD] = dict(_SPACER_DEF)
        else:
            data.pop(SPACER_LEFT_MOD, None)
        if post_c:
            data[SPACER_RIGHT_MOD] = dict(_SPACER_DEF)
        else:
            data.pop(SPACER_RIGHT_MOD, None)
    else:
        data["modules-left"] = left
        data["modules-center"] = center
        data["modules-right"] = right
        data["expand-left"] = False
        data["expand-right"] = False
        data.pop(SPACER_LEFT_MOD, None)
        data.pop(SPACER_RIGHT_MOD, None)
    return data


def import_from_waybar(bar_dir: str) -> tuple[bool, str]:
    """Import `~/.config/waybar` config & CSS into native NC-Bar `~/.config/ncui/bar/`."""
    wdir = get_waybar_config_dir()
    src_cfg = next(
        (os.path.join(wdir, fn) for fn in ("config.jsonc", "config") if os.path.isfile(os.path.join(wdir, fn))),
        "",
    )
    src_css = os.path.join(wdir, "style.css")
    has_css = os.path.isfile(src_css)
    if not src_cfg and not has_css:
        return False, wdir

    imported_any = False
    if src_cfg:
        try:
            with open(src_cfg, "r", encoding="utf-8") as f:
                raw = json.loads(strip_jsonc_comments(f.read()))
            if isinstance(raw, list) and raw:
                raw = next((c for c in raw if isinstance(c, dict)), {})
            if isinstance(raw, dict):
                data = copy.deepcopy(raw)
                unpack_waybar_spacers(data)
                for mk, mv in list(data.items()):
                    if isinstance(mv, dict) and mk.startswith("custom/"):
                        m_ag = _AGENT_EXEC_RE.match(str(mv.get("exec") or ""))
                        if m_ag:
                            mv.pop("exec", None)
                            mv.pop("return-type", None)
                            mv["panel"] = m_ag.group(1)
                atomic_write_text(
                    os.path.join(bar_dir, "config.jsonc"),
                    json.dumps(data, indent=4, ensure_ascii=False) + "\n",
                )
                imported_any = True
        except Exception as e:
            return False, str(e)

    if has_css:
        try:
            with open(src_css, "r", encoding="utf-8") as f:
                css_txt = f.read()
            atomic_write_text(os.path.join(bar_dir, "style.css"), adapt_waybar_css_for_ncbar(css_txt))
            imported_any = True
        except Exception as e:
            return False, str(e)

    return imported_any, bar_dir


def sync_to_waybar(bar_dir: str) -> tuple[bool, str]:
    """Export native `~/.config/ncui/bar/` config & CSS to `~/.config/waybar/` for legacy Waybar."""
    wdir = get_waybar_config_dir()
    src_cfg = os.path.join(bar_dir, "config.jsonc")
    src_css = os.path.join(bar_dir, "style.css")
    if not os.path.isfile(src_cfg) and not os.path.isfile(src_css):
        return False, bar_dir

    if os.path.isfile(src_cfg):
        try:
            with open(src_cfg, "r", encoding="utf-8") as f:
                raw = json.loads(strip_jsonc_comments(f.read()))
            if isinstance(raw, dict):
                data = copy.deepcopy(raw)
                for mk, mv in list(data.items()):
                    if isinstance(mv, dict) and mk.startswith("custom/") and mk not in INTERNAL_SPACER_MODS:
                        panel_id = str(mv.pop("panel", "") or "").strip()
                        if panel_id and not mv.get("exec"):
                            mv["exec"] = f"nc-bar-agent {panel_id}"
                            mv["return-type"] = "json"
                        if mk != "custom/media":
                            mv["tooltip"] = True
                            mv["tooltip-format"] = ""
                try:
                    from core.config import get_bar_center_mode
                    cmode = get_bar_center_mode()
                except Exception:
                    cmode = "calendar"
                pack_waybar_spacers(data, center_mode=cmode)
                atomic_write_text(
                    os.path.join(wdir, "config.jsonc"),
                    json.dumps(data, indent=4, ensure_ascii=False) + "\n",
                )
        except Exception as e:
            return False, str(e)

    if os.path.isfile(src_css):
        try:
            with open(src_css, "r", encoding="utf-8") as f:
                css_txt = f.read()
            atomic_write_text(os.path.join(wdir, "style.css"), adapt_ncbar_css_for_waybar(css_txt))
        except Exception as e:
            return False, str(e)

    return True, wdir
