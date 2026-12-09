//! Shared gamepad calibration, axis/button maps, macro compiler, and window rule matching.

pub mod uinput;

use regex_lite::RegexBuilder;
use serde::Deserialize;
use serde_json::Value;
use std::collections::{HashMap, HashSet};
use std::fs;
use std::path::Path;

pub const PAD_MAPPER_PID_FILE: &str = "/tmp/nc_pad_mapper.pid";
pub const PAD_MAPPER_STATUS_FILE: &str = "/tmp/nc_pad_mapper_status.json";
pub const MACRO_ACTIVE_PID_FILE: &str = "/tmp/nc_macro_play_active.pid";

pub const BTN_THUMB: u16 = 0x121;
pub const BTN_THUMB2: u16 = 0x122;
pub const BTN_SOUTH: u16 = 0x130;
pub const BTN_EAST: u16 = 0x131;
pub const BTN_NORTH: u16 = 0x133;
pub const BTN_WEST: u16 = 0x134;
pub const BTN_TL: u16 = 0x136;
pub const BTN_TR: u16 = 0x137;
pub const BTN_TL2: u16 = 0x138;
pub const BTN_TR2: u16 = 0x139;
pub const BTN_SELECT: u16 = 0x13A;
pub const BTN_START: u16 = 0x13B;
pub const BTN_MODE: u16 = 0x13C;
pub const BTN_THUMBL: u16 = 0x13D;
pub const BTN_THUMBR: u16 = 0x13E;
pub const BTN_GEAR_DOWN: u16 = 0x150;
pub const BTN_GEAR_UP: u16 = 0x151;
pub const BTN_DPAD_UP: u16 = 0x220;
pub const BTN_DPAD_DOWN: u16 = 0x221;
pub const BTN_DPAD_LEFT: u16 = 0x222;
pub const BTN_DPAD_RIGHT: u16 = 0x223;
pub const BTN_GRIPL: u16 = 0x224;
pub const BTN_GRIPR: u16 = 0x225;
pub const BTN_GRIPL2: u16 = 0x226;
pub const BTN_GRIPR2: u16 = 0x227;
pub const BTN_TRIGGER_HAPPY1: u16 = 0x2C0;
pub const BTN_TRIGGER_HAPPY2: u16 = 0x2C1;
pub const BTN_TRIGGER_HAPPY3: u16 = 0x2C2;
pub const BTN_TRIGGER_HAPPY4: u16 = 0x2C3;
pub const BTN_TRIGGER_HAPPY5: u16 = 0x2C4;
pub const BTN_TRIGGER_HAPPY6: u16 = 0x2C5;
pub const BTN_TRIGGER_HAPPY7: u16 = 0x2C6;
pub const BTN_TRIGGER_HAPPY8: u16 = 0x2C7;
pub const KEY_BACK: u16 = 0x9E;
pub const KEY_RECORD: u16 = 0xA7;
pub const KEY_HOMEPAGE: u16 = 0xAC;

pub const ABS_X: u16 = 0x00;
pub const ABS_Y: u16 = 0x01;
pub const ABS_Z: u16 = 0x02;
pub const ABS_RX: u16 = 0x03;
pub const ABS_RY: u16 = 0x04;
pub const ABS_RZ: u16 = 0x05;
pub const ABS_GAS: u16 = 0x09;
pub const ABS_BRAKE: u16 = 0x0A;
pub const ABS_HAT0X: u16 = 0x10;
pub const ABS_HAT0Y: u16 = 0x11;
pub const ABS_HAT2X: u16 = 0x14;
pub const ABS_HAT2Y: u16 = 0x15;
pub const ABS_PROFILE: u16 = 0x21;

pub const PROBE_AXES: &[u16] = &[
    ABS_X, ABS_Y, ABS_Z, ABS_RX, ABS_RY, ABS_RZ, ABS_GAS, ABS_BRAKE, ABS_HAT0X, ABS_HAT0Y,
    ABS_HAT2X, ABS_HAT2Y, ABS_PROFILE,
];

pub fn mouse_target_to_evdev(target: &str) -> Option<u16> {
    match target {
        "LMB" => Some(0x110),
        "RMB" => Some(0x111),
        "MMB" => Some(0x112),
        "Mouse4" => Some(0x113),
        "Mouse5" => Some(0x114),
        _ => None,
    }
}

pub fn dir_to_key(mode: &str, dir: &str) -> Option<u16> {
    match (mode, dir) {
        ("wasd", "up") => Some(17),
        ("wasd", "left") => Some(30),
        ("wasd", "down") => Some(31),
        ("wasd", "right") => Some(32),
        ("arrows", "up") => Some(103),
        ("arrows", "down") => Some(108),
        ("arrows", "left") => Some(105),
        ("arrows", "right") => Some(106),
        _ => None,
    }
}

pub fn bitmask_has(hex_line: &str, bit_num: usize) -> bool {
    let words: Vec<&str> = hex_line.split_whitespace().collect();
    let word_idx = bit_num / 64;
    let bit_pos = bit_num % 64;
    if word_idx >= words.len() {
        return false;
    }
    u64::from_str_radix(words[words.len() - 1 - word_idx], 16)
        .map(|v| ((v >> bit_pos) & 1) != 0)
        .unwrap_or(false)
}

#[derive(Debug, Clone)]
pub struct DiscoveredGamepad {
    pub id: String,
    pub name: String,
    pub family: &'static str,
    pub evdev: String,
}

pub fn detect_family(name: &str, vendor: &str, product: &str) -> &'static str {
    let vl = vendor.to_ascii_lowercase();
    let pl = product.to_ascii_lowercase();
    let nl = format!("{name} {vl} {pl}").to_ascii_lowercase();
    if vl == "28de"
        || ["steam controller", "steam deck", "valve", "neptune"]
            .iter()
            .any(|k| nl.contains(k))
    {
        return "steam";
    }
    if vl == "054c"
        || ["dualsense", "dualshock", "sony", "playstation", "ps4", "ps5"]
            .iter()
            .any(|k| nl.contains(k))
    {
        return "playstation";
    }
    if vl == "057e"
        || ["nintendo", "switch", "joy-con", "pro controller"]
            .iter()
            .any(|k| nl.contains(k))
    {
        return "nintendo";
    }
    if (vl == "045e" && matches!(pl.as_str(), "02e3" | "0b00" | "0b05" | "0b22"))
        || (nl.contains("elite")
            && ["xbox", "microsoft", "045e"].iter().any(|k| nl.contains(k)))
    {
        return "xbox_elite";
    }
    "xbox"
}

pub fn discover_active_gamepad(prefer: &str) -> Option<DiscoveredGamepad> {
    let txt = fs::read_to_string("/proc/bus/input/devices").ok()?;
    let mut cands = Vec::new();
    for blk in txt.trim().split("\n\n") {
        let (mut vendor, mut product, mut name, mut uniq, mut key) =
            (String::new(), String::new(), String::new(), String::new(), String::new());
        let mut handlers: Vec<String> = Vec::new();
        for ln in blk.lines() {
            if let Some(rest) = ln.strip_prefix("I:") {
                for tok in rest.split_whitespace() {
                    if let Some(v) = tok.strip_prefix("Vendor=") {
                        vendor = v.to_ascii_lowercase();
                    } else if let Some(p) = tok.strip_prefix("Product=") {
                        product = p.to_ascii_lowercase();
                    }
                }
            } else if let Some(rest) = ln.strip_prefix("N: Name=") {
                name = rest.trim().trim_matches('"').to_string();
            } else if let Some(rest) = ln.strip_prefix("U: Uniq=") {
                uniq = rest.trim().to_string();
            } else if let Some(rest) = ln.strip_prefix("H: Handlers=") {
                handlers = rest.split_whitespace().map(str::to_string).collect();
            } else if let Some(rest) = ln.strip_prefix("B: KEY=") {
                key = rest.trim().to_string();
            }
        }
        if name.is_empty() {
            continue;
        }
        let nl = name.to_ascii_lowercase();
        if ["touchpad", "motion sensors", "consumer control", "keyboard", "mouse", "nc-ui-"]
            .iter()
            .any(|s| nl.contains(s))
        {
            continue;
        }
        let has_js = handlers.iter().any(|h| h.starts_with("js"));
        let has_gp = bitmask_has(&key, BTN_SOUTH as usize) || bitmask_has(&key, 0x120);
        if !(has_js || has_gp) {
            continue;
        }
        let Some(ev_h) = handlers.iter().find(|h| h.starts_with("event")) else {
            continue;
        };
        let ev_path = format!("/dev/input/{ev_h}");
        if !Path::new(&ev_path).exists() || fs::File::open(&ev_path).is_err() {
            continue;
        }
        let uniq_clean = uniq.to_ascii_lowercase().replace(':', "");
        let uniq_part = if uniq_clean.is_empty() { ev_h.as_str() } else { uniq_clean.as_str() };
        let family = detect_family(&name, &vendor, &product);
        cands.push(DiscoveredGamepad {
            id: format!("{vendor}_{product}_{uniq_part}"),
            name,
            family,
            evdev: ev_path,
        });
    }
    if !prefer.is_empty() {
        if let Some(m) = cands.iter().find(|c| c.evdev == prefer || c.id == prefer) {
            return Some(m.clone());
        }
    }
    cands.into_iter().next()
}

#[derive(Debug, Default, Clone)]
pub struct AxisMap {
    pub lx: Option<u16>,
    pub ly: Option<u16>,
    pub rx: Option<u16>,
    pub ry: Option<u16>,
    pub lt: Option<u16>,
    pub rt: Option<u16>,
    pub hat_x: Option<u16>,
    pub hat_y: Option<u16>,
}

pub fn resolve_evdev_axis_map(abs_ranges: &HashMap<u16, (i32, i32)>) -> AxisMap {
    let has = |a: u16| abs_ranges.contains_key(&a);
    let mut am = AxisMap {
        lx: has(ABS_X).then_some(ABS_X),
        ly: has(ABS_Y).then_some(ABS_Y),
        ..AxisMap::default()
    };
    if has(ABS_GAS) || has(ABS_BRAKE) {
        am.lt = has(ABS_BRAKE).then_some(ABS_BRAKE);
        am.rt = has(ABS_GAS).then_some(ABS_GAS);
        if has(ABS_RX) && has(ABS_RY) {
            am.rx = Some(ABS_RX);
            am.ry = Some(ABS_RY);
        } else {
            am.rx = has(ABS_Z).then_some(ABS_Z);
            am.ry = has(ABS_RZ).then_some(ABS_RZ);
        }
    } else if has(ABS_HAT2X) || has(ABS_HAT2Y) {
        am.lt = has(ABS_HAT2Y).then_some(ABS_HAT2Y);
        am.rt = has(ABS_HAT2X).then_some(ABS_HAT2X);
        am.rx = has(ABS_RX).then_some(ABS_RX);
        am.ry = has(ABS_RY).then_some(ABS_RY);
    } else if has(ABS_RX) && has(ABS_RY) {
        let (rx_mn, rx_mx) = abs_ranges[&ABS_RX];
        let z_mx = abs_ranges.get(&ABS_Z).map(|r| r.1).unwrap_or(0);
        if has(ABS_Z) && has(ABS_RZ) && rx_mn == 0 && rx_mx <= 255 && z_mx > 255 {
            am.rx = Some(ABS_Z);
            am.ry = Some(ABS_RZ);
            am.lt = Some(ABS_RX);
            am.rt = Some(ABS_RY);
        } else {
            am.rx = Some(ABS_RX);
            am.ry = Some(ABS_RY);
            am.lt = has(ABS_Z).then_some(ABS_Z);
            am.rt = has(ABS_RZ).then_some(ABS_RZ);
        }
    } else if has(ABS_Z) || has(ABS_RZ) {
        am.rx = has(ABS_Z).then_some(ABS_Z);
        am.ry = has(ABS_RZ).then_some(ABS_RZ);
    }
    if let Some(&(_, mx)) = abs_ranges.get(&ABS_HAT0X) {
        if mx <= 2 {
            am.hat_x = Some(ABS_HAT0X);
        }
    }
    if let Some(&(_, mx)) = abs_ranges.get(&ABS_HAT0Y) {
        if mx <= 2 {
            am.hat_y = Some(ABS_HAT0Y);
        }
    }
    am
}

pub fn resolve_evdev_btn_map(family: &str) -> HashMap<u16, &'static str> {
    let swap_xy = matches!(family, "xbox" | "xbox_elite" | "steam");
    HashMap::from([
        (BTN_SOUTH, "south"),
        (BTN_EAST, "east"),
        (BTN_NORTH, if swap_xy { "west" } else { "north" }),
        (BTN_WEST, if swap_xy { "north" } else { "west" }),
        (BTN_TL, "lb"),
        (BTN_TR, "rb"),
        (BTN_SELECT, "view"),
        (KEY_BACK, "view"),
        (BTN_START, "menu"),
        (BTN_MODE, "guide"),
        (KEY_HOMEPAGE, "guide"),
        (KEY_RECORD, "share"),
        (BTN_THUMBL, "l3"),
        (BTN_THUMBR, "r3"),
        (BTN_THUMB, "l3"),
        (BTN_THUMB2, "r3"),
        (BTN_GEAR_DOWN, "l4"),
        (BTN_GEAR_UP, "r4"),
        (BTN_GRIPR, "p1"),
        (BTN_GRIPR2, "p2"),
        (BTN_GRIPL, "p3"),
        (BTN_GRIPL2, "p4"),
        (BTN_TRIGGER_HAPPY5, "p1"),
        (BTN_TRIGGER_HAPPY6, "p2"),
        (BTN_TRIGGER_HAPPY7, "p3"),
        (BTN_TRIGGER_HAPPY8, "p4"),
        (BTN_TRIGGER_HAPPY1, "p1"),
        (BTN_TRIGGER_HAPPY2, "p2"),
        (BTN_TRIGGER_HAPPY3, "p3"),
        (BTN_TRIGGER_HAPPY4, "p4"),
        (BTN_DPAD_UP, "dup"),
        (BTN_DPAD_DOWN, "ddown"),
        (BTN_DPAD_LEFT, "dleft"),
        (BTN_DPAD_RIGHT, "dright"),
    ])
}

#[derive(Debug, Clone, Deserialize)]
#[serde(default)]
pub struct HwProfile {
    pub layout: String,
    pub curve: String,
    pub inner_dz: f64,
    pub outer_th: f64,
    pub trigger_cut: f64,
    pub inv_ly: bool,
    pub inv_ry: bool,
    pub swap_sticks: bool,
    pub cal_lx: f64,
    pub cal_ly: f64,
    pub cal_rx: f64,
    pub cal_ry: f64,
    pub stick_calc: String,
}

impl Default for HwProfile {
    fn default() -> Self {
        Self {
            layout: "xbox".into(),
            curve: "linear".into(),
            inner_dz: 8.0,
            outer_th: 95.0,
            trigger_cut: 85.0,
            inv_ly: false,
            inv_ry: false,
            swap_sticks: false,
            cal_lx: 0.0,
            cal_ly: 0.0,
            cal_rx: 0.0,
            cal_ry: 0.0,
            stick_calc: "radial".into(),
        }
    }
}

pub fn eval_response_curve(raw_mag: f64, inner_dz: f64, outer_th: f64, curve: &str) -> f64 {
    let m = raw_mag.clamp(0.0, 1.0);
    let lo = inner_dz.clamp(0.0, 0.45);
    let hi = outer_th.clamp(lo + 0.05, 1.0);
    if m <= lo {
        return 0.0;
    }
    if m >= hi {
        return 1.0;
    }
    let u = (m - lo) / (hi - lo);
    match curve {
        "aggressive" => u.powf(0.55),
        "relaxed" => u.powf(1.85),
        "instant" => (0.22 + 0.78 * u.powf(0.45)).min(1.0),
        "smooth" => u * u * (3.0 - 2.0 * u),
        _ => u,
    }
}

pub fn eval_trigger_curve(raw_pull: f64, trigger_cut: f64) -> f64 {
    let p = raw_pull.clamp(0.0, 1.0);
    let lo = 0.04;
    let hi = trigger_cut.clamp(lo + 0.06, 1.0);
    if p <= lo {
        0.0
    } else if p >= hi {
        1.0
    } else {
        (p - lo) / (hi - lo)
    }
}

pub fn apply_stick_calibration(rx: f64, ry: f64, prof: &HwProfile, is_right: bool) -> (f64, f64) {
    let (ox, oy) = if is_right { (prof.cal_rx, prof.cal_ry) } else { (prof.cal_lx, prof.cal_ly) };
    let x = (rx - ox).clamp(-1.0, 1.0);
    let mut y = (ry - oy).clamp(-1.0, 1.0);
    if (is_right && prof.inv_ry) || (!is_right && prof.inv_ly) {
        y = -y;
    }
    let inner_dz = prof.inner_dz / 100.0;
    let outer_th = prof.outer_th / 100.0;
    let calc = if prof.layout == "xbox_elite" { prof.stick_calc.as_str() } else { "radial" };

    if calc == "axis" {
        let mut ax = eval_response_curve(x.abs(), inner_dz, outer_th, &prof.curve) * if x < 0.0 { -1.0 } else { 1.0 };
        let mut ay = eval_response_curve(y.abs(), inner_dz, outer_th, &prof.curve) * if y < 0.0 { -1.0 } else { 1.0 };
        let m_out = ax.hypot(ay);
        if m_out > 1.0 {
            ax /= m_out;
            ay /= m_out;
        }
        return (ax, ay);
    }

    let mag = x.hypot(y);
    if mag < 1e-6 {
        return (0.0, 0.0);
    }
    let eff_in = if calc == "true_diag" { x.abs().max(y.abs()) } else { mag.min(1.0) };
    let out_mag = eval_response_curve(eff_in, inner_dz, outer_th, &prof.curve);
    if out_mag <= 0.0 {
        return (0.0, 0.0);
    }
    ((x / mag) * out_mag, (y / mag) * out_mag)
}

pub fn eval_8way_directions(
    cal_x: f64,
    cal_y: f64,
    active_dirs: &HashSet<&'static str>,
    thresh: f64,
    hyst: f64,
) -> HashSet<&'static str> {
    let hi = thresh.clamp(0.15, 0.85);
    let lo = (hi - hyst).max(0.05);
    let mut out = HashSet::new();
    if -cal_y >= if active_dirs.contains("up") { lo } else { hi } {
        out.insert("up");
    }
    if cal_y >= if active_dirs.contains("down") { lo } else { hi } {
        out.insert("down");
    }
    if -cal_x >= if active_dirs.contains("left") { lo } else { hi } {
        out.insert("left");
    }
    if cal_x >= if active_dirs.contains("right") { lo } else { hi } {
        out.insert("right");
    }
    out
}

pub fn rule_matches(rule: &str, val: &str, exact_plain: bool) -> bool {
    let r = rule.trim();
    let v = val.trim();
    if r.is_empty() || v.is_empty() {
        return false;
    }
    if let Some(pat) = r.strip_prefix('~') {
        if !pat.is_empty() {
            return RegexBuilder::new(pat)
                .case_insensitive(true)
                .build()
                .map(|re| re.is_match(v))
                .unwrap_or(false);
        }
    }
    if r.contains('*') || r.contains('?') || r.contains('|') {
        if let Ok(re) = RegexBuilder::new(r).case_insensitive(true).build() {
            return re.is_match(v);
        }
    }
    let rl = r.to_ascii_lowercase();
    let vl = v.to_ascii_lowercase();
    if exact_plain {
        rl == vl || vl.starts_with(&rl)
    } else {
        vl.contains(&rl)
    }
}

pub fn compile_macro_events(macro_val: &Value) -> Vec<(f64, u16, i32)> {
    let Some(steps) = macro_val.get("steps").and_then(Value::as_array) else {
        return Vec::new();
    };
    let t_mode = macro_val.get("timing_mode").and_then(Value::as_str).unwrap_or("recorded");
    let fixed_ms = macro_val
        .get("fixed_delay_ms")
        .and_then(Value::as_f64)
        .unwrap_or(25.0)
        .max(5.0);
    let speed_raw = macro_val.get("speed_mult").and_then(Value::as_f64).unwrap_or(1.0);
    let speed = if speed_raw.is_finite() && speed_raw > 0.0 {
        speed_raw.max(0.1)
    } else {
        1.0
    };

    let mut events: Vec<(f64, u16, i32)> = Vec::with_capacity(steps.len() * 2);
    let mut cur_ms = 0.0f64;
    for st in steps {
        let kc = st.get("keycode").and_then(Value::as_i64).unwrap_or(0);
        if kc <= 0 || kc >= 256 {
            continue;
        }
        let kcu = kc as u16;
        match t_mode {
            "zero" => {
                events.push((cur_ms, kcu, 1));
                events.push((cur_ms + 4.0, kcu, 0));
                cur_ms += 6.0;
            }
            "fixed" => {
                let wait = fixed_ms / speed;
                let hold = (fixed_ms / speed).max(8.0);
                cur_ms += wait;
                events.push((cur_ms, kcu, 1));
                events.push((cur_ms + hold, kcu, 0));
            }
            _ => {
                let raw_delay = st.get("delay_ms").and_then(Value::as_f64).unwrap_or(0.0);
                let raw_hold = st.get("hold_ms").and_then(Value::as_f64).unwrap_or(50.0);
                if !(raw_delay.is_finite() && raw_hold.is_finite()) {
                    continue;
                }
                let wait = raw_delay.max(0.0) / speed;
                let hold = raw_hold.max(10.0) / speed;
                cur_ms += wait;
                events.push((cur_ms, kcu, 1));
                events.push((cur_ms + hold, kcu, 0));
            }
        }
    }
    events.sort_by(|a, b| {
        a.0.total_cmp(&b.0)
            .then_with(|| (if a.2 == 1 { 0 } else { 1 }).cmp(&(if b.2 == 1 { 0 } else { 1 })))
    });
    events
}

#[derive(Default)]
pub struct KeyRefTracker {
    counts: HashMap<u16, usize>,
}

impl KeyRefTracker {
    /// Returns `true` if the virtual key transitioned `0 -> 1` and should be emitted down.
    pub fn press(&mut self, code: u16) -> bool {
        let e = self.counts.entry(code).or_insert(0);
        let first = *e == 0;
        *e += 1;
        first
    }

    /// Returns `true` if the virtual key transitioned `1 -> 0` and should be emitted up.
    pub fn release(&mut self, code: u16) -> bool {
        match self.counts.get_mut(&code) {
            Some(c) if *c > 1 => {
                *c -= 1;
                false
            }
            Some(c) if *c == 1 => {
                self.counts.remove(&code);
                true
            }
            _ => {
                self.counts.remove(&code);
                false
            }
        }
    }

    pub fn drain_all(&mut self) -> Vec<u16> {
        self.counts.drain().filter(|&(_, c)| c > 0).map(|(k, _)| k).collect()
    }

    pub fn count(&self, code: u16) -> usize {
        self.counts.get(&code).copied().unwrap_or(0)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn response_curves_and_deadzone() {
        assert_eq!(eval_response_curve(0.05, 0.08, 0.95, "linear"), 0.0);
        assert_eq!(eval_response_curve(0.98, 0.08, 0.95, "linear"), 1.0);
        assert!(eval_response_curve(0.5, 0.0, 1.0, "aggressive") > 0.5);
        assert!(eval_response_curve(0.5, 0.0, 1.0, "relaxed") < 0.5);
        assert!((eval_response_curve(0.5, 0.0, 1.0, "smooth") - 0.5).abs() < 1e-9);
    }

    #[test]
    fn window_rule_matching() {
        assert!(rule_matches("steam_app_", "steam_app_1091500", true));
        assert!(rule_matches("~^cyber.*2077$", "Cyberpunk 2077", false));
        assert!(rule_matches("firefox|chromium", "firefox", true));
        assert!(!rule_matches("kitty", "ghostty", true));
    }

    #[test]
    fn macro_compiler_ordering() {
        let m = json!({
            "timing_mode": "recorded",
            "speed_mult": 2.0,
            "steps": [
                {"keycode": 30, "delay_ms": 0, "hold_ms": 40},
                {"keycode": 31, "delay_ms": 20, "hold_ms": 20}
            ]
        });
        let evs = compile_macro_events(&m);
        assert_eq!(evs, vec![(0.0, 30, 1), (10.0, 31, 1), (20.0, 30, 0), (20.0, 31, 0)]);
    }

    #[test]
    fn refcount_shared_key_no_double_release() {
        let mut tr = KeyRefTracker::default();
        assert!(tr.press(57)); // hold button A -> Space down
        assert!(!tr.press(57)); // turbo button B down -> Space still down (ref=2)
        assert!(!tr.release(57)); // turbo button B duty-off -> ref=1
        // releasing button B while turbo_down==false must NOT release again:
        assert_eq!(tr.count(57), 1);
        assert!(tr.release(57)); // release button A -> ref=0 -> Space up
        assert_eq!(tr.count(57), 0);
    }
}
