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
    get_bar_hover_brightness_pct,
    get_bar_hover_tint_pct,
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
        "modules-center": ["custom/settings"],
        "modules-right": ["custom/audio", "custom/netcycle", "custom/session"],
        "custom/settings": {"class": "module-nc", "format": "\uf013", "on-click": "nc-ctl settings"},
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
        font_rule = f"font-family: '{ff}', 'DejaVu Sans Mono', 'Liberation Mono', monospace, 'Symbols Nerd Font';\n    "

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

    tight_h = max(24, int(round(bar_h * 0.82)))
    tight_font = max(10, int(round(bar_font_px * 0.85)))
    tight_vmar = max(1, min(4, (tight_h - 20) // 4))
    tight_ws_h = max(12, tight_h - (2 * tight_vmar) - 2)

    comp_h = max(26, int(round(bar_h * 0.90)))
    comp_font = max(11, int(round(bar_font_px * 0.92)))
    comp_vmar = max(1, min(5, (comp_h - 22) // 4))
    comp_ws_h = max(14, comp_h - (2 * comp_vmar) - 2)

    uhd_h = min(60, int(round(bar_h * 1.23)))
    uhd_font = min(22, int(round(bar_font_px * 1.23)))
    uhd_vmar = max(2, min(7, (uhd_h - 24) // 4))
    uhd_vpad = max(1, min(7, (uhd_h - 26) // 5))
    uhd_ws_h = max(18, uhd_h - (2 * uhd_vmar) - (2 * uhd_vpad) - 2)

    uhd_hi_h = min(64, int(round(bar_h * 1.38)))
    uhd_hi_font = min(24, int(round(bar_font_px * 1.38)))
    uhd_hi_vmar = max(2, min(8, (uhd_hi_h - 24) // 4))
    uhd_hi_vpad = max(1, min(8, (uhd_hi_h - 26) // 5))
    uhd_hi_ws_h = max(20, uhd_hi_h - (2 * uhd_hi_vmar) - (2 * uhd_hi_vpad) - 2)

    def _tier_pill_rules(cls_name: str, h_px: int, f_px: int, vm: int, vp: int, hp: int, hm: int, w_h: int) -> str:
        p = f"window#nc-bar.{cls_name}"
        pills = ",\n".join(
            f"{p} {sel}"
            for sel in (
                ".module-nc", ".module-nc-media", "#window",
                "#clock", "#cpu", "#memory", "label.module",
            )
        )
        return f"""{p} {{
    min-height: {h_px}px;
}}
{p},
{p} * {{
    font-size: {f_px}px;
}}
{p} #workspaces {{
    margin: {vm}px {max(2, hm + 1)}px;
    padding: {vp}px {max(4, hp // 2)}px;
}}
{p} #workspaces button {{
    min-width: {max(14, w_h - 2)}px;
    min-height: {w_h}px;
    margin: {max(1, vm - 1)}px {max(2, hm + 1)}px;
    padding: {max(0, vp - 1)}px {max(4, hp // 2)}px;
}}
{p} #workspaces.ws-single-mode button.ws-single {{
    margin: {vm}px {max(2, hm + 1)}px;
    padding: {vp}px {hp + 2}px;
}}
{pills} {{
    margin: {vm}px {hm}px;
    padding: {vp}px {hp}px;
}}
{p} #custom-calendar {{
    margin-left: {max(3, hm * 2)}px;
    margin-right: {max(3, hm * 2)}px;
}}"""

    density_css = "\n".join([
        _tier_pill_rules("bar-tight", tight_h, tight_font, tight_vmar, 0, 7, 1, tight_ws_h),
        _tier_pill_rules("bar-compact", comp_h, comp_font, comp_vmar, 0, 10, 2, comp_ws_h),
        _tier_pill_rules("bar-uhd", uhd_h, uhd_font, uhd_vmar, uhd_vpad, 18, 4, uhd_ws_h),
        _tier_pill_rules("bar-uhd-hi", uhd_hi_h, uhd_hi_font, uhd_hi_vmar, uhd_hi_vpad, 20, 5, uhd_hi_ws_h),
    ])

    hover_bright = get_bar_hover_brightness_pct()
    hover_tint = get_bar_hover_tint_pct()
    accent_hex = intent_hex if get_bar_sync_color() else str(cols.get("bar_accent") or intent_hex)
    ar, ag, ab, _ = _parse_rgba_components(accent_hex)
    bar_fg_hex = str(cols.get("focus_val") if get_bar_sync_color() else (cols.get("bar_fg") or focus_hex))
    fgr, fgg, fgb, _ = _parse_rgba_components(bar_fg_hex)
    inactive_hex = str(cols.get("inactive") or "#59665f")
    bar_act_hex = str(cols.get("vitality") if get_bar_sync_color() else (cols.get("bar_active") or "#00e5c3"))
    bar_warn_hex = str(cols.get("attention") if get_bar_sync_color() else (cols.get("bar_warn") or "#ffd026"))
    bar_crit_hex = str(cols.get("fault") if get_bar_sync_color() else (cols.get("bar_crit") or "#ff1e38"))
    wr, wg, wb_c, _ = _parse_rgba_components(bar_warn_hex)
    cr, cg, cb, _ = _parse_rgba_components(bar_crit_hex)

    hover_targets = ",\n".join((
        "window#nc-bar .module-nc.nc-hover",
        "window#nc-bar .module-nc:hover",
        "window#nc-bar .module-nc.nc-dim.nc-hover",
        "window#nc-bar .module-nc.muted.nc-hover",
        "window#nc-bar .module-nc.online.nc-hover",
        "window#nc-bar .module-nc.printing.nc-hover",
        "window#nc-bar .module-nc.on-battery.nc-hover",
        "window#nc-bar .module-nc.warn.nc-hover",
        "window#nc-bar .module-nc.offline.nc-hover",
        "window#nc-bar .module-nc.crit.nc-hover",
        "window#nc-bar .module-nc.nc-glow.nc-hover",
        "window#nc-bar .module-nc.module-nc-alert.nc-hover",
        "window#nc-bar .module-nc.nc-glow-static.nc-hover",
        "window#nc-bar .module-nc.nc-glow-subtle.nc-hover",
        "window#nc-bar .module-nc.nc-glow-crit.nc-hover",
        "window#nc-bar .module-nc.nc-glow-crit-static.nc-hover",
        "window#nc-bar #custom-disk_sync.flushing.nc-hover",
        "window#nc-bar #custom-disk_sync.sync-wait.nc-hover",
        "window#nc-bar .module-nc-media.nc-hover",
        "window#nc-bar #window.nc-hover",
        "window#nc-bar #clock.nc-hover",
        "window#nc-bar #clock:hover",
        "window#nc-bar #cpu.nc-hover",
        "window#nc-bar #cpu:hover",
        "window#nc-bar #memory.nc-hover",
        "window#nc-bar #memory:hover",
        "window#nc-bar #workspaces button:hover",
        "window#nc-bar #workspaces button.active:hover",
        "window#nc-bar #workspaces button.focused:hover",
    ))
    if hover_bright <= 0:
        hover_css = f"""window#nc-bar .module-nc.nc-hover,
window#nc-bar .module-nc:hover,
window#nc-bar #clock.nc-hover,
window#nc-bar #clock:hover,
window#nc-bar #cpu.nc-hover,
window#nc-bar #cpu:hover,
window#nc-bar #memory.nc-hover,
window#nc-bar #memory:hover {{
    background-color: {pill_bg_css};
    color: {bar_fg_hex};
    background-image: none;
    border: none;
    box-shadow: none;
    text-shadow: none;
}}
window#nc-bar #workspaces button:hover {{
    background-color: transparent;
    background-image: none;
    border: none;
    box-shadow: none;
}}"""
    else:
        b = hover_bright / 100.0
        ht = hover_tint / 100.0
        tr = round(235 * (1.0 - ht) + ar * ht)
        tg = round(240 * (1.0 - ht) + ag * ht)
        tb = round(248 * (1.0 - ht) + ab * ht)
        lift = 0.08 + 0.34 * b
        hr = round(pr + (tr - pr) * lift)
        hg = round(pg + (tg - pg) * lift)
        hb = round(pb + (tb - pb) * lift)
        h_alpha = min(0.95, max(0.16 + 0.32 * b, pill_alpha + 0.10 + 0.24 * b))
        fg_mix = min(1.0, (0.20 + 0.55 * b) * (0.25 + 0.75 * ht))
        hfr = round(fgr + (tr - fgr) * fg_mix)
        hfg = round(fgg + (tg - fgg) * fg_mix)
        hfb = round(fgb + (tb - fgb) * fg_mix)
        sheen_a = min(0.38, 0.06 + 0.24 * b)
        ring_a = min(0.75, (0.12 + 0.48 * b) * (0.35 + 0.65 * ht))
        glow_a = min(0.45, (0.05 + 0.28 * b) * (0.30 + 0.70 * ht))
        t_glow_a = min(0.85, (0.18 + 0.55 * b) * (0.40 + 0.60 * ht))
        t_glow_r = int(round(3 + 6 * b))
        hover_css = f"""{hover_targets} {{
    background-color: rgba({hr}, {hg}, {hb}, {h_alpha:.2f});
    background-image: radial-gradient(ellipse closest-side at center, rgba({tr}, {tg}, {tb}, {sheen_a:.2f}) 0%, rgba({tr}, {tg}, {tb}, 0.00) 100%);
    color: rgb({hfr}, {hfg}, {hfb});
    border: none;
    box-shadow: inset 0 0 0 1px rgba({tr}, {tg}, {tb}, {ring_a:.2f}), inset 0 0 8px rgba({tr}, {tg}, {tb}, {glow_a:.2f});
    text-shadow: 0 0 {t_glow_r}px rgba({tr}, {tg}, {tb}, {t_glow_a:.2f});
    animation: none;
}}"""

    focus_css = f"""
/* NC-Bar Live Aesthetic Overrides & Keyboard Focus Ring */
window#nc-bar {{
    min-height: {bar_h}px;
    background-color: rgba({sr}, {sg}, {sb}, {bar_alpha:.2f});
    color: {bar_fg_hex};
    border-radius: {bar_rad};
}}
window#nc-bar,
window#nc-bar * {{
    {font_rule}font-size: {bar_font_px}px;
}}
#workspaces {{
    background-color: {ws_bg_css};
    border-radius: {ws_rad};
    margin: {v_mar}px 4px;
    padding: {v_pad}px 6px;
}}
#workspaces button {{
    min-height: {ws_btn_min_h}px;
    border-radius: {ws_rad};
    margin: {max(1, v_mar - 1)}px 4px;
    padding: {max(0, v_pad - 1)}px 6px;
}}
#workspaces button.active,
#workspaces button.focused {{
    background-clip: padding-box;
    color: {focus_hex};
    background-color: rgba({ar}, {ag}, {ab}, 0.58);
    background-image: radial-gradient(ellipse closest-side at center, rgba({ar}, {ag}, {ab}, 0.90) 0%, rgba({ar}, {ag}, {ab}, 0.52) 65%, rgba({ar}, {ag}, {ab}, 0.14) 100%);
    box-shadow: 0 0 2px 0 rgba({ar}, {ag}, {ab}, 0.70), inset 0 0 8px 0 rgba({ar}, {ag}, {ab}, 0.75);
    text-shadow: 0 0 8px rgba({ar}, {ag}, {ab}, 1.0);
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
window#nc-bar .module-nc,
window#nc-bar #clock,
window#nc-bar #cpu,
window#nc-bar #memory {{
    border-radius: {pill_rad};
    background-color: {pill_bg_css};
    color: {bar_fg_hex};
    font-weight: 600;
    background-image: none;
    border: none;
    box-shadow: none;
    text-shadow: none;
    margin: {v_mar}px 4px;
    padding: {v_pad}px 16px;
}}
window#nc-bar #custom-calendar {{
    margin-left: 10px;
    margin-right: 10px;
}}
window#nc-bar .module-nc-error {{
    color: {bar_crit_hex};
    background-color: rgba({cr}, {cg}, {cb}, 0.16);
    box-shadow: inset 0 0 0 1px rgba({cr}, {cg}, {cb}, 0.65);
}}
label.module {{
    margin-top: {v_mar}px;
    margin-bottom: {v_mar}px;
    padding-top: {v_pad}px;
    padding-bottom: {v_pad}px;
}}
window#nc-bar #window {{
    border-radius: {pill_rad};
    background-color: {win_bg_css};
    color: {bar_fg_hex};
    font-weight: 600;
    border: none;
    margin: {v_mar}px 4px;
    padding: {v_pad}px 16px;
}}
window#nc-bar .module-nc-media,
window#nc-bar #custom-media {{
    border-radius: {pill_rad};
    background-color: {med_bg_css};
    color: {bar_fg_hex};
    font-weight: 600;
    border: none;
    margin: {v_mar}px 4px;
    padding: {v_pad}px 16px;
}}
window#nc-bar .module-nc.nc-dim,
window#nc-bar .module-nc.muted {{
    color: {inactive_hex};
}}
window#nc-bar .module-nc.online {{
    color: {bar_act_hex};
}}
window#nc-bar .module-nc.printing {{
    color: {bar_warn_hex};
}}
window#nc-bar .module-nc.on-battery,
window#nc-bar .module-nc.warn,
window#nc-bar #custom-disk_sync.flushing {{
    color: {bar_warn_hex};
    background-color: rgba({wr}, {wg}, {wb_c}, 0.16);
    box-shadow: inset 0 0 0 1px rgba({wr}, {wg}, {wb_c}, 0.40);
}}
window#nc-bar #custom-disk_sync.sync-wait {{
    color: {bar_warn_hex};
    background-color: rgba({wr}, {wg}, {wb_c}, 0.24);
    box-shadow: inset 0 0 0 1px rgba({wr}, {wg}, {wb_c}, 0.58);
}}
window#nc-bar .module-nc.offline,
window#nc-bar .module-nc.crit {{
    color: {bar_crit_hex};
    background-color: rgba({cr}, {cg}, {cb}, 0.16);
    box-shadow: inset 0 0 0 1px rgba({cr}, {cg}, {cb}, 0.45);
}}
window#nc-bar .module-nc.nc-glow,
window#nc-bar .module-nc.module-nc-alert {{
    background-clip: padding-box;
    color: {focus_hex};
    background-color: rgba({ar}, {ag}, {ab}, 0.45);
    background-image: radial-gradient(ellipse closest-side at center, rgba({ar}, {ag}, {ab}, 0.78) 0%, rgba({ar}, {ag}, {ab}, 0.38) 65%, rgba({ar}, {ag}, {ab}, 0.10) 100%);
    box-shadow: 0 0 2px 0 rgba({ar}, {ag}, {ab}, 0.60), inset 0 0 6px 0 rgba({ar}, {ag}, {ab}, 0.65);
    text-shadow: 0 0 8px rgba({ar}, {ag}, {ab}, 0.95);
    animation-name: nc-glow-pulse;
    animation-duration: 2.4s;
    animation-timing-function: ease-in-out;
    animation-iteration-count: infinite;
}}
window#nc-bar label.module.nc-glow-static,
window#nc-bar .module-nc.nc-glow-static {{
    background-clip: padding-box;
    color: {focus_hex};
    background-color: rgba({ar}, {ag}, {ab}, 0.42);
    background-image: radial-gradient(ellipse closest-side at center, rgba({ar}, {ag}, {ab}, 0.72) 0%, rgba({ar}, {ag}, {ab}, 0.34) 65%, rgba({ar}, {ag}, {ab}, 0.10) 100%);
    box-shadow: 0 0 2px 0 rgba({ar}, {ag}, {ab}, 0.55), inset 0 0 6px 0 rgba({ar}, {ag}, {ab}, 0.60);
    text-shadow: 0 0 6px rgba({ar}, {ag}, {ab}, 0.85);
}}
window#nc-bar label.module.nc-glow-subtle,
window#nc-bar .module-nc.nc-glow-subtle {{
    background-clip: padding-box;
    color: {focus_hex};
    background-color: rgba({ar}, {ag}, {ab}, 0.16);
    background-image: none;
    box-shadow: inset 0 0 0 1px rgba({ar}, {ag}, {ab}, 0.48), inset 0 0 4px 0 rgba({ar}, {ag}, {ab}, 0.25);
}}
window#nc-bar .module-nc.nc-glow-crit,
window#nc-bar .module-nc.low-battery {{
    background-clip: padding-box;
    color: {focus_hex};
    background-color: rgba({cr}, {cg}, {cb}, 0.24);
    background-image: radial-gradient(ellipse closest-side at center, rgba({cr}, {cg}, {cb}, 0.42) 0%, rgba({cr}, {cg}, {cb}, 0.16) 65%, rgba({cr}, {cg}, {cb}, 0.0) 100%);
    box-shadow: 0 0 2.5px 0 rgba({cr}, {cg}, {cb}, 0.45), inset 0 0 5px 0 rgba({cr}, {cg}, {cb}, 0.45);
    text-shadow: 0 0 6px rgba({cr}, {cg}, {cb}, 0.85);
    animation-name: nc-glow-crit;
    animation-duration: 1.8s;
    animation-timing-function: ease-in-out;
    animation-iteration-count: infinite;
}}
window#nc-bar label.module.nc-glow-crit-static,
window#nc-bar .module-nc.nc-glow-crit-static {{
    background-clip: padding-box;
    color: {focus_hex};
    background-color: rgba({cr}, {cg}, {cb}, 0.28);
    background-image: radial-gradient(ellipse closest-side at center, rgba({cr}, {cg}, {cb}, 0.44) 0%, rgba({cr}, {cg}, {cb}, 0.18) 65%, rgba({cr}, {cg}, {cb}, 0.0) 100%);
    box-shadow: 0 0 2px 0 rgba({cr}, {cg}, {cb}, 0.45), inset 0 0 5px 0 rgba({cr}, {cg}, {cb}, 0.48);
    text-shadow: 0 0 6px rgba({cr}, {cg}, {cb}, 0.85);
}}
/* Per-Monitor Progressive Density & UHD Cell Tiers */
{density_css}

{hover_css}

window#nc-bar .module-nc-empty,
window#nc-bar .module-nc.module-nc-empty,
window#nc-bar .module-nc-media-empty,
window#nc-bar .module-nc-media.module-nc-media-empty,
window#nc-bar .module-nc.empty {{
    padding: 0px;
    margin: 0px;
    min-width: 0px;
    background: transparent;
    background-color: transparent;
    box-shadow: none;
}}
{anim_off_css}.module.nc-kbd-focus,
label.module.nc-kbd-focus,
window#nc-bar label.nc-kbd-focus,
window#nc-bar button.nc-kbd-focus,
window#nc-bar .module-nc.nc-kbd-focus,
window#nc-bar .nc-kbd-focus {{
    {focus_body}
}}
"""
    css_parts.append(focus_css)
    return "\n".join(css_parts)
