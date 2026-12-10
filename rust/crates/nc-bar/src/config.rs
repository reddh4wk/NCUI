//! NC-Bar configuration, theme TOML reader, JSONC loader, and dynamic GTK4 CSS generator.

use nc_common::color::parse_rgba_components;
use nc_common::jsonc::parse_jsonc;
use nc_common::paths::{ncui_cache_dir, ncui_config_dir, xdg_config_home};
use serde_json::{json, Value};
use std::fs;
use std::path::{Path, PathBuf};

#[derive(Debug, Clone)]
pub struct BarStyle {
    pub pill_style: String,
    pub layout_style: String,
    pub center_mode: String,
    pub focus_ring_style: String,
    pub workspace_style: String,
    pub workspace_icon_style: String,
    pub workspace_count: usize,
    pub sync_color: bool,
    pub sync_opacity: bool,
    pub font_sync_ui: bool,
    pub animations: bool,
    pub waybar_compat: bool,
    pub bg_opacity_pct: f64,
    pub pill_opacity_pct: f64,
    pub window_bg_opacity_pct: f64,
    pub media_bg_opacity_pct: f64,
    pub hover_brightness_pct: f64,
    pub hover_tint_pct: f64,
    pub font_size_px: i32,
    pub icon_size_pct: i32,
    pub font_family: String,
    pub window_opacity: f64,
    pub surface_bg: String,
    pub intent: String,
    pub intent_bg: String,
    pub focus: String,
    pub focus_val: String,
    pub inactive: String,
    pub vitality: String,
    pub attention: String,
    pub fault: String,
    pub structure_bg: String,
    pub bar_bg: String,
    pub bar_pill_bg: String,
    pub bar_accent: String,
    pub bar_fg: String,
    pub bar_active: String,
    pub bar_warn: String,
    pub bar_crit: String,
    pub disk_sync_bar_mode: String,
    pub disk_sync_btn_width: i32,
    pub disk_sync_bar_width: i32,
    pub disk_sync_show_text: bool,
    pub disk_sync_threshold_mb: u64,
    pub network_show_bar_speed: bool,
    pub audio_show_bar_pct: bool,
    pub ups_enabled: bool,
    pub ups_host: String,
    pub ups_port: u16,
    pub ups_target: String,
    pub ups_low_pct: u32,
    pub notif_glow_mode: String,
    pub notif_glow_duration_s: f64,
    pub notif_glow_interval_s: f64,
}

impl Default for BarStyle {
    fn default() -> Self {
        Self {
            pill_style: "pill".into(),
            layout_style: "floating".into(),
            center_mode: "calendar".into(),
            focus_ring_style: "glow".into(),
            workspace_style: "multi".into(),
            workspace_icon_style: "dots".into(),
            workspace_count: 5,
            sync_color: true,
            sync_opacity: true,
            font_sync_ui: true,
            animations: true,
            waybar_compat: false,
            bg_opacity_pct: 86.0,
            pill_opacity_pct: 55.0,
            window_bg_opacity_pct: 0.0,
            media_bg_opacity_pct: 0.0,
            hover_brightness_pct: 55.0,
            hover_tint_pct: 65.0,
            font_size_px: 13,
            icon_size_pct: 100,
            font_family: "JetBrainsMono Nerd Font".into(),
            window_opacity: 0.86,
            surface_bg: "#080a0f".into(),
            intent: "#00f0ff".into(),
            intent_bg: "#002b36".into(),
            focus: "#ffffff".into(),
            focus_val: "#e6edf3".into(),
            inactive: "#5f657b".into(),
            vitality: "#00ff73".into(),
            attention: "#ffeb19".into(),
            fault: "#ff213f".into(),
            structure_bg: "#141824".into(),
            bar_bg: String::new(),
            bar_pill_bg: String::new(),
            bar_accent: String::new(),
            bar_fg: String::new(),
            bar_active: "#00e5c3".into(),
            bar_warn: "#ffd026".into(),
            bar_crit: "#ff1e38".into(),
            disk_sync_bar_mode: "always".into(),
            disk_sync_btn_width: 112,
            disk_sync_bar_width: 66,
            disk_sync_show_text: false,
            disk_sync_threshold_mb: 16,
            network_show_bar_speed: false,
            audio_show_bar_pct: false,
            ups_enabled: false,
            ups_host: "127.0.0.1".into(),
            ups_port: 3493,
            ups_target: String::new(),
            ups_low_pct: 20,
            notif_glow_mode: "glow".into(),
            notif_glow_duration_s: 2.4,
            notif_glow_interval_s: 0.0,
        }
    }
}

fn find_packaged_file(rel: &str) -> Option<PathBuf> {
    let sys = PathBuf::from("/usr/share/ncui").join(rel);
    if sys.is_file() {
        return Some(sys);
    }
    if let Ok(cwd) = std::env::current_dir() {
        for base in [
            "packages/nc-ui-bar",
            "packages/nc-ui-core",
        ] {
            let c = cwd.join(base).join(rel);
            if c.is_file() {
                return Some(c);
            }
        }
    }
    None
}

fn load_toml_table(path: &Path) -> toml::Table {
    fs::read_to_string(path)
        .ok()
        .and_then(|s| s.parse::<toml::Table>().ok())
        .unwrap_or_default()
}

fn t_str(tbl: &toml::Table, sec: &str, key: &str) -> Option<String> {
    tbl.get(sec)
        .and_then(|v| v.get(key))
        .and_then(toml::Value::as_str)
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
}

fn t_bool(tbl: &toml::Table, sec: &str, key: &str) -> Option<bool> {
    tbl.get(sec).and_then(|v| v.get(key)).and_then(toml::Value::as_bool)
}

fn t_num(tbl: &toml::Table, sec: &str, key: &str) -> Option<f64> {
    let v = tbl.get(sec)?.get(key)?;
    v.as_float().or_else(|| v.as_integer().map(|i| i as f64))
}

fn t_sub<'a>(tbl: &'a toml::Table, sec: &str, sub: &str, key: &str) -> Option<&'a toml::Value> {
    tbl.get(sec)?.get(sub)?.get(key)
}

fn load_state_json() -> Value {
    fs::read_to_string(ncui_cache_dir().join("state.json"))
        .ok()
        .and_then(|s| serde_json::from_str(&s).ok())
        .unwrap_or(Value::Null)
}

pub fn load_bar_style() -> BarStyle {
    let mut s = BarStyle::default();
    let cfg_dir = ncui_config_dir();

    let pkg_cfg = find_packaged_file("config/ncui/config.toml")
        .map(|p| load_toml_table(&p))
        .unwrap_or_default();
    let usr_cfg = load_toml_table(&cfg_dir.join("config.toml"));
    let pkg_thm = find_packaged_file("config/ncui/theme.toml")
        .map(|p| load_toml_table(&p))
        .unwrap_or_default();
    let usr_thm = load_toml_table(&cfg_dir.join("theme.toml"));
    let st = load_state_json();

    let get_c_str = |sec: &str, key: &str| t_str(&usr_cfg, sec, key).or_else(|| t_str(&pkg_cfg, sec, key));
    let get_c_bool = |sec: &str, key: &str| t_bool(&usr_cfg, sec, key).or_else(|| t_bool(&pkg_cfg, sec, key));
    let get_c_num = |sec: &str, key: &str| t_num(&usr_cfg, sec, key).or_else(|| t_num(&pkg_cfg, sec, key));
    let get_t_str = |sec: &str, key: &str| t_str(&usr_thm, sec, key).or_else(|| t_str(&pkg_thm, sec, key));
    let get_t_num = |sec: &str, key: &str| t_num(&usr_thm, sec, key).or_else(|| t_num(&pkg_thm, sec, key));
    let get_b_str = |key: &str| {
        t_str(&usr_thm, "bar", key)
            .or_else(|| t_str(&usr_cfg, "bar", key))
            .or_else(|| t_str(&pkg_thm, "bar", key))
            .or_else(|| t_str(&pkg_cfg, "bar", key))
    };
    let get_b_bool = |key: &str| {
        t_bool(&usr_thm, "bar", key)
            .or_else(|| t_bool(&usr_cfg, "bar", key))
            .or_else(|| t_bool(&pkg_thm, "bar", key))
            .or_else(|| t_bool(&pkg_cfg, "bar", key))
    };
    let get_b_num = |key: &str| {
        t_num(&usr_thm, "bar", key)
            .or_else(|| t_num(&usr_cfg, "bar", key))
            .or_else(|| t_num(&pkg_thm, "bar", key))
            .or_else(|| t_num(&pkg_cfg, "bar", key))
    };

    if let Some(v) = get_b_str("pill_style") { s.pill_style = v; }
    if let Some(v) = get_b_str("layout_style") { s.layout_style = v; }
    if let Some(v) = get_b_str("center_mode") { s.center_mode = v; }
    if let Some(v) = get_b_str("focus_ring_style") { s.focus_ring_style = v; }
    if let Some(v) = get_b_str("workspace_style") { s.workspace_style = v; }
    if let Some(v) = get_b_str("workspace_icon_style") { s.workspace_icon_style = v; }
    if let Some(v) = get_b_num("workspace_count") { s.workspace_count = (v.round() as usize).clamp(1, 10); }
    if let Some(v) = get_b_bool("sync_color") { s.sync_color = v; }
    if let Some(v) = get_b_bool("sync_opacity") { s.sync_opacity = v; }
    if let Some(v) = get_b_bool("font_sync_ui") { s.font_sync_ui = v; }
    if let Some(v) = get_b_bool("animations") { s.animations = v; }
    if let Some(v) = get_c_bool("bar", "waybar_compat") { s.waybar_compat = v; }
    if let Some(v) = get_b_num("bg_opacity_pct") { s.bg_opacity_pct = v.clamp(5.0, 100.0); }
    if let Some(v) = get_b_num("pill_opacity_pct") { s.pill_opacity_pct = v.clamp(0.0, 100.0); }
    if let Some(v) = get_b_num("window_bg_opacity_pct") { s.window_bg_opacity_pct = v.clamp(0.0, 100.0); }
    if let Some(v) = get_b_num("media_bg_opacity_pct") { s.media_bg_opacity_pct = v.clamp(0.0, 100.0); }
    if let Some(v) = get_b_num("hover_brightness_pct") { s.hover_brightness_pct = v.clamp(0.0, 100.0); }
    if let Some(v) = get_b_num("hover_tint_pct") { s.hover_tint_pct = v.clamp(0.0, 100.0); }
    if let Some(v) = get_b_num("font_size_px") { s.font_size_px = (v.round() as i32).clamp(9, 24); }
    if let Some(v) = get_b_num("icon_size_pct") { s.icon_size_pct = (v.round() as i32).clamp(70, 160); }

    if let Some(v) = get_t_str("typography", "font_family") { s.font_family = v; }
    if let Some(v) = get_t_num("colors", "window_opacity") { s.window_opacity = v.clamp(0.05, 1.0); }
    if let Some(v) = get_t_str("colors", "surface_bg") { s.surface_bg = v; }
    if let Some(v) = get_t_str("colors", "intent") { s.intent = v; }
    if let Some(v) = get_t_str("colors", "intent_bg") { s.intent_bg = v; }
    if let Some(v) = get_t_str("colors", "focus") { s.focus = v; }
    if let Some(v) = get_t_str("colors", "focus_val") { s.focus_val = v; }
    if let Some(v) = get_t_str("colors", "inactive") { s.inactive = v; }
    if let Some(v) = get_t_str("colors", "vitality") { s.vitality = v; }
    if let Some(v) = get_t_str("colors", "attention") { s.attention = v; }
    if let Some(v) = get_t_str("colors", "fault") { s.fault = v; }
    if let Some(v) = get_t_str("colors", "structure_bg") { s.structure_bg = v; }
    if let Some(v) = get_t_str("colors", "bar_bg") { s.bar_bg = v; }
    if let Some(v) = get_t_str("colors", "bar_pill_bg") { s.bar_pill_bg = v; }
    if let Some(v) = get_t_str("colors", "bar_accent") { s.bar_accent = v; }
    if let Some(v) = get_t_str("colors", "bar_fg") { s.bar_fg = v; }
    if let Some(v) = get_t_str("colors", "bar_active") { s.bar_active = v; }
    if let Some(v) = get_t_str("colors", "bar_warn") { s.bar_warn = v; }
    if let Some(v) = get_t_str("colors", "bar_crit") { s.bar_crit = v; }

    if let Some(v) = get_c_str("disk_sync", "bar_mode") { s.disk_sync_bar_mode = v; }
    if let Some(v) = get_c_num("disk_sync", "btn_width") { s.disk_sync_btn_width = (v.round() as i32).clamp(48, 280); }
    if let Some(v) = get_c_num("disk_sync", "bar_width") { s.disk_sync_bar_width = (v.round() as i32).clamp(24, 220); }
    if let Some(v) = get_c_bool("disk_sync", "show_text") { s.disk_sync_show_text = v; }
    if let Some(v) = get_c_num("disk_sync", "threshold_mb") { s.disk_sync_threshold_mb = (v.round() as u64).clamp(1, 4096); }
    if let Some(v) = st.pointer("/network/show_bar_speed").and_then(Value::as_bool)
        .or_else(|| get_c_bool("network", "show_bar_speed"))
    {
        s.network_show_bar_speed = v;
    }
    if let Some(v) = st.pointer("/audio/show_bar_pct").and_then(Value::as_bool)
        .or_else(|| get_c_bool("audio", "show_bar_pct"))
    {
        s.audio_show_bar_pct = v;
    }
    if let Some(v) = st.pointer("/power/nut_enabled").and_then(Value::as_bool)
        .or_else(|| t_sub(&usr_cfg, "power", "nut", "enabled").and_then(toml::Value::as_bool))
        .or_else(|| t_sub(&pkg_cfg, "power", "nut", "enabled").and_then(toml::Value::as_bool))
    {
        s.ups_enabled = v;
    }
    if let Some(v) = st.pointer("/power/nut_host").and_then(Value::as_str).map(str::trim).filter(|x| !x.is_empty())
        .or_else(|| t_sub(&usr_cfg, "power", "nut", "host").and_then(toml::Value::as_str).map(str::trim).filter(|x| !x.is_empty()))
        .or_else(|| t_sub(&pkg_cfg, "power", "nut", "host").and_then(toml::Value::as_str).map(str::trim).filter(|x| !x.is_empty()))
    {
        s.ups_host = v.to_string();
    }
    if let Some(v) = st.pointer("/power/nut_port").and_then(Value::as_u64)
        .or_else(|| t_sub(&usr_cfg, "power", "nut", "port").and_then(toml::Value::as_integer).map(|i| i as u64))
        .or_else(|| t_sub(&pkg_cfg, "power", "nut", "port").and_then(toml::Value::as_integer).map(|i| i as u64))
    {
        s.ups_port = v.clamp(1, 65535) as u16;
    }
    if let Some(v) = st.pointer("/power/nut_ups_name").and_then(Value::as_str).map(str::trim).filter(|x| !x.is_empty())
        .or_else(|| t_sub(&usr_cfg, "power", "nut", "ups_name").and_then(toml::Value::as_str).map(str::trim).filter(|x| !x.is_empty()))
        .or_else(|| t_sub(&pkg_cfg, "power", "nut", "ups_name").and_then(toml::Value::as_str).map(str::trim).filter(|x| !x.is_empty()))
        .map(str::to_string)
        .or_else(|| get_c_str("ups", "target"))
        .or_else(|| get_c_str("nut", "target"))
    {
        if let Some((ups_part, hp_part)) = v.split_once('@') {
            s.ups_target = ups_part.trim().to_string();
            if let Some((h_part, p_part)) = hp_part.rsplit_once(':') {
                if !h_part.trim().is_empty() && s.ups_host == "127.0.0.1" {
                    s.ups_host = h_part.trim().to_string();
                }
                if let Ok(p) = p_part.trim().parse::<u16>() {
                    if p >= 1 && s.ups_port == 3493 {
                        s.ups_port = p;
                    }
                }
            } else if !hp_part.trim().is_empty() && s.ups_host == "127.0.0.1" {
                s.ups_host = hp_part.trim().to_string();
            }
        } else {
            s.ups_target = v;
        }
    }
    if let Some(v) = st.pointer("/power/ups_low_pct").and_then(Value::as_u64)
        .or_else(|| t_sub(&usr_cfg, "power", "nut", "low_pct").and_then(toml::Value::as_integer).map(|i| i as u64))
        .or_else(|| t_sub(&pkg_cfg, "power", "nut", "low_pct").and_then(toml::Value::as_integer).map(|i| i as u64))
    {
        s.ups_low_pct = v.clamp(1, 99) as u32;
    }
    if let Ok(raw) = fs::read_to_string(ncui_config_dir().join("notifications_rules.json")) {
        if let Ok(nr) = serde_json::from_str::<Value>(&raw) {
            if let Some(m) = nr.get("bar_glow_mode").and_then(Value::as_str) {
                let low = m.trim().to_ascii_lowercase();
                if low == "glow" || low == "static" {
                    s.notif_glow_mode = low;
                }
            }
            if let Some(d) = nr.get("bar_glow_duration").and_then(Value::as_f64) {
                if d.is_finite() {
                    s.notif_glow_duration_s = d.clamp(0.4, 30.0);
                }
            }
            if let Some(iv) = nr.get("bar_glow_interval").and_then(Value::as_f64) {
                if iv.is_finite() {
                    s.notif_glow_interval_s = if iv <= 0.0 { 0.0 } else { iv.clamp(0.4, 300.0) };
                }
            }
        }
    }
    s
}

pub fn load_bar_jsonc(waybar_compat: bool) -> Value {
    let mut cands = vec![ncui_config_dir().join("bar/config.jsonc")];
    if waybar_compat {
        let wb = xdg_config_home().join("waybar");
        cands.push(wb.join("config.jsonc"));
        cands.push(wb.join("config"));
    }
    if let Some(p) = find_packaged_file("config/bar/config.jsonc") {
        cands.push(p);
    }
    for p in cands {
        if let Ok(txt) = fs::read_to_string(&p) {
            if let Ok(v) = parse_jsonc(&txt) {
                if v.is_object() {
                    return v;
                }
            }
        }
    }
    json!({
        "layer": "top",
        "position": "top",
        "height": 36,
        "spacing": 2,
        "margin-top": 4,
        "margin-bottom": 0,
        "margin-left": 4,
        "margin-right": 4,
        "modules-left": ["niri/workspaces", "niri/window"],
        "modules-center": ["custom/media", "custom/settings"],
        "modules-right": ["custom/audio", "custom/netcycle", "custom/session"],
        "custom/settings": {"class": "module-nc", "format": "\u{f013}", "on-click": "nc-ctl settings"}
    })
}

pub fn density_class_for_monitor(w: i32, h: i32, w_mm: i32, h_mm: i32) -> &'static str {
    if w < 1366 {
        return "bar-tight";
    }
    if w < 1600 {
        return "bar-compact";
    }
    if w >= 3840 && h >= 2160 {
        let diag_in = if w_mm > 0 && h_mm > 0 {
            ((w_mm as f64).hypot(h_mm as f64)) / 25.4
        } else {
            0.0
        };
        if diag_in >= 38.0 {
            return "bar-uhd-hi";
        }
        return "bar-uhd";
    }
    if w >= 3200 && h >= 1800 {
        return "bar-uhd";
    }
    ""
}

pub fn widget_css_name(mod_id: &str) -> String {
    if let Some(rest) = mod_id.strip_prefix("custom/") {
        return format!("custom-{}", rest.replace('/', "-"));
    }
    if mod_id.ends_with("/workspaces") || mod_id == "river/tags" {
        return "workspaces".into();
    }
    if mod_id.ends_with("/window") {
        return "window".into();
    }
    mod_id.replace('/', "-")
}

#[allow(clippy::too_many_arguments)]
fn glow_rule(
    sels: &[&str],
    rgb: (u8, u8, u8),
    focus_hex: &str,
    bg_a: &str,
    shadow: &str,
    grad: Option<(&str, &str, &str)>,
    t_shadow: Option<(i32, &str)>,
    anim: Option<(&str, &str)>,
) -> String {
    let c = format!("{}, {}, {}", rgb.0, rgb.1, rgb.2);
    let bg_img = match grad {
        Some((g0, g1, g2)) => format!(
            "radial-gradient(ellipse closest-side at center, rgba({c}, {g0}) 0%, rgba({c}, {g1}) 65%, rgba({c}, {g2}) 100%)"
        ),
        None => "none".into(),
    };
    let hdr = sels.iter().map(|s| format!("window#nc-bar {s}")).collect::<Vec<_>>().join(",\n");
    let sh = shadow.replace("{c}", &c);
    let mut out = format!(
        "{hdr} {{\n    background-clip: padding-box;\n    color: {focus_hex};\n    background-color: rgba({c}, {bg_a});\n    background-image: {bg_img};\n    box-shadow: {sh};\n"
    );
    if let Some((rad, ta)) = t_shadow {
        out.push_str(&format!("    text-shadow: 0 0 {rad}px rgba({c}, {ta});\n"));
    }
    if let Some((name, dur)) = anim {
        out.push_str(&format!(
            "    animation-name: {name};\n    animation-duration: {dur};\n    animation-timing-function: ease-in-out;\n    animation-iteration-count: infinite;\n"
        ));
    }
    out.push('}');
    out
}

fn build_notif_glow_css(
    pill_rgba: (u8, u8, u8, f64),
    rgb: (u8, u8, u8),
    focus_hex: &str,
    animations: bool,
    mode: &str,
    duration_s: f64,
    interval_s: f64,
) -> String {
    let (ar, ag, ab) = rgb;
    if !animations || mode == "static" {
        return glow_rule(
            &["#custom-notifications.nc-glow"],
            rgb,
            focus_hex,
            "0.42",
            "0 0 2px 0 rgba({c}, 0.55), inset 0 0 6px 0 rgba({c}, 0.60)",
            Some(("0.72", "0.34", "0.10")),
            Some((6, "0.85")),
            None,
        )
        .replace("\n}", "\n    animation: none;\n}");
    }
    let dur = duration_s.clamp(0.4, 30.0);
    let gapped = interval_s > dur + 0.01;
    let total = if gapped { interval_s.clamp(dur, 300.0) } else { dur };
    let (rr, rg, rb, ra) = if gapped { (ar, ag, ab, 0.14) } else { pill_rgba };
    let (rest_ir, rest_ia) = if gapped { (3.0, 0.38) } else { (0.0, 0.0) };
    let lerp = |a: f64, b: f64, w: f64| a + (b - a) * w;
    let lerp_u8 = |a: u8, b: u8, w: f64| lerp(a as f64, b as f64, w).round().clamp(0.0, 255.0) as u8;
    let frame = |w: f64| {
        format!(
            "background-color: rgba({}, {}, {}, {:.3}); background-image: radial-gradient(ellipse closest-side at center, rgba({ar}, {ag}, {ab}, {:.3}) 0%, rgba({ar}, {ag}, {ab}, {:.3}) 65%, rgba({ar}, {ag}, {ab}, {:.3}) 100%); box-shadow: 0 0 {:.2}px 0 rgba({ar}, {ag}, {ab}, {:.3}), inset 0 0 {:.2}px 0 rgba({ar}, {ag}, {ab}, {:.3}); text-shadow: 0 0 {:.2}px rgba({ar}, {ag}, {ab}, {:.3});",
            lerp_u8(rr, ar, w), lerp_u8(rg, ag, w), lerp_u8(rb, ab, w), lerp(ra, 0.58, w),
            0.90 * w, 0.50 * w, 0.12 * w,
            2.0 * w, 0.72 * w, lerp(rest_ir, 8.0, w), lerp(rest_ia, 0.78, w),
            8.0 * w, w,
        )
    };
    let anim_name = format!(
        "nc-notif-pulse-{}-{}-{ar:02x}{ag:02x}{ab:02x}",
        (dur * 10.0).round() as u32,
        (total * 10.0).round() as u32,
    );
    // GTK4 eases the entire cycle clock instead of each keyframe segment, and caches
    // active animations strictly by name; linear + cosine-sampled stops keep timing exact.
    let steps = 12usize;
    let span_pct = (dur / total) * 100.0;
    let mut kf = format!("@keyframes {anim_name} {{\n");
    for i in 0..=steps {
        let u = i as f64 / steps as f64;
        let w = 0.5 * (1.0 - (std::f64::consts::TAU * u).cos());
        let pct = if i == 0 { "0%".into() } else if !gapped && i == steps { "100%".into() } else { format!("{:.3}%", u * span_pct) };
        kf.push_str(&format!("    {pct} {{ {} }}\n", frame(w)));
    }
    if gapped {
        kf.push_str(&format!("    100% {{ {} }}\n", frame(0.0)));
    }
    kf.push_str("}\n");
    let dur_str = format!("{total:.2}s");
    let rule = glow_rule(
        &["#custom-notifications.nc-glow"],
        rgb,
        focus_hex,
        "0.45",
        "0 0 2px 0 rgba({c}, 0.60), inset 0 0 6px 0 rgba({c}, 0.65)",
        Some(("0.78", "0.38", "0.10")),
        Some((8, "0.95")),
        Some((&anim_name, &dur_str)),
    )
    .replace("animation-timing-function: ease-in-out;", "animation-timing-function: linear;");
    format!("{kf}{rule}")
}

pub fn build_bar_css(s: &BarStyle, bar_cfg: &Value) -> String {
    let mut parts = vec!["window#nc-bar {\n    background-color: rgba(8, 10, 15, 0.86);\n}".to_string()];

    let mut css_cands = vec![ncui_config_dir().join("bar/style.css")];
    if s.waybar_compat {
        css_cands.push(xdg_config_home().join("waybar/style.css"));
    }
    if let Some(p) = find_packaged_file("config/bar/style.css") {
        css_cands.push(p);
    }
    for p in css_cands {
        if let Ok(mut raw) = fs::read_to_string(&p) {
            if s.waybar_compat {
                raw = raw.replace("#waybar", "#nc-bar");
            }
            // Sanitize any legacy GTK3-only CSS property just in case.
            raw = raw.replace("-gtk-icon-shadow: none;", "");
            parts.push(raw);
            break;
        }
    }

    let (ir, ig, ib, _) = parse_rgba_components(&s.intent);
    let (br, bg, bb, _) = parse_rgba_components(&s.intent_bg);
    let surf_hex = if s.sync_color || s.bar_bg.is_empty() { &s.surface_bg } else { &s.bar_bg };
    let (sr, sg, sb, _) = parse_rgba_components(surf_hex);
    let bar_alpha = if s.sync_opacity { s.window_opacity } else { s.bg_opacity_pct / 100.0 }.clamp(0.05, 1.0);

    let pill_hex = if !s.bar_pill_bg.is_empty() { &s.bar_pill_bg } else { &s.structure_bg };
    let (pr, pg, pb, _) = parse_rgba_components(pill_hex);
    let is_flat = s.pill_style == "flat";
    let pill_alpha = if is_flat { 0.0 } else { (s.pill_opacity_pct / 100.0).clamp(0.0, 1.0) };
    let bar_rad = if s.layout_style == "docked" {
        "0px"
    } else {
        match s.pill_style.as_str() {
            "pill" => "50px",
            "rounded" => "12px",
            _ => "0px",
        }
    };
    let pill_rad = match s.pill_style.as_str() {
        "pill" => "50px",
        "rounded" => "10px",
        "flat" => "6px",
        _ => "0px",
    };
    let ws_rad = match s.pill_style.as_str() {
        "pill" => "999px",
        "rounded" => "10px",
        "flat" => "6px",
        _ => "0px",
    };

    let font_rule = if s.font_sync_ui {
        let ff = s.font_family.replace('\'', "");
        format!("font-family: '{ff}', 'DejaVu Sans Mono', 'Liberation Mono', monospace, 'Symbols Nerd Font';\n    ")
    } else {
        String::new()
    };
    let pill_bg = if is_flat { "transparent".into() } else { format!("rgba({pr}, {pg}, {pb}, {pill_alpha:.2})") };
    let ws_bg = if is_flat { "transparent".into() } else { format!("rgba({pr}, {pg}, {pb}, {:.2})", (pill_alpha + 0.18).min(1.0)) };
    let win_bg = if is_flat || s.window_bg_opacity_pct <= 0.0 {
        "transparent".into()
    } else {
        format!("rgba({pr}, {pg}, {pb}, {:.2})", s.window_bg_opacity_pct / 100.0)
    };
    let med_bg = if is_flat || s.media_bg_opacity_pct <= 0.0 {
        "transparent".into()
    } else {
        format!("rgba({pr}, {pg}, {pb}, {:.2})", s.media_bg_opacity_pct / 100.0)
    };

    let focus_body = match s.focus_ring_style.as_str() {
        "border" => format!(
            "background-image: none;\n    background-color: rgba({br}, {bg}, {bb}, 0.90);\n    color: {};\n    border: 2px solid {};\n    box-shadow: none;\n    text-shadow: none;",
            s.focus, s.intent
        ),
        "solid" => format!(
            "background-image: none;\n    background-color: {};\n    color: #080a0f;\n    border: none;\n    box-shadow: none;\n    text-shadow: none;",
            s.intent
        ),
        _ => format!(
            "background-image: none;\n    background-color: rgba({br}, {bg}, {bb}, 0.96);\n    color: {};\n    border: 2px solid {};\n    box-shadow: inset 0 0 0 1px rgba({ir}, {ig}, {ib}, 0.95), 0 0 8px rgba({ir}, {ig}, {ib}, 0.55);\n    text-shadow: 0 0 6px rgba({ir}, {ig}, {ib}, 0.85);",
            s.focus, s.intent
        ),
    };

    let bar_h = (bar_cfg.get("height").and_then(Value::as_i64).unwrap_or(30) as i32).clamp(20, 64);
    let v_mar = ((bar_h - 22) / 4).clamp(1, 6);
    let v_pad = ((bar_h - 24) / 5).clamp(0, 6);
    let ws_min_h = (bar_h - 2 * v_mar - 2 * v_pad - 2).max(12);

    let accent_hex = if s.sync_color || s.bar_accent.is_empty() { &s.intent } else { &s.bar_accent };
    let (ar, ag, ab, _) = parse_rgba_components(accent_hex);
    let bar_fg_hex = if s.sync_color { &s.focus_val } else if !s.bar_fg.is_empty() { &s.bar_fg } else { &s.focus };
    let (fgr, fgg, fgb, _) = parse_rgba_components(bar_fg_hex);
    let bar_act = if s.sync_color { &s.vitality } else { &s.bar_active };
    let bar_warn = if s.sync_color { &s.attention } else { &s.bar_warn };
    let bar_crit = if s.sync_color { &s.fault } else { &s.bar_crit };
    let (wr, wg, wb, _) = parse_rgba_components(bar_warn);
    let (cr, cg, cb, _) = parse_rgba_components(bar_crit);

    let hover_css = if s.hover_brightness_pct <= 0.0 {
        format!(
            "window#nc-bar .module-nc.nc-hover, window#nc-bar .module-nc:hover {{ background-color: {pill_bg}; color: {bar_fg_hex}; background-image: none; border: none; box-shadow: none; text-shadow: none; }}"
        )
    } else {
        let b = s.hover_brightness_pct / 100.0;
        let ht = s.hover_tint_pct / 100.0;
        let tr = (235.0 * (1.0 - ht) + ar as f64 * ht).round() as u8;
        let tg = (240.0 * (1.0 - ht) + ag as f64 * ht).round() as u8;
        let tb = (248.0 * (1.0 - ht) + ab as f64 * ht).round() as u8;
        let lift = 0.08 + 0.34 * b;
        let hr = (pr as f64 + (tr as f64 - pr as f64) * lift).round() as u8;
        let hg = (pg as f64 + (tg as f64 - pg as f64) * lift).round() as u8;
        let hb = (pb as f64 + (tb as f64 - pb as f64) * lift).round() as u8;
        let h_a = (0.16 + 0.32 * b).max(pill_alpha + 0.10 + 0.24 * b).min(0.95);
        let fg_mix = ((0.20 + 0.55 * b) * (0.25 + 0.75 * ht)).min(1.0);
        let hfr = (fgr as f64 + (tr as f64 - fgr as f64) * fg_mix).round() as u8;
        let hfg = (fgg as f64 + (tg as f64 - fgg as f64) * fg_mix).round() as u8;
        let hfb = (fgb as f64 + (tb as f64 - fgb as f64) * fg_mix).round() as u8;
        let sheen_a = (0.06 + 0.24 * b).min(0.38);
        let ring_a = ((0.12 + 0.48 * b) * (0.35 + 0.65 * ht)).min(0.75);
        let glow_a = ((0.05 + 0.28 * b) * (0.30 + 0.70 * ht)).min(0.45);
        let t_glow_a = ((0.18 + 0.55 * b) * (0.40 + 0.60 * ht)).min(0.85);
        let t_glow_r = (3.0 + 6.0 * b).round() as i32;
        format!(
            "window#nc-bar .module-nc.nc-hover,\nwindow#nc-bar .module-nc:hover,\nwindow#nc-bar .module-nc-media.nc-hover,\nwindow#nc-bar #window.nc-hover,\nwindow#nc-bar #clock.nc-hover,\nwindow#nc-bar #clock:hover,\nwindow#nc-bar #workspaces button:hover {{\n    background-color: rgba({hr}, {hg}, {hb}, {h_a:.2});\n    background-image: radial-gradient(ellipse closest-side at center, rgba({tr}, {tg}, {tb}, {sheen_a:.2}) 0%, rgba({tr}, {tg}, {tb}, 0.00) 100%);\n    color: rgb({hfr}, {hfg}, {hfb});\n    border: none;\n    box-shadow: inset 0 0 0 1px rgba({tr}, {tg}, {tb}, {ring_a:.2}), inset 0 0 8px rgba({tr}, {tg}, {tb}, {glow_a:.2});\n    text-shadow: 0 0 {t_glow_r}px rgba({tr}, {tg}, {tb}, {t_glow_a:.2});\n    animation: none;\n}}"
        )
    };

    let mut density_css = String::new();
    for (cls, is_up, h_lim, h_mul, f_lim, f_mul, vm_lo, vm_hi, vm_sub, vp_hi, hp, hm, ws_min) in [
        ("bar-tight", false, 24, 0.82f64, 10, 0.85f64, 1, 4, 20, 0, 7, 1, 12),
        ("bar-compact", false, 26, 0.90, 11, 0.92, 1, 5, 22, 0, 10, 2, 14),
        ("bar-uhd", true, 60, 1.23, 22, 1.23, 2, 7, 24, 7, 18, 4, 18),
        ("bar-uhd-hi", true, 64, 1.38, 24, 1.38, 2, 8, 24, 8, 20, 5, 20),
    ] {
        let th_r = (bar_h as f64 * h_mul).round() as i32;
        let tf_r = (s.font_size_px as f64 * f_mul).round() as i32;
        let th = if is_up { th_r.min(h_lim) } else { th_r.max(h_lim) };
        let tf = if is_up { tf_r.min(f_lim) } else { tf_r.max(f_lim) };
        let tvm = ((th - vm_sub) / 4).clamp(vm_lo, vm_hi);
        let tvp = if vp_hi > 0 { ((th - 26) / 5).clamp(1, vp_hi) } else { 0 };
        let tws = (th - 2 * tvm - 2 * tvp - 2).max(ws_min);
        density_css.push_str(&format!(
            "window#nc-bar.{cls} {{ min-height: {th}px; }}\nwindow#nc-bar.{cls}, window#nc-bar.{cls} * {{ font-size: {tf}px; }}\nwindow#nc-bar.{cls} #workspaces {{ margin: {tvm}px {}px; padding: {tvp}px {}px; }}\nwindow#nc-bar.{cls} #workspaces button {{ min-width: {}px; min-height: {tws}px; margin: {}px {}px; padding: {}px {}px; }}\nwindow#nc-bar.{cls} .module-nc, window#nc-bar.{cls} .module-nc-media, window#nc-bar.{cls} #window, window#nc-bar.{cls} #clock {{ margin: {tvm}px {hm}px; padding: {tvp}px {hp}px; }}\nwindow#nc-bar.{cls} #custom-calendar {{ margin-left: {}px; margin-right: {}px; }}\n",
            (hm + 1).max(2), (hp / 2).max(4), (tws - 2).max(14), (tvm - 1).max(1), (hm + 1).max(2), (tvp - 1).max(0), (hp / 2).max(4), (hm * 2).max(3), (hm * 2).max(3)
        ));
    }

    let keyframes_css = format!(
        "@keyframes nc-glow-pulse {{\n    0% {{ background-color: {pill_bg}; background-image: radial-gradient(ellipse closest-side at center, rgba({ar}, {ag}, {ab}, 0.0) 0%, rgba({ar}, {ag}, {ab}, 0.0) 65%, rgba({ar}, {ag}, {ab}, 0.0) 100%); box-shadow: 0 0 0 0 rgba({ar}, {ag}, {ab}, 0.0), inset 0 0 0 0 rgba({ar}, {ag}, {ab}, 0.0); text-shadow: 0 0 0 rgba({ar}, {ag}, {ab}, 0.0); }}\n    50% {{ background-color: rgba({ar}, {ag}, {ab}, 0.58); background-image: radial-gradient(ellipse closest-side at center, rgba({ar}, {ag}, {ab}, 0.90) 0%, rgba({ar}, {ag}, {ab}, 0.50) 65%, rgba({ar}, {ag}, {ab}, 0.12) 100%); box-shadow: 0 0 2px 0 rgba({ar}, {ag}, {ab}, 0.72), inset 0 0 8px 0 rgba({ar}, {ag}, {ab}, 0.78); text-shadow: 0 0 8px rgba({ar}, {ag}, {ab}, 1.0); }}\n    100% {{ background-color: {pill_bg}; background-image: radial-gradient(ellipse closest-side at center, rgba({ar}, {ag}, {ab}, 0.0) 0%, rgba({ar}, {ag}, {ab}, 0.0) 65%, rgba({ar}, {ag}, {ab}, 0.0) 100%); box-shadow: 0 0 0 0 rgba({ar}, {ag}, {ab}, 0.0), inset 0 0 0 0 rgba({ar}, {ag}, {ab}, 0.0); text-shadow: 0 0 0 rgba({ar}, {ag}, {ab}, 0.0); }}\n}}\n@keyframes nc-glow-crit {{\n    0% {{ background-color: rgba({cr}, {cg}, {cb}, 0.14); box-shadow: 0 0 0 0 rgba({cr}, {cg}, {cb}, 0.0), inset 0 0 0 1px rgba({cr}, {cg}, {cb}, 0.40); }}\n    50% {{ background-color: rgba({cr}, {cg}, {cb}, 0.42); box-shadow: 0 0 3px 0 rgba({cr}, {cg}, {cb}, 0.65), inset 0 0 7px 0 rgba({cr}, {cg}, {cb}, 0.60); }}\n    100% {{ background-color: rgba({cr}, {cg}, {cb}, 0.14); box-shadow: 0 0 0 0 rgba({cr}, {cg}, {cb}, 0.0), inset 0 0 0 1px rgba({cr}, {cg}, {cb}, 0.40); }}\n}}\n"
    );
    let notif_glow_css = build_notif_glow_css(
        (pr, pg, pb, pill_alpha),
        (ar, ag, ab),
        &s.focus,
        s.animations,
        &s.notif_glow_mode,
        s.notif_glow_duration_s,
        s.notif_glow_interval_s,
    );
    let glow_css = format!("{keyframes_css}{}\n{notif_glow_css}", [
        glow_rule(&[".module-nc.nc-glow", ".module-nc.module-nc-alert"], (ar, ag, ab), &s.focus, "0.45", "0 0 2px 0 rgba({c}, 0.60), inset 0 0 6px 0 rgba({c}, 0.65)", Some(("0.78", "0.38", "0.10")), Some((8, "0.95")), if s.animations { Some(("nc-glow-pulse", "2.4s")) } else { None }),
        glow_rule(&[".module-nc.nc-glow-static"], (ar, ag, ab), &s.focus, "0.42", "0 0 2px 0 rgba({c}, 0.55), inset 0 0 6px 0 rgba({c}, 0.60)", Some(("0.72", "0.34", "0.10")), Some((6, "0.85")), None),
        glow_rule(&[".module-nc.nc-glow-subtle"], (ar, ag, ab), &s.focus, "0.16", "inset 0 0 0 1px rgba({c}, 0.48), inset 0 0 4px 0 rgba({c}, 0.25)", None, None, None),
        glow_rule(&[".module-nc.nc-glow-crit", ".module-nc.low-battery"], (cr, cg, cb), &s.focus, "0.24", "0 0 2.5px 0 rgba({c}, 0.45), inset 0 0 5px 0 rgba({c}, 0.45)", Some(("0.42", "0.16", "0.0")), Some((6, "0.85")), if s.animations { Some(("nc-glow-crit", "1.8s")) } else { None }),
        glow_rule(&[".module-nc.nc-glow-crit-static"], (cr, cg, cb), &s.focus, "0.28", "0 0 2px 0 rgba({c}, 0.45), inset 0 0 5px 0 rgba({c}, 0.48)", Some(("0.44", "0.18", "0.0")), Some((6, "0.85")), None),
    ].join("\n"));

    let anim_off = if s.animations { "" } else { "\nwindow#nc-bar * { transition: none; animation: none; }\n" };

    parts.push(format!(
        r#"
window#nc-bar {{
    min-height: {bar_h}px;
    background-color: rgba({sr}, {sg}, {sb}, {bar_alpha:.2});
    color: {bar_fg_hex};
    border-radius: {bar_rad};
}}
window#nc-bar,
window#nc-bar * {{
    {font_rule}font-size: {}px;
    font-feature-settings: "liga" 0, "clig" 0, "dlig" 0, "hlig" 0;
}}
#workspaces {{
    background-color: {ws_bg};
    border-radius: {ws_rad};
    margin: {v_mar}px 4px;
    padding: {v_pad}px 6px;
}}
#workspaces button {{
    min-height: {ws_min_h}px;
    min-width: {}px;
    border-radius: {ws_rad};
    margin: {}px 4px;
    padding: {}px 6px;
    background: transparent;
    border: none;
    box-shadow: none;
    color: {};
}}
#workspaces button.occupied {{
    color: {bar_fg_hex};
}}
#workspaces button.active,
#workspaces button.focused {{
    background-clip: padding-box;
    color: {};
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
window#nc-bar #clock {{
    border-radius: {pill_rad};
    background-color: {pill_bg};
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
    color: {bar_crit};
    background-color: rgba({cr}, {cg}, {cb}, 0.16);
    box-shadow: inset 0 0 0 1px rgba({cr}, {cg}, {cb}, 0.65);
}}
window#nc-bar #window {{
    border-radius: {pill_rad};
    background-color: {win_bg};
    color: {bar_fg_hex};
    font-weight: 600;
    border: none;
    margin: {v_mar}px 4px;
    padding: {v_pad}px 16px;
}}
window#nc-bar .module-nc-media,
window#nc-bar #custom-media {{
    border-radius: {pill_rad};
    background-color: {med_bg};
    color: {bar_fg_hex};
    font-weight: 600;
    border: none;
    margin: {v_mar}px 4px;
    padding: {v_pad}px 16px;
}}
window#nc-bar .module-nc.nc-dim,
window#nc-bar .module-nc.muted {{ color: {}; }}
window#nc-bar .module-nc.online {{ color: {bar_act}; }}
window#nc-bar .module-nc.printing {{ color: {bar_warn}; }}
window#nc-bar .module-nc.on-battery,
window#nc-bar .module-nc.warn,
window#nc-bar #custom-disk_sync.flushing {{
    color: {bar_warn};
    background-color: rgba({wr}, {wg}, {wb}, 0.16);
    box-shadow: inset 0 0 0 1px rgba({wr}, {wg}, {wb}, 0.40);
}}
window#nc-bar #custom-disk_sync.sync-wait {{
    color: {bar_warn};
    background-color: rgba({wr}, {wg}, {wb}, 0.24);
    box-shadow: inset 0 0 0 1px rgba({wr}, {wg}, {wb}, 0.58);
}}
window#nc-bar .module-nc.offline,
window#nc-bar .module-nc.crit {{
    color: {bar_crit};
    background-color: rgba({cr}, {cg}, {cb}, 0.16);
    box-shadow: inset 0 0 0 1px rgba({cr}, {cg}, {cb}, 0.45);
}}
{glow_css}
{density_css}
{hover_css}
window#nc-bar .module-nc-empty,
window#nc-bar .module-nc-media-empty,
window#nc-bar .module-nc.empty {{
    padding: 0px;
    margin: 0px;
    min-width: 0px;
    background: transparent;
    box-shadow: none;
}}
{anim_off}
window#nc-bar .nc-kbd-focus,
window#nc-bar label.nc-kbd-focus,
window#nc-bar button.nc-kbd-focus,
window#nc-bar .module-nc.nc-kbd-focus {{
    {focus_body}
}}
"#,
        s.font_size_px,
        (ws_min_h - 2).max(14),
        (v_mar - 1).max(1),
        (v_pad - 1).max(0),
        s.inactive,
        s.focus,
        s.inactive,
    ));

    parts.join("\n")
}

pub fn format_custom_text(fmt: &str, text: &str, alt: &str, pct: i32, fmt_icons: Option<&Value>) -> String {
    let mut icon = String::new();
    if let Some(fi) = fmt_icons {
        if let Some(obj) = fi.as_object() {
            if let Some(s) = obj.get(alt).and_then(Value::as_str) {
                icon = s.to_string();
            } else if let Some(s) = obj.get("default").and_then(Value::as_str) {
                icon = s.to_string();
            }
        } else if let Some(arr) = fi.as_array() {
            if !arr.is_empty() {
                let idx = ((pct.clamp(0, 100) as usize) * (arr.len() - 1)) / 100;
                icon = arr[idx].as_str().unwrap_or("").to_string();
            }
        }
    }
    if fmt.is_empty() || fmt == "{}" {
        return text.to_string();
    }
    fmt.replace("{}", text)
        .replace("{text}", text)
        .replace("{icon}", &icon)
        .replace("{alt}", alt)
        .replace("{percentage}", &pct.to_string())
}

pub fn collect_module_list(bar_cfg: &Value, key: &str) -> Vec<String> {
    bar_cfg
        .get(key)
        .and_then(Value::as_array)
        .map(|a| a.iter().filter_map(Value::as_str).map(str::to_string).collect())
        .unwrap_or_default()
}

pub fn effective_bar_height(base_h: i32, density: &str) -> i32 {
    let bh = base_h.clamp(20, 64);
    match density {
        "bar-tight" => ((bh as f64 * 0.82).round() as i32).max(24),
        "bar-compact" => ((bh as f64 * 0.90).round() as i32).max(26),
        "bar-uhd" => ((bh as f64 * 1.23).round() as i32).min(60),
        "bar-uhd-hi" => ((bh as f64 * 1.38).round() as i32).min(64),
        _ => bh,
    }
}

pub fn effective_outer_margin(density: &str, raw: i32) -> i32 {
    if raw <= 0 {
        return 0;
    }
    match density {
        "bar-tight" => raw.min(2),
        "bar-compact" => raw.min(3),
        "bar-uhd" => ((raw as f64 * 1.25).round() as i32).max(raw),
        "bar-uhd-hi" => ((raw as f64 * 1.4).round() as i32).max(raw),
        _ => raw,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn css_generation_valid_for_all_styles() {
        let cfg = json!({"height": 36});
        for ps in ["pill", "rounded", "sharp", "flat"] {
            for fr in ["glow", "border", "solid"] {
                let s = BarStyle {
                    pill_style: ps.into(),
                    focus_ring_style: fr.into(),
                    ..Default::default()
                };
                let css = build_bar_css(&s, &cfg);
                assert!(css.contains(r#"font-feature-settings: "liga" 0"#));
                assert!(!css.contains("-gtk-icon-shadow"));
                assert!(css.contains("window#nc-bar"));
            }
        }
    }

    #[test]
    fn format_tokens() {
        assert_eq!(format_custom_text("{}", "5%", "", 0, None), "5%");
        let icons = json!({"default": "X", "muted": "M"});
        assert_eq!(format_custom_text("{icon} {text}", "40%", "muted", 40, Some(&icons)), "M 40%");
    }

    #[test]
    fn notif_glow_smooth_and_timing() {
        let cfg = json!({"height": 36});
        let s_cont = BarStyle { notif_glow_mode: "glow".into(), notif_glow_duration_s: 2.4, notif_glow_interval_s: 0.0, ..Default::default() };
        let css_cont = build_bar_css(&s_cont, &cfg);
        assert!(!css_cont.contains("steps(12"));
        assert!(css_cont.contains("animation-timing-function: ease-in-out;"));
        assert!(css_cont.contains("animation-duration: 2.40s;"));
        assert!(css_cont.contains("nc-notif-pulse-24-24-"));

        let s_gap = BarStyle { notif_glow_mode: "glow".into(), notif_glow_duration_s: 2.0, notif_glow_interval_s: 5.0, ..Default::default() };
        let css_gap = build_bar_css(&s_gap, &cfg);
        assert!(css_gap.contains("animation-duration: 5.00s;"));
        assert!(css_gap.contains("animation-timing-function: linear;"));
        assert!(css_gap.contains("nc-notif-pulse-20-50-"));
        assert!(css_gap.contains("20.000%"));
        assert!(css_gap.contains("40.000%"));

        let s_stat = BarStyle { notif_glow_mode: "static".into(), ..Default::default() };
        let css_stat = build_bar_css(&s_stat, &cfg);
        assert!(css_stat.contains("#custom-notifications.nc-glow"));
        assert!(!css_stat.contains("@keyframes nc-notif-pulse"));
    }
}
