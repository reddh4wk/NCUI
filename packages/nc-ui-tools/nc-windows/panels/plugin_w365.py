#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""NC-UI Waybar/Bar Plugin & Popup — Windows 365 (`panels/plugin_w365.py`)."""

from __future__ import annotations

from typing import Any

from core.i18n import t
from core.state import STATE
from panels.base import BasePanel
from panels.cc_engine_windows import (
    CODEC_MODES,
    GLOW_STYLES,
    SCALE_MODES,
    TEAMS_MODES,
    TEAMS_PLUGIN_SO,
    WEBKIT_DIR,
    WINDOW_PRESETS,
    apply_w365_action,
    detect_tty_state,
    find_active_pids,
    get_niri_outputs,
    load_cfg,
    make_topology_map,
    read_session_info,
    resolve_topo,
    save_cfg,
    set_primary_slice,
    slice_widths,
    toggle_output_enabled,
)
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
from ui.widgets import AsciiCard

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

        cfg = load_cfg()
        sess = read_session_info()
        pids = find_active_pids()
        tty_st = detect_tty_state(cfg)
        connected = bool(pids or tty_st["active_tty"])
        outputs_data = get_niri_outputs()
        topo = resolve_topo(cfg, outputs_data)

        sel_id = str(STATE.get("windows", "selected_slice", "") or "")
        if sel_id not in topo["slices"]:
            sel_id = topo["primary"] if topo["primary"] in topo["slices"] else next(iter(topo["slices"]), "")
            STATE.set("windows", "selected_slice", sel_id)

        if tty_st["active_tty"]:
            st_badge = StateBadge(True, t("cc_w365.state_tty_live", n=tty_st["active_tty"]), on_tone="ok")
        elif connected:
            st_badge = StateBadge(True, t("cc_w365.state_connected"), on_tone="ok")
        elif sess["has_token"]:
            st_badge = StateBadge(True, t("cc_w365.state_ready"), on_tone="ok")
        else:
            st_badge = Badge(t("cc_w365.state_login"), style="warn")

        exp_ic = "\uf066" if is_exp else "\uf065"
        sess_box = Box(
            t("cc_w365.title"),
            icon=self.icon,
            actions=[
                st_badge,
                ActionBtn("\uf013", "w365:open_cc", tone="neutral"),
                ActionBtn(exp_ic, "w365:toggle_expand", tone="neutral"),
            ],
            highlighted=False,
        )
        sess_box.add_row(" ")
        if sess["upn"]:
            host_s = f" · {sess['host']}" if sess["host"] else ""
            acc_val = Txt(canvas.truncate_plain(f"{sess['upn']}{host_s}", max(32, cols - 20)), role="focus_val")
        else:
            acc_val = Txt(t("cc_w365.not_signed"), role="schema")
        sess_box.add_kv(t("cc_w365.kv_account"), acc_val, key_width=13)

        if cfg["layout_mode"] == "map" and topo["virt_count"] > 0:
            desk_txt = t(
                "cc_w365.map_summary",
                n=topo["virt_count"],
                p=topo["phys_count"],
                w=topo["span_w"],
                h=topo["span_h"],
                prim=topo["primary_label"],
            )
            if cfg["tty_enabled"] and tty_st["effective_tty"]:
                desk_txt = f"{desk_txt} · TTY{tty_st['effective_tty']}"
        else:
            desk_txt = t("cc_w365.tiled_summary", size=cfg["window_size"])
        sess_box.add_kv(t("cc_w365.kv_desktop"), Txt(desk_txt, role="focus_val"), key_width=13)

        tmode = cfg["teams_mode"]
        if not TEAMS_PLUGIN_SO.is_file():
            t_badge = Badge(t("cc_w365.teams_missing"), style="warn")
        elif tmode == "off":
            t_badge = StateBadge(False, "", t("cc_w365.teams_off"))
        elif tmode == "av":
            t_badge = StateBadge(True, t("cc_w365.teams_av"), on_tone="ok")
        else:
            t_badge = StateBadge(True, t("cc_w365.teams_audio"), on_tone="ok")
        sess_box.add_kv(t("cc_w365.kv_teams"), t_badge, key_width=13)

        acts = []
        if connected:
            if tty_st["active_tty"]:
                acts.append(ActionBtn(f"\uf07e {t('cc_w365.btn_switch_tty', n=tty_st['active_tty'])}", "w365:switch_tty", tone="apply"))
            acts.append(ActionBtn(f"\uf021 {t('cc_w365.btn_reconnect')}", "w365:reconnect", tone="neutral"))
            acts.append(ActionBtn(f"\uf011 {t('cc_w365.btn_disconnect')}", "w365:disconnect", tone="danger_soft"))
        else:
            acts.append(ActionBtn(f"\uf04b {t('cc_w365.btn_connect')}", "w365:connect", tone="apply"))
        acts.append(ActionBtn(f"\uf086 {t('cc_w365.btn_teams')}", "w365:teams", tone="neutral"))
        if sess["has_token"] or WEBKIT_DIR.exists():
            acts.append(ActionBtn(t("cc_w365.btn_logout"), "w365:logout", tone="danger_soft"))
        sess_box.add_kv(t("cc_w365.kv_actions"), " ".join(acts), key_width=13)
        sess_box.add_row(" ")

        mode_pills = (
            f"{SelectPill(t('cc_w365.mode_map'), 'w365:mode:map', selected=(cfg['layout_mode'] == 'map'))} "
            f"{SelectPill(t('cc_w365.mode_tiled'), 'w365:mode:tiled', selected=(cfg['layout_mode'] == 'tiled'))}"
        )
        topo_card: Any = None
        foot_box: Box | None = None
        map_header: Box | None = None

        if cfg["layout_mode"] == "map" and outputs_data:
            map_header = Box(t("cc_w365.box_topo"), icon="\uf108", highlighted=False)
            map_header.add_row(" ")
            map_header.add_kv(t("cc_w365.kv_mode"), mode_pills, key_width=13)
            map_header.add_row(" ")
            map_header.open_bottom = True

            foot_box = Box("", highlighted=False)
            foot_box.open_top = True
            foot_box.add_row(" ")

            ordered_sids: list[str] = []
            for o in topo["outputs"]:
                if not o["enabled"]:
                    ordered_sids.append(f"{o['name']}:0")
                else:
                    ordered_sids.extend(f"{o['name']}:{si}" for si in range(o["split"]))
            target_pills = " ".join(
                SelectPill(topo["slices"][sid]["label"], f"w365:sel:{sid}", selected=(sid == sel_id))
                for sid in ordered_sids
                if sid in topo["slices"]
            )
            foot_box.add_kv(t("cc_w365.kv_target"), target_pills, key_width=11)

            sel_sl = topo["slices"].get(sel_id)
            if sel_sl is not None:
                sel_out = sel_sl["output"]
                sel_en = bool(sel_sl["enabled"])
                out_obj = next((o for o in topo["outputs"] if o["name"] == sel_out), None)

                en_pills = (
                    f"{SelectPill(t('cc_w365.out_on'), f'w365:out_en:{sel_out}:1', selected=sel_en)} "
                    f"{SelectPill(t('cc_w365.out_off'), f'w365:out_en:{sel_out}:0', selected=not sel_en)}"
                )
                foot_box.add_kv(t("cc_w365.kv_status"), en_pills, key_width=11)

                if sel_en and out_obj and out_obj["w"] >= 2560:
                    w2 = slice_widths(out_obj["w"], 2)
                    sp_pills = [
                        SelectPill(f"1x {out_obj['w']}", f"w365:split:{sel_out}:1", selected=(out_obj["split"] == 1)),
                        SelectPill(f"2x {w2[0]}+{w2[1]}", f"w365:split:{sel_out}:2", selected=(out_obj["split"] == 2)),
                    ]
                    if out_obj["w"] >= 3840:
                        w3 = slice_widths(out_obj["w"], 3)
                        sp_pills.append(
                            SelectPill(f"3x {w3[0]}+{w3[1]}+{w3[2]}", f"w365:split:{sel_out}:3", selected=(out_obj["split"] == 3))
                        )
                    foot_box.add_kv(t("cc_w365.kv_split"), " ".join(sp_pills), key_width=11)

                if sel_en:
                    if sel_sl["primary"]:
                        prim_ctrl = StateBadge(True, t("cc_w365.primary_badge_lbl"), on_tone="ok")
                    else:
                        prim_ctrl = ActionBtn(f"★ {t('cc_w365.btn_make_primary')}", f"w365:primary:{sel_sl['id']}", tone="apply")
                    foot_box.add_kv(t("cc_w365.kv_primary"), prim_ctrl, key_width=11)

            foot_box.add_row(" ")
        else:
            t_box = Box(t("cc_w365.box_topo"), icon="\uf108", highlighted=False)
            t_box.add_row(" ")
            t_box.add_kv(t("cc_w365.kv_mode"), mode_pills, key_width=13)
            if cfg["layout_mode"] == "tiled":
                win_pills = " ".join(
                    SelectPill(ws, f"w365:winsize:{ws}", selected=(cfg["window_size"] == ws))
                    for ws in WINDOW_PRESETS
                )
                t_box.add_kv(t("cc_w365.kv_window"), win_pills, key_width=13)
                t_box.add_row(f"  {Txt(t('cc_w365.tiled_hint'), role='inactive')}")
            else:
                t_box.add_row(f"  {Txt(t('cc_w365.no_outputs'), role='inactive')}")
            t_box.add_row(" ")
            topo_card = t_box

        stream_box = Box(t("cc_w365.box_stream"), icon="\uf1de", highlighted=False)
        stream_box.add_row(" ")
        tm_pills = " ".join(
            SelectPill(t(f"cc_w365.teams_opt_{m}"), f"w365:teams_mode:{m}", selected=(cfg["teams_mode"] == m))
            for m in TEAMS_MODES
        )
        stream_box.add_kv(t("cc_w365.kv_teams"), tm_pills, key_width=13)
        cd_pills = " ".join(
            SelectPill(t(f"cc_w365.codec_{c}"), f"w365:codec:{c}", selected=(cfg["codec"] == c))
            for c in CODEC_MODES
        )
        stream_box.add_kv(t("cc_w365.kv_codec"), cd_pills, key_width=13)
        sc_pills = " ".join(
            SelectPill(f"{sc}%", f"w365:scale:{sc}", selected=(int(cfg["scale"]) == sc))
            for sc in SCALE_MODES
        )
        stream_box.add_kv(t("cc_w365.kv_scale"), sc_pills, key_width=13)

        def _render_devices(b: Box) -> None:
            mic_pills = (
                f"{SelectPill(t('cc_w365.toggle_on'), 'w365:mic:1', selected=bool(cfg['mic']))} "
                f"{SelectPill(t('cc_w365.toggle_off'), 'w365:mic:0', selected=not bool(cfg['mic']))}"
            )
            b.add_kv(t("cc_w365.kv_mic"), mic_pills, key_width=13)
            sh_pills = (
                f"{SelectPill(t('cc_w365.share_on'), 'w365:share:1', selected=bool(cfg['share_downloads']))} "
                f"{SelectPill(t('cc_w365.share_off'), 'w365:share:0', selected=not bool(cfg['share_downloads']))}"
            )
            b.add_kv(t("cc_w365.kv_share"), sh_pills, key_width=13)
            b.add_row(f"  {Txt(canvas.truncate_plain(t('cc_w365.gpo_note'), max(44, cols - 6)), role='inactive')}")

        stream_box.add_collapsible(
            self,
            "show_devices",
            Txt(t("cc_w365.sec_devices"), role="focus"),
            _render_devices,
            label_is_markup=True,
            summary=t("cc_w365.devices_summary"),
        )
        stream_box.add_row(" ")

        if map_header is not None and foot_box is not None:
            shared_cols = sync_boxes_width([sess_box, map_header, foot_box, stream_box], canvas, cols)
            map_h = 236 if is_exp else 212
            self._map_widget = make_topology_map(
                outputs_data,
                topo,
                sel_id,
                on_select=lambda sid: (STATE.set("windows", "selected_slice", sid), self.request_throttled_refresh()),
                on_primary=lambda sid: (set_primary_slice(sid, notify=self._toast), self.request_throttled_refresh()),
                on_toggle_enabled=lambda nm: (toggle_output_enabled(nm, notify=self._toast), self.request_throttled_refresh()),
                map_width=int(round(shared_cols * canvas.char_w)),
                inset_x=max(10, int(round(canvas.char_w * 1.6))),
                padding=max(8, int(round(canvas.char_w * 1.2))),
                fixed_height=map_h,
                font_px=max(9.0, float(canvas.char_w) * 1.28),
            )
            topo_card = AsciiCard(map_header, canvas, embedded_widget=self._map_widget, footer_box_model=foot_box)
        else:
            self._map_widget = None
            sync_boxes_width([sess_box, topo_card, stream_box], canvas, cols)

        return [sess_box, topo_card, stream_box]

    def on_link(self, uri: str) -> bool:
        if not uri.startswith("w365:"):
            return False
        act = uri[len("w365:"):]
        if act == "toggle_expand":
            self.is_expanded = not self.is_expanded
            if self.shell and hasattr(self.shell, "apply_layout_mode"):
                self.shell.apply_layout_mode(expand=self.is_expanded)
            elif self.shell:
                self.shell.refresh_view()
            return True

        handled = apply_w365_action(act, cc_panel=None, notify_cb=self._toast)
        if handled:
            self.request_throttled_refresh()
        return handled
