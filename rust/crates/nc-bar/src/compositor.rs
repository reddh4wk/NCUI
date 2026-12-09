//! Direct Wayland compositor event stream (Niri native `$NIRI_SOCKET` + Sway/Hyprland adapters).

use nc_common::ipc::niri_request;
use serde_json::Value;
use std::collections::HashMap;
use std::env;
use std::io::{BufRead, BufReader, Write};
use std::os::unix::net::UnixStream;
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::Duration;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct WorkspaceInfo {
    pub id: u64,
    pub idx: i32,
    pub name: String,
    pub output: String,
    pub is_active: bool,
    pub is_focused: bool,
    pub is_urgent: bool,
    pub is_occupied: bool,
}

#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct CompositorSnapshot {
    pub compositor: String,
    pub workspaces: Vec<WorkspaceInfo>,
    pub focused_title: String,
    pub focused_app_id: String,
    pub focused_output: String,
    pub kb_layout_short: String,
    pub kb_layout_full: String,
    pub focus_seq: u64,
}

pub fn detect_compositor() -> &'static str {
    if env::var_os("NIRI_SOCKET").filter(|v| !v.is_empty()).is_some() {
        return "niri";
    }
    if env::var_os("HYPRLAND_INSTANCE_SIGNATURE").filter(|v| !v.is_empty()).is_some() {
        return "hyprland";
    }
    if env::var_os("SWAYSOCK").filter(|v| !v.is_empty()).is_some() {
        return "sway";
    }
    if let Ok(d) = env::var("XDG_CURRENT_DESKTOP") {
        let dl = d.to_ascii_lowercase();
        for c in ["niri", "hyprland", "sway", "river", "wayfire", "labwc", "qtile"] {
            if dl.contains(c) {
                return c;
            }
        }
    }
    "generic"
}

fn shorten_layout_name(name: &str) -> String {
    let low = name.trim().to_ascii_lowercase();
    if low.is_empty() {
        return "US".into();
    }
    for (needle, code) in [
        ("italian", "IT"),
        ("english (us", "US"),
        ("english (uk", "UK"),
        ("english", "US"),
        ("german", "DE"),
        ("french", "FR"),
        ("spanish", "ES"),
        ("portuguese", "PT"),
        ("russian", "RU"),
        ("japanese", "JP"),
        ("korean", "KR"),
        ("chinese", "ZH"),
        ("polish", "PL"),
        ("dutch", "NL"),
        ("swedish", "SE"),
        ("norwegian", "NO"),
        ("danish", "DK"),
        ("finnish", "FI"),
        ("czech", "CZ"),
        ("turkish", "TR"),
        ("ukrainian", "UA"),
        ("swiss", "CH"),
    ] {
        if low.contains(needle) {
            return code.into();
        }
    }
    let clean: String = name.chars().filter(|c| c.is_ascii_alphabetic()).take(2).collect();
    if clean.is_empty() { "??".into() } else { clean.to_ascii_uppercase() }
}

pub fn focus_workspace(compositor: &str, ws_idx: i32, ws_id: u64, output: &str) {
    match compositor {
        "niri" => {
            if !output.is_empty() {
                let _ = niri_request(
                    &serde_json::json!({"Action":{"FocusOutput":{"output": output}}}).to_string(),
                    Duration::from_millis(250),
                );
            }
            let req = if ws_id > 0 {
                serde_json::json!({"Action":{"FocusWorkspace":{"reference":{"Id": ws_id}}}})
            } else {
                serde_json::json!({"Action":{"FocusWorkspace":{"reference":{"Index": ws_idx}}}})
            };
            let _ = niri_request(&req.to_string(), Duration::from_millis(250));
        }
        "sway" => {
            let _ = Command::new("swaymsg")
                .arg(format!("workspace number {ws_idx}"))
                .stdout(Stdio::null())
                .stderr(Stdio::null())
                .spawn();
        }
        "hyprland" => {
            let _ = Command::new("hyprctl")
                .args(["dispatch", "workspace", &ws_idx.to_string()])
                .stdout(Stdio::null())
                .stderr(Stdio::null())
                .spawn();
        }
        _ => {}
    }
}

pub fn step_workspace(compositor: &str, delta: i32) {
    match compositor {
        "niri" => {
            let action = if delta > 0 {
                r#"{"Action":{"FocusWorkspaceDown":{}}}"#
            } else {
                r#"{"Action":{"FocusWorkspaceUp":{}}}"#
            };
            let _ = niri_request(action, Duration::from_millis(250));
        }
        "sway" => {
            let dir = if delta > 0 { "next_on_output" } else { "prev_on_output" };
            let _ = Command::new("swaymsg").args(["workspace", dir]).spawn();
        }
        "hyprland" => {
            let dir = if delta > 0 { "e+1" } else { "e-1" };
            let _ = Command::new("hyprctl").args(["dispatch", "workspace", dir]).spawn();
        }
        _ => {}
    }
}

pub fn start_compositor_stream<F>(
    shared: Arc<Mutex<CompositorSnapshot>>,
    stop: Arc<AtomicBool>,
    on_change: F,
) where
    F: Fn() + Send + Sync + 'static,
{
    let comp = detect_compositor();
    {
        let mut g = shared.lock().unwrap();
        g.compositor = comp.to_string();
    }
    if comp == "niri" {
        let _ = thread::Builder::new()
            .name("nc-bar-niri".into())
            .spawn(move || run_niri_loop(shared, stop, on_change));
    } else if comp == "sway" || comp == "hyprland" {
        let _ = thread::Builder::new()
            .name("nc-bar-wm".into())
            .spawn(move || run_poll_wm_loop(comp, shared, stop, on_change));
    }
}

fn run_niri_loop<F>(
    shared: Arc<Mutex<CompositorSnapshot>>,
    stop: Arc<AtomicBool>,
    on_change: F,
) where
    F: Fn(),
{
    let mut windows: HashMap<u64, (String, String, Option<u64>)> = HashMap::new();
    let mut kb_names: Vec<String> = Vec::new();
    while !stop.load(Ordering::Relaxed) {
        let Some(sock) = env::var_os("NIRI_SOCKET").filter(|v| !v.is_empty()) else {
            thread::sleep(Duration::from_secs(2));
            continue;
        };
        let Ok(mut stream) = UnixStream::connect(&sock) else {
            thread::sleep(Duration::from_secs(2));
            continue;
        };
        if stream.write_all(b"\"EventStream\"\n").is_err() || stream.flush().is_err() {
            thread::sleep(Duration::from_secs(2));
            continue;
        }
        let _ = stream.set_read_timeout(Some(Duration::from_secs(2)));
        let mut reader = BufReader::new(stream);
        let mut line = String::new();
        while !stop.load(Ordering::Relaxed) {
            line.clear();
            match reader.read_line(&mut line) {
                Ok(0) => break,
                Ok(_) => {
                    let Ok(v) = serde_json::from_str::<Value>(line.trim()) else { continue };
                    let mut changed = false;
                    let mut g = shared.lock().unwrap();
                    if let Some(arr) = v.pointer("/WorkspacesChanged/workspaces").and_then(Value::as_array) {
                        let mut wss: Vec<WorkspaceInfo> = arr
                            .iter()
                            .map(|w| {
                                let id = w.get("id").and_then(Value::as_u64).unwrap_or(0);
                                WorkspaceInfo {
                                    id,
                                    idx: w.get("idx").and_then(Value::as_i64).unwrap_or(0) as i32,
                                    name: w.get("name").and_then(Value::as_str).unwrap_or("").to_string(),
                                    output: w.get("output").and_then(Value::as_str).unwrap_or("").to_string(),
                                    is_active: w.get("is_active").and_then(Value::as_bool).unwrap_or(false),
                                    is_focused: w.get("is_focused").and_then(Value::as_bool).unwrap_or(false),
                                    is_urgent: w.get("is_urgent").and_then(Value::as_bool).unwrap_or(false),
                                    is_occupied: w.get("active_window_id").is_some_and(|x| !x.is_null()),
                                }
                            })
                            .collect();
                        wss.sort_by(|a, b| a.output.cmp(&b.output).then_with(|| a.idx.cmp(&b.idx)));
                        if let Some(fws) = wss.iter().find(|w| w.is_focused) {
                            g.focused_output = fws.output.clone();
                        }
                        if g.workspaces != wss {
                            g.workspaces = wss;
                            changed = true;
                        }
                    } else if let Some(wa) = v.get("WorkspaceActivated") {
                        let aid = wa.get("id").and_then(Value::as_u64).unwrap_or(0);
                        let focused = wa.get("focused").and_then(Value::as_bool).unwrap_or(false);
                        let target_out = g.workspaces.iter().find(|w| w.id == aid).map(|w| w.output.clone());
                        for w in &mut g.workspaces {
                            if target_out.as_deref() == Some(w.output.as_str()) {
                                w.is_active = w.id == aid;
                            }
                            if focused {
                                w.is_focused = w.id == aid;
                            }
                        }
                        if focused {
                            if let Some(o) = target_out {
                                g.focused_output = o;
                            }
                            g.focus_seq = g.focus_seq.wrapping_add(1);
                        }
                        changed = true;
                    } else if let Some(wu) = v.get("WorkspaceUrgencyChanged") {
                        let uid = wu.get("id").and_then(Value::as_u64).unwrap_or(0);
                        let urg = wu.get("urgent").and_then(Value::as_bool).unwrap_or(false);
                        if let Some(w) = g.workspaces.iter_mut().find(|w| w.id == uid) {
                            w.is_urgent = urg;
                            changed = true;
                        }
                    } else if let Some(wac) = v.get("WorkspaceActiveWindowChanged") {
                        let wid = wac.get("workspace_id").and_then(Value::as_u64).unwrap_or(0);
                        let occ = wac.get("active_window_id").is_some_and(|x| !x.is_null());
                        if let Some(w) = g.workspaces.iter_mut().find(|w| w.id == wid) {
                            w.is_occupied = occ;
                            changed = true;
                        }
                    } else if let Some(arr) = v.pointer("/WindowsChanged/windows").and_then(Value::as_array) {
                        windows.clear();
                        g.focused_title.clear();
                        g.focused_app_id.clear();
                        for w in arr {
                            if let Some(id) = w.get("id").and_then(Value::as_u64) {
                                let title = w.get("title").and_then(Value::as_str).unwrap_or("").to_string();
                                let app = w.get("app_id").and_then(Value::as_str).unwrap_or("").to_string();
                                let ws_id = w.get("workspace_id").and_then(Value::as_u64);
                                if w.get("is_focused").and_then(Value::as_bool) == Some(true) {
                                    g.focused_title = title.clone();
                                    g.focused_app_id = app.clone();
                                }
                                windows.insert(id, (title, app, ws_id));
                            }
                        }
                        changed = true;
                    } else if let Some(w) = v.pointer("/WindowOpenedOrChanged/window") {
                        if let Some(id) = w.get("id").and_then(Value::as_u64) {
                            let title = w.get("title").and_then(Value::as_str).unwrap_or("").to_string();
                            let app = w.get("app_id").and_then(Value::as_str).unwrap_or("").to_string();
                            let ws_id = w.get("workspace_id").and_then(Value::as_u64);
                            if w.get("is_focused").and_then(Value::as_bool) == Some(true) {
                                g.focused_title = title.clone();
                                g.focused_app_id = app.clone();
                                changed = true;
                            }
                            windows.insert(id, (title, app, ws_id));
                        }
                    } else if let Some(id) = v.pointer("/WindowClosed/id").and_then(Value::as_u64) {
                        windows.remove(&id);
                    } else if let Some(fc) = v.get("WindowFocusChanged") {
                        match fc.get("id").and_then(Value::as_u64) {
                            Some(id) => {
                                if let Some((t, a, _)) = windows.get(&id) {
                                    g.focused_title = t.clone();
                                    g.focused_app_id = a.clone();
                                }
                                g.focus_seq = g.focus_seq.wrapping_add(1);
                            }
                            None => {
                                g.focused_title.clear();
                                g.focused_app_id.clear();
                            }
                        }
                        changed = true;
                    } else if let Some(kl) = v.pointer("/KeyboardLayoutsChanged/keyboard_layouts") {
                        if let Some(names) = kl.get("names").and_then(Value::as_array) {
                            kb_names = names.iter().filter_map(Value::as_str).map(str::to_string).collect();
                        }
                        let cur = kl.get("current_idx").and_then(Value::as_u64).unwrap_or(0) as usize;
                        let full = kb_names.get(cur).cloned().unwrap_or_default();
                        g.kb_layout_short = shorten_layout_name(&full);
                        g.kb_layout_full = full;
                        changed = true;
                    } else if let Some(idx) = v.pointer("/KeyboardLayoutSwitched/idx").and_then(Value::as_u64) {
                        let full = kb_names.get(idx as usize).cloned().unwrap_or_default();
                        g.kb_layout_short = shorten_layout_name(&full);
                        g.kb_layout_full = full;
                        changed = true;
                    }
                    drop(g);
                    if changed {
                        on_change();
                    }
                }
                Err(ref e) if e.kind() == std::io::ErrorKind::WouldBlock || e.kind() == std::io::ErrorKind::TimedOut => {
                    continue;
                }
                Err(_) => break,
            }
        }
        if !stop.load(Ordering::Relaxed) {
            thread::sleep(Duration::from_secs(1));
        }
    }
}

fn run_poll_wm_loop<F>(
    comp: &str,
    shared: Arc<Mutex<CompositorSnapshot>>,
    stop: Arc<AtomicBool>,
    on_change: F,
) where
    F: Fn(),
{
    while !stop.load(Ordering::Relaxed) {
        let mut next = shared.lock().unwrap().clone();
        if comp == "sway" {
            if let Ok(o) = Command::new("swaymsg").args(["-t", "get_workspaces"]).output() {
                if let Ok(arr) = serde_json::from_slice::<Vec<Value>>(&o.stdout) {
                    next.workspaces = arr
                        .iter()
                        .map(|w| WorkspaceInfo {
                            id: w.get("id").and_then(Value::as_u64).unwrap_or(0),
                            idx: w.get("num").and_then(Value::as_i64).unwrap_or(0) as i32,
                            name: w.get("name").and_then(Value::as_str).unwrap_or("").to_string(),
                            output: w.get("output").and_then(Value::as_str).unwrap_or("").to_string(),
                            is_active: w.get("visible").and_then(Value::as_bool).unwrap_or(false),
                            is_focused: w.get("focused").and_then(Value::as_bool).unwrap_or(false),
                            is_urgent: w.get("urgent").and_then(Value::as_bool).unwrap_or(false),
                            is_occupied: true,
                        })
                        .collect();
                }
            }
        } else if comp == "hyprland" {
            if let Ok(o) = Command::new("hyprctl").args(["workspaces", "-j"]).output() {
                if let Ok(arr) = serde_json::from_slice::<Vec<Value>>(&o.stdout) {
                    next.workspaces = arr
                        .iter()
                        .map(|w| WorkspaceInfo {
                            id: w.get("id").and_then(Value::as_u64).unwrap_or(0),
                            idx: w.get("id").and_then(Value::as_i64).unwrap_or(0) as i32,
                            name: w.get("name").and_then(Value::as_str).unwrap_or("").to_string(),
                            output: w.get("monitor").and_then(Value::as_str).unwrap_or("").to_string(),
                            is_active: false,
                            is_focused: false,
                            is_urgent: false,
                            is_occupied: w.get("windows").and_then(Value::as_i64).unwrap_or(0) > 0,
                        })
                        .collect();
                }
            }
            if let Ok(o) = Command::new("hyprctl").args(["activeworkspace", "-j"]).output() {
                if let Ok(aw) = serde_json::from_slice::<Value>(&o.stdout) {
                    let aid = aw.get("id").and_then(Value::as_i64).unwrap_or(-1) as i32;
                    for w in &mut next.workspaces {
                        w.is_focused = w.idx == aid;
                        w.is_active = w.is_focused;
                    }
                }
            }
            if let Ok(o) = Command::new("hyprctl").args(["activewindow", "-j"]).output() {
                if let Ok(aw) = serde_json::from_slice::<Value>(&o.stdout) {
                    next.focused_title = aw.get("title").and_then(Value::as_str).unwrap_or("").to_string();
                    next.focused_app_id = aw.get("class").and_then(Value::as_str).unwrap_or("").to_string();
                }
            }
        }
        let changed = {
            let mut g = shared.lock().unwrap();
            if *g != next {
                *g = next;
                true
            } else {
                false
            }
        };
        if changed {
            on_change();
        }
        thread::sleep(Duration::from_millis(500));
    }
}
