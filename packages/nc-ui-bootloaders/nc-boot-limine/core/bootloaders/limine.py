#!/usr/bin/env python3
"""NC-UI Bootloader Compatibility Pack — Limine Studio (`nc-boot-limine`)."""

from __future__ import annotations

import json
import os
import re

import cairo
import gi

gi.require_version("Pango", "1.0")
from gi.repository import Pango  # noqa: E402

from core.bootloaders.base import (
    BootloaderBackend,
    boot_helper_priv_ok,
    esp_candidates,
    norm_hex6,
    open_boot_config_in_editor,
    parse_bool_yesno,
    run_boot_helper_async,
)
from core.config import THEME
from core.i18n import t
from core.resilience import read_env_kv as _read_env_kv
from core.state import STATE
from panels.boot_preview import (
    BootDisplayBezelBase,
    hex_to_rgb,
    load_cached_pixbuf,
    parse_res_aspect,
)
from ui.canvas import Canvas
from ui.kit import (
    ActionBtn,
    Badge,
    Box,
    CyclePill,
    InlineField,
    InspectorCell,
    SelectPill,
    Slider,
    SwatchTxt,
    Txt,
    rounded_rect_path,
    set_feedback,
    start_inline_input,
)
from ui.widgets import AsciiCard

LIMINE_THEME_PRESETS: dict[str, dict] = {
    "fallout": {
        "term_foreground": "#67d97a",
        "term_foreground_bright": "#ffffff",
        "term_background_rgb": "#000000",
        "term_background_alpha_pct": 50,
        "interface_branding_color": "#67d97a",
        "backdrop": "#000000",
        "term_palette": ["#000000", "#ff0000", "#67d97a", "#ffff00", "#0000ff", "#ff00ff", "#67d97a", "#ffffff"],
        "term_palette_bright": ["#333333", "#ff0000", "#67d97a", "#ffff00", "#0000ff", "#ff00ff", "#67d97a", "#ffffff"],
    },
    "cyber": {
        "term_foreground": "#8c9bba",
        "term_foreground_bright": "#00f0ff",
        "term_background_rgb": "#080a0f",
        "term_background_alpha_pct": 80,
        "interface_branding_color": "#00f0ff",
        "backdrop": "#080a0f",
        "term_palette": ["#080a0f", "#ff2442", "#00f57a", "#ffe619", "#3b82f6", "#ff2a9d", "#00f0ff", "#dce6f7"],
        "term_palette_bright": ["#43495c", "#ff4d66", "#33ff99", "#ffeb4d", "#60a5fa", "#ff55b2", "#33f3ff", "#ffffff"],
    },
    "amber": {
        "term_foreground": "#ffb000",
        "term_foreground_bright": "#fff1c2",
        "term_background_rgb": "#140d02",
        "term_background_alpha_pct": 80,
        "interface_branding_color": "#ffb000",
        "backdrop": "#0e0901",
        "term_palette": ["#140d02", "#ff4422", "#a3d900", "#ffb000", "#cc7a00", "#ff5577", "#ffd040", "#f2dec4"],
        "term_palette_bright": ["#4a3512", "#ff6644", "#c2ff1a", "#ffd040", "#ff991a", "#ff8899", "#ffe580", "#fff1c2"],
    },
    "arch": {
        "term_foreground": "#d8dee9",
        "term_foreground_bright": "#1793d1",
        "term_background_rgb": "#0d1117",
        "term_background_alpha_pct": 85,
        "interface_branding_color": "#1793d1",
        "backdrop": "#0d1117",
        "term_palette": ["#0d1117", "#f85149", "#3fb950", "#d29922", "#1793d1", "#bc8cff", "#39c5cf", "#d8dee9"],
        "term_palette_bright": ["#484f58", "#ff7b72", "#56d364", "#e3b341", "#38bdf8", "#d2a8ff", "#56d4dd", "#ffffff"],
    },
}


def find_limine_conf(search_esps: list[str] | None = None) -> str:
    for esp in (search_esps or esp_candidates()):
        for rel in ("limine.conf", os.path.join("limine", "limine.conf")):
            cand = os.path.join(esp, rel)
            if os.path.exists(cand):
                return cand
    return ""


def parse_limine_conf_text(raw: str) -> dict:
    def_pal = list(LIMINE_THEME_PRESETS["arch"]["term_palette"])
    def_pal_b = list(LIMINE_THEME_PRESETS["arch"]["term_palette_bright"])
    model = {
        "timeout": "5",
        "default_entry": "1",
        "remember_last_entry": False,
        "verbose": False,
        "quiet": False,
        "interface_resolution": "",
        "interface_branding": "",
        "interface_branding_color": "#00aaaa",
        "interface_help_hidden": False,
        "wallpaper": "",
        "wallpaper_style": "stretched",
        "backdrop": "#000000",
        "term_margin": 0,
        "term_margin_set": False,
        "term_margin_gradient": "",
        "term_foreground": "#d8dee9",
        "term_foreground_bright": "#ffffff",
        "term_background_rgb": "#000000",
        "term_background_alpha_pct": 100,
        "term_background_set": False,
        "term_palette": def_pal,
        "term_palette_bright": def_pal_b,
        "extra_globals": [],
        "nodes": [],
    }
    cur_node = None
    in_entries = False
    for raw_ln in (raw or "").splitlines():
        s = raw_ln.strip()
        if not s or s.startswith("#"):
            continue
        if s.startswith("/"):
            in_entries = True
            slashes = len(s) - len(s.lstrip("/"))
            rest = s[slashes:]
            expanded = rest.startswith("+")
            title = (rest[1:] if expanded else rest).strip()
            cur_node = {
                "id": len(model["nodes"]),
                "depth": max(1, slashes),
                "expanded": expanded,
                "title": title,
                "comment": "",
                "protocol": "",
                "path_key": "path",
                "path": "",
                "cmdline": "",
                "extra_lines": [],
            }
            model["nodes"].append(cur_node)
            continue
        if ":" not in s:
            if cur_node is not None:
                cur_node["extra_lines"].append(s)
            continue
        k, v = s.split(":", 1)
        kl = k.strip().lower()
        v = v.strip()
        if in_entries and cur_node is not None:
            if kl == "comment":
                if not cur_node["comment"]:
                    cur_node["comment"] = v
                else:
                    cur_node["extra_lines"].append(f"comment: {v}")
            elif kl == "protocol":
                cur_node["protocol"] = v
            elif kl in ("path", "image_path", "kernel_path"):
                cur_node["path_key"] = kl
                cur_node["path"] = v
            elif kl in ("cmdline", "kernel_cmdline"):
                cur_node["cmdline"] = v
            else:
                cur_node["extra_lines"].append(f"{kl}: {v}")
            continue

        if kl == "timeout":
            model["timeout"] = v
        elif kl == "default_entry":
            model["default_entry"] = v
        elif kl == "remember_last_entry":
            model["remember_last_entry"] = parse_bool_yesno(v, False)
        elif kl == "verbose":
            model["verbose"] = parse_bool_yesno(v, False)
        elif kl == "quiet":
            model["quiet"] = parse_bool_yesno(v, False)
        elif kl == "interface_resolution":
            model["interface_resolution"] = v
        elif kl == "interface_branding":
            model["interface_branding"] = v
        elif kl in ("interface_branding_colour", "interface_branding_color"):
            model["interface_branding_color"] = norm_hex6(v, "#00aaaa")
        elif kl == "interface_help_hidden":
            model["interface_help_hidden"] = parse_bool_yesno(v, False)
        elif kl == "wallpaper":
            model["wallpaper"] = v
        elif kl == "wallpaper_style" and v.lower() in ("stretched", "centered", "tiled"):
            model["wallpaper_style"] = v.lower()
        elif kl == "backdrop":
            model["backdrop"] = norm_hex6(v, "#000000")
        elif kl == "term_margin":
            try:
                model["term_margin"] = max(0, min(200, int(v)))
                model["term_margin_set"] = True
            except ValueError:
                pass
        elif kl == "term_margin_gradient":
            model["term_margin_gradient"] = v
        elif kl == "term_foreground":
            model["term_foreground"] = norm_hex6(v, "#ffffff")
        elif kl == "term_foreground_bright":
            model["term_foreground_bright"] = norm_hex6(v, "#ffffff")
        elif kl == "term_background":
            hx = v.lstrip("#")
            if len(hx) == 8 and re.match(r"^[0-9a-fA-F]{8}$", hx):
                tt = int(hx[:2], 16)
                model["term_background_alpha_pct"] = max(0, min(100, 100 - int(round((tt / 255.0) * 100.0))))
                model["term_background_rgb"] = f"#{hx[2:].lower()}"
                model["term_background_set"] = True
            elif len(hx) == 6 and re.match(r"^[0-9a-fA-F]{6}$", hx):
                model["term_background_rgb"] = f"#{hx.lower()}"
                model["term_background_alpha_pct"] = 100
                model["term_background_set"] = True
        elif kl == "term_palette":
            cols = [norm_hex6(c, def_pal[idx]) for idx, c in enumerate(v.split(";")) if idx < 8]
            if cols:
                model["term_palette"] = (cols + def_pal[len(cols):])[:8]
        elif kl == "term_palette_bright":
            cols = [norm_hex6(c, def_pal_b[idx]) for idx, c in enumerate(v.split(";")) if idx < 8]
            if cols:
                model["term_palette_bright"] = (cols + def_pal_b[len(cols):])[:8]
        else:
            model["extra_globals"].append((kl, v))

    if model["wallpaper"] and not model["term_background_set"]:
        model["term_background_alpha_pct"] = 50
    if model["wallpaper"] and not model["term_margin_set"]:
        model["term_margin"] = 64
    return model


def _limine_compute_node_flags(nodes: list[dict]) -> None:
    for idx, n in enumerate(nodes):
        has_child = idx + 1 < len(nodes) and nodes[idx + 1]["depth"] > n["depth"]
        n["is_dir"] = has_child and not n.get("path")
        n["id"] = idx


def render_limine_conf(model: dict) -> str:
    lines = ["# Managed by NC-UI Bootloader Studio", ""]
    tp = ";".join(c.lstrip("#") for c in model.get("term_palette", [])[:8])
    tpb = ";".join(c.lstrip("#") for c in model.get("term_palette_bright", [])[:8])
    if tp:
        lines.append(f"term_palette: {tp}")
    if tpb:
        lines.append(f"term_palette_bright: {tpb}")
    alpha_pct = max(0, min(100, int(model.get("term_background_alpha_pct", 100))))
    tt = int(round(((100 - alpha_pct) / 100.0) * 255.0))
    tbg_rgb = norm_hex6(model.get("term_background_rgb", "#000000"), "#000000").lstrip("#")
    lines.append(f"term_background: {tt:02x}{tbg_rgb}")
    lines.append(f"term_foreground: {norm_hex6(model.get('term_foreground', '#d8dee9')).lstrip('#')}")
    lines.append(f"term_foreground_bright: {norm_hex6(model.get('term_foreground_bright', '#ffffff')).lstrip('#')}")
    if str(model.get("interface_branding", "")).strip():
        lines.append(f"interface_branding: {model['interface_branding'].strip()}")
    else:
        lines.append("interface_branding:")
    if model.get("interface_branding_color"):
        lines.append(f"interface_branding_colour: {norm_hex6(model['interface_branding_color']).lstrip('#')}")
    if model.get("wallpaper"):
        lines.append(f"wallpaper: {model['wallpaper']}")
        if model.get("wallpaper_style") and model["wallpaper_style"] != "stretched":
            lines.append(f"wallpaper_style: {model['wallpaper_style']}")
        if model.get("wallpaper_style") == "centered":
            lines.append(f"backdrop: {norm_hex6(model.get('backdrop', '#000000')).lstrip('#')}")
    elif norm_hex6(model.get("backdrop", "#000000")) != "#000000":
        lines.append(f"backdrop: {norm_hex6(model['backdrop']).lstrip('#')}")

    lines.append("")
    lines.append(f"timeout: {model.get('timeout', '5')}")
    if str(model.get("default_entry", "")).strip():
        lines.append(f"default_entry: {model['default_entry']}")
    lines.append(f"verbose: {'yes' if model.get('verbose') else 'no'}")
    if model.get("quiet"):
        lines.append("quiet: yes")
    lines.append(f"term_margin: {int(model.get('term_margin', 0))}")
    if model.get("term_margin_gradient"):
        lines.append(f"term_margin_gradient: {model['term_margin_gradient']}")
    if model.get("interface_resolution"):
        lines.append(f"interface_resolution: {model['interface_resolution']}")
    lines.append(f"remember_last_entry: {'yes' if model.get('remember_last_entry') else 'no'}")
    if model.get("interface_help_hidden"):
        lines.append("interface_help_hidden: yes")
    for ek, ev in model.get("extra_globals") or []:
        lines.append(f"{ek}: {ev}")

    nodes = model.get("nodes") or []
    _limine_compute_node_flags(nodes)
    for idx, n in enumerate(nodes):
        indent = "  " * max(0, int(n["depth"]) - 1)
        if n["depth"] == 1 and idx > 0:
            lines.append("")
        plus = "+" if (n.get("is_dir") and n.get("expanded")) else ""
        lines.append(f"{indent}{'/' * int(n['depth'])}{plus}{n['title']}")
        opt_ind = indent + "  "
        if n.get("comment"):
            lines.append(f"{opt_ind}comment: {n['comment']}")
        if n.get("protocol"):
            lines.append(f"{opt_ind}protocol: {n['protocol']}")
        if n.get("path"):
            lines.append(f"{opt_ind}{n.get('path_key', 'path')}: {n['path']}")
        if n.get("cmdline"):
            lines.append(f"{opt_ind}cmdline: {n['cmdline']}")
        for ex in n.get("extra_lines") or []:
            lines.append(f"{opt_ind}{ex}")
    lines.append("")
    return "\n".join(lines)


def load_limine_studio_data() -> dict:
    esps = esp_candidates()
    conf_path = find_limine_conf(esps)
    raw = ""
    readable = False
    cached = False
    if conf_path:
        try:
            raw = open(conf_path, "r", encoding="utf-8", errors="ignore").read()
            readable = True
        except Exception:
            pass
    if not raw and os.path.isfile("/var/lib/ncui/limine.conf.cache"):
        try:
            raw = open("/var/lib/ncui/limine.conf.cache", "r", encoding="utf-8", errors="ignore").read()
            cached = True
        except Exception:
            pass
    rescue_env = _read_env_kv("/var/lib/ncui/rescue-status.env")
    if not conf_path and rescue_env.get("LIMINE_CONF_PATH"):
        conf_path = rescue_env["LIMINE_CONF_PATH"]

    live_model = parse_limine_conf_text(raw)
    _limine_compute_node_flags(live_model["nodes"])

    draft = STATE.get("telemetry", "limine_draft", None)
    is_dirty = isinstance(draft, dict)
    model = draft if is_dirty else live_model
    _limine_compute_node_flags(model["nodes"])

    wp_cache = rescue_env.get("LIMINE_WALLPAPER_CACHE") or "/var/lib/ncui/limine-wallpaper.cache"
    wp_preview = str(STATE.get("telemetry", "limine_wp_preview_path", "") or "")
    if wp_preview and os.path.isfile(wp_preview):
        wp_image_file = wp_preview
    elif os.path.isfile(wp_cache):
        wp_image_file = wp_cache
    else:
        wp_image_file = ""
    if not model.get("wallpaper"):
        wp_image_file = ""

    esp_imgs = [s.strip() for s in str(rescue_env.get("LIMINE_ESP_IMAGES") or "").split(",") if s.strip()]
    sel_id = int(STATE.get("telemetry", "limine_selected_id", -1) or -1)
    leaf_ids = [n["id"] for n in model["nodes"] if not n.get("is_dir")]
    if sel_id < 0 or sel_id >= len(model["nodes"]):
        sel_id = leaf_ids[0] if leaf_ids else (0 if model["nodes"] else -1)

    return {
        "conf_path": conf_path or os.path.join(esps[0], "limine.conf"),
        "readable": readable,
        "cached": cached,
        "is_dirty": is_dirty,
        "model": model,
        "wp_image_file": wp_image_file,
        "esp_images": esp_imgs,
        "selected_id": sel_id,
        "priv_boot_ok": boot_helper_priv_ok(),
        "rescue_busy": str(STATE.get("system", "rescue_busy", "") or ""),
    }


def _stage_limine_draft(mutator) -> None:
    st = load_limine_studio_data()
    draft = json.loads(json.dumps(st["model"]))
    mutator(draft)
    _limine_compute_node_flags(draft["nodes"])
    STATE.set("telemetry", "limine_draft", draft)


def _match_preset(m: dict) -> str:
    for pid, pr in LIMINE_THEME_PRESETS.items():
        if (
            m.get("term_foreground") == pr["term_foreground"]
            and m.get("term_foreground_bright") == pr["term_foreground_bright"]
            and m.get("term_background_rgb") == pr["term_background_rgb"]
        ):
            return pid
    return ""


class LimineDisplayPreviewWidget(BootDisplayBezelBase):
    """Faithful interactive Limine bootloader screen rendered inside a Display bezel."""

    def get_aspect_resolution(self) -> tuple[int, int]:
        return parse_res_aspect(self._studio["model"].get("interface_resolution", ""))

    def get_hud_labels(self) -> tuple[str, str]:
        m = self._studio["model"]
        nodes = m.get("nodes") or []
        res_lbl = m.get("interface_resolution") or t("cc_system.boot_res_auto").upper()
        to_lbl = f"{m.get('timeout', '5')}s" if m.get("timeout") != "no" else t("cc_system.boot_manual").upper()
        return (
            t("cc_system.boot_hud_left", p0=res_lbl, p1=to_lbl, p2=m.get("term_margin", 0)),
            t("cc_system.boot_hud_nodes", p0=len(nodes)),
        )

    def _visible_tree_rows(self, nodes: list[dict]) -> list[dict]:
        visible = []
        skip_depth = None
        for n in nodes:
            d = int(n.get("depth", 1))
            if skip_depth is not None:
                if d > skip_depth:
                    continue
                skip_depth = None
            visible.append(n)
            if n.get("is_dir") and not n.get("expanded"):
                skip_depth = d
        return visible

    def render_screen(
        self,
        cr: cairo.Context,
        sx: float,
        sy: float,
        sw: float,
        sh: float,
        res_w: int,
        res_h: int,
        pal: dict[str, str],
    ) -> None:
        st = self._studio
        m = st["model"]

        backdrop_rgb = hex_to_rgb(m.get("backdrop", "#000000"))
        cr.set_source_rgb(*backdrop_rgb)
        cr.rectangle(sx, sy, sw, sh)
        cr.fill()

        pb = load_cached_pixbuf(st.get("wp_image_file", "")) if m.get("wallpaper") else None
        if pb is not None:
            self._paint_wallpaper(cr, pb, sx, sy, sw, sh, m.get("wallpaper_style", "stretched"), res_w)

        margin_px = max(4.0, min(sw * 0.22, float(int(m.get("term_margin", 0))) * (sw / float(max(800, res_w))) * 2.2))
        mx = sx + margin_px
        my = sy + margin_px
        mw = max(40.0, sw - margin_px * 2.0)
        mh = max(30.0, sh - margin_px * 2.0)

        tbg_rgb = hex_to_rgb(m.get("term_background_rgb", "#000000"))
        alpha_f = max(0.0, min(1.0, float(int(m.get("term_background_alpha_pct", 50))) / 100.0))
        fg_rgb = hex_to_rgb(m.get("term_foreground", "#d8dee9"), (0.85, 0.87, 0.91))
        fgb_rgb = hex_to_rgb(m.get("term_foreground_bright", "#ffffff"), (1.0, 1.0, 1.0))
        brand_rgb = hex_to_rgb(m.get("interface_branding_color", ""), fgb_rgb)

        rounded_rect_path(cr, mx, my, mw, mh, 3.0)
        cr.set_source_rgba(tbg_rgb[0], tbg_rgb[1], tbg_rgb[2], alpha_f)
        cr.fill_preserve()
        cr.set_source_rgba(fg_rgb[0], fg_rgb[1], fg_rgb[2], 0.22)
        cr.set_line_width(0.8)
        cr.stroke()

        base_pt = float((THEME.get("typography") or {}).get("font_size", 11) or 11)
        brand_txt = str(m.get("interface_branding") or "").strip()
        pad_in = 10.0
        cur_y = my + 7.0
        if brand_txt:
            bh_px = self._draw_text(
                cr,
                brand_txt,
                mx + pad_in,
                cur_y,
                brand_rgb,
                alpha=0.98,
                size_pt=base_pt * 0.92,
                bold=True,
                max_w=max(30.0, mw - pad_in * 2.0),
                align=Pango.Alignment.CENTER,
            )
            cur_y += bh_px + 6.0
        else:
            cur_y += 8.0

        footer_h = 32.0
        list_max_y = my + mh - footer_h
        nodes = m.get("nodes") or []
        vis_rows = self._visible_tree_rows(nodes)
        sel_id = int(st.get("selected_id", -1))

        def _entry_key_num(nid_target: int) -> int:
            top_c = 0
            for nd in nodes:
                if int(nd.get("depth", 1)) == 1:
                    top_c += 1
                if int(nd.get("id", -1)) == nid_target and int(nd.get("depth", 1)) == 1:
                    return top_c
            return -1

        row_h = 18.0
        sel_node = None
        for nd in vis_rows:
            if nd["id"] == sel_id:
                sel_node = nd
            if cur_y + row_h > list_max_y:
                self._draw_text(cr, "...", mx + pad_in + 8.0, cur_y - 2.0, fg_rgb, alpha=0.6, size_pt=base_pt * 0.82)
                break

            nid = int(nd["id"])
            is_sel = nid == sel_id
            is_hov = nid == self._hover_hit
            depth = int(nd.get("depth", 1))
            ind_px = float(max(0, depth - 1)) * 12.0
            rx = mx + pad_in + ind_px
            rw = max(30.0, mw - pad_in * 2.0 - ind_px)

            prefix = ("[-] " if nd.get("expanded") else "[+] ") if nd.get("is_dir") else "    "
            top_n = _entry_key_num(nid)
            def_tag = "  *" if (top_n > 0 and str(top_n) == str(m.get("default_entry", "1"))) else ""
            row_label = f"{prefix}{nd.get('title', 'Entry')}{def_tag}"

            if is_sel:
                rounded_rect_path(cr, rx - 3.0, cur_y - 1.0, rw + 4.0, row_h - 1.0, 2.0)
                cr.set_source_rgba(fg_rgb[0], fg_rgb[1], fg_rgb[2], 0.92)
                cr.fill()
                txt_c = tbg_rgb
                bold_r = True
            elif is_hov:
                rounded_rect_path(cr, rx - 3.0, cur_y - 1.0, rw + 4.0, row_h - 1.0, 2.0)
                cr.set_source_rgba(fgb_rgb[0], fgb_rgb[1], fgb_rgb[2], 0.16)
                cr.fill()
                txt_c = fgb_rgb
                bold_r = bool(nd.get("is_dir"))
            else:
                txt_c = fgb_rgb if nd.get("is_dir") else fg_rgb
                bold_r = bool(nd.get("is_dir"))

            self._draw_text(
                cr,
                row_label,
                rx,
                cur_y,
                txt_c,
                alpha=0.98,
                size_pt=base_pt * 0.86,
                bold=bold_r,
                max_w=rw,
            )
            self._hit_rects.append((rx - 3.0, cur_y - 1.0, rw + 4.0, row_h, nid))
            cur_y += row_h

        comment_str = ""
        if sel_node is not None:
            comment_str = str(sel_node.get("comment") or sel_node.get("path") or "").strip()
        if comment_str:
            self._draw_text(
                cr,
                comment_str,
                mx + pad_in,
                my + mh - 28.0,
                fgb_rgb,
                alpha=0.85,
                size_pt=base_pt * 0.80,
                max_w=max(30.0, mw - pad_in * 2.0),
            )
        self._draw_text(
            cr,
            t("cc_system.boot_key_hints"),
            mx + pad_in,
            my + mh - 14.0,
            fg_rgb,
            alpha=0.60,
            size_pt=base_pt * 0.78,
            max_w=max(30.0, mw - pad_in * 2.0),
        )


class LimineBackend(BootloaderBackend):
    """Limine Bootloader Studio backend (`nc-boot-limine`)."""

    kind = "limine"

    def build_cards(self, cc_panel, canvas: Canvas, bl_info: dict) -> list:
        st = load_limine_studio_data()
        m = st["model"]
        is_dirty = st["is_dirty"]
        cards = []

        acts_1 = []
        if st["rescue_busy"]:
            acts_1.append(Badge(t("cc_system.rescue_busy_badge", p0=st["rescue_busy"]), style="warn"))
        if is_dirty:
            acts_1.append(Badge(t("cc_system.boot_preview_badge"), style="warn"))
        elif not st["readable"] and not st["cached"]:
            acts_1.append(Badge(t("cc_system.boot_cached_badge"), style="warn"))
        acts_1.append(ActionBtn(t("cc_system.boot_reset_btn"), "cc_boot:reset", tone="warn" if is_dirty else "muted"))
        acts_1.append(ActionBtn(t("cc_system.boot_apply_btn"), "cc_boot:apply", tone="apply" if is_dirty else "muted"))

        box1 = Box(t("cc_system.limine_bootloader"), icon="\uf120", actions=acts_1, highlighted=False, open_bottom=True)

        cur_to = str(m.get("timeout", "5"))
        to_pills = " ".join(
            SelectPill(lbl, f"cc_boot:to:{val}", selected=(cur_to == val), dirty=(is_dirty and cur_to == val))
            for val, lbl in (("0", "0s"), ("3", "3s"), ("5", "5s"), ("10", "10s"), ("no", t("cc_system.boot_manual")))
        )
        beh_pills = " ".join([
            SelectPill(t("cc_system.boot_remember_last"), "cc_boot:toggle_remember", selected=bool(m.get("remember_last_entry"))),
            SelectPill(t("cc_system.boot_verbose"), "cc_boot:toggle_verbose", selected=bool(m.get("verbose"))),
        ])
        box1.add_kv(t("cc_system.boot_timeout_flags"), f"{to_pills}  {beh_pills}")

        cur_res = str(m.get("interface_resolution") or "auto")
        res_pills = " ".join(
            SelectPill(lbl, f"cc_boot:res:{val}", selected=(cur_res == val), dirty=(is_dirty and cur_res == val))
            for val, lbl in (("auto", t("cc_system.boot_res_auto")), ("1920x1080", "1920x1080"), ("2560x1440", "2560x1440"), ("3840x2160", "3840x2160"))
        )
        box1.add_kv(t("cc_system.boot_resolution"), res_pills)

        cur_margin = int(m.get("term_margin", 0))
        margin_sl = Slider(cur_margin, "cc_boot:margin", min_val=0, max_val=160, width=20, show_pct=False, step_buttons=True, step=8, enabled=True)
        box1.add_kv(
            t("cc_system.boot_term_margin"),
            f"{margin_sl} {Txt(f'{cur_margin} px', role='val')}",
            right_markup=f"{Txt(st['conf_path'], role='schema')} {ActionBtn(t('cc_system.open_in_editor'), 'cc_set:limine_edit', tone='neutral')}",
        )
        box1.add_row(" ")

        foot1 = Box("", highlighted=False, open_top=True)
        foot1.add_row(" ")
        inset_px = max(14.0, float(canvas.char_w) * 2.0)
        cards.append(AsciiCard(box1, canvas, embedded_widget=LimineDisplayPreviewWidget(st, cc_panel, inset_x=inset_px), footer_box_model=foot1))

        box2 = Box(t("cc_system.boot_palette_box"), icon="\uf53f", highlighted=False)

        active_pres = _match_preset(m)
        pres_pills = " ".join(
            SelectPill(lbl, f"cc_boot:preset:{pid}", selected=(active_pres == pid))
            for pid, lbl in (
                ("fallout", "Fallout"),
                ("cyber", t("cc_system.boot_preset_cyber")),
                ("amber", "Amber CRT"),
                ("arch", "Arch Blue"),
            )
        )
        box2.add_kv(t("cc_system.boot_presets"), pres_pills)

        cur_wp = str(m.get("wallpaper") or "")
        wp_disp = os.path.basename(cur_wp.split("#", 1)[0].replace("boot():/", "")) if cur_wp else t("cc_system.boot_wp_none")
        wp_style = str(m.get("wallpaper_style", "stretched"))
        wp_btns = [
            Txt(wp_disp, role="val" if cur_wp else "inactive"),
            ActionBtn(t("cc_system.boot_wp_import"), "cc_boot:wp_import", tone="neutral"),
            ActionBtn(t("cc_system.boot_wp_clear"), "cc_boot:wp_clear", tone="danger_soft" if cur_wp else "muted"),
            CyclePill(wp_style, "cc_boot:wp_cycle_style", active=bool(cur_wp) and wp_style != "stretched"),
        ]
        box2.add_kv(t("cc_system.boot_wallpaper"), " ".join(wp_btns))

        alpha_pct = int(m.get("term_background_alpha_pct", 50))
        op_sl = Slider(alpha_pct, "cc_boot:opacity", min_val=0, max_val=100, width=14, show_pct=True, step_buttons=True, step=10, enabled=True)
        brand_field = InlineField(
            "limine_branding",
            "cc_boot:branding_open",
            value=str(m.get("interface_branding") or ""),
            placeholder=t("cc_system.boot_ph_brand"),
            empty_label=t("cc_system.boot_ph_brand"),
            width=20,
        )
        box2.add_kv(t("cc_system.boot_overlay_brand"), f"{op_sl}   {Txt(t('cc_system.boot_brand_lbl'), role='schema')} {brand_field}")

        col_rows = []
        for ckey, lbl_key in (
            ("term_foreground", "cc_system.boot_col_fg"),
            ("term_foreground_bright", "cc_system.boot_col_fgb"),
            ("term_background_rgb", "cc_system.boot_col_bg"),
            ("interface_branding_color", "cc_system.boot_col_brand"),
            ("backdrop", "cc_system.boot_col_backdrop"),
        ):
            hx = str(m.get(ckey) or "#000000").lower()
            fld = InlineField(f"cc_lim_col_{ckey}", f"cc_boot:inline_col:{ckey}", value=hx.upper(), width=9, is_hex_color=True)
            col_rows.append([Txt(t(lbl_key), role="schema"), SwatchTxt(hx, show_hex=False), fld])
        box2.add_table(
            headers=[t("cc_system.boot_col_prop"), t("cc_system.boot_col_swatch"), t("cc_system.boot_col_hex")],
            widths=[28, 8, 18],
            rows=col_rows,
            aligns=["left", "left", "left"],
        )

        def _build_ansi_palette(target_box):
            ansi_rows = []
            pal8 = m.get("term_palette") or []
            for idx in range(min(8, len(pal8))):
                hx = str(pal8[idx]).lower()
                fld = InlineField(f"cc_lim_col_pal_{idx}", f"cc_boot:inline_col:pal_{idx}", value=hx.upper(), width=9, is_hex_color=True)
                ansi_rows.append([Txt(t(f"cc_system.boot_ansi_{idx}"), role="val"), SwatchTxt(hx, show_hex=False), fld])
            target_box.add_table(
                headers=[t("cc_system.boot_ansi_idx"), t("cc_system.boot_col_swatch"), t("cc_system.boot_col_hex")],
                widths=[18, 8, 18],
                rows=ansi_rows,
                aligns=["left", "left", "left"],
            )

        box2.add_collapsible(cc_panel, "boot_ansi_open", t("cc_system.boot_ansi_sec"), _build_ansi_palette)
        cards.append(box2)

        nodes = m.get("nodes") or []
        box3 = Box(
            t("cc_system.boot_entries_box", p0=len(nodes)),
            icon="\uf03a",
            actions=[ActionBtn(t("cc_system.boot_add_btn"), "cc_boot:add_entry", tone="apply")],
            highlighted=False,
        )

        sel_id = int(st.get("selected_id", -1))
        def_idx_str = str(m.get("default_entry", "1"))
        top_counter = 0
        node_rows = []
        for nd in nodes:
            nid = int(nd["id"])
            depth = int(nd.get("depth", 1))
            if depth == 1:
                top_counter += 1
            is_sel = nid == sel_id
            prefix = "  " * max(0, depth - 1)
            icon_c = ("\uf07c " if nd.get("expanded") else "\uf07b ") if nd.get("is_dir") else ""
            cell = InspectorCell(f"{prefix}{nd.get('title', '')}", f"cc_boot:sel_node:{nid}", selected=is_sel, icon=icon_c)

            path_disp = nd.get("path") or (t("cc_system.boot_dir_expanded") if nd.get("expanded") else t("cc_system.boot_dir_collapsed"))
            path_cell = Txt(path_disp[:32], role="val" if nd.get("path") else "schema")

            acts = []
            if nd.get("is_dir"):
                dir_lbl = t("cc_system.boot_dir_close") if nd.get("expanded") else t("cc_system.boot_dir_open")
                acts.append(ActionBtn(dir_lbl, f"cc_boot:toggle_dir:{nid}", tone="neutral", min_chars=5))
            elif depth == 1:
                acts.append(SelectPill(t("cc_system.boot_default_lbl"), f"cc_boot:set_default:{top_counter}", selected=(def_idx_str == str(top_counter))))
            acts.append(ActionBtn("↑", f"cc_boot:move_up:{nid}", tone="neutral", min_chars=1))
            acts.append(ActionBtn("↓", f"cc_boot:move_dn:{nid}", tone="neutral", min_chars=1))
            acts.append(ActionBtn("x", f"cc_boot:del_node:{nid}", tone="danger_soft" if len(nodes) > 1 else "muted", min_chars=1))
            node_rows.append([cell, path_cell, " ".join(acts)])

        if node_rows:
            box3.add_table(
                headers=[t("cc_system.boot_col_entry"), t("cc_system.boot_col_target"), t("cc_system.col_actions")],
                widths=[28, 30, 24],
                rows=node_rows,
                aligns=["left", "left", "right"],
            )

        sel_node = nodes[sel_id] if 0 <= sel_id < len(nodes) else None
        if sel_node is not None:
            box3.add_section(t("cc_system.boot_entry_insp"))
            box3.add_kv(
                t("cc_system.boot_fld_title"),
                InlineField(f"lim_node_title_{sel_id}", f"cc_boot:edit_node:title:{sel_id}", value=str(sel_node.get("title") or ""), width=34),
                right_markup=Txt(sel_node.get("protocol") or ("folder" if sel_node.get("is_dir") else "efi"), role="schema"),
            )
            box3.add_kv(
                t("cc_system.boot_fld_comment"),
                InlineField(f"lim_node_comment_{sel_id}", f"cc_boot:edit_node:comment:{sel_id}", value=str(sel_node.get("comment") or ""), placeholder=t("cc_system.boot_ph_optional"), empty_label=t("cc_system.boot_ph_optional"), width=38),
            )
            if not sel_node.get("is_dir"):
                box3.add_kv(
                    t("cc_system.boot_fld_path"),
                    InlineField(f"lim_node_path_{sel_id}", f"cc_boot:edit_node:path:{sel_id}", value=str(sel_node.get("path") or ""), width=38),
                )
                box3.add_kv(
                    t("cc_system.boot_fld_cmdline"),
                    InlineField(f"lim_node_cmdline_{sel_id}", f"cc_boot:edit_node:cmdline:{sel_id}", value=str(sel_node.get("cmdline") or ""), placeholder=t("cc_system.boot_ph_optional"), empty_label=t("cc_system.boot_ph_optional"), width=38),
                )

        cards.append(box3)
        return cards

    def handle_link(self, cc_panel, uri: str) -> bool:
        if uri == "cc_set:limine_edit":
            open_boot_config_in_editor(load_limine_studio_data()["conf_path"])
            if cc_panel and cc_panel.shell:
                cc_panel.shell.refresh_view()
            return True
        if not uri.startswith("cc_boot:"):
            return False
        sub = uri[len("cc_boot:"):]

        if sub == "apply":
            draft = STATE.get("telemetry", "limine_draft", None)
            if not isinstance(draft, dict):
                set_feedback("system", True, t("cc_system.limine_fb_no_changes"))
            else:
                conf_txt = render_limine_conf(draft)

                def _on_apply(opened: bool, rc: int, out: str):
                    if opened:
                        return
                    if rc == 0:
                        STATE.set("telemetry", "limine_draft", None)
                        STATE.set("telemetry", "limine_wp_preview_path", "")
                        set_feedback("system", True, t("cc_system.limine_fb_applied"))
                    else:
                        set_feedback("system", False, t("cc_system.limine_fb_err", p0=(out.splitlines()[-1] if out else "error")[:140]))

                run_boot_helper_async(cc_panel, "LIMINE", ["limine-apply-stdin"], stdin_data=conf_txt, timeout=25.0, on_done=_on_apply)
        elif sub == "reset":
            STATE.set("telemetry", "limine_draft", None)
            STATE.set("telemetry", "limine_wp_preview_path", "")
            set_feedback("system", True, t("cc_system.limine_fb_reset"))
        elif sub.startswith("preset:"):
            pid = sub.split(":", 1)[1]
            pres = LIMINE_THEME_PRESETS.get(pid)
            if pres:
                def _apply_pres(m, pr=pres):
                    for pk, pv in pr.items():
                        m[pk] = list(pv) if isinstance(pv, list) else pv
                _stage_limine_draft(_apply_pres)
        elif sub.startswith("to:"):
            v = sub.split(":", 1)[1]
            if v in ("0", "3", "5", "10", "no"):
                _stage_limine_draft(lambda m, val=v: m.__setitem__("timeout", val))
        elif sub == "toggle_remember":
            _stage_limine_draft(lambda m: m.__setitem__("remember_last_entry", not bool(m.get("remember_last_entry"))))
        elif sub == "toggle_verbose":
            _stage_limine_draft(lambda m: m.__setitem__("verbose", not bool(m.get("verbose"))))
        elif sub.startswith("res:"):
            rval = sub.split(":", 1)[1]
            _stage_limine_draft(lambda m, val=("" if rval == "auto" else rval): m.__setitem__("interface_resolution", val))
        elif sub.startswith("margin:"):
            try:
                mv = max(0, min(160, int(round(float(sub.split(":", 1)[1])))))
                _stage_limine_draft(lambda m, val=mv: m.__setitem__("term_margin", val))
                cc_panel.request_throttled_refresh()
                return True
            except ValueError:
                pass
        elif sub.startswith("margin_scroll:"):
            st = load_limine_studio_data()
            cur_m = int(st["model"].get("term_margin", 0))
            step = 8 if sub.endswith(":up") else -8
            _stage_limine_draft(lambda m, val=max(0, min(160, cur_m + step)): m.__setitem__("term_margin", val))
            cc_panel.request_throttled_refresh()
            return True
        elif sub.startswith("opacity:"):
            try:
                ov = max(0, min(100, int(round(float(sub.split(":", 1)[1])))))
                _stage_limine_draft(lambda m, val=ov: m.__setitem__("term_background_alpha_pct", val))
                cc_panel.request_throttled_refresh()
                return True
            except ValueError:
                pass
        elif sub.startswith("opacity_scroll:"):
            st = load_limine_studio_data()
            cur_o = int(st["model"].get("term_background_alpha_pct", 50))
            step = 10 if sub.endswith(":up") else -10
            _stage_limine_draft(lambda m, val=max(0, min(100, cur_o + step)): m.__setitem__("term_background_alpha_pct", val))
            cc_panel.request_throttled_refresh()
            return True
        elif sub == "wp_cycle_style":
            order = ("stretched", "centered", "tiled")
            st = load_limine_studio_data()
            cur_s = st["model"].get("wallpaper_style", "stretched")
            nxt = order[(order.index(cur_s) + 1) % len(order)] if cur_s in order else "stretched"
            _stage_limine_draft(lambda m, val=nxt: m.__setitem__("wallpaper_style", val))
        elif sub == "wp_clear":
            STATE.set("telemetry", "limine_wp_preview_path", "")
            _stage_limine_draft(lambda m: m.__setitem__("wallpaper", ""))
        elif sub == "wp_import":
            cc_panel.request_prompt("cc_boot_wp_path", t("cc_system.boot_prompt_wp_lbl"), "", title=t("cc_system.boot_prompt_wp_title"), completion="path_file", required=True)
            return True
        elif sub == "branding_open":
            st = load_limine_studio_data()
            start_inline_input(
                "limine_branding",
                shell=cc_panel.shell,
                trigger_uri=uri,
                initial_text=str(st["model"].get("interface_branding", "")),
                max_len=48,
                strip_leading_hash=False,
                uppercase=False,
                on_commit=lambda s: _stage_limine_draft(lambda m, v=s.strip(): m.__setitem__("interface_branding", v)),
            )
            return True
        elif sub.startswith("inline_col:"):
            ckey = sub.split(":", 1)[1]
            st = load_limine_studio_data()
            m = st["model"]
            if ckey in ("term_foreground", "term_foreground_bright", "term_background_rgb", "interface_branding_color", "backdrop"):
                init_hx = str(m.get(ckey, "#ffffff")).upper()
            elif ckey.startswith("pal_") and ckey[4:].isdigit() and 0 <= int(ckey[4:]) < 8:
                init_hx = str(m["term_palette"][int(ckey[4:])]).upper()
            else:
                return True

            def _commit_hx(raw_h: str, k=ckey):
                vh = norm_hex6(raw_h, "")
                if not vh:
                    set_feedback("system", False, t("cc_system.limine_fb_err", p0=raw_h))
                    return
                if k.startswith("pal_"):
                    i = int(k[4:])
                    _stage_limine_draft(lambda mod, idx=i, v=vh: mod["term_palette"].__setitem__(idx, v))
                else:
                    _stage_limine_draft(lambda mod, key=k, v=vh: mod.__setitem__(key, v))

            start_inline_input(
                f"cc_lim_col_{ckey}",
                shell=cc_panel.shell,
                trigger_uri=uri,
                initial_text=init_hx,
                max_len=7,
                strip_leading_hash=False,
                uppercase=True,
                validator=lambda s: bool(norm_hex6(s, "")),
                on_commit=_commit_hx,
            )
            return True
        elif sub.startswith("preview_sel:"):
            arg_id = sub.split(":", 1)[1]
            if arg_id.isdigit():
                nid = int(arg_id)
                st = load_limine_studio_data()
                nodes = st["model"]["nodes"]
                if 0 <= nid < len(nodes):
                    if nodes[nid].get("is_dir"):
                        _stage_limine_draft(lambda m, i=nid: m["nodes"][i].__setitem__("expanded", not bool(m["nodes"][i].get("expanded"))))
                    else:
                        STATE.set("telemetry", "limine_selected_id", nid)
        elif sub.startswith("sel_node:"):
            arg_id = sub.split(":", 1)[1]
            if arg_id.isdigit():
                STATE.set("telemetry", "limine_selected_id", int(arg_id))
        elif sub.startswith("toggle_dir:"):
            arg_id = sub.split(":", 1)[1]
            if arg_id.isdigit():
                nid = int(arg_id)
                _stage_limine_draft(lambda m, i=nid: m["nodes"][i].__setitem__("expanded", not bool(m["nodes"][i].get("expanded"))) if 0 <= i < len(m["nodes"]) else None)
        elif sub.startswith("set_default:"):
            arg_id = sub.split(":", 1)[1]
            if arg_id.isdigit():
                _stage_limine_draft(lambda m, v=arg_id: m.__setitem__("default_entry", v))
        elif sub.startswith("move_up:") or sub.startswith("move_dn:"):
            op, arg_id = sub.split(":", 1)
            if arg_id.isdigit():
                nid = int(arg_id)

                def _mv(m, i=nid, up=(op == "move_up")):
                    ns = m["nodes"]
                    j = i - 1 if up else i + 1
                    if 0 <= i < len(ns) and 0 <= j < len(ns):
                        ns[i], ns[j] = ns[j], ns[i]
                        STATE.set("telemetry", "limine_selected_id", j)

                _stage_limine_draft(_mv)
        elif sub.startswith("del_node:"):
            arg_id = sub.split(":", 1)[1]
            if arg_id.isdigit():
                nid = int(arg_id)
                _stage_limine_draft(lambda m, i=nid: m["nodes"].pop(i) if (0 <= i < len(m["nodes"]) and len(m["nodes"]) > 1) else None)
        elif sub.startswith("edit_node:"):
            _, fld, arg_id = sub.split(":", 2)
            if arg_id.isdigit() and fld in ("title", "comment", "path", "cmdline"):
                nid = int(arg_id)
                st = load_limine_studio_data()
                if 0 <= nid < len(st["model"]["nodes"]):
                    cur_v = str(st["model"]["nodes"][nid].get(fld, ""))
                    start_inline_input(
                        f"lim_node_{fld}_{nid}",
                        shell=cc_panel.shell,
                        trigger_uri=uri,
                        initial_text=cur_v,
                        max_len=140,
                        strip_leading_hash=False,
                        uppercase=False,
                        validator=lambda s, f=fld: bool(s.strip()) if f in ("title", "path") else True,
                        on_commit=lambda s, i=nid, f=fld: _stage_limine_draft(lambda m: m["nodes"][i].__setitem__(f, s.strip()) if 0 <= i < len(m["nodes"]) else None),
                    )
                    return True
        elif sub == "add_entry":
            cc_panel.request_prompt("cc_boot_add_title", t("cc_system.boot_prompt_add_lbl"), "", title=t("cc_system.boot_prompt_add_title"), required=True)
            return True
        else:
            return False

        if cc_panel and cc_panel.shell:
            cc_panel.shell.refresh_view()
        return True

    def handle_prompt(self, cc_panel, action_id: str, text: str) -> bool:
        if action_id == "cc_boot_wp_path":
            wp_p = str(text or "").strip()
            if not wp_p or ".." in wp_p or not os.path.isfile(wp_p):
                set_feedback("system", False, t("cc_system.limine_fb_err", p0=wp_p or "missing file"))
                return True

            def _on_wp(opened: bool, rc: int, out: str, src_f=wp_p):
                if opened:
                    return
                if rc == 0 and "WALLPAPER_OK|" in out:
                    parts = out.splitlines()[-1].split("|")
                    wp_val = parts[1] if len(parts) > 1 else ""
                    wp_name = parts[2] if len(parts) > 2 else os.path.basename(src_f)
                    if wp_val:
                        STATE.set("telemetry", "limine_wp_preview_path", src_f)
                        _stage_limine_draft(lambda m, val=wp_val: m.__setitem__("wallpaper", val))
                    set_feedback("system", True, t("cc_system.limine_fb_wp_staged", p0=wp_name))
                else:
                    set_feedback("system", False, t("cc_system.limine_fb_err", p0=(out.splitlines()[-1] if out else "error")[:140]))

            run_boot_helper_async(cc_panel, "WALL", ["limine-wallpaper-stdin"], stdin_data=f"{wp_p}\n", timeout=25.0, on_done=_on_wp)
            return True
        if action_id == "cc_boot_add_title":
            title_s = str(text or "").strip()
            if not title_s:
                return True
            cc_panel.request_prompt(
                f"cc_boot_add_path|{title_s}",
                t("cc_system.boot_prompt_path_lbl", p0=title_s),
                "boot():/EFI/Linux/",
                title=t("cc_system.boot_prompt_add_title"),
                required=True,
            )
            return True
        if action_id.startswith("cc_boot_add_path|"):
            title_s = action_id.split("|", 1)[1].strip()
            path_s = str(text or "").strip()
            if not title_s or not path_s:
                return True

            def _add_n(m, tt=title_s, pp=path_s):
                nodes = m["nodes"]
                nodes.append({
                    "id": len(nodes),
                    "depth": 1,
                    "expanded": False,
                    "is_dir": False,
                    "title": tt,
                    "comment": "",
                    "protocol": "efi",
                    "path_key": "path",
                    "path": pp,
                    "cmdline": "",
                    "extra_lines": [],
                })
                STATE.set("telemetry", "limine_selected_id", len(nodes) - 1)

            _stage_limine_draft(_add_n)
            set_feedback("system", True, t("cc_system.limine_fb_entry_added", p0=title_s))
            if cc_panel and cc_panel.shell:
                cc_panel.shell.refresh_view()
            return True
        return False
