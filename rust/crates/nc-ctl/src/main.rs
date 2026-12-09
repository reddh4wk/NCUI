//! Ultra-fast (<2 ms) native IPC dispatcher for NC-UI (`nc-ctl`).
//! Fast-paths `bar`, `vault automount`, popup toggle/close, and pre-warmed
//! `nc-ui.sock` daemon calls; seamlessly `exec`s Python `nc-ctl-py` for admin
//! subcommands and standalone fallback.

use nc_common::ipc::send_unix_json;
use nc_common::paths::{bar_socket_path, ncui_cache_dir, ncui_config_dir, ui_socket_path};
use nc_common::sys::{find_in_path, flock_exclusive, is_pid_alive};
use serde_json::{json, Value};
use std::env;
use std::fs;
use std::os::unix::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{self, Command, Stdio};
use std::thread;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

const ACTIVE_POPUP_FILE: &str = "/tmp/nc_ui_active_popup.json";
const LEAVE_STAMP_FILE: &str = "/tmp/nc_ui_last_leave.json";
const TOGGLE_LOCK_FILE: &str = "/tmp/nc_ui_toggle.lock";

fn now_unix_f64() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0)
}

fn read_json_map(path: &str) -> Value {
    fs::read_to_string(path)
        .ok()
        .and_then(|s| serde_json::from_str::<Value>(&s).ok())
        .filter(|v| v.is_object())
        .unwrap_or_else(|| json!({}))
}

fn kill_pid_graceful(pid: i32) {
    if pid <= 0 {
        return;
    }
    unsafe {
        libc::kill(pid, libc::SIGTERM);
    }
    for _ in 0..15 {
        if !is_pid_alive(pid) {
            return;
        }
        thread::sleep(Duration::from_millis(10));
    }
    unsafe {
        libc::kill(pid, libc::SIGKILL);
    }
}

fn read_config_toml() -> toml::Table {
    let p = ncui_config_dir().join("config.toml");
    fs::read_to_string(p)
        .ok()
        .and_then(|s| s.parse::<toml::Table>().ok())
        .unwrap_or_default()
}

fn read_state_json() -> Value {
    let p = ncui_cache_dir().join("state.json");
    fs::read_to_string(p)
        .ok()
        .and_then(|s| serde_json::from_str::<Value>(&s).ok())
        .unwrap_or_else(|| json!({}))
}

fn super_bar_focus_enabled() -> bool {
    let st = read_state_json();
    for ptr in ["/general/super_bar_focus_enabled", "/ui/super_bar_focus"] {
        if let Some(b) = st.pointer(ptr).and_then(Value::as_bool) {
            return b;
        }
    }
    let cfg = read_config_toml();
    for sec in ["general", "behavior"] {
        for key in ["super_bar_focus_enabled", "super_bar_focus"] {
            if let Some(b) = cfg
                .get(sec)
                .and_then(|v| v.get(key))
                .and_then(toml::Value::as_bool)
            {
                return b;
            }
        }
    }
    true
}

fn super_focus_target() -> String {
    let st = read_state_json();
    for ptr in ["/general/super_focus_target", "/ui/super_focus_target"] {
        if let Some(s) = st.pointer(ptr).and_then(Value::as_str) {
            if !s.trim().is_empty() {
                return s.trim().to_string();
            }
        }
    }
    let cfg = read_config_toml();
    for sec in ["general", "behavior", "bar"] {
        if let Some(s) = cfg
            .get(sec)
            .and_then(|v| v.get("super_focus_target"))
            .and_then(toml::Value::as_str)
        {
            if !s.trim().is_empty() {
                return s.trim().to_string();
            }
        }
    }
    "custom/settings".to_string()
}

fn resolve_nc_ctl_py() -> PathBuf {
    if let Some(p) = env::var_os("NC_CTL_PY").filter(|v| !v.is_empty()) {
        return PathBuf::from(p);
    }
    let installed = PathBuf::from("/usr/lib/ncui/bin/nc-ctl-py");
    if installed.is_file() {
        return installed;
    }
    if let Ok(exe) = env::current_exe() {
        let mut cur = exe.parent();
        while let Some(d) = cur {
            let cand = d.join("packages/nc-ui-core/bin/nc-ctl");
            if cand.is_file() {
                return cand;
            }
            cur = d.parent();
        }
    }
    if let Ok(cwd) = env::current_dir() {
        let cand = cwd.join("packages/nc-ui-core/bin/nc-ctl");
        if cand.is_file() {
            return cand;
        }
    }
    PathBuf::from("/usr/lib/ncui/bin/nc-ctl-py")
}

fn exec_python_fallback(args: &[String]) -> ! {
    let py = env::var_os("PYTHON").unwrap_or_else(|| "python3".into());
    let script = resolve_nc_ctl_py();
    let err = Command::new(&py).arg(&script).args(args).exec();
    eprintln!("nc-ctl: failed to exec {} {}: {err}", py.to_string_lossy(), script.display());
    process::exit(127);
}

fn try_close_active_popup_daemon() -> bool {
    let sock = ui_socket_path();
    if !sock.exists() {
        return false;
    }
    match send_unix_json(&sock, &json!({"cmd": "close"}), Duration::from_millis(250)) {
        Ok(v) => v.get("closed").and_then(Value::as_bool).unwrap_or(false),
        Err(_) => false,
    }
}

fn handle_bar(sub_args: &[String], full_args: &[String]) -> i32 {
    let sub = sub_args.first().map(String::as_str).unwrap_or("focus-toggle");
    let rest = if sub_args.len() > 1 { &sub_args[1..] } else { &[] };
    let force_bar = rest.iter().any(|a| a == "--force");
    let clean: Vec<&str> = rest.iter().filter(|a| !a.starts_with('-')).map(String::as_str).collect();
    let sock = bar_socket_path();
    let timeout = Duration::from_millis(600);

    match sub {
        "status" => match send_unix_json(&sock, &json!({"cmd": "status"}), timeout) {
            Ok(v) if v.get("ok").and_then(Value::as_bool) == Some(true) => {
                println!("{v}");
                0
            }
            _ => 1,
        },
        "focus-exit" => match send_unix_json(&sock, &json!({"cmd": "focus-exit"}), timeout) {
            Ok(v) if v.get("ok").and_then(Value::as_bool) == Some(true) => 0,
            _ => 1,
        },
        "signal" => {
            let Some(raw) = clean.first() else {
                exec_python_fallback(full_args);
            };
            let Ok(sig_n) = raw.parse::<i32>() else {
                return 2;
            };
            match send_unix_json(&sock, &json!({"cmd": "signal", "num": sig_n}), timeout) {
                Ok(v) if v.get("ok").and_then(Value::as_bool) == Some(true) => 0,
                _ => 1,
            }
        }
        "focus-toggle" | "focus-enter" => {
            if sub == "focus-toggle" {
                let _lock = flock_exclusive(Path::new(TOGGLE_LOCK_FILE)).ok();
                if try_close_active_popup_daemon() {
                    return 0;
                }
                let active = read_json_map(ACTIVE_POPUP_FILE);
                let old_pid = active.get("pid").and_then(Value::as_i64).unwrap_or(0) as i32;
                if old_pid > 0 && is_pid_alive(old_pid) {
                    kill_pid_graceful(old_pid);
                    let _ = fs::remove_file(ACTIVE_POPUP_FILE);
                    return 0;
                }
                if !force_bar && clean.is_empty() && !super_bar_focus_enabled() {
                    return 0;
                }
            }
            let tgt = clean
                .first()
                .map(|s| (*s).to_string())
                .unwrap_or_else(super_focus_target);
            match send_unix_json(&sock, &json!({"cmd": sub, "target": tgt}), timeout) {
                Ok(v) if v.get("ok").and_then(Value::as_bool) == Some(true) => 0,
                _ => 1,
            }
        }
        _ => exec_python_fallback(full_args),
    }
}

fn handle_vault_automount() -> i32 {
    let helper = ["/usr/lib/ncui/sbin/nc-vault", "/usr/lib/ncui/libexec/nc-vault"]
        .into_iter()
        .find(|p| Path::new(p).is_file());
    if let (Some(h), Some(sudo)) = (helper, find_in_path("sudo")) {
        let mut cmd = Command::new(sudo);
        cmd.args(["-n", h, "automount"])
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null());
        unsafe {
            cmd.pre_exec(|| {
                libc::setsid();
                Ok(())
            });
        }
        let _ = cmd.spawn();
    }
    0
}

fn handle_window_toggle(args: &[String]) -> ! {
    let cmd = args.first().map(String::as_str).unwrap_or("");
    let mut pos: Vec<String> = Vec::new();
    let mut anchor_x: Option<i64> = None;
    let mut is_startup = false;
    let mut is_kbd = false;
    let mut is_search = false;
    let mut no_daemon = false;

    let mut i = 1;
    while i < args.len() {
        match args[i].as_str() {
            "--x" if i + 1 < args.len() => {
                anchor_x = args[i + 1].parse::<i64>().ok();
                i += 2;
            }
            "--startup" => {
                is_startup = true;
                i += 1;
            }
            "--kbd" => {
                is_kbd = true;
                i += 1;
            }
            "--search" => {
                is_search = true;
                i += 1;
            }
            "--no-daemon" => {
                no_daemon = true;
                i += 1;
            }
            s if !s.starts_with('-') => {
                pos.push(s.trim().to_string());
                i += 1;
            }
            _ => i += 1,
        }
    }

    let (mode, mut target, mut subtab) = if cmd == "settings" {
        (
            "settings",
            pos.first().cloned().unwrap_or_default(),
            pos.get(1).cloned().unwrap_or_default(),
        )
    } else if cmd == "popup" && pos.first().map(String::as_str) == Some("settings") {
        (
            "settings",
            pos.get(1).cloned().unwrap_or_default(),
            pos.get(2).cloned().unwrap_or_default(),
        )
    } else if cmd == "popup" {
        ("popup", pos.first().cloned().unwrap_or_else(|| "network".into()), String::new())
    } else {
        ("popup", cmd.to_string(), String::new())
    };

    if mode == "settings" && target.contains(':') {
        let mut it = target.splitn(2, ':');
        let a = it.next().unwrap_or("").trim().to_string();
        let b = it.next().unwrap_or("").trim().to_string();
        target = a;
        subtab = b;
    }
    if mode == "settings" {
        if target == "waybar" {
            target = "bar".into();
        } else if target == "tools" {
            target = "windows".into();
        }
    }

    if is_startup && mode == "popup" && target == "hotkeys" {
        exec_python_fallback(args);
    }

    // Check leave-stamp hysteresis and standalone toggle-close under advisory lock.
    {
        let _lock = flock_exclusive(Path::new(TOGGLE_LOCK_FILE)).ok();
        let active = read_json_map(ACTIVE_POPUP_FILE);
        let old_pid = active.get("pid").and_then(Value::as_i64).unwrap_or(0) as i32;
        let old_panel = active.get("panel_id").and_then(Value::as_str).unwrap_or("");
        let old_mode = active.get("mode").and_then(Value::as_str).unwrap_or("");
        if old_pid > 0 && is_pid_alive(old_pid) {
            let same = (mode == "settings" && old_mode == "settings" && target.is_empty())
                || (old_panel == target && old_mode == mode);
            if same {
                kill_pid_graceful(old_pid);
                let _ = fs::remove_file(ACTIVE_POPUP_FILE);
                process::exit(0);
            }
        } else if mode == "popup" {
            let leave = read_json_map(LEAVE_STAMP_FILE);
            let lp = leave.get("panel_id").and_then(Value::as_str).unwrap_or("");
            let lts = leave.get("ts").and_then(Value::as_f64).unwrap_or(0.0);
            if lp == target && (now_unix_f64() - lts) < 0.32 {
                let _ = fs::remove_file(LEAVE_STAMP_FILE);
                process::exit(0);
            }
        }

        // Fast-path: send directly to pre-warmed resident GTK4 popup daemon if alive.
        let sock = ui_socket_path();
        if !no_daemon && sock.exists() {
            let payload = json!({
                "cmd": "toggle",
                "mode": mode,
                "target": target,
                "subtab": subtab,
                "anchor_x": anchor_x,
                "kbd": is_kbd,
                "search": is_search,
                "startup": is_startup,
            });
            if let Ok(resp) = send_unix_json(&sock, &payload, Duration::from_millis(1500)) {
                if resp.get("ok").and_then(Value::as_bool) == Some(true) {
                    process::exit(0);
                }
            }
        }
    }

    exec_python_fallback(args);
}

fn main() {
    let args: Vec<String> = env::args().skip(1).collect();
    if args.is_empty() {
        exec_python_fallback(&args);
    }
    match args[0].as_str() {
        "-h" | "--help" | "-v" | "--version" | "help" | "doctor" | "setup" | "wallpaper"
        | "action" | "completion" | "_complete" | "daemon" => exec_python_fallback(&args),
        "bar" => process::exit(handle_bar(&args[1..], &args)),
        "vault" if args.get(1).map(String::as_str) == Some("automount") => {
            process::exit(handle_vault_automount());
        }
        "vault" => exec_python_fallback(&args),
        "ai" => {
            if let Some(nc_ai) = find_in_path("nc-ai") {
                let py = env::var_os("PYTHON").unwrap_or_else(|| "python3".into());
                let _ = Command::new(py).arg(nc_ai).args(&args[1..]).exec();
            }
            exec_python_fallback(&args);
        }
        "popup" | "settings" => handle_window_toggle(&args),
        s if s.starts_with('-') => exec_python_fallback(&args),
        _ => handle_window_toggle(&args),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn read_missing_json_returns_object() {
        let v = read_json_map("/tmp/nc_nonexistent_test_file_xyz.json");
        assert!(v.is_object());
    }
}
