#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""NC-UI Status Bar Plugin (`custom/ai`) — AI Assistant pill, options card & quick status popup."""

from __future__ import annotations

from typing import Any

from core import probe
from core.ai_config import (
    BAR_GLOW_MODES,
    BAR_ICON_MAP,
    WINDOW_MODES,
    get_bar_icon_glyph,
    get_effective_model_prefs,
    get_provider_cfg,
    is_provider_ready,
    load_ai_cfg,
    read_runtime_status,
    save_ai_cfg,
    short_model_name,
)
from core.ai_providers import get_provider_optional
from core.ai_tmux import get_tmux_broker
from core.config import refresh_bar_modules
from core.i18n import t
from core.paths import find_bin
from panels.base import BasePanel
from ui.canvas import Canvas
from ui.kit import (
    ActionBtn,
    Badge,
    Box,
    SelectPill,
    StateBadge,
    Txt,
    sync_boxes_width,
)

PLUGIN_META = {
    "module_id": "custom/ai",
    "panel_id": "ai",
    "icon": "\U000f0674",
    "label": {
        "en": "AI Assistant",
        "it": "Assistente AI",
    },
    "desc": {
        "en": "Modular AI system assistant, side column/popup chat & observable tmux lanes",
        "it": "Assistente AI di sistema modulare, chat in colonna/popup e corsie tmux osservabili",
    },
    "bar": {
        "class": "module-nc",
        "panel": "ai",
        "interval": 2,
        "tooltip": False,
        "on-click": "nc-ctl ai toggle",
        "on-click-right": "nc-ctl ai tmux",
        "on-click-middle": "nc-ctl settings windows ai",
    },
}

COMPACT_MIN_COLS = 58
EXPANDED_MIN_COLS = 78


class Panel(BasePanel):
    id = "ai"
    icon = "\U000f0674"
    supports_expand = True
    refresh_ms = 2500

    def __init__(self, shell=None) -> None:
        self.title = t("cc_ai.title")
        super().__init__(shell)

    def get_cols(self, force_expanded: bool = False) -> int:
        base = super().get_cols(force_expanded=force_expanded)
        want = EXPANDED_MIN_COLS if (force_expanded or self.is_expanded) else COMPACT_MIN_COLS
        return max(base, want)

    def get_bar_pill(self) -> dict[str, Any]:
        cfg = load_ai_cfg()
        ic = get_bar_icon_glyph(cfg)
        st = read_runtime_status()
        pending = int(st.get("pending_confirm") or 0)
        res_act = int(st.get("research_active") or 0)
        streaming = bool(st.get("streaming", False))
        busy_lanes = int(st.get("lanes_busy") or 0)

        active = bool(pending or res_act or streaming or busy_lanes)
        if pending:
            txt = f"{ic} ?"
        elif res_act:
            txt = f"{ic} \uf5d2"
        elif streaming:
            txt = f"{ic} \u2026"
        elif busy_lanes:
            txt = f"{ic} {busy_lanes}"
        else:
            txt = ic

        classes = ["module-nc"]
        if active and cfg.get("ui", {}).get("bar_glow", "smart") == "smart":
            classes.append("nc-glow-subtle")
        return {"text": txt, "tooltip": "", "class": classes}

    def build_options_card(self, cc_panel: Any, canvas: Canvas) -> Box:
        cfg = load_ai_cfg()
        ui_cfg = cfg["ui"]
        cur_ic = str(ui_cfg.get("bar_icon") or "sparkles")
        gstyle = str(ui_cfg.get("bar_glow") or "smart")
        wm = str(ui_cfg.get("window_mode") or "column")
        prov = get_provider_optional(cfg["provider"]["active"])
        has_key = is_provider_ready(cfg, prov)

        badge = StateBadge(has_key, t("cc_ai.opt_badge_on"), t("cc_ai.opt_badge_off"), on_tone="ok")
        box = Box(t("cc_ai.opt_card_title"), icon=get_bar_icon_glyph(cfg), actions=[badge], highlighted=False)
        box.add_row(" ")
        ic_pills = " ".join(
            SelectPill(f"{glyph} {t(f'cc_ai.icon_{ik}')}", f"cc_bar:plugopt:ai:icon:{ik}", selected=(cur_ic == ik))
            for ik, glyph in BAR_ICON_MAP.items()
        )
        box.add_kv(t("cc_ai.kv_bar_icon"), ic_pills)
        glow_pills = " ".join(
            SelectPill(t(f"cc_ai.glow_{g}"), f"cc_bar:plugopt:ai:glow:{g}", selected=(gstyle == g))
            for g in BAR_GLOW_MODES
        )
        box.add_kv(t("cc_ai.kv_bar_glow"), glow_pills)
        wm_pills = " ".join(
            SelectPill(t(f"cc_ai.wmode_{m}"), f"cc_bar:plugopt:ai:wmode:{m}", selected=(wm == m))
            for m in WINDOW_MODES
        )
        box.add_kv(t("cc_ai.kv_window_mode"), wm_pills)
        box.add_row(" ")
        return box

    def on_options_link(self, action: str, cc_panel: Any) -> bool:
        cfg = load_ai_cfg()
        if action.startswith("icon:"):
            val = action.split(":", 1)[1]
            if val in BAR_ICON_MAP:
                cfg["ui"]["bar_icon"] = val
                save_ai_cfg(cfg)
                refresh_bar_modules(["custom/ai"])
                return True
        if action.startswith("glow:"):
            val = action.split(":", 1)[1]
            if val in BAR_GLOW_MODES:
                cfg["ui"]["bar_glow"] = val
                save_ai_cfg(cfg)
                refresh_bar_modules(["custom/ai"])
                return True
        if action.startswith("wmode:"):
            val = action.split(":", 1)[1]
            if val in WINDOW_MODES:
                cfg["ui"]["window_mode"] = val
                save_ai_cfg(cfg)
                return True
        return False

    def build_cards(self, canvas: Canvas, force_expanded: bool = False) -> list:
        cfg = load_ai_cfg()
        ic = get_bar_icon_glyph(cfg)
        st = read_runtime_status()
        active_pid = str(cfg["provider"]["active"] or "")
        prov = get_provider_optional(active_pid)
        has_key = is_provider_ready(cfg, prov)
        lanes = get_tmux_broker().list_lanes()

        badge = (
            StateBadge(True, t("cc_ai.state_ready"), on_tone="ok")
            if has_key
            else Badge(t("cc_ai.state_no_key"), style="warn")
        )
        box = Box(t("cc_ai.title"), icon=ic, actions=[badge], highlighted=False)
        box.add_row(" ")
        p_cfg = get_provider_cfg(cfg, active_pid)
        tlvl = str(p_cfg.get("thinking_level") or "medium")
        def_m = get_effective_model_prefs(cfg, active_pid).get("default_model") or ""
        model_disp = short_model_name(def_m, cfg, provider_id=active_pid)
        if prov and prov.has_cap("thinking"):
            model_disp = f"{model_disp} · {t(f'cc_ai.think_{tlvl}')}"
        box.add_kv(
            t("cc_ai.kv_default_model"),
            Txt(model_disp, role="focus_val"),
            key_width=14,
        )
        box.add_kv(
            t("cc_ai.kv_local_access"),
            Txt(t(f"cc_ai.perm_{cfg['permissions']['local']}"), role="focus_val"),
            key_width=14,
        )
        box.add_kv(
            t("cc_ai.chat_tmux"),
            Txt(f"{len(lanes)} · {int(st.get('lanes_busy') or 0)} {t('cc_ai.lane_busy').lower()}", role="focus_val"),
            key_width=14,
        )
        acts = " ".join([
            ActionBtn(f"\uf086 {t('cc_ai.btn_open_chat')}", "ai:open_chat", tone="apply"),
            ActionBtn(f"\uf120 {t('cc_ai.btn_toggle_tmux')}", "ai:toggle_tmux", tone="neutral"),
            ActionBtn(f"\uf013 {t('cc_ai.chat_settings')}", "ai:open_cc", tone="neutral"),
        ])
        box.add_kv(t("cc_ai.col_actions"), acts, key_width=14)
        box.add_row(" ")
        sync_boxes_width([box], canvas, canvas.inner_cols)
        return [box]

    def on_link(self, uri: str) -> None:
        nc_ai = find_bin("nc-ai")
        nc_ctl = find_bin("nc-ctl")
        if uri == "ai:open_chat" and nc_ai:
            probe.spawn_bg([nc_ai, "open"])
            if self.shell:
                self.shell.hide()
        elif uri == "ai:toggle_tmux" and nc_ai:
            probe.spawn_bg([nc_ai, "tmux"])
        elif uri == "ai:open_cc" and nc_ctl:
            probe.spawn_bg([nc_ctl, "settings", "windows", "ai"])

    def on_bar_action(self, action: str, args: list | None = None) -> None:
        nc_ai = find_bin("nc-ai")
        if not nc_ai:
            return
        act = str(action or "toggle").strip()
        probe.spawn_bg([nc_ai, act, *(args or [])])
