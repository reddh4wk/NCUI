//! Deterministic `/dev/uinput` macro player (`nc-macro-play`) with `poll(2)` panic-key guard.

use nc_common::paths::{atomic_write_text, ncui_config_dir};
use nc_common::sys::{is_pid_alive, set_process_name};
use nc_pad_mapper::uinput::{read_input_events, InputEvent, UinputDevice, EV_KEY};
use nc_pad_mapper::{compile_macro_events, MACRO_ACTIVE_PID_FILE};
use serde_json::Value;
use std::collections::HashSet;
use std::env;
use std::fs::{self, File, OpenOptions};
use std::os::fd::AsRawFd;
use std::os::unix::fs::OpenOptionsExt;
use std::path::Path;
use std::process::Command;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{Duration, Instant};

static STOP: AtomicBool = AtomicBool::new(false);

extern "C" fn on_stop(_sig: libc::c_int) {
    STOP.store(true, Ordering::Relaxed);
}

fn find_macro(query: &str) -> Option<(String, Value)> {
    let raw = fs::read_to_string(ncui_config_dir().join("macros.json")).ok()?;
    let arr = serde_json::from_str::<Value>(&raw).ok()?.as_array()?.clone();
    for (idx, m) in arr.iter().enumerate() {
        let mid = m.get("id").and_then(Value::as_str).unwrap_or("");
        let name = m.get("name").and_then(Value::as_str).unwrap_or("");
        if (!mid.is_empty() && mid == query) || idx.to_string() == query || (!name.is_empty() && name == query) {
            let id_out = if !mid.is_empty() { mid.to_string() } else { idx.to_string() };
            return Some((id_out, m.clone()));
        }
    }
    None
}

fn open_evdev_fds() -> Vec<File> {
    let mut out = Vec::new();
    let Ok(rd) = fs::read_dir("/dev/input") else { return out };
    for ent in rd.flatten() {
        let name = ent.file_name();
        if !name.to_string_lossy().starts_with("event") {
            continue;
        }
        if let Ok(f) = OpenOptions::new()
            .read(true)
            .custom_flags(libc::O_NONBLOCK)
            .open(ent.path())
        {
            out.push(f);
        }
    }
    out
}

/// Sleep until `deadline` using `poll(2)` on keyboard evdev FDs so panic key stops immediately.
fn sleep_guarded(deadline: Instant, ev_fds: &[File], panic_code: u16) -> bool {
    let mut pfds: Vec<libc::pollfd> = ev_fds
        .iter()
        .map(|f| libc::pollfd { fd: f.as_raw_fd(), events: libc::POLLIN, revents: 0 })
        .collect();
    let mut evs: Vec<InputEvent> = Vec::new();
    while !STOP.load(Ordering::Relaxed) {
        let now = Instant::now();
        if now >= deadline {
            return true;
        }
        let rem_ms = deadline.duration_since(now).as_millis().min(50) as libc::c_int;
        if pfds.is_empty() {
            std::thread::sleep(Duration::from_millis(rem_ms.max(1) as u64));
            continue;
        }
        let rc = unsafe { libc::poll(pfds.as_mut_ptr(), pfds.len() as libc::nfds_t, rem_ms.max(1)) };
        if rc > 0 {
            for p in &pfds {
                if (p.revents & libc::POLLIN) != 0 {
                    evs.clear();
                    let _ = read_input_events(p.fd, &mut evs);
                    if evs.iter().any(|e| e.ev_type == EV_KEY && e.code == panic_code && e.value == 1) {
                        STOP.store(true, Ordering::Relaxed);
                        return false;
                    }
                }
            }
        }
    }
    false
}

fn main() {
    set_process_name("nc-macro-play");
    let Some(query) = env::args().nth(1) else {
        eprintln!("Usage: nc-macro-play <macro_id_or_index_or_name>");
        std::process::exit(2);
    };
    let Some((macro_id, macro_val)) = find_macro(&query) else {
        eprintln!("nc-macro-play: macro not found: {query}");
        std::process::exit(1);
    };

    unsafe {
        libc::signal(libc::SIGTERM, on_stop as *const () as libc::sighandler_t);
        libc::signal(libc::SIGINT, on_stop as *const () as libc::sighandler_t);
    }

    let safe_id: String = macro_id
        .chars()
        .map(|c| if c.is_ascii_alphanumeric() || c == '_' || c == '-' { c } else { '_' })
        .collect();
    let pid_file = format!("/tmp/nc_macro_play_{safe_id}.pid");
    let repeat_mode = macro_val.get("repeat_mode").and_then(Value::as_str).unwrap_or("once");

    if repeat_mode == "toggle_loop" {
        if let Ok(old_s) = fs::read_to_string(&pid_file) {
            if let Ok(old_pid) = old_s.trim().parse::<i32>() {
                if old_pid > 0 && old_pid != std::process::id() as i32 && is_pid_alive(old_pid) {
                    unsafe { libc::kill(old_pid, libc::SIGTERM) };
                    let _ = fs::remove_file(&pid_file);
                    return;
                }
            }
        }
    }

    let events = compile_macro_events(&macro_val);
    if events.is_empty() {
        let cmd_s = macro_val.get("cmd").and_then(Value::as_str).unwrap_or("").trim();
        if !cmd_s.is_empty() {
            let status = Command::new("bash").args(["-c", cmd_s]).status();
            std::process::exit(status.ok().and_then(|s| s.code()).unwrap_or(1));
        }
        return;
    }

    let pid_s = std::process::id().to_string();
    let _ = atomic_write_text(Path::new(&pid_file), &pid_s, None);
    let _ = atomic_write_text(Path::new(MACRO_ACTIVE_PID_FILE), &pid_s, None);

    let panic_code: u16 = match macro_val.get("panic_key").and_then(Value::as_str).unwrap_or("F12") {
        "Pause" => 119,
        _ => 88, // F12
    };
    let ev_fds = open_evdev_fds();
    let countdown_s = macro_val.get("countdown_s").and_then(Value::as_f64).unwrap_or(0.0).clamp(0.0, 15.0);
    if countdown_s > 0.0 && !sleep_guarded(Instant::now() + Duration::from_secs_f64(countdown_s), &ev_fds, panic_code) {
        let _ = fs::remove_file(&pid_file);
        let _ = fs::remove_file(MACRO_ACTIVE_PID_FILE);
        return;
    }

    let mut used: Vec<u16> = events.iter().map(|e| e.1).collect();
    used.sort_unstable();
    used.dedup();

    let Ok(mut dev) = UinputDevice::create("nc-ui-macro-kbd", 0x4E43, 0x4D41, &used, &[]) else {
        eprintln!("nc-macro-play: failed to open /dev/uinput");
        let _ = fs::remove_file(&pid_file);
        let _ = fs::remove_file(MACRO_ACTIVE_PID_FILE);
        std::process::exit(1);
    };

    let reps: i64 = match repeat_mode {
        "toggle_loop" => i64::MAX / 2,
        "count" => macro_val.get("repeat_count").and_then(Value::as_i64).unwrap_or(1).max(1),
        _ => 1,
    };

    let mut pressed: HashSet<u16> = HashSet::new();
    for r in 0..reps {
        if STOP.load(Ordering::Relaxed) {
            break;
        }
        let start = Instant::now();
        for &(t_ms, kc, val) in &events {
            let due = start + Duration::from_secs_f64(t_ms / 1000.0);
            if !sleep_guarded(due, &ev_fds, panic_code) {
                break;
            }
            dev.emit(EV_KEY, kc, val);
            dev.syn();
            if val != 0 {
                pressed.insert(kc);
            } else {
                pressed.remove(&kc);
            }
        }
        if r + 1 < reps && !sleep_guarded(Instant::now() + Duration::from_millis(20), &ev_fds, panic_code) {
            break;
        }
    }

    if !pressed.is_empty() {
        for kc in pressed {
            dev.emit(EV_KEY, kc, 0);
        }
        dev.syn();
    }
    let _ = fs::remove_file(&pid_file);
    let _ = fs::remove_file(MACRO_ACTIVE_PID_FILE);
}
