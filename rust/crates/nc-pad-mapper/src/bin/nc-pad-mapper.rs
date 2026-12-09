//! Low-jitter, deterministic `evdev` -> `/dev/uinput` gamepad-to-KBM daemon (`nc-pad-mapper`).
//! Connects directly to `$NIRI_SOCKET` `"EventStream"` with automatic reconnect,
//! normalizes mouse look by real `dt_sec`, and eliminates the legacy turbo double-release bug.

use nc_common::ipc::niri_request;
use nc_common::paths::{atomic_write_text, ncui_config_dir};
use nc_common::sys::set_process_name;
use nc_pad_mapper::uinput::{
    read_abs_info, read_input_events, set_evdev_grab, InputEvent, UinputDevice, EV_ABS, EV_KEY,
    EV_REL, REL_HWHEEL, REL_WHEEL, REL_X, REL_Y,
};
use nc_pad_mapper::{
    apply_stick_calibration, compile_macro_events, dir_to_key, discover_active_gamepad,
    eval_8way_directions, eval_trigger_curve, mouse_target_to_evdev, resolve_evdev_axis_map,
    resolve_evdev_btn_map, rule_matches, AxisMap, DiscoveredGamepad, HwProfile, KeyRefTracker,
    BTN_TL2, BTN_TR2, PAD_MAPPER_PID_FILE, PAD_MAPPER_STATUS_FILE, PROBE_AXES,
};
use serde_json::{json, Value};
use std::collections::{HashMap, HashSet};
use std::env;
use std::fs::{self, File, OpenOptions};
use std::io::{self, Read, Write};
use std::os::fd::AsRawFd;
use std::os::unix::fs::OpenOptionsExt;
use std::os::unix::net::UnixStream;
use std::path::Path;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{Duration, Instant};

static RUNNING: AtomicBool = AtomicBool::new(true);
static RELOAD: AtomicBool = AtomicBool::new(false);

extern "C" fn on_stop(_sig: libc::c_int) {
    RUNNING.store(false, Ordering::Relaxed);
}

extern "C" fn on_reload(_sig: libc::c_int) {
    RELOAD.store(true, Ordering::Relaxed);
}

struct MacroTask {
    pad_mode: String,
    events: Vec<(f64, u16, i32)>,
    idx: usize,
    start_t: Instant,
    reps_left: i64,
    pressed: HashSet<u16>,
}

struct TurboEntry {
    codes: Vec<u16>,
    wheel_val: i32,
    down: bool,
    next_ts: Instant,
}

struct Daemon {
    prefer_device: String,
    uinput: UinputDevice,
    pad_file: Option<File>,
    grabbed: bool,
    dev_info: Option<DiscoveredGamepad>,
    hw_prof: HwProfile,
    axis_map: AxisMap,
    btn_map: HashMap<u16, &'static str>,
    abs_ranges: HashMap<u16, (i32, i32)>,

    store: Value,
    macros_by_id: HashMap<String, Value>,
    windows_by_id: HashMap<u64, (String, String)>,
    focus_app_id: String,
    focus_title: String,
    active_prof: Option<Value>,
    paused: bool,

    lx: f64,
    ly: f64,
    rx: f64,
    ry: f64,
    lt: f64,
    rt: f64,
    lt_down: bool,
    rt_down: bool,
    hat_x: i32,
    hat_y: i32,
    phys_pressed: HashSet<String>,
    panic_since: Option<Instant>,

    refs: KeyRefTracker,
    held_by_ctrl: HashMap<String, Vec<u16>>,
    toggled_ctrls: HashMap<String, Vec<u16>>,
    turbo_entries: HashMap<String, TurboEntry>,
    active_dirs: [HashSet<&'static str>; 2],
    dir_codes_held: [HashSet<u16>; 2],
    rem_mouse: [f64; 2],
    rem_scroll: [f64; 2],
    macro_tasks: HashMap<String, MacroTask>,
    last_status_json: String,

    niri_stream: Option<UnixStream>,
    niri_buf: String,
    next_niri_retry: Instant,
    last_scan: Instant,
    last_tick: Instant,
}

fn load_json(path: &Path) -> Value {
    fs::read_to_string(path)
        .ok()
        .and_then(|s| serde_json::from_str(&s).ok())
        .unwrap_or(Value::Null)
}

fn load_hw_profile(dev_id: &str) -> HwProfile {
    if dev_id.is_empty() {
        return HwProfile::default();
    }
    let data = load_json(&ncui_config_dir().join("controllers.json"));
    data.get(dev_id)
        .and_then(|v| serde_json::from_value::<HwProfile>(v.clone()).ok())
        .unwrap_or_default()
}

fn load_macros_map() -> HashMap<String, Value> {
    let mut out = HashMap::new();
    let data = load_json(&ncui_config_dir().join("macros.json"));
    if let Some(arr) = data.as_array() {
        for (idx, m) in arr.iter().enumerate() {
            if m.is_object() {
                let mid = m
                    .get("id")
                    .and_then(Value::as_str)
                    .filter(|s| !s.is_empty())
                    .map(str::to_string)
                    .unwrap_or_else(|| idx.to_string());
                out.insert(mid, m.clone());
            }
        }
    }
    out
}

fn query_focused_window() -> (String, String) {
    if let Ok(resp) = niri_request("\"FocusedWindow\"", Duration::from_millis(800)) {
        if let Some(fw) = resp.pointer("/Ok/FocusedWindow").filter(|v| v.is_object()) {
            return (
                fw.get("app_id").and_then(Value::as_str).unwrap_or("").to_string(),
                fw.get("title").and_then(Value::as_str).unwrap_or("").to_string(),
            );
        }
    }
    (String::new(), String::new())
}

fn connect_niri_stream() -> Option<UnixStream> {
    let sock = env::var_os("NIRI_SOCKET").filter(|v| !v.is_empty())?;
    let mut stream = UnixStream::connect(sock).ok()?;
    stream.write_all(b"\"EventStream\"\n").ok()?;
    stream.flush().ok()?;
    stream.set_nonblocking(true).ok()?;
    Some(stream)
}

fn match_profile(store: &Value, app_id: &str, title: &str) -> Option<Value> {
    let profiles = store.get("profiles").and_then(Value::as_array)?;
    if profiles.is_empty() {
        return None;
    }
    let auto_switch = store.get("auto_switch").and_then(Value::as_bool).unwrap_or(true);
    let active_id = store.get("active_profile_id").and_then(Value::as_str).unwrap_or("");
    if !auto_switch {
        return profiles
            .iter()
            .find(|p| p.get("id").and_then(Value::as_str) == Some(active_id))
            .or_else(|| profiles.first())
            .cloned();
    }
    for p in profiles {
        let r = p.get("match_app_id").and_then(Value::as_str).unwrap_or("");
        if !r.is_empty() && rule_matches(r, app_id, true) {
            return Some(p.clone());
        }
    }
    for p in profiles {
        let r = p.get("match_title").and_then(Value::as_str).unwrap_or("");
        if !r.is_empty() && rule_matches(r, title, false) {
            return Some(p.clone());
        }
    }
    profiles
        .iter()
        .find(|p| p.get("is_fallback").and_then(Value::as_bool) == Some(true))
        .cloned()
}

impl Daemon {
    fn new(prefer_device: String) -> io::Result<Self> {
        let mut keys: Vec<u16> = (1..=248).collect();
        keys.extend_from_slice(&[0x110, 0x111, 0x112, 0x113, 0x114]);
        let uinput = UinputDevice::create(
            "nc-ui-virtual-kbm",
            0x4E43,
            0x504D,
            &keys,
            &[REL_X, REL_Y, REL_HWHEEL, REL_WHEEL],
        )?;
        let (focus_app_id, focus_title) = query_focused_window();
        let store = load_json(&ncui_config_dir().join("pad_profiles.json"));
        let now = Instant::now();
        let mut d = Self {
            prefer_device,
            uinput,
            pad_file: None,
            grabbed: false,
            dev_info: None,
            hw_prof: HwProfile::default(),
            axis_map: AxisMap::default(),
            btn_map: HashMap::new(),
            abs_ranges: HashMap::new(),
            store,
            macros_by_id: load_macros_map(),
            windows_by_id: HashMap::new(),
            focus_app_id,
            focus_title,
            active_prof: None,
            paused: false,
            lx: 0.0,
            ly: 0.0,
            rx: 0.0,
            ry: 0.0,
            lt: 0.0,
            rt: 0.0,
            lt_down: false,
            rt_down: false,
            hat_x: 0,
            hat_y: 0,
            phys_pressed: HashSet::new(),
            panic_since: None,
            refs: KeyRefTracker::default(),
            held_by_ctrl: HashMap::new(),
            toggled_ctrls: HashMap::new(),
            turbo_entries: HashMap::new(),
            active_dirs: [HashSet::new(), HashSet::new()],
            dir_codes_held: [HashSet::new(), HashSet::new()],
            rem_mouse: [0.0, 0.0],
            rem_scroll: [0.0, 0.0],
            macro_tasks: HashMap::new(),
            last_status_json: String::new(),
            niri_stream: connect_niri_stream(),
            niri_buf: String::new(),
            next_niri_retry: now + Duration::from_secs(2),
            last_scan: now - Duration::from_secs(5),
            last_tick: now,
        };
        d.select_active_profile();
        d.attach_gamepad();
        d.write_status(true);
        Ok(d)
    }

    fn press_code(&mut self, code: u16) {
        if self.refs.press(code) {
            self.uinput.emit(EV_KEY, code, 1);
            self.uinput.syn();
        }
    }

    fn release_code(&mut self, code: u16) {
        if self.refs.release(code) {
            self.uinput.emit(EV_KEY, code, 0);
            self.uinput.syn();
        }
    }

    fn release_all_virtual(&mut self) {
        self.held_by_ctrl.clear();
        self.toggled_ctrls.clear();
        self.turbo_entries.clear();
        self.active_dirs[0].clear();
        self.active_dirs[1].clear();
        self.dir_codes_held[0].clear();
        self.dir_codes_held[1].clear();
        self.macro_tasks.clear();
        let remaining = self.refs.drain_all();
        if !remaining.is_empty() {
            for kc in remaining {
                self.uinput.emit(EV_KEY, kc, 0);
            }
            self.uinput.syn();
        }
    }

    fn sync_grab(&mut self) {
        let want = self.pad_file.is_some()
            && !self.paused
            && self
                .active_prof
                .as_ref()
                .and_then(|p| p.get("exclusive_grab"))
                .and_then(Value::as_bool)
                .unwrap_or(false);
        if want == self.grabbed {
            return;
        }
        if let Some(ref f) = self.pad_file {
            if set_evdev_grab(f.as_raw_fd(), want) {
                self.grabbed = want;
            }
        } else {
            self.grabbed = false;
        }
    }

    fn detach_gamepad(&mut self) {
        if let Some(f) = self.pad_file.take() {
            if self.grabbed {
                let _ = set_evdev_grab(f.as_raw_fd(), false);
            }
        }
        self.grabbed = false;
        self.dev_info = None;
        self.phys_pressed.clear();
        self.panic_since = None;
        self.release_all_virtual();
    }

    fn attach_gamepad(&mut self) {
        let Some(dev) = discover_active_gamepad(&self.prefer_device) else {
            return;
        };
        if self.pad_file.is_some()
            && self.dev_info.as_ref().map(|d| d.evdev.as_str()) == Some(dev.evdev.as_str())
        {
            return;
        }
        self.detach_gamepad();
        let Ok(file) = OpenOptions::new()
            .read(true)
            .custom_flags(libc::O_NONBLOCK)
            .open(&dev.evdev)
        else {
            return;
        };
        let fd = file.as_raw_fd();
        self.abs_ranges.clear();
        let mut init_vals = Vec::new();
        for &ax in PROBE_AXES {
            if let Some(info) = read_abs_info(fd, ax) {
                self.abs_ranges.insert(ax, (info.minimum, info.maximum));
                init_vals.push((ax, info.value));
            }
        }
        self.axis_map = resolve_evdev_axis_map(&self.abs_ranges);
        self.btn_map = resolve_evdev_btn_map(dev.family);
        self.hw_prof = load_hw_profile(&dev.id);
        self.dev_info = Some(dev);
        self.pad_file = Some(file);
        for (ax, val) in init_vals {
            self.apply_abs(ax, val, false);
        }
        self.sync_grab();
        self.write_status(true);
    }

    fn select_active_profile(&mut self) {
        let next = match_profile(&self.store, &self.focus_app_id, &self.focus_title);
        let old_id = self
            .active_prof
            .as_ref()
            .and_then(|p| p.get("id"))
            .and_then(Value::as_str)
            .unwrap_or("");
        let new_id = next
            .as_ref()
            .and_then(|p| p.get("id"))
            .and_then(Value::as_str)
            .unwrap_or("");
        if old_id != new_id {
            self.release_all_virtual();
        }
        self.active_prof = next;
        self.sync_grab();
    }

    fn reload_configs(&mut self) {
        self.store = load_json(&ncui_config_dir().join("pad_profiles.json"));
        self.macros_by_id = load_macros_map();
        if let Some(ref d) = self.dev_info {
            self.hw_prof = load_hw_profile(&d.id);
        }
        self.paused = false;
        self.release_all_virtual();
        self.select_active_profile();
        self.write_status(true);
    }

    fn norm_axis(&self, ax: u16, val: i32, signed: bool) -> f64 {
        let (mn, mx) = self
            .abs_ranges
            .get(&ax)
            .copied()
            .unwrap_or(if signed { (-32768, 32767) } else { (0, 255) });
        let span = (mx - mn).max(1) as f64;
        let u = (val - mn) as f64 / span;
        if signed {
            (u * 2.0 - 1.0).clamp(-1.0, 1.0)
        } else {
            u.clamp(0.0, 1.0)
        }
    }

    fn apply_abs(&mut self, code: u16, val: i32, emit_edges: bool) {
        if self.axis_map.lx == Some(code) {
            self.lx = self.norm_axis(code, val, true);
        } else if self.axis_map.ly == Some(code) {
            self.ly = self.norm_axis(code, val, true);
        } else if self.axis_map.rx == Some(code) {
            self.rx = self.norm_axis(code, val, true);
        } else if self.axis_map.ry == Some(code) {
            self.ry = self.norm_axis(code, val, true);
        } else if self.axis_map.lt == Some(code) {
            self.lt = self.norm_axis(code, val, false);
            if emit_edges {
                let cut = self.hw_prof.trigger_cut / 100.0;
                let now_d = eval_trigger_curve(self.lt, cut) >= 0.45;
                if now_d != self.lt_down {
                    self.lt_down = now_d;
                    self.on_ctrl_edge("lt", now_d);
                }
            }
        } else if self.axis_map.rt == Some(code) {
            self.rt = self.norm_axis(code, val, false);
            if emit_edges {
                let cut = self.hw_prof.trigger_cut / 100.0;
                let now_d = eval_trigger_curve(self.rt, cut) >= 0.45;
                if now_d != self.rt_down {
                    self.rt_down = now_d;
                    self.on_ctrl_edge("rt", now_d);
                }
            }
        } else if self.axis_map.hat_x == Some(code) {
            let old = self.hat_x;
            self.hat_x = val.signum();
            if emit_edges && self.hat_x != old {
                if old < 0 {
                    self.on_ctrl_edge("dleft", false);
                } else if old > 0 {
                    self.on_ctrl_edge("dright", false);
                }
                if self.hat_x < 0 {
                    self.on_ctrl_edge("dleft", true);
                } else if self.hat_x > 0 {
                    self.on_ctrl_edge("dright", true);
                }
            }
        } else if self.axis_map.hat_y == Some(code) {
            let old = self.hat_y;
            self.hat_y = val.signum();
            if emit_edges && self.hat_y != old {
                if old < 0 {
                    self.on_ctrl_edge("dup", false);
                } else if old > 0 {
                    self.on_ctrl_edge("ddown", false);
                }
                if self.hat_y < 0 {
                    self.on_ctrl_edge("dup", true);
                } else if self.hat_y > 0 {
                    self.on_ctrl_edge("ddown", true);
                }
            }
        }
    }

    fn is_shift_held(&self) -> bool {
        let Some(binds) = self.active_prof.as_ref().and_then(|p| p.get("binds")).and_then(Value::as_object) else {
            return false;
        };
        for cid in &self.phys_pressed {
            if binds
                .get(cid)
                .and_then(|e| e.get("base"))
                .and_then(|b| b.get("kind"))
                .and_then(Value::as_str)
                == Some("shift")
            {
                return true;
            }
        }
        false
    }

    fn resolve_action(&self, cid: &str) -> Option<Value> {
        let entry = self.active_prof.as_ref()?.get("binds")?.get(cid)?;
        if self.is_shift_held() {
            if let Some(sh) = entry.get("shift").filter(|v| v.is_object()) {
                return Some(sh.clone());
            }
        }
        entry.get("base").filter(|v| v.is_object()).cloned()
    }

    fn spec_codes(spec: &Value) -> Vec<u16> {
        match spec.get("kind").and_then(Value::as_str).unwrap_or("") {
            "key" => spec
                .get("codes")
                .and_then(Value::as_array)
                .map(|arr| {
                    arr.iter()
                        .filter_map(Value::as_i64)
                        .filter(|&c| c > 0 && c < 256)
                        .map(|c| c as u16)
                        .collect()
                })
                .unwrap_or_default(),
            "mouse_btn" => spec
                .get("target")
                .and_then(Value::as_str)
                .and_then(mouse_target_to_evdev)
                .into_iter()
                .collect(),
            _ => Vec::new(),
        }
    }

    fn stop_macro_task(&mut self, cid: &str) {
        if let Some(t) = self.macro_tasks.remove(cid) {
            for kc in t.pressed {
                self.release_code(kc);
            }
        }
    }

    fn trigger_macro(&mut self, cid: &str, act: &Value) {
        let mid = act.get("macro_id").and_then(Value::as_str).unwrap_or("");
        let pad_mode = act.get("mode").and_then(Value::as_str).unwrap_or("once").to_string();
        if pad_mode == "toggle_loop" && self.macro_tasks.contains_key(cid) {
            self.stop_macro_task(cid);
            return;
        }
        let Some(m) = self.macros_by_id.get(mid) else { return };
        let events = compile_macro_events(m);
        if events.is_empty() {
            return;
        }
        let reps = match pad_mode.as_str() {
            "while_held" | "toggle_loop" => i64::MAX / 2,
            _ => m.get("repeat_count").and_then(Value::as_i64).unwrap_or(1).max(1),
        };
        self.stop_macro_task(cid);
        self.macro_tasks.insert(
            cid.to_string(),
            MacroTask {
                pad_mode,
                events,
                idx: 0,
                start_t: Instant::now(),
                reps_left: reps,
                pressed: HashSet::new(),
            },
        );
    }

    fn on_ctrl_edge(&mut self, cid: &str, pressed: bool) {
        if pressed {
            self.phys_pressed.insert(cid.to_string());
        } else {
            self.phys_pressed.remove(cid);
        }
        if self.phys_pressed.contains("view") && self.phys_pressed.contains("menu") {
            if self.panic_since.is_none() {
                self.panic_since = Some(Instant::now());
            }
        } else {
            self.panic_since = None;
        }
        if self.active_prof.is_none() || self.paused {
            return;
        }

        if !pressed {
            if let Some(old) = self.held_by_ctrl.remove(cid) {
                for kc in old {
                    self.release_code(kc);
                }
            }
            if let Some(te) = self.turbo_entries.remove(cid) {
                if te.down {
                    for kc in te.codes {
                        self.release_code(kc);
                    }
                }
            }
            if self.macro_tasks.get(cid).map(|t| t.pad_mode.as_str()) == Some("while_held") {
                self.stop_macro_task(cid);
            }
            return;
        }

        let Some(act) = self.resolve_action(cid) else { return };
        let kind = act.get("kind").and_then(Value::as_str).unwrap_or("");
        if kind == "shift" {
            return;
        }
        let hz = self
            .active_prof
            .as_ref()
            .and_then(|p| p.get("turbo_hz"))
            .and_then(Value::as_f64)
            .unwrap_or(12.0)
            .max(2.0);
        if kind == "mouse_wheel" {
            let val = if act.get("target").and_then(Value::as_str) == Some("WheelUp") { 1 } else { -1 };
            self.uinput.emit(EV_REL, REL_WHEEL, val);
            self.uinput.syn();
            if act.get("mode").and_then(Value::as_str) == Some("turbo") {
                self.turbo_entries.insert(
                    cid.to_string(),
                    TurboEntry {
                        codes: Vec::new(),
                        wheel_val: val,
                        down: false,
                        next_ts: Instant::now() + Duration::from_secs_f64(1.0 / hz),
                    },
                );
            }
            return;
        }
        if kind == "key" || kind == "mouse_btn" {
            let codes = Self::spec_codes(&act);
            if codes.is_empty() {
                return;
            }
            match act.get("mode").and_then(Value::as_str).unwrap_or("hold") {
                "toggle" => {
                    if let Some(prev) = self.toggled_ctrls.remove(cid) {
                        for kc in prev {
                            self.release_code(kc);
                        }
                    } else {
                        for &kc in &codes {
                            self.press_code(kc);
                        }
                        self.toggled_ctrls.insert(cid.to_string(), codes);
                    }
                }
                "turbo" => {
                    for &kc in &codes {
                        self.press_code(kc);
                    }
                    self.turbo_entries.insert(
                        cid.to_string(),
                        TurboEntry {
                            codes,
                            wheel_val: 0,
                            down: true,
                            next_ts: Instant::now() + Duration::from_secs_f64(0.5 / hz),
                        },
                    );
                }
                _ => {
                    for &kc in &codes {
                        self.press_code(kc);
                    }
                    self.held_by_ctrl.insert(cid.to_string(), codes);
                }
            }
            return;
        }
        if kind == "macro" {
            self.trigger_macro(cid, &act);
        }
    }

    fn drain_gamepad(&mut self) {
        let Some(fd) = self.pad_file.as_ref().map(AsRawFd::as_raw_fd) else { return };
        let mut evs: Vec<InputEvent> = Vec::new();
        match read_input_events(fd, &mut evs) {
            Ok(true) => {}
            Ok(false) | Err(_) => {
                self.detach_gamepad();
                self.write_status(true);
                return;
            }
        }
        let has_analog_lt = self.axis_map.lt.is_some();
        let has_analog_rt = self.axis_map.rt.is_some();
        for ev in evs {
            if ev.ev_type == EV_ABS {
                self.apply_abs(ev.code, ev.value, true);
            } else if ev.ev_type == EV_KEY {
                let down = ev.value != 0;
                if ev.code == BTN_TL2 && !has_analog_lt {
                    self.lt = if down { 1.0 } else { 0.0 };
                    self.on_ctrl_edge("lt", down);
                } else if ev.code == BTN_TR2 && !has_analog_rt {
                    self.rt = if down { 1.0 } else { 0.0 };
                    self.on_ctrl_edge("rt", down);
                } else if let Some(&cid) = self.btn_map.get(&ev.code) {
                    self.on_ctrl_edge(cid, down);
                }
            }
        }
    }

    fn drain_niri(&mut self) {
        let mut buf = [0u8; 8192];
        let mut eof = false;
        if let Some(ref mut s) = self.niri_stream {
            loop {
                match s.read(&mut buf) {
                    Ok(0) => {
                        eof = true;
                        break;
                    }
                    Ok(n) => self.niri_buf.push_str(&String::from_utf8_lossy(&buf[..n])),
                    Err(ref e) if e.kind() == io::ErrorKind::WouldBlock => break,
                    Err(_) => {
                        eof = true;
                        break;
                    }
                }
            }
        }
        if eof {
            self.niri_stream = None;
            self.niri_buf.clear();
            self.next_niri_retry = Instant::now() + Duration::from_secs(2);
            return;
        }
        let mut changed = false;
        while let Some(pos) = self.niri_buf.find('\n') {
            let line = self.niri_buf[..pos].trim().to_string();
            self.niri_buf.drain(..=pos);
            let Ok(v) = serde_json::from_str::<Value>(&line) else { continue };
            if let Some(ws) = v.pointer("/WindowsChanged/windows").and_then(Value::as_array) {
                self.windows_by_id.clear();
                for w in ws {
                    if let Some(id) = w.get("id").and_then(Value::as_u64) {
                        let a = w.get("app_id").and_then(Value::as_str).unwrap_or("").to_string();
                        let t = w.get("title").and_then(Value::as_str).unwrap_or("").to_string();
                        if w.get("is_focused").and_then(Value::as_bool) == Some(true) {
                            self.focus_app_id = a.clone();
                            self.focus_title = t.clone();
                            changed = true;
                        }
                        self.windows_by_id.insert(id, (a, t));
                    }
                }
            } else if let Some(w) = v.pointer("/WindowOpenedOrChanged/window") {
                if let Some(id) = w.get("id").and_then(Value::as_u64) {
                    let a = w.get("app_id").and_then(Value::as_str).unwrap_or("").to_string();
                    let t = w.get("title").and_then(Value::as_str).unwrap_or("").to_string();
                    if w.get("is_focused").and_then(Value::as_bool) == Some(true) {
                        self.focus_app_id = a.clone();
                        self.focus_title = t.clone();
                        changed = true;
                    }
                    self.windows_by_id.insert(id, (a, t));
                }
            } else if let Some(id) = v.pointer("/WindowClosed/id").and_then(Value::as_u64) {
                self.windows_by_id.remove(&id);
            } else if let Some(fc) = v.get("WindowFocusChanged") {
                match fc.get("id").and_then(Value::as_u64) {
                    Some(id) => {
                        if let Some((a, t)) = self.windows_by_id.get(&id) {
                            self.focus_app_id = a.clone();
                            self.focus_title = t.clone();
                        }
                    }
                    None => {
                        self.focus_app_id.clear();
                        self.focus_title.clear();
                    }
                }
                changed = true;
            }
        }
        if changed {
            self.select_active_profile();
            self.write_status(false);
        }
    }

    fn tick_continuous(&mut self, now: Instant) -> bool {
        let dt_sec = now.duration_since(self.last_tick).as_secs_f64().clamp(0.0005, 0.05);
        self.last_tick = now;

        if let Some(ps) = self.panic_since {
            if now.duration_since(ps) >= Duration::from_millis(800) && !self.paused {
                self.paused = true;
                self.panic_since = None;
                self.release_all_virtual();
                self.sync_grab();
                self.write_status(true);
                return false;
            }
        }
        let Some(prof) = self.active_prof.clone() else { return false };
        if self.paused {
            return false;
        }

        let mut any_active = self.panic_since.is_some();
        let (rlx, rly, rrx, rry) = if self.hw_prof.swap_sticks {
            (self.rx, self.ry, self.lx, self.ly)
        } else {
            (self.lx, self.ly, self.rx, self.ry)
        };
        let (clx, cly) = apply_stick_calibration(rlx, rly, &self.hw_prof, false);
        let (crx, cry) = apply_stick_calibration(rrx, rry, &self.hw_prof, true);

        let (mut total_dx, mut total_dy, mut total_wv, mut total_wh) = (0i32, 0i32, 0i32, 0i32);
        let dt_ratio = dt_sec / 0.008;
        for (si, (skey, cx, cy)) in [("l_stick", clx, cly), ("r_stick", crx, cry)].into_iter().enumerate() {
            let Some(scfg) = prof.get(skey) else { continue };
            let smode = scfg.get("mode").and_then(Value::as_str).unwrap_or("off");
            match smode {
                "wasd" | "arrows" => {
                    let th = scfg.get("threshold").and_then(Value::as_f64).unwrap_or(35.0) / 100.0;
                    let new_dirs = eval_8way_directions(cx, cy, &self.active_dirs[si], th, 0.08);
                    let want: HashSet<u16> = new_dirs.iter().filter_map(|d| dir_to_key(smode, d)).collect();
                    let rel: Vec<u16> = self.dir_codes_held[si].difference(&want).copied().collect();
                    let prs: Vec<u16> = want.difference(&self.dir_codes_held[si]).copied().collect();
                    for kc in rel {
                        self.release_code(kc);
                    }
                    for kc in prs {
                        self.press_code(kc);
                    }
                    if !want.is_empty() {
                        any_active = true;
                    }
                    self.active_dirs[si] = new_dirs;
                    self.dir_codes_held[si] = want;
                }
                "mouse" => {
                    if cx.hypot(cy) > 0.005 {
                        any_active = true;
                        let inv_y = scfg.get("invert_y").and_then(Value::as_bool).unwrap_or(false);
                        let sens = prof.get("mouse_sens").and_then(Value::as_f64).unwrap_or(18.0);
                        let scale = sens * 1.15 * dt_ratio;
                        let sy = if inv_y { -cy } else { cy };
                        let fx = cx * scale + self.rem_mouse[0];
                        let fy = sy * scale + self.rem_mouse[1];
                        let dx = fx.trunc() as i32;
                        let dy = fy.trunc() as i32;
                        self.rem_mouse = [fx - dx as f64, fy - dy as f64];
                        total_dx += dx;
                        total_dy += dy;
                    } else {
                        self.rem_mouse = [0.0, 0.0];
                    }
                }
                "scroll" if cx.hypot(cy) > 0.05 => {
                    any_active = true;
                    let ssens = prof.get("scroll_sens").and_then(Value::as_f64).unwrap_or(4.0) * 0.08 * dt_ratio;
                    let fx = cx * ssens + self.rem_scroll[0];
                    let fy = (-cy) * ssens + self.rem_scroll[1];
                    let wh = fx.trunc() as i32;
                    let wv = fy.trunc() as i32;
                    self.rem_scroll = [fx - wh as f64, fy - wv as f64];
                    total_wh += wh;
                    total_wv += wv;
                }
                _ => {}
            }
        }
        if total_dx != 0 || total_dy != 0 || total_wv != 0 || total_wh != 0 {
            if total_dx != 0 {
                self.uinput.emit(EV_REL, REL_X, total_dx);
            }
            if total_dy != 0 {
                self.uinput.emit(EV_REL, REL_Y, total_dy);
            }
            if total_wv != 0 {
                self.uinput.emit(EV_REL, REL_WHEEL, total_wv);
            }
            if total_wh != 0 {
                self.uinput.emit(EV_REL, REL_HWHEEL, total_wh);
            }
            self.uinput.syn();
        }

        if !self.turbo_entries.is_empty() {
            any_active = true;
            let hz = prof.get("turbo_hz").and_then(Value::as_f64).unwrap_or(12.0).max(2.0);
            let half = Duration::from_secs_f64(0.5 / hz);
            let full = Duration::from_secs_f64(1.0 / hz);
            let mut key_ops: Vec<(u16, bool)> = Vec::new();
            let mut wheels: Vec<i32> = Vec::new();
            for te in self.turbo_entries.values_mut() {
                if now >= te.next_ts {
                    if te.wheel_val != 0 {
                        wheels.push(te.wheel_val);
                        te.next_ts = now + full;
                    } else {
                        te.down = !te.down;
                        for &kc in &te.codes {
                            key_ops.push((kc, te.down));
                        }
                        te.next_ts = now + half;
                    }
                }
            }
            for wv in wheels {
                self.uinput.emit(EV_REL, REL_WHEEL, wv);
                self.uinput.syn();
            }
            for (kc, down) in key_ops {
                if down {
                    self.press_code(kc);
                } else {
                    self.release_code(kc);
                }
            }
        }

        if !self.macro_tasks.is_empty() {
            any_active = true;
            let mut done = Vec::new();
            let mut ops: Vec<(u16, bool)> = Vec::new();
            for (cid, task) in self.macro_tasks.iter_mut() {
                while task.idx < task.events.len() {
                    let (t_ms, kc, val) = task.events[task.idx];
                    if now < task.start_t + Duration::from_secs_f64(t_ms / 1000.0) {
                        break;
                    }
                    task.idx += 1;
                    if val != 0 {
                        ops.push((kc, true));
                        task.pressed.insert(kc);
                    } else {
                        ops.push((kc, false));
                        task.pressed.remove(&kc);
                    }
                }
                if task.idx >= task.events.len() {
                    task.reps_left -= 1;
                    if task.reps_left > 0 {
                        task.idx = 0;
                        task.start_t = now + Duration::from_millis(20);
                    } else {
                        done.push(cid.clone());
                    }
                }
            }
            for (kc, down) in ops {
                if down {
                    self.press_code(kc);
                } else {
                    self.release_code(kc);
                }
            }
            for cid in done {
                self.stop_macro_task(&cid);
            }
        }

        any_active
    }

    fn write_status(&mut self, force: bool) {
        let title_trunc: String = self.focus_title.chars().take(60).collect();
        let payload = json!({
            "running": true,
            "pid": std::process::id(),
            "device_name": self.dev_info.as_ref().map(|d| d.name.as_str()).unwrap_or(""),
            "device_evdev": self.dev_info.as_ref().map(|d| d.evdev.as_str()).unwrap_or(""),
            "active_profile_id": self.active_prof.as_ref().and_then(|p| p.get("id")).and_then(Value::as_str).unwrap_or(""),
            "active_profile_name": self.active_prof.as_ref().and_then(|p| p.get("name")).and_then(Value::as_str).unwrap_or(""),
            "app_id": self.focus_app_id,
            "title": title_trunc,
            "grabbed": self.grabbed,
            "paused": self.paused,
        })
        .to_string();
        if !force && payload == self.last_status_json {
            return;
        }
        self.last_status_json = payload.clone();
        let _ = atomic_write_text(Path::new(PAD_MAPPER_STATUS_FILE), &payload, None);
    }

    fn run(&mut self) {
        let mut need_fast = false;
        while RUNNING.load(Ordering::Relaxed) {
            if RELOAD.swap(false, Ordering::Relaxed) {
                self.reload_configs();
            }
            let now = Instant::now();
            if self.pad_file.is_none() && now.duration_since(self.last_scan) >= Duration::from_secs(2) {
                self.last_scan = now;
                self.attach_gamepad();
            }
            if self.niri_stream.is_none() && now >= self.next_niri_retry {
                self.niri_stream = connect_niri_stream();
                self.next_niri_retry = now + Duration::from_secs(2);
            }

            let mut pfds = [
                libc::pollfd { fd: -1, events: libc::POLLIN, revents: 0 },
                libc::pollfd { fd: -1, events: libc::POLLIN, revents: 0 },
            ];
            let mut nfds = 0usize;
            let pad_idx = if let Some(ref f) = self.pad_file {
                let i = nfds;
                pfds[i].fd = f.as_raw_fd();
                nfds += 1;
                Some(i)
            } else {
                None
            };
            let niri_idx = if let Some(ref s) = self.niri_stream {
                let i = nfds;
                pfds[i].fd = s.as_raw_fd();
                nfds += 1;
                Some(i)
            } else {
                None
            };
            let timeout_ms: libc::c_int = if need_fast { 4 } else { 2000 };
            let rc = unsafe { libc::poll(pfds.as_mut_ptr(), nfds as libc::nfds_t, timeout_ms) };
            if rc > 0 {
                if let Some(i) = pad_idx {
                    if pfds[i].revents != 0 {
                        self.drain_gamepad();
                    }
                }
                if let Some(i) = niri_idx {
                    if pfds[i].revents != 0 {
                        self.drain_niri();
                    }
                }
            }
            need_fast = self.tick_continuous(Instant::now());
        }
        self.detach_gamepad();
    }
}

fn main() {
    set_process_name("nc-pad-mapper");
    let mut prefer = String::new();
    let args: Vec<String> = env::args().skip(1).collect();
    let mut i = 0;
    while i < args.len() {
        if args[i] == "--device" && i + 1 < args.len() {
            prefer = args[i + 1].clone();
            i += 2;
        } else {
            i += 1;
        }
    }

    unsafe {
        libc::signal(libc::SIGTERM, on_stop as *const () as libc::sighandler_t);
        libc::signal(libc::SIGINT, on_stop as *const () as libc::sighandler_t);
        libc::signal(libc::SIGHUP, on_reload as *const () as libc::sighandler_t);
    }

    let _ = atomic_write_text(Path::new(PAD_MAPPER_PID_FILE), &std::process::id().to_string(), None);
    match Daemon::new(prefer) {
        Ok(mut d) => d.run(),
        Err(e) => {
            eprintln!("nc-pad-mapper: failed to initialize uinput: {e}");
            let _ = fs::remove_file(PAD_MAPPER_PID_FILE);
            std::process::exit(1);
        }
    }
    let _ = fs::remove_file(PAD_MAPPER_PID_FILE);
    let _ = atomic_write_text(Path::new(PAD_MAPPER_STATUS_FILE), r#"{"running":false}"#, None);
}
