#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""NC-UI Control Center — Interface Settings Engine (`panels/cc_engine_settings.py`)."""

import json
import os
import shutil
from core import probe
from core.config import (
    CONFIG,
    _update_toml_key_in_section,
    get_hide_unavailable_settings,
    reload_active_bar,
    resolve_bar_file,
    set_bar_center_mode,
    set_esc_returns_to_bar,
    set_hide_unavailable_settings,
    set_hover_tooltip_delay,
    set_hover_tooltips_enabled,
    set_show_hotkeys_at_startup,
    set_super_bar_focus_enabled,
    set_super_focus_target,
    set_tiled_push_niri,
    strip_jsonc_comments,
)
from core.i18n import list_available_languages, set_language, t
from core.paths import find_package_file
from core.resilience import resolve_sbin_helper, run_helper_async
from core.state import STATE
from ui.kit import feedback_cards, handle_scroll_action, set_feedback


def get_keyd_super_status() -> dict:
    """Inspect `keyd` single-tap Super integration without privilege escalation."""
    conf_path = os.environ.get("NC_KEYD_CONF") or "/etc/keyd/ncui-super.conf"
    installed = bool(shutil.which("keyd"))
    configured = os.path.isfile(conf_path)
    active = False
    if installed and probe.has_bin("systemctl"):
        ok_act, _ = probe.run_cmd(["systemctl", "is-active", "--quiet", "keyd"], timeout=0.5)
        active = bool(ok_act)
    return {
        "installed": installed,
        "configured": configured,
        "active": active,
    }


def get_bar_target_choices() -> list[tuple[str, str]]:
    """Return ordered clickable bar targets for Super single-tap focus selection."""
    known_labels = {
        "custom/settings": t("cc_settings.target_settings"),
        "custom/calendar": t("cc_settings.target_calendar"),
        "custom/audio": t("cc_settings.target_audio"),
        "custom/netcycle": t("cc_settings.target_network"),
        "custom/cliphist": t("cc_settings.target_clipboard"),
        "custom/screenshot": t("cc_settings.target_capture"),
        "custom/desktop": t("cc_settings.target_display"),
        "custom/cpu": t("cc_settings.target_cpu"),
        "custom/ram": t("cc_settings.target_ram"),
        "custom/gpu": t("cc_settings.target_gpu"),
        "custom/ups": t("cc_settings.target_ups"),
        "custom/printers": t("cc_settings.target_printers"),
        "custom/disk_sync": t("cc_settings.target_disk_sync"),
        "custom/kb_layout": t("cc_settings.target_kb_layout"),
        "custom/telegram": t("cc_settings.target_telegram"),
        "custom/spotify": t("cc_settings.target_spotify"),
        "custom/notifications": t("cc_settings.target_notifications"),
        "custom/session": t("cc_settings.target_session"),
    }
    choices: list[tuple[str, str]] = [
        ("custom/settings", known_labels["custom/settings"]),
        ("last", t("cc_settings.target_last")),
    ]
    seen = {"custom/settings", "last"}

    bar_data: dict = {}
    cand = resolve_bar_file("config.jsonc")
    if cand and os.path.isfile(cand):
        try:
            with open(cand, "r", encoding="utf-8") as f:
                parsed = json.loads(strip_jsonc_comments(f.read()))
            if isinstance(parsed, dict):
                bar_data = parsed
        except Exception:
            pass

    ordered_mods = (
        list(bar_data.get("modules-left") or [])
        + list(bar_data.get("modules-center") or [])
        + list(bar_data.get("modules-right") or [])
    )
    for mid in ordered_mods:
        s_mid = str(mid or "").strip()
        if not s_mid or s_mid in seen or s_mid.startswith("custom/nc-spacer-") or s_mid == "tray":
            continue
        mcfg = bar_data.get(s_mid)
        is_clickable = isinstance(mcfg, dict) and bool(mcfg.get("on-click"))
        if s_mid in known_labels:
            choices.append((s_mid, known_labels[s_mid]))
            seen.add(s_mid)
        elif is_clickable and s_mid.startswith("custom/"):
            choices.append((s_mid, s_mid.split("/", 1)[1]))
            seen.add(s_mid)
    return choices


def backup_all_ui_settings(dest_path: str = "") -> tuple[bool, str]:
    """Skeleton: backup all NC-UI settings & themes (to be implemented)."""
    return True, t("cc_settings.backup_skeleton_msg")


def build_distro_package(dest_path: str = "") -> tuple[bool, str]:
    """Skeleton: build a distro package bundling NC-UI and current settings (to be implemented)."""
    return True, t("cc_settings.distro_pkg_skeleton_msg")


def _feedback_cards() -> list:
    return feedback_cards("settings", "cc_settings.status_title")

def _read_log_window(offset: int = 0, window_size: int = 30) -> tuple[str, list[tuple[int, str]], int, int]:
    lp = str(CONFIG.get("general", {}).get("log_file", "/tmp/nc-ui.log"))
    if not os.path.exists(lp):
        return lp, [], 0, 0
    try:
        lines = open(lp, "r", encoding="utf-8", errors="ignore").read().splitlines()
        total = len(lines)
        max_off = max(0, total - window_size)
        clamped_off = max(0, min(int(offset), max_off))
        end_idx = total - clamped_off
        start_idx = max(0, end_idx - window_size)
        win_lines = [(i + 1, lines[i]) for i in range(start_idx, end_idx)]
        return lp, win_lines, total, clamped_off
    except Exception:
        return lp, [], 0, 0

def handle_cc_settings_link(cc_panel, uri: str) -> bool:
    if not uri.startswith("cc_set:"):
        return False
    if handle_scroll_action(uri, "cc_set:log_scroll", "settings", "log_scroll_offset", step=5, anchor="bottom", panel=cc_panel):
        return True
    parts = uri.split(":", 2)
    cmd = parts[1]
    arg = parts[2] if len(parts) > 2 else ""

    if cmd == "hide_unavail" and arg in ("0", "1"):
        val = (arg == "1")
        set_hide_unavailable_settings(val)
        set_feedback("settings", True, t("cc_settings.hide_unavailable_settings", p0=val))
    elif cmd == "side" and arg in ("left", "right"):
        _update_toml_key_in_section("control_center", "side", f'"{arg}"')
        CONFIG.setdefault("control_center", {})["side"] = arg
        set_feedback("settings", True, t("cc_settings.control_center_anchor_side_set_to", p0=arg))
    elif cmd == "bar_center" and arg in ("calendar", "block"):
        chosen_cm = set_bar_center_mode(arg)
        reload_active_bar(css_only=False)
        set_feedback("settings", True, t("cc_settings.bar_center_mode_set", p0=t(f"cc_settings.bar_center_{chosen_cm}")))
    elif cmd == "lang" and arg in list_available_languages():
        set_language(arg)
        set_feedback("settings", True, t("cc_settings.interface_language_set_to", p0=arg.upper()))
    elif cmd == "loglevel" and arg.isdigit():
        lvl = int(arg)
        _update_toml_key_in_section("general", "log_level", str(lvl))
        CONFIG.setdefault("general", {})["log_level"] = lvl
        set_feedback("settings", True, t("cc_settings.log_level_set_to", p0=lvl))
    elif cmd == "hover_help" and arg in ("0", "1"):
        val = (arg == "1")
        set_hover_tooltips_enabled(val)
        if not val and cc_panel and cc_panel.shell and hasattr(cc_panel.shell, "dismiss_hover_help"):
            cc_panel.shell.dismiss_hover_help()
        set_feedback("settings", True, t("cc_settings.hover_help_set", p0=t("common.on") if val else t("common.off")))
    elif cmd == "hover_delay":
        try:
            v = set_hover_tooltip_delay(float(arg))
            set_feedback("settings", True, t("cc_settings.hover_delay_set", p0=f"{v:.1f}s"))
        except (TypeError, ValueError):
            pass
    elif cmd == "startup_hotkeys" and arg in ("0", "1"):
        val = (arg == "1")
        set_show_hotkeys_at_startup(val)
        set_feedback("settings", True, t("cc_settings.startup_hotkeys_set", p0=t("common.on") if val else t("common.off")))
    elif cmd == "tiled_push" and arg in ("0", "1"):
        val = (arg == "1")
        set_tiled_push_niri(val)
        if cc_panel and cc_panel.shell and hasattr(cc_panel.shell, "apply_layout_margins"):
            cc_panel.shell.apply_layout_margins()
        lbl = t("cc_settings.panel_mode_push") if val else t("cc_settings.panel_mode_overlay")
        set_feedback("settings", True, t("cc_settings.panel_window_mode_set", p0=lbl))
    elif cmd == "super_focus" and arg in ("0", "1"):
        val = (arg == "1")
        set_super_bar_focus_enabled(val)
        set_feedback("settings", True, t("cc_settings.super_focus_set", p0=t("common.on") if val else t("common.off")))
    elif cmd == "super_target" and arg:
        valid_ids = {cid for cid, _lbl in get_bar_target_choices()}
        if arg in valid_ids or arg == "last" or arg.startswith("custom/"):
            set_super_focus_target(arg)
            set_feedback("settings", True, t("cc_settings.super_target_set", p0=arg))
    elif cmd == "esc_bar" and arg in ("0", "1"):
        val = (arg == "1")
        set_esc_returns_to_bar(val)
        set_feedback(
            "settings",
            True,
            t("cc_settings.esc_bar_set", p0=t("cc_settings.esc_to_bar") if val else t("cc_settings.esc_to_desktop")),
        )
    elif cmd == "keyd" and arg in ("enable", "disable"):
        def _on_keyd_done(rc: int, out: str) -> None:
            if rc == 0:
                set_feedback(
                    "settings",
                    True,
                    t("cc_settings.keyd_enabled_ok" if arg == "enable" else "cc_settings.keyd_disabled_ok"),
                )
            else:
                msg = (out.splitlines()[-1] if out else "error")[:120]
                set_feedback("settings", False, t("cc_settings.keyd_err", p0=msg))
            if cc_panel and cc_panel.shell:
                cc_panel.shell.refresh_view()

        run_helper_async(
            cc_panel,
            "keyd_busy",
            t("cc_settings.keyd_busy"),
            "nc-keyd",
            "keyd_super",
            [arg],
            timeout=12.0,
            on_done=_on_keyd_done,
        )
        return True
    elif cmd == "keyd" and arg == "install":
        import shlex
        pm = probe.get_preferred_pkg_manager() or "pacman"
        helper = shlex.quote(resolve_sbin_helper("nc-keyd"))
        if pm in ("paru", "yay"):
            inst_cmd = f"{pm} -S --needed keyd && sudo {helper} enable"
        elif pm == "apt":
            inst_cmd = f"sudo apt-get update && sudo apt-get install -y keyd && sudo {helper} enable"
        elif pm == "dnf":
            inst_cmd = f"sudo dnf install -y keyd && sudo {helper} enable"
        else:
            inst_cmd = f"sudo pacman -S --needed keyd && sudo {helper} enable"
        if probe.open_terminal(["bash", "-c", f"{inst_cmd}; echo; read -p 'Press Enter to close...'"]):
            set_feedback("settings", True, t("cc_settings.keyd_install_launched"))
        else:
            set_feedback("settings", False, t("cc_settings.no_terminal_err"))
    elif cmd == "clear_log":
        lp = str(CONFIG.get("general", {}).get("log_file", "/tmp/nc-ui.log"))
        try:
            with open(lp, "w", encoding="utf-8") as f:
                f.write("")
            STATE.set("settings", "log_scroll_offset", 0)
            set_feedback("settings", True, t("cc_settings.cleared", p0=lp))
        except Exception as e:
            set_feedback("settings", False, str(e))
    elif cmd == "backup_ui":
        ok_b, msg_b = backup_all_ui_settings()
        set_feedback("settings", ok_b, msg_b)
    elif cmd == "build_distro_pkg":
        ok_p, msg_p = build_distro_package()
        set_feedback("settings", ok_p, msg_p)
    elif cmd == "term_restart":
        from ui.embedded_tui import has_tmux, tmux_kill_session

        if has_tmux():
            tmux_kill_session("ncui_settings_terminal")
            if cc_panel and cc_panel.shell:
                cc_panel.shell.refresh_view()
        else:
            from panels.cc_engine_resources import restart_tui_session

            restart_tui_session("settings_terminal", cc_panel=cc_panel)
        return True
    elif cmd == "term_clear":
        from panels.cc_engine_resources import get_tui_session, set_active_tui

        for tid in ("ncui_settings_terminal", "settings_terminal"):
            sess = get_tui_session(tid)
            if sess is not None and sess.alive:
                sess.send_bytes(b"\x0c")
                set_active_tui(tid, shell=getattr(cc_panel, "shell", None))
                break
        return True
    elif cmd == "term_popout":
        from ui.embedded_tui import has_tmux, tmux_popout_session

        if has_tmux():
            tmux_popout_session(cc_panel, "ncui_settings_terminal")
        return True
    elif cmd == "term_reattach":
        from ui.embedded_tui import has_tmux, tmux_reattach_session

        if has_tmux():
            tmux_reattach_session(cc_panel, "ncui_settings_terminal")
        return True
    else:
        return False

    if cc_panel and cc_panel.shell:
        cc_panel.shell.refresh_view()
    return True


def handle_cc_settings_prompt(cc_panel, action_id: str, text: str) -> bool:
    return False
