#!/usr/bin/env python3
"""NC-Bar JSONC config, CSS loader & dynamic focus styling."""

import json
import os

from core.config import (
    THEME,
    _load_waybar_compat,
    _parse_rgba_components,
    ensure_bar_config_seeded,
    get_bar_animations_enabled,
    get_bar_bg_opacity_pct,
    get_bar_focus_ring_style,
    get_bar_font_size_px,
    get_bar_font_sync_ui,
    get_bar_layout_style,
    get_bar_media_bg_opacity_pct,
    get_bar_pill_opacity_pct,
    get_bar_pill_style,
    get_bar_sync_color,
    get_bar_sync_opacity,
    get_bar_window_bg_opacity_pct,
    get_surface_bg_hex,
    get_waybar_compat_enabled,
    get_window_opacity,
    resolve_bar_file,
    strip_jsonc_comments,
)
from core.paths import find_package_file


def load_bar_config(config_dir: str | None = None) -> dict:
    """Load `config.jsonc` from `~/.config/ncui/bar/` (with optional Waybar/packaged fallback)."""
    candidates: list[str] = []
    if config_dir:
        cdir = str(config_dir).strip()
        candidates.extend([os.path.join(cdir, "config.jsonc"), os.path.join(cdir, "config")])
    else:
        ensure_bar_config_seeded()
        resolved = resolve_bar_file("config.jsonc")
        if resolved:
            candidates.append(resolved)
    pkg_cfg = find_package_file("config", "bar", "config.jsonc")
    if pkg_cfg and pkg_cfg not in candidates:
        candidates.append(pkg_cfg)

    for path in candidates:
        if path and os.path.isfile(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    parsed = json.loads(strip_jsonc_comments(f.read()))
                if isinstance(parsed, dict):
                    return parsed
            except Exception:
                pass
    return {
        "layer": "top",
        "position": "top",
        "height": 36,
        "spacing": 2,
        "margin-top": 4,
        "margin-bottom": 0,
        "margin-left": 4,
        "margin-right": 4,
        "modules-left": ["niri/workspaces", "niri/window", "custom/media"],
        "modules-center": ["custom/settings", "custom/calendar", "custom/notifications"],
        "modules-right": ["custom/audio", "custom/netcycle", "custom/session"],
        "custom/settings": {"format": "\uf013", "on-click": "nc-ctl settings"},
    }


def resolve_bar_css(config_dir: str | None = None) -> str:
    """Load active bar CSS (adapting Waybar selectors if compat is active) + focus ring."""
    css_parts: list[str] = ["window#nc-bar {\n    background-color: rgba(8, 10, 15, 0.86);\n}"]
    candidates: list[str] = []
    if config_dir:
        candidates.append(os.path.join(str(config_dir).strip(), "style.css"))
    else:
        ensure_bar_config_seeded()
        resolved = resolve_bar_file("style.css")
        if resolved:
            candidates.append(resolved)
    pkg_css = find_package_file("config", "bar", "style.css") or ""
    if pkg_css and pkg_css not in candidates:
        candidates.append(pkg_css)

    wb = _load_waybar_compat() if get_waybar_compat_enabled() else None
    for path in candidates:
        if path and os.path.isfile(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    raw_css = f.read()
                if wb is not None:
                    raw_css = wb.adapt_waybar_css_for_ncbar(raw_css)
                css_parts.append(raw_css)
                break
            except Exception:
                pass

    cols = THEME.get("colors", {})
    typo = THEME.get("typography", {})
    intent_hex = str(cols.get("intent", "#00f0ff") or "#00f0ff")
    intent_bg = str(cols.get("intent_bg", "#002b36") or "#002b36")
    focus_hex = str(cols.get("focus", "#ffffff") or "#ffffff")
    ir, ig, ib, _ = _parse_rgba_components(intent_hex)
    br, bg, bb, _ = _parse_rgba_components(intent_bg)

    surf_hex = get_surface_bg_hex() if get_bar_sync_color() else str(cols.get("bar_bg") or get_surface_bg_hex())
    sr, sg, sb, _ = _parse_rgba_components(surf_hex)
    bar_alpha = get_window_opacity() if get_bar_sync_opacity() else (get_bar_bg_opacity_pct() / 100.0)
    bar_alpha = max(0.05, min(1.0, float(bar_alpha)))

    pill_hex = str(cols.get("bar_pill_bg") or cols.get("structure_bg") or "#141824")
    pr, pg, pb, _ = _parse_rgba_components(pill_hex)
    pill_style = get_bar_pill_style()
    pill_alpha = 0.0 if pill_style == "flat" else max(0.0, min(1.0, get_bar_pill_opacity_pct() / 100.0))
    layout_st = get_bar_layout_style()
    bar_rad = "0px" if layout_st == "docked" else {"pill": "50px", "rounded": "12px"}.get(pill_style, "0px")
    pill_rad = {"pill": "50px", "rounded": "10px", "flat": "6px"}.get(pill_style, "0px")
    ws_rad = {"pill": "999px", "rounded": "10px", "flat": "6px"}.get(pill_style, "0px")

    bar_font_px = get_bar_font_size_px()
    font_rule = ""
    if get_bar_font_sync_ui():
        ff = str(typo.get("font_family") or "Courier").replace("'", "")
        font_rule = f"font-family: '{ff}', 'Font Awesome 6 Free', 'Font Awesome 6 Brands', 'Symbols Nerd Font', monospace;\n    "

    anim_off_css = "" if get_bar_animations_enabled() else "\nwindow#nc-bar * {\n    transition: none;\n    animation: none;\n}\n"
    pill_bg_css = "transparent" if pill_style == "flat" else f"rgba({pr}, {pg}, {pb}, {pill_alpha:.2f})"
    ws_bg_css = "transparent" if pill_style == "flat" else f"rgba({pr}, {pg}, {pb}, {min(1.0, pill_alpha + 0.18):.2f})"
    win_op = get_bar_window_bg_opacity_pct()
    med_op = get_bar_media_bg_opacity_pct()
    win_bg_css = "transparent" if (pill_style == "flat" or win_op <= 0) else f"rgba({pr}, {pg}, {pb}, {win_op / 100.0:.2f})"
    med_bg_css = "transparent" if (pill_style == "flat" or med_op <= 0) else f"rgba({pr}, {pg}, {pb}, {med_op / 100.0:.2f})"

    ring_st = get_bar_focus_ring_style()
    if ring_st == "border":
        focus_body = (
            f"background-image: none;\n"
            f"    background-color: rgba({br}, {bg}, {bb}, 0.90);\n"
            f"    color: {focus_hex};\n"
            f"    border: 2px solid {intent_hex};\n"
            f"    box-shadow: none;\n"
            f"    text-shadow: none;"
        )
    elif ring_st == "solid":
        focus_body = (
            f"background-image: none;\n"
            f"    background-color: {intent_hex};\n"
            f"    color: #080a0f;\n"
            f"    border: none;\n"
            f"    box-shadow: none;\n"
            f"    text-shadow: none;"
        )
    else:
        focus_body = (
            f"background-image: none;\n"
            f"    background-color: rgba({br}, {bg}, {bb}, 0.96);\n"
            f"    color: {focus_hex};\n"
            f"    border: 2px solid {intent_hex};\n"
            f"    box-shadow: inset 0 0 0 1px rgba({ir}, {ig}, {ib}, 0.95), 0 0 8px rgba({ir}, {ig}, {ib}, 0.55);\n"
            f"    text-shadow: 0 0 6px rgba({ir}, {ig}, {ib}, 0.85);"
        )

    bar_cfg = load_bar_config(config_dir=config_dir)
    bar_h = max(20, min(64, int(bar_cfg.get("height") or 30)))
    v_mar = max(1, min(6, (bar_h - 22) // 4))
    v_pad = max(0, min(6, (bar_h - 24) // 5))
    ws_btn_min_h = max(12, bar_h - (2 * v_mar) - (2 * v_pad) - 2)

    focus_css = f"""
/* NC-Bar Live Aesthetic Overrides & Keyboard Focus Ring */
window#nc-bar {{
    min-height: {bar_h}px;
    background-color: rgba({sr}, {sg}, {sb}, {bar_alpha:.2f});
    border-radius: {bar_rad};
}}
window#nc-bar,
window#nc-bar * {{
    {font_rule}font-size: {bar_font_px}px;
}}
#workspaces {{
    background-color: {ws_bg_css};
    border-radius: {ws_rad};
    margin-top: {v_mar}px;
    margin-bottom: {v_mar}px;
    padding-top: {v_pad}px;
    padding-bottom: {v_pad}px;
}}
#workspaces button {{
    min-height: {ws_btn_min_h}px;
    border-radius: {ws_rad};
    margin-top: {max(1, v_mar - 1)}px;
    margin-bottom: {max(1, v_mar - 1)}px;
    padding-top: {max(0, v_pad - 1)}px;
    padding-bottom: {max(0, v_pad - 1)}px;
}}
#workspaces.ws-single-mode {{
    background-color: transparent;
    border-radius: 0px;
    margin: 0px;
    padding: 0px;
}}
#workspaces.ws-single-mode button.ws-single {{
    min-height: 0px;
    border-radius: {pill_rad};
    margin: {v_mar}px 4px;
    padding: {v_pad}px 14px;
}}
#clock,
#cpu,
#memory,
#custom-settings,
.module-nc {{
    border-radius: {pill_rad};
    background-color: {pill_bg_css};
    margin-top: {v_mar}px;
    margin-bottom: {v_mar}px;
    padding-top: {v_pad}px;
    padding-bottom: {v_pad}px;
}}
label.module {{
    margin-top: {v_mar}px;
    margin-bottom: {v_mar}px;
    padding-top: {v_pad}px;
    padding-bottom: {v_pad}px;
}}
#window {{
    border-radius: {pill_rad};
    background-color: {win_bg_css};
    margin-top: {v_mar}px;
    margin-bottom: {v_mar}px;
    padding-top: {v_pad}px;
    padding-bottom: {v_pad}px;
}}
#custom-media {{
    border-radius: {pill_rad};
    background-color: {med_bg_css};
    margin-top: {v_mar}px;
    margin-bottom: {v_mar}px;
    padding-top: {v_pad}px;
    padding-bottom: {v_pad}px;
}}
label.module.nc-glow-static,
.module-nc.nc-glow-static {{
    background-clip: padding-box;
    color: #f7f5fa;
    background-color: rgba(255, 184, 0, 0.42);
    background-image: radial-gradient(ellipse closest-side at center, rgba(255, 184, 0, 0.72) 0%, rgba(255, 184, 0, 0.34) 65%, rgba(255, 184, 0, 0.10) 100%);
    box-shadow: 0 0 2px 0 rgba(255, 184, 0, 0.55), inset 0 0 6px 0 rgba(255, 184, 0, 0.60);
    text-shadow: 0 0 6px rgba(255, 184, 0, 0.85);
}}
label.module.nc-glow-subtle,
.module-nc.nc-glow-subtle {{
    background-clip: padding-box;
    color: #f7f5fa;
    background-color: rgba(255, 184, 0, 0.16);
    background-image: none;
    box-shadow: inset 0 0 0 1px rgba(255, 184, 0, 0.48), inset 0 0 4px 0 rgba(255, 184, 0, 0.25);
}}
label.module.nc-glow-crit-static,
.module-nc.nc-glow-crit-static {{
    background-clip: padding-box;
    color: #f7f5fa;
    background-color: rgba(255, 30, 56, 0.28);
    background-image: radial-gradient(ellipse closest-side at center, rgba(255, 30, 56, 0.44) 0%, rgba(255, 30, 56, 0.18) 65%, rgba(255, 30, 56, 0.0) 100%);
    box-shadow: 0 0 2px 0 rgba(255, 30, 56, 0.45), inset 0 0 5px 0 rgba(255, 30, 56, 0.48);
    text-shadow: 0 0 6px rgba(255, 30, 56, 0.85);
}}
{anim_off_css}.module.nc-kbd-focus,
label.module.nc-kbd-focus,
#nc-bar label.nc-kbd-focus,
#nc-bar button.nc-kbd-focus,
#nc-bar .nc-kbd-focus {{
    {focus_body}
}}
"""
    css_parts.append(focus_css)
    return "\n".join(css_parts)
