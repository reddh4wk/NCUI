#!/usr/bin/env python3
"""NC-UI Bootloader Compatibility Pack — GRUB2 + BLS Studio (`nc-boot-grub`)."""

from __future__ import annotations

import glob
import json
import os
import re
import shlex

import cairo
import gi

gi.require_version("Pango", "1.0")
from gi.repository import Pango  # noqa: E402

from core import probe
from core.bootloaders.base import BootloaderBackend, open_boot_config_in_editor, run_boot_helper_async
from core.config import THEME
from core.i18n import t
from core.state import STATE
from panels.boot_preview import BootDisplayBezelBase, hex_to_rgb, load_cached_pixbuf, parse_res_aspect
from ui.canvas import Canvas
from ui.kit import ActionBtn, Badge, Box, InlineField, InspectorCell, SelectPill, Txt, rounded_rect_path, set_feedback, start_inline_input
from ui.widgets import AsciiCard

GRUB_COLOR_MAP: dict[str, str] = {
    "black": "#080a0f",
    "blue": "#3b82f6",
    "green": "#22c55e",
    "cyan": "#06b6d4",
    "red": "#ef4444",
    "magenta": "#ec4899",
    "brown": "#a16207",
    "light-gray": "#cbd5e1",
    "dark-gray": "#64748b",
    "light-blue": "#60a5fa",
    "light-green": "#00ff73",
    "light-cyan": "#00f0ff",
    "light-red": "#ff3355",
    "light-magenta": "#f472b6",
    "yellow": "#ffd026",
    "white": "#f8fafc",
}

GRUB_PRESETS: dict[str, dict[str, str]] = {
    "cyber": {"normal": "light-cyan/black", "highlight": "black/light-cyan"},
    "fallout": {"normal": "light-green/black", "highlight": "black/light-green"},
    "amber": {"normal": "yellow/black", "highlight": "black/yellow"},
    "classic": {"normal": "light-gray/black", "highlight": "black/light-gray"},
}


def _grub_pair_to_rgb(pair_str: str, def_fg: str = "#cbd5e1", def_bg: str = "#080a0f"):
    parts = [p.strip().lower() for p in str(pair_str or "").split("/", 1)]
    fg_hx = GRUB_COLOR_MAP.get(parts[0] if parts else "", def_fg)
    bg_hx = GRUB_COLOR_MAP.get(parts[1] if len(parts) > 1 else "", def_bg)
    return hex_to_rgb(fg_hx), hex_to_rgb(bg_hx)


def _find_grub_cfg() -> str:
    if os.path.isfile("/boot/grub2/grub.cfg") or os.path.isdir("/boot/grub2"):
        return "/boot/grub2/grub.cfg"
    return "/boot/grub/grub.cfg"


def parse_default_grub(raw: str) -> dict[str, str]:
    kv: dict[str, str] = {
        "GRUB_DEFAULT": "0",
        "GRUB_TIMEOUT": "5",
        "GRUB_TIMEOUT_STYLE": "menu",
        "GRUB_CMDLINE_LINUX_DEFAULT": "",
        "GRUB_GFXMODE": "auto",
        "GRUB_BACKGROUND": "",
        "GRUB_THEME": "",
        "GRUB_DISABLE_OS_PROBER": "false",
        "GRUB_SAVEDEFAULT": "false",
        "GRUB_COLOR_NORMAL": "light-gray/black",
        "GRUB_COLOR_HIGHLIGHT": "black/light-gray",
    }
    for ln in (raw or "").splitlines():
        s = ln.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        key = k.strip()
        val = v.strip()
        if len(val) >= 2 and ((val[0] == '"' and val[-1] == '"') or (val[0] == "'" and val[-1] == "'")):
            val = val[1:-1]
        if re.fullmatch(r"[A-Z][A-Z0-9_]*", key):
            kv[key] = val
    return kv


def render_default_grub(raw_orig: str, updates: dict[str, str]) -> str:
    """Update `/etc/default/grub` while preserving comments and untouched variables verbatim."""
    orig_kv = parse_default_grub(raw_orig) if raw_orig else {}
    written: set[str] = set()
    out_lines: list[str] = []
    for ln in (raw_orig or "").splitlines():
        s = ln.strip()
        if s and not s.startswith("#") and "=" in s:
            key, orig_rhs = s.split("=", 1)
            key = key.strip()
            orig_val = orig_rhs.strip()
            if len(orig_val) >= 2 and ((orig_val[0] == '"' and orig_val[-1] == '"') or (orig_val[0] == "'" and orig_val[-1] == "'")):
                orig_val = orig_val[1:-1]
            if key in updates:
                val = str(updates[key] or "")
                # Keep untouched non-comment lines verbatim (critical for Debian GRUB_DISTRIBUTOR backticks)
                if key in orig_kv and orig_val == val:
                    out_lines.append(ln)
                else:
                    out_lines.append(f'{key}="{val}"')
                written.add(key)
                continue
        out_lines.append(ln)
    if not any("NC-UI" in ln for ln in out_lines[:3]):
        out_lines.insert(0, "# Managed by NC-UI Bootloader Studio")
    for k, v in updates.items():
        if k in written:
            continue
        if v == "" and k in ("GRUB_BACKGROUND", "GRUB_THEME"):
            continue
        out_lines.append(f'{k}="{v}"')
    return "\n".join(out_lines) + "\n"


def _discover_grub_themes() -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for base in ("/boot/grub/themes", "/boot/grub2/themes", "/usr/share/grub/themes"):
        for tf in sorted(glob.glob(os.path.join(base, "*", "theme.txt"))):
            tname = os.path.basename(os.path.dirname(tf))
            if tf not in seen:
                seen.add(tf)
                out.append((tname, tf))
    return out


def _read_grubenv(grub_dir: str) -> tuple[str, str]:
    saved_ent, next_ent = "", ""
    raw = ""
    for cmd in ("grub2-editenv", "grub-editenv"):
        if probe.has_bin(cmd):
            ok, out = probe.run_cmd([cmd, "list"], timeout=1.5)
            if ok and out:
                raw = out
                break
    if not raw:
        env_p = os.path.join(grub_dir, "grubenv")
        if os.path.isfile(env_p):
            try:
                raw = open(env_p, "r", encoding="utf-8", errors="ignore").read()
            except OSError:
                pass
    for ln in raw.splitlines():
        if ln.startswith("saved_entry="):
            saved_ent = ln.split("=", 1)[1].strip()
        elif ln.startswith("next_entry="):
            next_ent = ln.split("=", 1)[1].strip()
    return saved_ent, next_ent


def _parse_bls_entries() -> list[dict]:
    entries: list[dict] = []
    for p in sorted(glob.glob("/boot/loader/entries/*.conf"), reverse=True):
        eid = os.path.basename(p)[:-5]
        meta = {"id": eid, "title": eid, "version": "-", "target": "-", "options": "", "source": "BLS"}
        try:
            with open(p, "r", encoding="utf-8", errors="ignore") as f:
                for ln in f:
                    s = ln.strip()
                    if not s or s.startswith("#"):
                        continue
                    parts = s.split(None, 1)
                    if len(parts) != 2:
                        continue
                    k, v = parts[0].lower(), parts[1].strip()
                    if k == "title":
                        meta["title"] = v
                    elif k == "version":
                        meta["version"] = v
                    elif k in ("linux", "efi"):
                        meta["target"] = v
                    elif k == "options":
                        meta["options"] = v
        except OSError:
            pass
        entries.append(meta)
    return entries


def _parse_grub_cfg_entries(grub_cfg: str) -> list[dict]:
    entries: list[dict] = []
    if not (grub_cfg and os.path.isfile(grub_cfg)):
        return entries
    submenu_prefix = ""
    depth = 0
    try:
        with open(grub_cfg, "r", encoding="utf-8", errors="ignore") as f:
            for ln in f:
                s = ln.strip()
                m_sub = re.match(r"""^submenu\s+(['"])(.+?)\1""", s)
                if m_sub:
                    submenu_prefix = m_sub.group(2)
                    depth += s.count("{") - s.count("}")
                    continue
                m_ent = re.match(r"""^menuentry\s+(['"])(.+?)\1""", s)
                if m_ent:
                    ttl = m_ent.group(2)
                    full_id = f"{submenu_prefix}>{ttl}" if (submenu_prefix and depth > 0) else str(len(entries))
                    entries.append({
                        "id": full_id,
                        "title": ttl,
                        "version": "submenu" if (submenu_prefix and depth > 0) else "grub.cfg",
                        "target": os.path.basename(grub_cfg),
                        "options": "",
                        "source": "grub.cfg",
                    })
                    if len(entries) >= 24:
                        break
                if submenu_prefix:
                    depth += s.count("{") - s.count("}")
                    if depth <= 0:
                        submenu_prefix = ""
                        depth = 0
    except OSError:
        pass
    return entries


def _parse_custom_entries() -> list[dict]:
    cust_p = "/etc/grub.d/42_ncui_custom"
    out: list[dict] = []
    if not os.path.isfile(cust_p):
        return out
    try:
        txt = open(cust_p, "r", encoding="utf-8", errors="ignore").read()
    except OSError:
        return out
    for m in re.finditer(r"""menuentry\s+"([^"]+)"\s*\{\s*([\s\S]*?)\s*\}""", txt):
        title = m.group(1).strip()
        body = m.group(2).strip()
        chain_m = re.search(r"chainloader\s+([^\n]+)", body)
        target = chain_m.group(1).strip() if chain_m else body.splitlines()[0] if body else "-"
        out.append({"title": title, "target": target, "body": body})
    return out


def render_custom_grub_script(entries: list[dict]) -> str:
    if not entries:
        return ""
    lines = ["#!/bin/sh", "# Managed by NC-UI Bootloader Studio", "exec tail -n +4 $0"]
    for ent in entries:
        title = str(ent.get("title") or "").replace('"', "")
        target = str(ent.get("target") or "").strip()
        if not title or not target:
            continue
        lines.append(f'menuentry "{title}" {{')
        lines.append("    insmod part_gpt")
        lines.append("    insmod fat")
        lines.append("    search --no-floppy --file --set=root " + target)
        lines.append("    chainloader " + target)
        lines.append("}")
    return "\n".join(lines) + "\n"


def load_grub_studio_data() -> dict:
    def_path = "/etc/default/grub"
    grub_cfg = _find_grub_cfg()
    raw_def = ""
    readable = False
    if os.path.isfile(def_path):
        try:
            raw_def = open(def_path, "r", encoding="utf-8", errors="ignore").read()
            readable = True
        except OSError:
            pass
    live_kv = parse_default_grub(raw_def)
    draft = STATE.get("telemetry", "grub_draft", None)
    is_dirty = isinstance(draft, dict)
    kv = dict(draft) if is_dirty else live_kv

    bls_entries = _parse_bls_entries()
    cfg_entries = _parse_grub_cfg_entries(grub_cfg)
    custom_entries = _parse_custom_entries()

    # Combine entries clearly: custom entries also appear in grub.cfg after mkconfig, plus BLS if present.
    entries = bls_entries + [e for e in cfg_entries if not bls_entries or e["source"] == "grub.cfg"]
    if not entries and custom_entries:
        entries = [
            {"id": str(i), "title": ce["title"], "version": "custom", "target": ce["target"], "options": "", "source": "Custom"}
            for i, ce in enumerate(custom_entries)
        ]

    saved_ent, next_ent = _read_grubenv(os.path.dirname(grub_cfg))
    wp_prev = str(STATE.get("telemetry", "grub_wp_preview_path", "") or "")
    bg_path = str(kv.get("GRUB_BACKGROUND") or "")
    wp_file = wp_prev if (wp_prev and os.path.isfile(wp_prev)) else (bg_path if (bg_path and os.path.isfile(bg_path)) else ("/var/lib/ncui/grub-wallpaper.cache" if (bg_path and os.path.isfile("/var/lib/ncui/grub-wallpaper.cache")) else ""))

    sel_idx = int(STATE.get("telemetry", "grub_selected_id", 0) or 0)
    if entries and (sel_idx < 0 or sel_idx >= len(entries)):
        sel_idx = 0

    return {
        "def_path": def_path,
        "raw_def": raw_def,
        "grub_cfg": grub_cfg,
        "readable": readable,
        "is_dirty": is_dirty,
        "model": kv,
        "entries": entries,
        "custom_entries": custom_entries,
        "themes": _discover_grub_themes(),
        "saved_entry": saved_ent,
        "next_entry": next_ent,
        "wp_image_file": wp_file,
        "selected_id": sel_idx,
        "rescue_busy": str(STATE.get("system", "rescue_busy", "") or ""),
    }


def _stage_grub_draft(mutator) -> None:
    st = load_grub_studio_data()
    draft = dict(st["model"])
    mutator(draft)
    STATE.set("telemetry", "grub_draft", draft)


class GrubDisplayPreviewWidget(BootDisplayBezelBase):
    """Faithful interactive GNU GRUB2 boot menu preview rendered inside Display bezel."""

    click_prefix = "cc_boot:grub_sel:"

    def get_aspect_resolution(self) -> tuple[int, int]:
        return parse_res_aspect(self._studio["model"].get("GRUB_GFXMODE", ""))

    def get_hud_labels(self) -> tuple[str, str]:
        m = self._studio["model"]
        res_lbl = str(m.get("GRUB_GFXMODE") or "auto")
        to_v = str(m.get("GRUB_TIMEOUT") or "5")
        to_lbl = t("cc_system.boot_manual").upper() if to_v == "-1" else f"{to_v}s"
        return (
            t("cc_system.grub_hud_left", p0=res_lbl, p1=to_lbl, p2=str(m.get("GRUB_TIMEOUT_STYLE") or "menu")),
            t("cc_system.grub_hud_entries", p0=len(self._studio.get("entries") or [])),
        )

    def render_screen(self, cr: cairo.Context, sx: float, sy: float, sw: float, sh: float, res_w: int, res_h: int, pal: dict[str, str]) -> None:
        st = self._studio
        m = st["model"]
        fg_n, bg_n = _grub_pair_to_rgb(m.get("GRUB_COLOR_NORMAL", "light-gray/black"), "#cbd5e1", "#080a0f")
        fg_h, bg_h = _grub_pair_to_rgb(m.get("GRUB_COLOR_HIGHLIGHT", "black/light-gray"), "#080a0f", "#cbd5e1")

        cr.set_source_rgb(*bg_n)
        cr.rectangle(sx, sy, sw, sh)
        cr.fill()

        pb = load_cached_pixbuf(st.get("wp_image_file", ""))
        if pb is not None:
            self._paint_wallpaper(cr, pb, sx, sy, sw, sh, "stretched", res_w)

        base_pt = float((THEME.get("typography") or {}).get("font_size", 11) or 11)
        self._draw_text(
            cr,
            "GNU GRUB  version 2.12",
            sx + 10.0,
            sy + 8.0,
            fg_n,
            alpha=0.92,
            size_pt=base_pt * 0.86,
            bold=True,
            max_w=sw - 80.0,
            align=Pango.Alignment.CENTER,
        )

        bx = sx + 14.0
        by = sy + 28.0
        bw = max(60.0, sw - 28.0)
        bh = max(40.0, sh - 62.0)
        rounded_rect_path(cr, bx, by, bw, bh, 2.0)
        cr.set_source_rgba(bg_n[0], bg_n[1], bg_n[2], 0.58 if pb is not None else 0.90)
        cr.fill_preserve()
        cr.set_source_rgba(fg_n[0], fg_n[1], fg_n[2], 0.72)
        cr.set_line_width(1.0)
        cr.stroke()

        entries = st.get("entries") or []
        sel_idx = int(st.get("selected_id", 0))
        def_raw = str(m.get("GRUB_DEFAULT") or "0").strip()
        row_h = 18.0
        cur_y = by + 6.0
        for idx, ent in enumerate(entries):
            if cur_y + row_h > by + bh - 6.0:
                self._draw_text(cr, "...", bx + 10.0, cur_y - 2.0, fg_n, alpha=0.65, size_pt=base_pt * 0.82)
                break
            is_sel = idx == sel_idx
            is_hov = idx == self._hover_hit
            is_def = def_raw in (str(idx), str(ent.get("id")), str(ent.get("title")))
            lbl = ("*" if is_def else " ") + " " + str(ent.get("title") or ent.get("id") or "Entry")
            rx = bx + 5.0
            rw = bw - 10.0
            if is_sel:
                cr.set_source_rgba(bg_h[0], bg_h[1], bg_h[2], 0.96)
                cr.rectangle(rx, cur_y - 1.0, rw, row_h - 1.0)
                cr.fill()
                tc = fg_h
            elif is_hov:
                cr.set_source_rgba(fg_n[0], fg_n[1], fg_n[2], 0.16)
                cr.rectangle(rx, cur_y - 1.0, rw, row_h - 1.0)
                cr.fill()
                tc = fg_n
            else:
                tc = fg_n
            self._draw_text(cr, lbl, rx + 4.0, cur_y, tc, alpha=0.98, size_pt=base_pt * 0.84, bold=is_sel, max_w=rw - 8.0)
            self._hit_rects.append((rx, cur_y - 1.0, rw, row_h, idx))
            cur_y += row_h

        to_v = str(m.get("GRUB_TIMEOUT") or "5")
        hint = t("cc_system.grub_preview_hint", p0=(t("cc_system.boot_manual") if to_v == "-1" else f"{to_v}s"))
        self._draw_text(cr, hint, bx + 4.0, sy + sh - 24.0, fg_n, alpha=0.72, size_pt=base_pt * 0.76, max_w=bw)


class GrubBackend(BootloaderBackend):
    """GRUB2 + Fedora BLS backend (`nc-boot-grub`)."""

    kind = "grub"

    def build_cards(self, cc_panel, canvas: Canvas, bl_info: dict) -> list:
        st = load_grub_studio_data()
        m = st["model"]
        is_dirty = st["is_dirty"]
        cards = []

        acts_1 = []
        if st["rescue_busy"]:
            acts_1.append(Badge(t("cc_system.rescue_busy_badge", p0=st["rescue_busy"]), style="warn"))
        if is_dirty:
            acts_1.append(Badge(t("cc_system.boot_preview_badge"), style="warn"))
        acts_1.append(ActionBtn(t("cc_system.boot_reset_btn"), "cc_boot:grub_reset", tone="warn" if is_dirty else "muted"))
        acts_1.append(ActionBtn(t("cc_system.boot_apply_btn"), "cc_boot:grub_apply", tone="apply" if is_dirty else "muted"))

        box1 = Box(t("cc_system.boot_grub_title"), icon="\uf120", actions=acts_1, highlighted=False, open_bottom=True)

        cur_to = str(m.get("GRUB_TIMEOUT") or "5")
        to_pills = " ".join(
            SelectPill(lbl, f"cc_boot:grub_to:{val}", selected=(cur_to == val), dirty=(is_dirty and cur_to == val))
            for val, lbl in (("0", "0s"), ("3", "3s"), ("5", "5s"), ("10", "10s"), ("-1", t("cc_system.boot_manual")))
        )
        cur_st = str(m.get("GRUB_TIMEOUT_STYLE") or "menu")
        st_pills = " ".join(
            SelectPill(lbl, f"cc_boot:grub_style:{val}", selected=(cur_st == val))
            for val, lbl in (("menu", t("cc_system.grub_style_menu")), ("countdown", t("cc_system.grub_style_countdown")), ("hidden", t("cc_system.grub_style_hidden")))
        )
        box1.add_kv(t("cc_system.boot_timeout_flags"), f"{to_pills}  {st_pills}")

        rem_on = (str(m.get("GRUB_DEFAULT") or "").lower() == "saved")
        prober_on = (str(m.get("GRUB_DISABLE_OS_PROBER") or "false").lower() != "true")
        beh_pills = " ".join([
            SelectPill(t("cc_system.boot_remember_last"), "cc_boot:grub_toggle_saved", selected=rem_on),
            SelectPill(t("cc_system.grub_os_prober"), "cc_boot:grub_toggle_prober", selected=prober_on),
        ])
        cur_res = str(m.get("GRUB_GFXMODE") or "auto")
        res_pills = " ".join(
            SelectPill(lbl, f"cc_boot:grub_res:{val}", selected=(cur_res == val))
            for val, lbl in (("auto", t("cc_system.boot_res_auto")), ("1920x1080", "1920x1080"), ("2560x1440", "2560x1440"), ("3840x2160", "3840x2160"))
        )
        box1.add_kv(t("cc_system.boot_resolution"), f"{res_pills}  {beh_pills}")

        cmd_fld = InlineField(
            "grub_cmdline",
            "cc_boot:grub_cmdline_open",
            value=str(m.get("GRUB_CMDLINE_LINUX_DEFAULT") or ""),
            placeholder=t("cc_system.boot_ph_optional"),
            empty_label=t("cc_system.boot_ph_optional"),
            width=42,
        )
        box1.add_kv(
            t("cc_system.boot_fld_cmdline"),
            cmd_fld,
            right_markup=f"{Txt(st['def_path'], role='schema')} {ActionBtn(t('cc_system.open_in_editor'), 'cc_boot:open_editor', tone='neutral')}",
        )
        box1.add_row(" ")

        foot1 = Box("", highlighted=False, open_top=True)
        foot1.add_row(" ")
        inset_px = max(14.0, float(canvas.char_w) * 2.0)
        cards.append(AsciiCard(box1, canvas, embedded_widget=GrubDisplayPreviewWidget(st, cc_panel, inset_x=inset_px), footer_box_model=foot1))

        # Card 2: Background, Presets & Theme
        box2 = Box(t("cc_system.boot_palette_box"), icon="\uf53f", highlighted=False)
        cur_n = str(m.get("GRUB_COLOR_NORMAL") or "").strip().lower()
        pres_pills = " ".join(
            SelectPill(lbl, f"cc_boot:grub_preset:{pid}", selected=(cur_n == GRUB_PRESETS[pid]["normal"]))
            for pid, lbl in (
                ("cyber", t("cc_system.boot_preset_cyber")),
                ("fallout", "Fallout"),
                ("amber", "Amber CRT"),
                ("classic", t("cc_system.grub_preset_classic")),
            )
        )
        box2.add_kv(t("cc_system.boot_presets"), pres_pills)

        cur_wp = str(m.get("GRUB_BACKGROUND") or "")
        wp_disp = os.path.basename(cur_wp) if cur_wp else t("cc_system.boot_wp_none")
        box2.add_kv(
            t("cc_system.boot_wallpaper"),
            " ".join([
                Txt(wp_disp, role="val" if cur_wp else "inactive"),
                ActionBtn(t("cc_system.boot_wp_import"), "cc_boot:grub_wp_import", tone="neutral"),
                ActionBtn(t("cc_system.boot_wp_clear"), "cc_boot:grub_wp_clear", tone="danger_soft" if cur_wp else "muted"),
            ]),
        )

        cur_th = str(m.get("GRUB_THEME") or "")
        th_pills = [SelectPill(t("common.none"), "cc_boot:grub_theme_clear", selected=(not cur_th))]
        for idx, (tname, _tpath) in enumerate(st["themes"][:4]):
            th_pills.append(SelectPill(tname, f"cc_boot:grub_theme:{idx}", selected=(cur_th == _tpath)))
        box2.add_kv(t("cc_system.grub_theme_lbl"), " ".join(th_pills))
        cards.append(box2)

        # Card 3: Entries, One-Shot & Custom Chainload
        entries = st["entries"]
        box3 = Box(
            t("cc_system.boot_entries_box", p0=len(entries)),
            icon="\uf03a",
            actions=[ActionBtn(t("cc_system.boot_add_btn"), "cc_boot:grub_add_custom", tone="apply")],
            highlighted=False,
        )
        sel_idx = int(st["selected_id"])
        def_str = str(m.get("GRUB_DEFAULT") or "0").strip()
        next_str = str(st.get("next_entry") or "").strip()
        saved_str = str(st.get("saved_entry") or "").strip()

        rows = []
        for idx, ent in enumerate(entries):
            eid = str(ent.get("id") or idx)
            ttl = str(ent.get("title") or eid)
            is_sel = idx == sel_idx
            is_def = (def_str == eid or def_str == str(idx) or def_str == ttl or (def_str == "saved" and saved_str in (eid, str(idx), ttl)))
            is_next = bool(next_str and next_str in (eid, str(idx), ttl))
            cell = InspectorCell(canvas.truncate_plain(ttl, 30), f"cc_boot:grub_sel:{idx}", selected=is_sel)
            src_txt = f"{ent.get('source', '-')} · {ent.get('version', '-')}"
            acts = [
                SelectPill(t("cc_system.boot_default_lbl"), f"cc_boot:grub_set_def:{idx}", selected=is_def),
                SelectPill(t("cc_system.boot_next_btn"), f"cc_boot:grub_reboot:{idx}", selected=is_next),
            ]
            rows.append([cell, Txt(canvas.truncate_plain(src_txt, 22), role="schema"), " ".join(acts)])
        if rows:
            box3.add_table(
                headers=[t("cc_system.boot_col_entry"), t("cc_system.boot_col_ver"), t("cc_system.col_actions")],
                widths=[30, 22, 24],
                rows=rows,
                aligns=["left", "left", "right"],
            )
        else:
            box3.add_row(f"  {Txt(t('cc_system.boot_no_entries'), role='inactive')}")

        if st["custom_entries"]:
            box3.add_section(t("cc_system.grub_custom_sec"))
            c_rows = [
                [
                    Txt(ce["title"], role="focus"),
                    Txt(canvas.truncate_plain(ce["target"], 32), role="val"),
                    ActionBtn("x", f"cc_boot:grub_del_custom:{ci}", tone="danger_soft", min_chars=1),
                ]
                for ci, ce in enumerate(st["custom_entries"])
            ]
            box3.add_table(
                headers=[t("cc_system.boot_col_entry"), t("cc_system.boot_col_target"), t("cc_system.col_actions")],
                widths=[28, 34, 8],
                rows=c_rows,
                aligns=["left", "left", "right"],
            )

        if 0 <= sel_idx < len(entries):
            se = entries[sel_idx]
            box3.add_section(t("cc_system.boot_entry_insp"))
            box3.add_kv(t("cc_system.boot_fld_title"), Txt(se.get("title") or "-", role="focus"), right_markup=Txt(se.get("source") or "-", role="schema"))
            box3.add_kv(t("cc_system.boot_fld_path"), Txt(se.get("target") or "-", role="val"))
            if se.get("options"):
                box3.add_kv(t("cc_system.boot_fld_cmdline"), Txt(canvas.truncate_plain(se["options"], 60), role="val"))

        cards.append(box3)
        return cards

    def handle_link(self, cc_panel, uri: str) -> bool:
        if not uri.startswith("cc_boot:grub"):
            return False
        sub = uri[len("cc_boot:"):]

        if sub == "grub_reset":
            STATE.set("telemetry", "grub_draft", None)
            STATE.set("telemetry", "grub_wp_preview_path", "")
            set_feedback("system", True, t("cc_system.limine_fb_reset"))
        elif sub == "grub_apply":
            draft = STATE.get("telemetry", "grub_draft", None)
            if not isinstance(draft, dict):
                set_feedback("system", True, t("cc_system.limine_fb_no_changes"))
            else:
                st = load_grub_studio_data()
                payload = render_default_grub(st["raw_def"], draft)

                def _on_apply(opened: bool, rc: int, out: str):
                    if opened:
                        return
                    if rc == 0:
                        STATE.set("telemetry", "grub_draft", None)
                        STATE.set("telemetry", "grub_wp_preview_path", "")
                        set_feedback("system", True, t("cc_system.grub_fb_applied"))
                    else:
                        set_feedback("system", False, t("cc_system.boot_fb_err", p0=(out.splitlines()[-1] if out else "error")[:140]))

                run_boot_helper_async(cc_panel, "GRUB", ["grub-apply-stdin"], stdin_data=payload, timeout=90.0, on_done=_on_apply)
        elif sub.startswith("grub_to:"):
            v = sub.split(":", 1)[1]
            if v in ("0", "3", "5", "10", "-1"):
                _stage_grub_draft(lambda d, val=v: d.__setitem__("GRUB_TIMEOUT", val))
        elif sub.startswith("grub_style:"):
            v = sub.split(":", 1)[1]
            if v in ("menu", "countdown", "hidden"):
                _stage_grub_draft(lambda d, val=v: d.__setitem__("GRUB_TIMEOUT_STYLE", val))
        elif sub == "grub_toggle_saved":
            def _tog_saved(d):
                is_sv = (str(d.get("GRUB_DEFAULT") or "").lower() == "saved")
                d["GRUB_DEFAULT"] = "0" if is_sv else "saved"
                d["GRUB_SAVEDEFAULT"] = "false" if is_sv else "true"
            _stage_grub_draft(_tog_saved)
        elif sub == "grub_toggle_prober":
            def _tog_p(d):
                dis = (str(d.get("GRUB_DISABLE_OS_PROBER") or "false").lower() == "true")
                d["GRUB_DISABLE_OS_PROBER"] = "false" if dis else "true"
            _stage_grub_draft(_tog_p)
        elif sub.startswith("grub_res:"):
            rval = sub.split(":", 1)[1]
            _stage_grub_draft(lambda d, val=rval: d.__setitem__("GRUB_GFXMODE", val))
        elif sub.startswith("grub_preset:"):
            pid = sub.split(":", 1)[1]
            pr = GRUB_PRESETS.get(pid)
            if pr:
                def _ap(d, p=pr):
                    d["GRUB_COLOR_NORMAL"] = p["normal"]
                    d["GRUB_COLOR_HIGHLIGHT"] = p["highlight"]
                _stage_grub_draft(_ap)
        elif sub == "grub_cmdline_open":
            st = load_grub_studio_data()
            start_inline_input(
                "grub_cmdline",
                shell=cc_panel.shell,
                trigger_uri=uri,
                initial_text=str(st["model"].get("GRUB_CMDLINE_LINUX_DEFAULT") or ""),
                max_len=240,
                strip_leading_hash=False,
                uppercase=False,
                validator=lambda s: ("$(" not in s and "`" not in s and '"' not in s),
                on_commit=lambda s: _stage_grub_draft(lambda d, v=s.strip(): d.__setitem__("GRUB_CMDLINE_LINUX_DEFAULT", v)),
            )
            return True
        elif sub == "grub_wp_import":
            cc_panel.request_prompt("cc_boot_grub_wp", t("cc_system.grub_prompt_wp_lbl"), "", title=t("cc_system.grub_prompt_wp_title"), completion="path_file", required=True)
            return True
        elif sub == "grub_wp_clear":
            STATE.set("telemetry", "grub_wp_preview_path", "")
            _stage_grub_draft(lambda d: d.__setitem__("GRUB_BACKGROUND", ""))
        elif sub == "grub_theme_clear":
            _stage_grub_draft(lambda d: d.__setitem__("GRUB_THEME", ""))
        elif sub.startswith("grub_theme:"):
            arg = sub.split(":", 1)[1]
            if arg.isdigit():
                ths = load_grub_studio_data()["themes"]
                idx = int(arg)
                if 0 <= idx < len(ths):
                    _stage_grub_draft(lambda d, tp=ths[idx][1]: d.__setitem__("GRUB_THEME", tp))
        elif sub.startswith("grub_sel:"):
            arg = sub.split(":", 1)[1]
            if arg.isdigit():
                STATE.set("telemetry", "grub_selected_id", int(arg))
        elif sub.startswith("grub_set_def:") or sub.startswith("grub_reboot:"):
            op, arg = sub.split(":", 1)
            if arg.isdigit():
                st = load_grub_studio_data()
                entries = st["entries"]
                idx = int(arg)
                if 0 <= idx < len(entries):
                    ent = entries[idx]
                    target = str(ent.get("title") if ent.get("source") == "BLS" else (ent.get("id") or idx))
                    subcmd = "grub-reboot-stdin" if op == "grub_reboot" else "grub-set-default-stdin"
                    fb_key = "cc_system.boot_fb_oneshot" if op == "grub_reboot" else "cc_system.boot_fb_default"

                    def _on_act(opened: bool, rc: int, out: str, lbl=target, k=fb_key):
                        if opened:
                            return
                        if rc == 0:
                            set_feedback("system", True, t(k, p0=lbl))
                        else:
                            set_feedback("system", False, t("cc_system.boot_fb_err", p0=(out.splitlines()[-1] if out else "error")[:140]))

                    run_boot_helper_async(cc_panel, "GRUB", [subcmd], stdin_data=f"{target}\n", timeout=15.0, on_done=_on_act)
                    return True
        elif sub == "grub_add_custom":
            cc_panel.request_prompt("cc_boot_grub_add_title", t("cc_system.boot_prompt_add_lbl"), "", title=t("cc_system.grub_prompt_add_title"), required=True)
            return True
        elif sub.startswith("grub_del_custom:"):
            arg = sub.split(":", 1)[1]
            if arg.isdigit():
                st = load_grub_studio_data()
                cust = list(st["custom_entries"])
                idx = int(arg)
                if 0 <= idx < len(cust):
                    cust.pop(idx)
                    payload = render_custom_grub_script(cust)

                    def _on_del(opened: bool, rc: int, out: str):
                        if opened:
                            return
                        if rc == 0:
                            set_feedback("system", True, t("cc_system.grub_fb_applied"))
                        else:
                            set_feedback("system", False, t("cc_system.boot_fb_err", p0=(out.splitlines()[-1] if out else "error")[:140]))

                    run_boot_helper_async(cc_panel, "GRUB", ["grub-custom-apply-stdin"], stdin_data=payload, timeout=90.0, on_done=_on_del)
                    return True
        else:
            return False

        if cc_panel and cc_panel.shell:
            cc_panel.shell.refresh_view()
        return True

    def handle_prompt(self, cc_panel, action_id: str, text: str) -> bool:
        if action_id == "cc_boot_grub_wp":
            wp_p = str(text or "").strip()
            if not wp_p or ".." in wp_p or not os.path.isfile(wp_p):
                set_feedback("system", False, t("cc_system.boot_fb_err", p0=wp_p or "missing file"))
                return True

            def _on_wp(opened: bool, rc: int, out: str, src_f=wp_p):
                if opened:
                    return
                if rc == 0 and "GRUB_WALLPAPER_OK|" in out:
                    parts = out.splitlines()[-1].split("|")
                    dst_p = parts[1] if len(parts) > 1 else ""
                    bname = parts[2] if len(parts) > 2 else os.path.basename(src_f)
                    if dst_p:
                        STATE.set("telemetry", "grub_wp_preview_path", src_f)
                        _stage_grub_draft(lambda d, val=dst_p: d.__setitem__("GRUB_BACKGROUND", val))
                    set_feedback("system", True, t("cc_system.limine_fb_wp_staged", p0=bname))
                else:
                    set_feedback("system", False, t("cc_system.boot_fb_err", p0=(out.splitlines()[-1] if out else "error")[:140]))

            run_boot_helper_async(cc_panel, "WALL", ["grub-wallpaper-stdin"], stdin_data=f"{wp_p}\n", timeout=25.0, on_done=_on_wp)
            return True

        if action_id == "cc_boot_grub_add_title":
            ttl = str(text or "").strip()
            if not ttl:
                return True
            cc_panel.request_prompt(
                f"cc_boot_grub_add_path|{ttl}",
                t("cc_system.grub_prompt_path_lbl", p0=ttl),
                "/EFI/Linux/nc-rescue.efi",
                title=t("cc_system.grub_prompt_add_title"),
                required=True,
            )
            return True

        if action_id.startswith("cc_boot_grub_add_path|"):
            ttl = action_id.split("|", 1)[1].strip()
            path_s = str(text or "").strip()
            if not ttl or not path_s or not path_s.startswith("/"):
                set_feedback("system", False, t("cc_system.boot_fb_err", p0="target must start with /"))
                return True
            st = load_grub_studio_data()
            cust = list(st["custom_entries"]) + [{"title": ttl, "target": path_s}]
            payload = render_custom_grub_script(cust)

            def _on_add(opened: bool, rc: int, out: str, lbl=ttl):
                if opened:
                    return
                if rc == 0:
                    set_feedback("system", True, t("cc_system.grub_fb_entry_added", p0=lbl))
                else:
                    set_feedback("system", False, t("cc_system.boot_fb_err", p0=(out.splitlines()[-1] if out else "error")[:140]))

            run_boot_helper_async(cc_panel, "GRUB", ["grub-custom-apply-stdin"], stdin_data=payload, timeout=90.0, on_done=_on_add)
            return True
        return False
