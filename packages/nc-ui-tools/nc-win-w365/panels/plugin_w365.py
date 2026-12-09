#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""NC-UI Waybar/Bar Plugin & Popup — Windows 365 (`panels/plugin_w365.py`)."""

from __future__ import annotations

from typing import Any

from core.i18n import t
from panels.base import BasePanel
from panels.cc_engine_windows import (
    GLOW_STYLES,
    apply_w365_action,
    build_w365_cards,
    detect_tty_state,
    find_active_pids,
    load_cfg,
    save_cfg,
)
from ui.canvas import Canvas
from ui.kit import ActionBtn, Box, SelectPill, StateBadge

PLUGIN_META = {
    "module_id": "custom/w365",
    "panel_id": "w365",
    "icon": "\uf17a",
    "label": {
        "en": "Windows 365",
        "it": "Windows 365",
    },
    "desc": {
        "en": "Windows 365 Cloud PC launcher, RDP monitor topology & dedicated TTY session",
        "it": "Launcher Windows 365 Cloud PC, topologia monitor RDP e sessione TTY dedicata",
    },
    "bar": {
        "class": "module-nc",
        "panel": "w365",
        "interval": 3,
        "tooltip": False,
        "on-click": "nc-ctl popup w365",
    },
}

COMPACT_MIN_COLS = 70
EXPANDED_MIN_COLS = 96


class Panel(BasePanel):
    id = "w365"
    icon = "\uf17a"
    supports_expand = True
    refresh_ms = 3000

    def __init__(self, shell=None) -> None:
        self.title = t("cc_w365.title")
        super().__init__(shell)
        self._map_widget = None

    def get_cols(self, force_expanded: bool = False) -> int:
        base = super().get_cols(force_expanded=force_expanded)
        want = EXPANDED_MIN_COLS if (force_expanded or self.is_expanded) else COMPACT_MIN_COLS
        return max(base, want)

    def _toast(self, ok: bool, msg: str) -> None:
        if self.shell and hasattr(self.shell, "show_toast"):
            self.shell.show_toast(msg, level=("ok" if ok else "warn"), title=t("cc_w365.title"))

    def get_bar_pill(self) -> dict[str, Any]:
        cfg = load_cfg()
        pids = find_active_pids()
        tty_st = detect_tty_state(cfg)
        active = bool(pids or tty_st["active_tty"])
        if tty_st["active_tty"]:
            txt = f"{self.icon} T{tty_st['active_tty']}"
        elif active:
            txt = f"{self.icon} ●"
        else:
            txt = self.icon
        classes = ["module-nc"]
        if active and cfg.get("glow_style", "smart") == "smart":
            classes.append("nc-glow-subtle")
        return {"text": txt, "tooltip": "", "class": classes}

    def build_options_card(self, cc_panel: Any, canvas: Canvas) -> Box:
        cfg = load_cfg()
        gstyle = cfg["glow_style"]
        badge = StateBadge(gstyle != "off", t("cc_w365.opt_badge_on"), t("cc_w365.opt_badge_off"), on_tone="ok")
        box = Box(t("cc_w365.opt_card_title"), icon=self.icon, actions=[badge], highlighted=False)
        box.add_row(" ")
        pills = " ".join(
            SelectPill(t(f"cc_w365.opt_glow_{st}"), f"cc_bar:plugopt:w365:glow:{st}", selected=(gstyle == st))
            for st in GLOW_STYLES
        )
        box.add_kv(t("cc_w365.opt_glow_lbl"), pills)
        box.add_row(" ")
        return box

    def on_options_link(self, action: str, cc_panel: Any) -> bool:
        act = str(action or "").strip()
        if act.startswith("glow:"):
            val = act.split(":", 1)[1]
            if val in GLOW_STYLES:
                cfg = load_cfg()
                cfg["glow_style"] = val
                save_cfg(cfg)
                return True
        return False

    def build_cards(self, canvas: Canvas, force_expanded: bool = False) -> list[Any]:
        is_exp = bool(force_expanded or self.is_expanded)
        cols = self.get_cols(force_expanded=force_expanded)
        canvas.set_cols(cols)
        exp_ic = "\uf066" if is_exp else "\uf065"
        cards, self._map_widget = build_w365_cards(
            canvas,
            cols,
            owner=self,
            uri_prefix="w365",
            key_width=13,
            foot_key_width=11,
            session_title=t("cc_w365.title"),
            session_extra_actions=[
                ActionBtn("\uf013", "ui:open_settings:windows:w365", tone="neutral"),
                ActionBtn(exp_ic, "ui:toggle_expand", tone="neutral"),
            ],
            account_max_cols=max(32, cols - 20),
            collapsible_key="show_devices",
            map_height=236 if is_exp else 212,
            font_scale=1.28,
            on_refresh=self.request_throttled_refresh,
            notify=self._toast,
        )
        return cards

    def on_link(self, uri: str) -> bool:
        if not uri.startswith("w365:"):
            return False
        handled = apply_w365_action(uri[len("w365:"):], cc_panel=None, notify_cb=self._toast)
        if handled:
            self.request_throttled_refresh()
        return handled
