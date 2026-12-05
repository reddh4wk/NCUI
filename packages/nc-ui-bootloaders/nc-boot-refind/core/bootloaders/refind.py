#!/usr/bin/env python3
"""NC-UI Bootloader Compatibility Pack — rEFInd Studio (`nc-boot-refind`)."""

from __future__ import annotations

import glob
import json
import os
import re

import cairo
import gi

gi.require_version("Pango", "1.0")
from gi.repository import Pango  # noqa: E402

from core.bootloaders.base import BootloaderBackend, esp_candidates, open_boot_config_in_editor, run_boot_helper_async
from core.config import THEME
from core.i18n import t
from core.state import STATE
from panels.boot_preview import BootDisplayBezelBase, hex_to_rgb, load_cached_pixbuf, parse_res_aspect
from ui.canvas import Canvas
from ui.kit import ActionBtn, Badge, Box, CyclePill, InlineField, InspectorCell, SelectPill, Txt, rounded_rect_path, set_feedback, start_inline_input
from ui.widgets import AsciiCard

REFIND_PRESETS: dict[str, dict[str, str]] = {
    "cyber": {"backdrop": "#080a0f", "accent": "#00f0ff", "text": "#e2e8f0"},
    "fallout": {"backdrop": "#060c07", "accent": "#00ff73", "text": "#d4f7dc"},
    "light": {"backdrop": "#e5e7eb", "accent": "#2563eb", "text": "#1e293b"},
}


def find_refind_dir() -> str:
    for esp in esp_candidates():
        for rel in (os.path.join("EFI", "refind"), os.path.join("EFI", "BOOT")):
            cand = os.path.join(esp, rel)
            if os.path.isfile(os.path.join(cand, "refind.conf")):
                return cand
    return ""


def parse_refind_conf(raw: str) -> dict:
    model = {
        "timeout": "20",
        "default_selection": "",
        "resolution": "",
        "textonly": False,
        "use_graphics_for": "osx,linux",
        "scanfor": "internal,external,optical,manual",
        "banner": "",
        "banner_scale": "noscale",
        "theme_include": "",
        "preview_preset": "cyber",
        "stanzas": [],
        "extra_lines": [],
    }
    in_stanza = False
    cur: dict | None = None
    depth = 0
    for raw_ln in (raw or "").splitlines():
        s = raw_ln.strip()
        if not s or s.startswith("#"):
            continue
        if not in_stanza:
            m_ent = re.match(r"""^menuentry\s+"([^"]+)"\s*\{""", s)
            if m_ent:
                in_stanza = True
                depth = s.count("{") - s.count("}")
                cur = {
                    "title": m_ent.group(1),
                    "ostype": "Linux",
                    "loader": "",
                    "initrd": "",
                    "options": "",
                    "disabled": False,
                    "extra": [],
                }
                if depth <= 0:
                    model["stanzas"].append(cur)
                    cur = None
                    in_stanza = False
                continue

            parts = s.split(None, 1)
            key = parts[0].lower()
            val = parts[1].strip() if len(parts) > 1 else ""
            if key == "timeout":
                model["timeout"] = val
            elif key == "default_selection":
                model["default_selection"] = val.strip('"')
            elif key == "resolution":
                toks = val.split()
                model["resolution"] = f"{toks[0]}x{toks[1]}" if len(toks) >= 2 and toks[0].isdigit() and toks[1].isdigit() else val
            elif key == "textonly":
                model["textonly"] = val.lower() in ("true", "1", "yes", "")
            elif key == "use_graphics_for":
                model["use_graphics_for"] = val
            elif key == "scanfor":
                model["scanfor"] = val
            elif key == "banner":
                model["banner"] = val.strip('"')
            elif key == "banner_scale":
                model["banner_scale"] = val if val in ("noscale", "fillscreen") else "noscale"
            elif key == "include" and "themes/" in val:
                model["theme_include"] = val
            else:
                model["extra_lines"].append(s)
        else:
            depth += s.count("{") - s.count("}")
            if s == "}" or depth <= 0:
                if cur is not None:
                    model["stanzas"].append(cur)
                cur = None
                in_stanza = False
                continue
            if cur is None:
                continue
            parts = s.split(None, 1)
            k = parts[0].lower()
            v = parts[1].strip() if len(parts) > 1 else ""
            if k == "loader":
                cur["loader"] = v
            elif k == "initrd":
                cur["initrd"] = v
            elif k == "options":
                cur["options"] = v.strip('"')
            elif k == "ostype":
                cur["ostype"] = v
            elif k == "disabled":
                cur["disabled"] = True
            else:
                cur["extra"].append(s)
    return model


def render_refind_conf(model: dict) -> str:
    lines = ["# Managed by NC-UI Bootloader Studio", ""]
    lines.append(f"timeout {model.get('timeout', '20')}")
    if str(model.get("default_selection") or "").strip():
        ds = str(model["default_selection"]).strip()
        lines.append(f'default_selection "{ds}"' if " " in ds else f"default_selection {ds}")
    res = str(model.get("resolution") or "").strip()
    if "x" in res:
        rw, rh = res.lower().split("x", 1)
        if rw.isdigit() and rh.isdigit():
            lines.append(f"resolution {rw} {rh}")
    if model.get("textonly"):
        lines.append("textonly true")
    if str(model.get("use_graphics_for") or "").strip():
        lines.append(f"use_graphics_for {model['use_graphics_for']}")
    if str(model.get("scanfor") or "").strip():
        lines.append(f"scanfor {model['scanfor']}")
    if str(model.get("banner") or "").strip():
        lines.append(f"banner {model['banner']}")
        lines.append(f"banner_scale {model.get('banner_scale', 'noscale')}")
    for ex in model.get("extra_lines") or []:
        lines.append(ex)
    if str(model.get("theme_include") or "").strip():
        lines.append(f"include {model['theme_include']}")
    lines.append("")

    for stz in model.get("stanzas") or []:
        ttl = str(stz.get("title") or "Linux").replace('"', "")
        lines.append(f'menuentry "{ttl}" {{')
        if stz.get("ostype"):
            lines.append(f"    ostype {stz['ostype']}")
        if stz.get("loader"):
            lines.append(f"    loader {stz['loader']}")
        if stz.get("initrd"):
            lines.append(f"    initrd {stz['initrd']}")
        if stz.get("options"):
            opt_clean = str(stz["options"]).replace('"', "")
            lines.append(f'    options "{opt_clean}"')
        for ex in stz.get("extra") or []:
            lines.append(f"    {ex}")
        if stz.get("disabled"):
            lines.append("    disabled")
        lines.append("}")
        lines.append("")
    return "\n".join(lines)


def _discover_refind_themes(rdir: str) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    if not rdir:
        return out
    for tf in sorted(glob.glob(os.path.join(rdir, "themes", "*", "theme.conf"))):
        tname = os.path.basename(os.path.dirname(tf))
        out.append((tname, f"themes/{tname}/theme.conf"))
    return out


def load_refind_studio_data() -> dict:
    rdir = find_refind_dir()
    conf_path = os.path.join(rdir, "refind.conf") if rdir else ""
    raw = ""
    readable = False
    cached = False
    if conf_path and os.path.isfile(conf_path):
        try:
            raw = open(conf_path, "r", encoding="utf-8", errors="ignore").read()
            readable = True
        except OSError:
            pass
    if not raw and os.path.isfile("/var/lib/ncui/refind.conf.cache"):
        try:
            raw = open("/var/lib/ncui/refind.conf.cache", "r", encoding="utf-8", errors="ignore").read()
            cached = True
        except OSError:
            pass

    live = parse_refind_conf(raw)
    draft = STATE.get("telemetry", "refind_draft", None)
    is_dirty = isinstance(draft, dict)
    model = json.loads(json.dumps(draft)) if is_dirty else live

    wp_prev = str(STATE.get("telemetry", "refind_wp_preview_path", "") or "")
    banner_v = str(model.get("banner") or "")
    wp_file = ""
    if banner_v:
        if wp_prev and os.path.isfile(wp_prev):
            wp_file = wp_prev
        elif rdir and os.path.isfile(os.path.join(rdir, banner_v)):
            wp_file = os.path.join(rdir, banner_v)
        elif os.path.isfile("/var/lib/ncui/refind-wallpaper.cache"):
            wp_file = "/var/lib/ncui/refind-wallpaper.cache"

    sel_idx = int(STATE.get("telemetry", "refind_selected_id", 0) or 0)
    stz_n = len(model["stanzas"])
    if stz_n and (sel_idx < 0 or sel_idx >= stz_n):
        sel_idx = 0

    return {
        "rdir": rdir,
        "conf_path": conf_path or "/boot/EFI/refind/refind.conf",
        "readable": readable,
        "cached": cached,
        "is_dirty": is_dirty,
        "model": model,
        "themes": _discover_refind_themes(rdir),
        "wp_image_file": wp_file,
        "selected_id": sel_idx,
        "rescue_busy": str(STATE.get("system", "rescue_busy", "") or ""),
    }


def _stage_refind_draft(mutator) -> None:
    st = load_refind_studio_data()
    draft = json.loads(json.dumps(st["model"]))
    mutator(draft)
    STATE.set("telemetry", "refind_draft", draft)


class RefindDisplayPreviewWidget(BootDisplayBezelBase):
    """Graphical rEFInd boot screen preview inside shared Display bezel."""

    click_prefix = "cc_boot:refind_sel:"

    def get_aspect_resolution(self) -> tuple[int, int]:
        return parse_res_aspect(self._studio["model"].get("resolution", ""))

    def get_hud_labels(self) -> tuple[str, str]:
        m = self._studio["model"]
        res_lbl = m.get("resolution") or t("cc_system.boot_res_auto").upper()
        to_v = str(m.get("timeout", "20"))
        to_lbl = t("cc_system.boot_manual").upper() if to_v == "-1" else f"{to_v}s"
        return (
            t("cc_system.refind_hud_left", p0=res_lbl, p1=to_lbl, p2=("TEXT" if m.get("textonly") else "GFX")),
            t("cc_system.grub_hud_entries", p0=len(m.get("stanzas") or [])),
        )

    def render_screen(self, cr: cairo.Context, sx: float, sy: float, sw: float, sh: float, res_w: int, res_h: int, pal: dict[str, str]) -> None:
        st = self._studio
        m = st["model"]
        pres = REFIND_PRESETS.get(str(m.get("preview_preset") or "cyber"), REFIND_PRESETS["cyber"])
        bg_rgb = hex_to_rgb(pres["backdrop"])
        acc_rgb = hex_to_rgb(pres["accent"])
        txt_rgb = hex_to_rgb(pres["text"])

        cr.set_source_rgb(*bg_rgb)
        cr.rectangle(sx, sy, sw, sh)
        cr.fill()

        pb = load_cached_pixbuf(st.get("wp_image_file", "")) if m.get("banner") else None
        if pb is not None:
            st_style = "stretched" if m.get("banner_scale") == "fillscreen" else "centered"
            self._paint_wallpaper(cr, pb, sx, sy, sw, sh, st_style, res_w)

        base_pt = float((THEME.get("typography") or {}).get("font_size", 11) or 11)
        stanzas = m.get("stanzas") or [{"title": "Linux Boot", "loader": "/EFI/Linux/linux.efi", "ostype": "Linux"}]
        sel_idx = max(0, min(len(stanzas) - 1, int(st.get("selected_id", 0))))

        if m.get("textonly"):
            cur_y = sy + 28.0
            for idx, stz in enumerate(stanzas[:6]):
                is_sel = idx == sel_idx
                rx, rw, rh = sx + 24.0, sw - 48.0, 18.0
                if is_sel:
                    rounded_rect_path(cr, rx, cur_y - 1.0, rw, rh, 2.0)
                    cr.set_source_rgba(acc_rgb[0], acc_rgb[1], acc_rgb[2], 0.85)
                    cr.fill()
                self._draw_text(cr, stz.get("title", "OS"), rx + 8.0, cur_y, bg_rgb if is_sel else txt_rgb, size_pt=base_pt * 0.86, bold=is_sel, max_w=rw - 16.0)
                self._hit_rects.append((rx, cur_y - 1.0, rw, rh, idx))
                cur_y += rh + 2.0
            return

        # Graphical icon row centered horizontally
        vis_cnt = min(len(stanzas), 5)
        tile_sz = min(56.0, max(36.0, sw / float(max(vis_cnt + 2, 4))))
        gap = 14.0
        row_w = vis_cnt * tile_sz + max(0, vis_cnt - 1) * gap
        start_x = sx + (sw - row_w) / 2.0
        tile_y = sy + sh * 0.34 - tile_sz / 2.0

        for idx, stz in enumerate(stanzas[:vis_cnt]):
            tx = start_x + idx * (tile_sz + gap)
            is_sel = idx == sel_idx
            is_hov = idx == self._hover_hit
            rounded_rect_path(cr, tx, tile_y, tile_sz, tile_sz, 7.0)
            if is_sel:
                cr.set_source_rgba(acc_rgb[0], acc_rgb[1], acc_rgb[2], 0.24)
            elif is_hov:
                cr.set_source_rgba(txt_rgb[0], txt_rgb[1], txt_rgb[2], 0.14)
            else:
                cr.set_source_rgba(txt_rgb[0], txt_rgb[1], txt_rgb[2], 0.07)
            cr.fill_preserve()
            if is_sel:
                cr.set_source_rgba(acc_rgb[0], acc_rgb[1], acc_rgb[2], 0.95)
                cr.set_line_width(1.6)
            else:
                cr.set_source_rgba(txt_rgb[0], txt_rgb[1], txt_rgb[2], 0.28)
                cr.set_line_width(0.8)
            cr.stroke()

            glyph = "\uf17c"
            if "win" in str(stz.get("ostype", "")).lower():
                glyph = "\uf17a"
            elif "recovery" in str(stz.get("title", "")).lower():
                glyph = "\uf0e2"
            self._draw_text(
                cr,
                glyph,
                tx,
                tile_y + tile_sz * 0.25,
                acc_rgb if is_sel else txt_rgb,
                alpha=0.95,
                size_pt=tile_sz * 0.38,
                max_w=tile_sz,
                align=Pango.Alignment.CENTER,
            )
            self._hit_rects.append((tx, tile_y, tile_sz, tile_sz, idx))

        sel_stz = stanzas[sel_idx]
        lbl_y = tile_y + tile_sz + 14.0
        self._draw_text(cr, str(sel_stz.get("title") or "OS"), sx + 12.0, lbl_y, txt_rgb, alpha=0.98, size_pt=base_pt * 0.95, bold=True, max_w=sw - 24.0, align=Pango.Alignment.CENTER)
        if sel_stz.get("loader"):
            self._draw_text(cr, str(sel_stz["loader"]), sx + 12.0, lbl_y + 18.0, txt_rgb, alpha=0.65, size_pt=base_pt * 0.78, max_w=sw - 24.0, align=Pango.Alignment.CENTER)

        self._draw_text(cr, "\uf013   \uf021   \uf011", sx + 12.0, sy + sh - 26.0, txt_rgb, alpha=0.62, size_pt=base_pt * 0.90, max_w=sw - 24.0, align=Pango.Alignment.CENTER)


class RefindBackend(BootloaderBackend):
    """rEFInd Boot Manager Studio backend (`nc-boot-refind`)."""

    kind = "refind"

    def build_cards(self, cc_panel, canvas: Canvas, bl_info: dict) -> list:
        st = load_refind_studio_data()
        m = st["model"]
        is_dirty = st["is_dirty"]
        cards = []

        acts1 = []
        if st["rescue_busy"]:
            acts1.append(Badge(t("cc_system.rescue_busy_badge", p0=st["rescue_busy"]), style="warn"))
        if is_dirty:
            acts1.append(Badge(t("cc_system.boot_preview_badge"), style="warn"))
        elif not st["readable"] and not st["cached"]:
            acts1.append(Badge(t("cc_system.boot_cached_badge"), style="warn"))
        acts1.append(ActionBtn(t("cc_system.boot_reset_btn"), "cc_boot:refind_reset", tone="warn" if is_dirty else "muted"))
        acts1.append(ActionBtn(t("cc_system.boot_apply_btn"), "cc_boot:refind_apply", tone="apply" if is_dirty else "muted"))

        box1 = Box(t("cc_system.boot_refind_title"), icon="\uf120", actions=acts1, highlighted=False, open_bottom=True)

        cur_to = str(m.get("timeout", "20"))
        to_pills = " ".join(
            SelectPill(lbl, f"cc_boot:refind_to:{val}", selected=(cur_to == val), dirty=(is_dirty and cur_to == val))
            for val, lbl in (("0", "0s"), ("5", "5s"), ("10", "10s"), ("20", "20s"), ("-1", t("cc_system.boot_manual")))
        )
        gfx_mode = str(m.get("use_graphics_for") or "osx,linux")
        beh_pills = " ".join([
            SelectPill(t("cc_system.refind_textonly"), "cc_boot:refind_textonly", selected=bool(m.get("textonly"))),
            CyclePill(f"gfx:{gfx_mode}", "cc_boot:refind_gfx", active=not bool(m.get("textonly"))),
        ])
        box1.add_kv(t("cc_system.boot_timeout_flags"), f"{to_pills}  {beh_pills}")

        cur_res = str(m.get("resolution") or "auto")
        res_pills = " ".join(
            SelectPill(lbl, f"cc_boot:refind_res:{val}", selected=(cur_res == val))
            for val, lbl in (("auto", t("cc_system.boot_res_auto")), ("1920x1080", "1920x1080"), ("2560x1440", "2560x1440"), ("3840x2160", "3840x2160"))
        )
        box1.add_kv(t("cc_system.boot_resolution"), res_pills)

        scan_fld = InlineField("refind_scanfor", "cc_boot:refind_scan_open", value=str(m.get("scanfor") or ""), width=36)
        box1.add_kv(
            t("cc_system.refind_scanfor"),
            scan_fld,
            right_markup=f"{Txt(st['conf_path'], role='schema')} {ActionBtn(t('cc_system.open_in_editor'), 'cc_boot:open_editor', tone='neutral')}",
        )
        box1.add_row(" ")

        foot1 = Box("", highlighted=False, open_top=True)
        foot1.add_row(" ")
        inset_px = max(14.0, float(canvas.char_w) * 2.0)
        cards.append(AsciiCard(box1, canvas, embedded_widget=RefindDisplayPreviewWidget(st, cc_panel, inset_x=inset_px), footer_box_model=foot1))

        # Card 2: Banner & Themes
        box2 = Box(t("cc_system.boot_palette_box"), icon="\uf53f", highlighted=False)
        pres_pills = " ".join(
            SelectPill(lbl, f"cc_boot:refind_preset:{pid}", selected=(m.get("preview_preset") == pid))
            for pid, lbl in (("cyber", t("cc_system.boot_preset_cyber")), ("fallout", "Fallout"), ("light", t("cc_system.refind_preset_light")))
        )
        box2.add_kv(t("cc_system.boot_presets"), pres_pills)

        cur_bn = str(m.get("banner") or "")
        bn_disp = os.path.basename(cur_bn) if cur_bn else t("cc_system.boot_wp_none")
        box2.add_kv(
            t("cc_system.boot_wallpaper"),
            " ".join([
                Txt(bn_disp, role="val" if cur_bn else "inactive"),
                ActionBtn(t("cc_system.boot_wp_import"), "cc_boot:refind_wp_import", tone="neutral"),
                ActionBtn(t("cc_system.boot_wp_clear"), "cc_boot:refind_wp_clear", tone="danger_soft" if cur_bn else "muted"),
                CyclePill(str(m.get("banner_scale") or "noscale"), "cc_boot:refind_bn_scale", active=bool(cur_bn)),
            ]),
        )

        cur_th = str(m.get("theme_include") or "")
        th_pills = [SelectPill(t("common.none"), "cc_boot:refind_theme_clear", selected=(not cur_th))]
        for idx, (tname, tinc) in enumerate(st["themes"][:4]):
            th_pills.append(SelectPill(tname, f"cc_boot:refind_theme:{idx}", selected=(cur_th == tinc)))
        box2.add_kv(t("cc_system.grub_theme_lbl"), " ".join(th_pills))
        cards.append(box2)

        # Card 3: Stanzas & Inspector
        stanzas = m.get("stanzas") or []
        box3 = Box(
            t("cc_system.boot_entries_box", p0=len(stanzas)),
            icon="\uf03a",
            actions=[ActionBtn(t("cc_system.boot_add_btn"), "cc_boot:refind_add", tone="apply")],
            highlighted=False,
        )
        sel_idx = int(st["selected_id"])
        def_s = str(m.get("default_selection") or "")
        rows = []
        for idx, stz in enumerate(stanzas):
            ttl = str(stz.get("title") or f"Entry {idx + 1}")
            is_sel = idx == sel_idx
            is_def = bool(def_s and def_s in (ttl, str(idx + 1)))
            cell = InspectorCell(canvas.truncate_plain(ttl, 30), f"cc_boot:refind_sel:{idx}", selected=is_sel)
            acts = " ".join([
                SelectPill(t("cc_system.boot_default_lbl"), f"cc_boot:refind_def:{idx}", selected=is_def),
                ActionBtn("↑", f"cc_boot:refind_up:{idx}", tone="neutral", min_chars=1),
                ActionBtn("↓", f"cc_boot:refind_dn:{idx}", tone="neutral", min_chars=1),
                ActionBtn("x", f"cc_boot:refind_del:{idx}", tone="danger_soft", min_chars=1),
            ])
            rows.append([cell, Txt(canvas.truncate_plain(stz.get("loader") or "-", 30), role="val"), acts])
        if rows:
            box3.add_table(
                headers=[t("cc_system.boot_col_entry"), t("cc_system.boot_col_target"), t("cc_system.col_actions")],
                widths=[28, 30, 22],
                rows=rows,
                aligns=["left", "left", "right"],
            )
        else:
            box3.add_row(f"  {Txt(t('cc_system.refind_auto_hint'), role='schema')}")

        if 0 <= sel_idx < len(stanzas):
            se = stanzas[sel_idx]
            box3.add_section(t("cc_system.boot_entry_insp"))
            box3.add_kv(t("cc_system.boot_fld_title"), InlineField(f"rf_t_{sel_idx}", f"cc_boot:refind_edit:title:{sel_idx}", value=se.get("title", ""), width=34))
            box3.add_kv(t("cc_system.boot_fld_path"), InlineField(f"rf_l_{sel_idx}", f"cc_boot:refind_edit:loader:{sel_idx}", value=se.get("loader", ""), width=38))
            box3.add_kv(t("cc_system.boot_fld_cmdline"), InlineField(f"rf_o_{sel_idx}", f"cc_boot:refind_edit:options:{sel_idx}", value=se.get("options", ""), placeholder=t("cc_system.boot_ph_optional"), empty_label=t("cc_system.boot_ph_optional"), width=40))

        cards.append(box3)
        return cards

    def handle_link(self, cc_panel, uri: str) -> bool:
        if not uri.startswith("cc_boot:refind_"):
            return False
        sub = uri[len("cc_boot:"):]

        if sub == "refind_reset":
            STATE.set("telemetry", "refind_draft", None)
            STATE.set("telemetry", "refind_wp_preview_path", "")
            set_feedback("system", True, t("cc_system.limine_fb_reset"))
        elif sub == "refind_apply":
            draft = STATE.get("telemetry", "refind_draft", None)
            if not isinstance(draft, dict):
                set_feedback("system", True, t("cc_system.limine_fb_no_changes"))
            else:
                payload = render_refind_conf(draft)

                def _on_apply(opened: bool, rc: int, out: str):
                    if opened:
                        return
                    if rc == 0:
                        STATE.set("telemetry", "refind_draft", None)
                        STATE.set("telemetry", "refind_wp_preview_path", "")
                        set_feedback("system", True, t("cc_system.limine_fb_applied"))
                    else:
                        set_feedback("system", False, t("cc_system.boot_fb_err", p0=(out.splitlines()[-1] if out else "error")[:140]))

                run_boot_helper_async(cc_panel, "REFIND", ["refind-apply-stdin"], stdin_data=payload, timeout=20.0, on_done=_on_apply)
        elif sub.startswith("refind_to:"):
            v = sub.split(":", 1)[1]
            if v in ("0", "5", "10", "20", "-1"):
                _stage_refind_draft(lambda d, val=v: d.__setitem__("timeout", val))
        elif sub == "refind_textonly":
            _stage_refind_draft(lambda d: d.__setitem__("textonly", not bool(d.get("textonly"))))
        elif sub == "refind_gfx":
            order = ("linux", "osx,linux", "all")
            cur = load_refind_studio_data()["model"].get("use_graphics_for", "osx,linux")
            nxt = order[(order.index(cur) + 1) % len(order)] if cur in order else "linux"
            _stage_refind_draft(lambda d, val=nxt: d.__setitem__("use_graphics_for", val))
        elif sub.startswith("refind_res:"):
            v = sub.split(":", 1)[1]
            _stage_refind_draft(lambda d, val=("" if v == "auto" else v): d.__setitem__("resolution", val))
        elif sub == "refind_scan_open":
            st = load_refind_studio_data()
            start_inline_input(
                "refind_scanfor",
                shell=cc_panel.shell,
                trigger_uri=uri,
                initial_text=str(st["model"].get("scanfor") or ""),
                max_len=120,
                strip_leading_hash=False,
                uppercase=False,
                on_commit=lambda s: _stage_refind_draft(lambda d, v=s.strip(): d.__setitem__("scanfor", v)),
            )
            return True
        elif sub.startswith("refind_preset:"):
            pid = sub.split(":", 1)[1]
            if pid in REFIND_PRESETS:
                _stage_refind_draft(lambda d, p=pid: d.__setitem__("preview_preset", p))
        elif sub == "refind_wp_import":
            cc_panel.request_prompt("cc_boot_refind_wp", t("cc_system.boot_prompt_wp_lbl"), "", title=t("cc_system.refind_prompt_wp_title"), completion="path_file", required=True)
            return True
        elif sub == "refind_wp_clear":
            STATE.set("telemetry", "refind_wp_preview_path", "")
            _stage_refind_draft(lambda d: d.__setitem__("banner", ""))
        elif sub == "refind_bn_scale":
            cur = load_refind_studio_data()["model"].get("banner_scale", "noscale")
            nxt = "fillscreen" if cur == "noscale" else "noscale"
            _stage_refind_draft(lambda d, val=nxt: d.__setitem__("banner_scale", val))
        elif sub == "refind_theme_clear":
            _stage_refind_draft(lambda d: d.__setitem__("theme_include", ""))
        elif sub.startswith("refind_theme:"):
            arg = sub.split(":", 1)[1]
            if arg.isdigit():
                ths = load_refind_studio_data()["themes"]
                idx = int(arg)
                if 0 <= idx < len(ths):
                    _stage_refind_draft(lambda d, inc=ths[idx][1]: d.__setitem__("theme_include", inc))
        elif sub.startswith("refind_sel:"):
            arg = sub.split(":", 1)[1]
            if arg.isdigit():
                STATE.set("telemetry", "refind_selected_id", int(arg))
        elif sub.startswith("refind_def:"):
            arg = sub.split(":", 1)[1]
            if arg.isdigit():
                stzs = load_refind_studio_data()["model"].get("stanzas") or []
                idx = int(arg)
                if 0 <= idx < len(stzs):
                    _stage_refind_draft(lambda d, ttl=stzs[idx]["title"]: d.__setitem__("default_selection", ttl))
        elif sub.startswith("refind_up:") or sub.startswith("refind_dn:"):
            op, arg = sub.split(":", 1)
            if arg.isdigit():
                idx = int(arg)

                def _mv(d, i=idx, up=(op == "refind_up")):
                    szs = d["stanzas"]
                    j = i - 1 if up else i + 1
                    if 0 <= i < len(szs) and 0 <= j < len(szs):
                        szs[i], szs[j] = szs[j], szs[i]
                        STATE.set("telemetry", "refind_selected_id", j)

                _stage_refind_draft(_mv)
        elif sub.startswith("refind_del:"):
            arg = sub.split(":", 1)[1]
            if arg.isdigit():
                idx = int(arg)
                _stage_refind_draft(lambda d, i=idx: d["stanzas"].pop(i) if 0 <= i < len(d["stanzas"]) else None)
        elif sub.startswith("refind_edit:"):
            _, fld, arg = sub.split(":", 2)
            if arg.isdigit() and fld in ("title", "loader", "options"):
                idx = int(arg)
                stzs = load_refind_studio_data()["model"].get("stanzas") or []
                if 0 <= idx < len(stzs):
                    start_inline_input(
                        f"rf_{fld}_{idx}",
                        shell=cc_panel.shell,
                        trigger_uri=uri,
                        initial_text=str(stzs[idx].get(fld) or ""),
                        max_len=180,
                        strip_leading_hash=False,
                        uppercase=False,
                        validator=(lambda s: bool(s.strip())) if fld in ("title", "loader") else (lambda _s: True),
                        on_commit=lambda s, i=idx, f=fld: _stage_refind_draft(lambda d: d["stanzas"][i].__setitem__(f, s.strip()) if 0 <= i < len(d["stanzas"]) else None),
                    )
                    return True
        elif sub == "refind_add":
            cc_panel.request_prompt("cc_boot_rf_add_title", t("cc_system.boot_prompt_add_lbl"), "", title=t("cc_system.refind_prompt_add_title"), required=True)
            return True
        else:
            return False

        if cc_panel and cc_panel.shell:
            cc_panel.shell.refresh_view()
        return True

    def handle_prompt(self, cc_panel, action_id: str, text: str) -> bool:
        if action_id == "cc_boot_refind_wp":
            wp_p = str(text or "").strip()
            if not wp_p or ".." in wp_p or not os.path.isfile(wp_p):
                set_feedback("system", False, t("cc_system.boot_fb_err", p0=wp_p or "missing file"))
                return True

            def _on_wp(opened: bool, rc: int, out: str, src_f=wp_p):
                if opened:
                    return
                if rc == 0 and "REFIND_WALLPAPER_OK|" in out:
                    parts = out.splitlines()[-1].split("|")
                    rel = parts[1] if len(parts) > 1 else os.path.basename(src_f)
                    STATE.set("telemetry", "refind_wp_preview_path", src_f)
                    _stage_refind_draft(lambda d, val=rel: d.__setitem__("banner", val))
                    set_feedback("system", True, t("cc_system.limine_fb_wp_staged", p0=rel))
                else:
                    set_feedback("system", False, t("cc_system.boot_fb_err", p0=(out.splitlines()[-1] if out else "error")[:140]))

            run_boot_helper_async(cc_panel, "WALL", ["refind-wallpaper-stdin"], stdin_data=f"{wp_p}\n", timeout=25.0, on_done=_on_wp)
            return True

        if action_id == "cc_boot_rf_add_title":
            ttl = str(text or "").strip()
            if not ttl:
                return True
            cc_panel.request_prompt(
                f"cc_boot_rf_add_path|{ttl}",
                t("cc_system.boot_prompt_path_lbl", p0=ttl),
                "/EFI/Linux/nc-rescue.efi",
                title=t("cc_system.refind_prompt_add_title"),
                required=True,
            )
            return True

        if action_id.startswith("cc_boot_rf_add_path|"):
            ttl = action_id.split("|", 1)[1].strip()
            path_s = str(text or "").strip()
            if not ttl or not path_s:
                return True

            def _add_s(d, tt=ttl, ll=path_s):
                d["stanzas"].append({"title": tt, "ostype": "Linux", "loader": ll, "initrd": "", "options": "", "disabled": False, "extra": []})
                STATE.set("telemetry", "refind_selected_id", len(d["stanzas"]) - 1)

            _stage_refind_draft(_add_s)
            set_feedback("system", True, t("cc_system.limine_fb_entry_added", p0=ttl))
            if cc_panel and cc_panel.shell:
                cc_panel.shell.refresh_view()
            return True
        return False
