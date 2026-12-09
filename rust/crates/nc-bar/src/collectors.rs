//! Centralized single-poller `StateBus` serving ALL monitors without thread duplication.
//! Zero-fork native collectors for cpu, ram, gpu (NVML dlopen + sysfs), network, disk_sync,
//! calendar, notifications, telegram, printers, ups (direct NUT TCP 3493), display, w365, ai;
//! event-driven audio via single `pactl subscribe`; single persistent Python bridge for drop-in
//! external `plugin_*.py` modules (`localify`, `spdl`, etc.).

use crate::compositor::CompositorSnapshot;
use crate::config::BarStyle;
use libc::{c_char, c_int, c_uint, c_void};
use nc_common::paths::{atomic_write_text, ncui_cache_dir};
use nc_common::sys::read_trimmed;
use serde_json::Value;
use std::collections::{HashMap, HashSet};
use std::ffi::CString;
use std::fs;
use std::io::{BufRead, BufReader, Write};
use std::net::{SocketAddr, TcpStream};
use std::os::unix::fs::MetadataExt;
use std::path::Path;
use std::process::{Child, ChildStdin, ChildStdout, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Condvar, Mutex};
use std::thread;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

const PILL_CACHE_FILE: &str = "/tmp/nc_bar_pills.json";

#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct PillData {
    pub visible: bool,
    pub text: String,
    pub alt: String,
    pub tooltip: String,
    pub classes: Vec<String>,
    pub percentage: i32,
}

#[derive(Debug, Clone, PartialEq)]
pub struct DiskSyncState {
    pub active: bool,
    pub dirty_bytes: u64,
    pub writeback_bytes: u64,
    pub pending_bytes: u64,
    pub progress_pct: f64,
    pub indeterminate: bool,
    pub rate_mb_s: f64,
    pub eta_sec: Option<f64>,
    pub has_sync_waiter: bool,
    pub devices: Vec<String>,
}

impl Default for DiskSyncState {
    fn default() -> Self {
        Self {
            active: false,
            dirty_bytes: 0,
            writeback_bytes: 0,
            pending_bytes: 0,
            progress_pct: 0.0,
            indeterminate: true,
            rate_mb_s: 0.0,
            eta_sec: None,
            has_sync_waiter: false,
            devices: Vec::new(),
        }
    }
}

#[derive(Debug, Clone)]
pub struct ModuleSpec {
    pub mod_id: String,
    pub panel_id: String,
    pub exec_cmd: String,
    pub exec_if: String,
    pub return_type: String,
    pub escape: bool,
    pub interval_sec: f64,
    pub signal_num: Option<i32>,
    pub is_once: bool,
}

// --- Dynamic NVML loader (zero nvidia-smi forks!) ---
#[repr(C)]
#[derive(Default)]
struct NvmlUtilization {
    gpu: c_uint,
    memory: c_uint,
}

struct NvmlHandle {
    _lib: *mut c_void,
    dev: *mut c_void,
    get_util: unsafe extern "C" fn(*mut c_void, *mut NvmlUtilization) -> c_int,
}
unsafe impl Send for NvmlHandle {}

impl NvmlHandle {
    fn try_open() -> Option<Self> {
        unsafe {
            let name = CString::new("libnvidia-ml.so.1").ok()?;
            let lib = libc::dlopen(name.as_ptr(), libc::RTLD_LAZY | libc::RTLD_LOCAL);
            if lib.is_null() {
                return None;
            }
            let init_sym = libc::dlsym(lib, c"nvmlInit_v2".as_ptr());
            let get_dev_sym = libc::dlsym(lib, c"nvmlDeviceGetHandleByIndex_v2".as_ptr());
            let get_util_sym = libc::dlsym(lib, c"nvmlDeviceGetUtilizationRates".as_ptr());
            if init_sym.is_null() || get_dev_sym.is_null() || get_util_sym.is_null() {
                libc::dlclose(lib);
                return None;
            }
            let init_fn: unsafe extern "C" fn() -> c_int = std::mem::transmute(init_sym);
            if init_fn() != 0 {
                libc::dlclose(lib);
                return None;
            }
            let get_dev: unsafe extern "C" fn(c_uint, *mut *mut c_void) -> c_int =
                std::mem::transmute(get_dev_sym);
            let mut dev: *mut c_void = std::ptr::null_mut();
            if get_dev(0, &mut dev) != 0 || dev.is_null() {
                libc::dlclose(lib);
                return None;
            }
            let get_util: unsafe extern "C" fn(*mut c_void, *mut NvmlUtilization) -> c_int =
                std::mem::transmute(get_util_sym);
            Some(Self { _lib: lib, dev, get_util })
        }
    }

    fn gpu_pct(&self) -> Option<u32> {
        let mut u = NvmlUtilization::default();
        let rc = unsafe { (self.get_util)(self.dev, &mut u) };
        (rc == 0).then_some(u.gpu.min(100))
    }
}

fn read_sysfs_gpu_pct() -> Option<u32> {
    let rd = fs::read_dir("/sys/class/drm").ok()?;
    for ent in rd.flatten() {
        let name = ent.file_name().to_string_lossy().into_owned();
        if !name.starts_with("card") || name.contains('-') {
            continue;
        }
        let p = ent.path().join("device/gpu_busy_percent");
        if let Some(s) = read_trimmed(&p) {
            if let Ok(v) = s.parse::<u32>() {
                return Some(v.min(100));
            }
        }
    }
    None
}

// --- Single persistent Python worker for external drop-in plugin_*.py ---
struct PyPluginBridge {
    _child: Child,
    stdin: ChildStdin,
    stdout: BufReader<ChildStdout>,
}

const PY_BRIDGE_CODE: &str = r#"
import json, os, sys
for p in ("/usr/lib/ncui", os.path.join(os.getcwd(), "packages", "nc-ui-core")):
    if os.path.isdir(p) and p not in sys.path:
        sys.path.insert(0, p)
from core.paths import bootstrap_sys_path
bootstrap_sys_path("/usr/bin/nc-ctl")
from panels.base import load_panel
for line in sys.stdin:
    pid = line.strip()
    if not pid:
        continue
    try:
        panel = load_panel(pid)
        pill = panel.get_bar_pill()
        sys.stdout.write(json.dumps(pill, ensure_ascii=False) + "\n")
    except Exception as e:
        sys.stdout.write(json.dumps({"text": f"\uf071 {pid}", "tooltip": str(e), "class": "module-nc module-nc-error"}) + "\n")
    sys.stdout.flush()
"#;

impl PyPluginBridge {
    fn spawn() -> Option<Self> {
        let mut child = Command::new("python3")
            .args(["-u", "-c", PY_BRIDGE_CODE])
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .spawn()
            .ok()?;
        let stdin = child.stdin.take()?;
        let stdout = BufReader::new(child.stdout.take()?);
        Some(Self { _child: child, stdin, stdout })
    }

    fn query(&mut self, panel_id: &str) -> Option<PillData> {
        self.stdin.write_all(panel_id.as_bytes()).ok()?;
        self.stdin.write_all(b"\n").ok()?;
        self.stdin.flush().ok()?;
        let mut line = String::new();
        let n = self.stdout.read_line(&mut line).ok()?;
        if n == 0 {
            return None;
        }
        let v: Value = serde_json::from_str(line.trim()).ok()?;
        let text = v.get("text").and_then(Value::as_str).unwrap_or("").to_string();
        let tooltip = v.get("tooltip").and_then(Value::as_str).unwrap_or("").to_string();
        let classes = parse_class_field(v.get("class"), &text);
        Some(PillData { visible: true, text, alt: String::new(), tooltip, classes, percentage: 0 })
    }
}

fn parse_class_field(v: Option<&Value>, text: &str) -> Vec<String> {
    match v {
        Some(Value::String(s)) => s.split_whitespace().map(str::to_string).collect(),
        Some(Value::Array(a)) => a
            .iter()
            .filter_map(Value::as_str)
            .map(|x| x.trim().to_string())
            .filter(|x| !x.is_empty())
            .collect(),
        _ => vec![if text.is_empty() { "module-nc-empty".into() } else { "module-nc".into() }],
    }
}

pub fn parse_custom_stdout(raw: &str, return_type: &str, escape: bool) -> PillData {
    let first = raw.lines().find(|l| !l.trim().is_empty() || return_type != "json").unwrap_or("");
    if first.is_empty() {
        return PillData::default();
    }
    if return_type.eq_ignore_ascii_case("json") {
        if let Ok(v) = serde_json::from_str::<Value>(first) {
            let mut text = v.get("text").and_then(Value::as_str).unwrap_or("").to_string();
            if escape {
                text = xml_escape(&text);
            }
            let alt = v.get("alt").and_then(Value::as_str).unwrap_or("").to_string();
            let tooltip = v.get("tooltip").and_then(Value::as_str).unwrap_or("").to_string();
            let classes = parse_class_field(v.get("class"), &text);
            let percentage = v.get("percentage").and_then(Value::as_i64).unwrap_or(0) as i32;
            return PillData { visible: true, text, alt, tooltip, classes, percentage };
        }
    }
    let lines: Vec<&str> = raw.lines().collect();
    let mut text = lines.first().copied().unwrap_or("").trim().to_string();
    if escape {
        text = xml_escape(&text);
    }
    let tooltip = lines.get(1).copied().unwrap_or("").trim().to_string();
    let cls_raw = lines.get(2).copied().unwrap_or("").trim();
    let classes = if cls_raw.is_empty() {
        vec!["module-nc".into()]
    } else {
        cls_raw.split_whitespace().map(str::to_string).collect()
    };
    PillData { visible: !text.is_empty(), text, alt: String::new(), tooltip, classes, percentage: 0 }
}

pub fn xml_escape(s: &str) -> String {
    s.replace('&', "&amp;").replace('<', "&lt;").replace('>', "&gt;")
}

type NetSample = (Instant, HashMap<String, (u64, u64)>);

// --- Native zero-fork samplers ---
struct SamplerState {
    prev_cpu: Option<(u64, u64)>,
    prev_net: Option<NetSample>,
    bt_cache: Option<(Instant, bool)>,
    nvml: Option<NvmlHandle>,
    nvml_tried: bool,
    notif_mtime: (u64, i64),
    notif_pill: PillData,
    ups_name_cache: Option<(Instant, Option<String>)>,
    ds_active: bool,
    ds_peak: u64,
    ds_prev_ts: Option<Instant>,
    ds_prev_pend: u64,
    ds_ema: f64,
    ds_idle_since: Option<Instant>,
    audio_pill: PillData,
    audio_dirty: Arc<AtomicBool>,
    py_bridge: Option<PyPluginBridge>,
    pill_cache_mem: HashMap<String, String>,
    pill_cache_dirty: bool,
    last_pill_flush: Instant,
}

impl SamplerState {
    fn new(audio_dirty: Arc<AtomicBool>) -> Self {
        Self {
            prev_cpu: None,
            prev_net: None,
            bt_cache: None,
            nvml: None,
            nvml_tried: false,
            notif_mtime: (u64::MAX, 0),
            notif_pill: PillData { visible: true, text: "\u{f1f6}".into(), classes: vec!["module-nc".into(), "nc-dim".into()], ..Default::default() },
            ups_name_cache: None,
            ds_active: false,
            ds_peak: 0,
            ds_prev_ts: None,
            ds_prev_pend: 0,
            ds_ema: 0.0,
            ds_idle_since: None,
            audio_pill: PillData { visible: true, text: "\u{f027}".into(), classes: vec!["module-nc".into()], ..Default::default() },
            audio_dirty,
            py_bridge: None,
            pill_cache_mem: HashMap::new(),
            pill_cache_dirty: false,
            last_pill_flush: Instant::now(),
        }
    }

    fn record_pill_cache(&mut self, panel_id: &str, text: &str) {
        if self.pill_cache_mem.get(panel_id).map(String::as_str) != Some(text) {
            self.pill_cache_mem.insert(panel_id.to_string(), text.to_string());
            self.pill_cache_dirty = true;
        }
    }

    fn maybe_flush_pill_cache(&mut self) {
        if self.pill_cache_dirty && self.last_pill_flush.elapsed() >= Duration::from_secs(2) {
            if let Ok(s) = serde_json::to_string(&self.pill_cache_mem) {
                let _ = atomic_write_text(Path::new(PILL_CACHE_FILE), &s, None);
            }
            self.pill_cache_dirty = false;
            self.last_pill_flush = Instant::now();
        }
    }

    fn sample_cpu(&mut self) -> PillData {
        let mut pct = 0u32;
        if let Ok(txt) = fs::read_to_string("/proc/stat") {
            if let Some(first) = txt.lines().next() {
                let nums: Vec<u64> = first.split_whitespace().skip(1).filter_map(|x| x.parse().ok()).collect();
                if nums.len() >= 4 {
                    let idle = nums[3] + nums.get(4).copied().unwrap_or(0);
                    let total: u64 = nums.iter().sum();
                    if let Some((pt, pi)) = self.prev_cpu {
                        let dt = total.saturating_sub(pt);
                        let di = idle.saturating_sub(pi);
                        if dt > 0 {
                            pct = (((dt.saturating_sub(di)) as f64 / dt as f64) * 100.0).round() as u32;
                        }
                    }
                    self.prev_cpu = Some((total, idle));
                }
            }
        }
        let mut classes = vec!["module-nc".into()];
        if pct >= 90 { classes.push("crit".into()); } else if pct >= 75 { classes.push("warn".into()); }
        let text = format!("\u{f2db}  {pct}%");
        self.record_pill_cache("cpu", &text);
        PillData { visible: true, text, tooltip: format!("CPU: {pct}%"), classes, percentage: pct as i32, alt: String::new() }
    }

    fn sample_ram(&mut self) -> PillData {
        let (mut total, mut avail) = (0u64, 0u64);
        if let Ok(txt) = fs::read_to_string("/proc/meminfo") {
            for ln in txt.lines() {
                if let Some(rest) = ln.strip_prefix("MemTotal:") {
                    total = rest.split_whitespace().next().and_then(|x| x.parse().ok()).unwrap_or(0);
                } else if let Some(rest) = ln.strip_prefix("MemAvailable:") {
                    avail = rest.split_whitespace().next().and_then(|x| x.parse().ok()).unwrap_or(0);
                }
                if total > 0 && avail > 0 { break; }
            }
        }
        let pct = if total > 0 {
            (((total.saturating_sub(avail)) as f64 / total as f64) * 100.0).round() as u32
        } else { 0 };
        let mut classes = vec!["module-nc".into()];
        if pct >= 92 { classes.push("crit".into()); } else if pct >= 80 { classes.push("warn".into()); }
        let text = format!("\u{f538} {pct}%");
        self.record_pill_cache("ram", &text);
        PillData { visible: true, text, tooltip: format!("RAM: {pct}%"), classes, percentage: pct as i32, alt: String::new() }
    }

    fn sample_gpu(&mut self) -> PillData {
        if !self.nvml_tried {
            self.nvml_tried = true;
            self.nvml = NvmlHandle::try_open();
        }
        let pct_opt = self.nvml.as_ref().and_then(NvmlHandle::gpu_pct).or_else(read_sysfs_gpu_pct);
        let Some(pct) = pct_opt else {
            self.record_pill_cache("gpu", "");
            return PillData { visible: false, classes: vec!["module-nc-empty".into()], ..Default::default() };
        };
        let mut classes = vec!["module-nc".into()];
        if pct >= 95 { classes.push("crit".into()); } else if pct >= 80 { classes.push("warn".into()); }
        let text = format!("\u{f08ae} {pct}%");
        self.record_pill_cache("gpu", &text);
        PillData { visible: true, text, tooltip: format!("GPU: {pct}%"), classes, percentage: pct as i32, alt: String::new() }
    }

    fn sample_network(&mut self, style: &BarStyle) -> PillData {
        let (mut eth_up, mut wifi_up, mut vpn_up) = (false, false, false);
        if let Ok(rd) = fs::read_dir("/sys/class/net") {
            for ent in rd.flatten() {
                let name = ent.file_name().to_string_lossy().into_owned();
                if name == "lo" { continue; }
                let bp = ent.path();
                let is_wifi = name.starts_with("wl") || bp.join("wireless").exists();
                let is_vpn = ["wg", "tun", "tap", "ipsec", "ppp", "tailscale"].iter().any(|p| name.starts_with(p));
                let is_br = ["br", "virbr", "docker", "veth"].iter().any(|p| name.starts_with(p)) || bp.join("bridge").exists();
                let oper = read_trimmed(bp.join("operstate")).unwrap_or_default().to_ascii_lowercase();
                let flags = read_trimmed(bp.join("flags"))
                    .and_then(|h| u32::from_str_radix(h.trim_start_matches("0x"), 16).ok())
                    .unwrap_or(0);
                let up = oper == "up" || (oper == "unknown" && (flags & 1) != 0);
                if up {
                    if is_wifi { wifi_up = true; }
                    else if is_vpn { vpn_up = true; }
                    else if !is_br { eth_up = true; }
                }
            }
        }
        let bt_up = match self.bt_cache {
            Some((ts, val)) if ts.elapsed() < Duration::from_secs(10) => val,
            _ => {
                let (mut seen, mut unblocked) = (false, false);
                if let Ok(rd) = fs::read_dir("/sys/class/rfkill") {
                    for ent in rd.flatten() {
                        let ep = ent.path();
                        if read_trimmed(ep.join("type")).as_deref() == Some("bluetooth") {
                            seen = true;
                            let soft = read_trimmed(ep.join("soft")).as_deref() == Some("0");
                            let hard = read_trimmed(ep.join("hard")).as_deref() == Some("0");
                            if soft && hard { unblocked = true; break; }
                        }
                    }
                }
                let powered = if unblocked {
                    // Check if any hci adapter is UP in sysfs first, fallback bluetoothctl show once per 10s
                    Command::new("bluetoothctl")
                        .arg("show")
                        .stderr(Stdio::null())
                        .output()
                        .map(|o| o.status.success() && String::from_utf8_lossy(&o.stdout).contains("Powered: yes"))
                        .unwrap_or(false)
                } else {
                    let _ = seen;
                    false
                };
                self.bt_cache = Some((Instant::now(), powered));
                powered
            }
        };
        let sub = |g: &str, on: bool| if on { g.to_string() } else { format!("<span alpha='42%'>{g}</span>") };
        let mut text = format!("{}  {}  {}", sub("\u{f6ff}", eth_up), sub("\u{f1eb}", wifi_up), sub("\u{f294}", bt_up));
        if style.network_show_bar_speed {
            if vpn_up { text.push_str(" \u{f132}"); }
            let now = Instant::now();
            let mut cur = HashMap::new();
            if let Ok(txt) = fs::read_to_string("/proc/net/dev") {
                for ln in txt.lines().skip(2) {
                    if let Some((k, rest)) = ln.split_once(':') {
                        let name = k.trim();
                        if name == "lo" { continue; }
                        let cols: Vec<u64> = rest.split_whitespace().filter_map(|x| x.parse().ok()).collect();
                        if cols.len() >= 9 {
                            cur.insert(name.to_string(), (cols[0], cols[8]));
                        }
                    }
                }
            }
            let (mut rx_s, mut tx_s) = (0.0f64, 0.0f64);
            if let Some((pt, ref prev)) = self.prev_net {
                let dt = now.duration_since(pt).as_secs_f64().max(0.2);
                for (k, &(rx, tx)) in &cur {
                    if let Some(&(prx, ptx)) = prev.get(k) {
                        rx_s += rx.saturating_sub(prx) as f64 / dt;
                        tx_s += tx.saturating_sub(ptx) as f64 / dt;
                    }
                }
            }
            self.prev_net = Some((now, cur));
            text.push_str(&format!("  \u{f063}{} \u{f062}{}", fmt_rate(rx_s), fmt_rate(tx_s)));
        }
        self.record_pill_cache("network", &text);
        PillData { visible: true, text, classes: vec!["module-nc".into()], ..Default::default() }
    }

    fn sample_calendar(&mut self) -> PillData {
        let ts = SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default().as_secs() as libc::time_t;
        let mut tm: libc::tm = unsafe { std::mem::zeroed() };
        unsafe { libc::localtime_r(&ts, &mut tm) };
        let mut buf = [0u8; 64];
        let fmt = c"\xef\x80\x97 %H:%M:%S  \xef\x81\xb3 %a %d %b"; // \uf017 ... \uf073 ...
        let n = unsafe { libc::strftime(buf.as_mut_ptr() as *mut c_char, buf.len(), fmt.as_ptr(), &tm) };
        let text = String::from_utf8_lossy(&buf[..n]).into_owned();
        self.record_pill_cache("calendar", &text);
        PillData { visible: true, text, classes: vec!["module-nc".into()], ..Default::default() }
    }

    fn sample_notifications(&mut self) -> PillData {
        let p = ncui_cache_dir().join("nc_notifications.json");
        let sig = fs::metadata(&p).map(|m| (m.size(), m.mtime())).unwrap_or((0, 0));
        if sig != self.notif_mtime {
            self.notif_mtime = sig;
            let count = fs::read_to_string(&p)
                .ok()
                .and_then(|s| serde_json::from_str::<Vec<Value>>(&s).ok())
                .map(|arr| arr.iter().filter(|x| x.get("deleted").and_then(Value::as_bool) != Some(true)).count())
                .unwrap_or(0);
            let st_dnd = fs::read_to_string(ncui_cache_dir().join("state.json"))
                .ok()
                .and_then(|s| serde_json::from_str::<Value>(&s).ok())
                .and_then(|v| v.pointer("/notifications/dnd").and_then(Value::as_bool))
                .unwrap_or(false);
            let mut classes = vec!["module-nc".into()];
            let text: String = if st_dnd {
                classes.push("nc-dim".into());
                "\u{f1f6}".into()
            } else if count > 0 {
                classes.push("nc-glow".into());
                "\u{f0f3}".into()
            } else {
                classes.push("nc-dim".into());
                "\u{f1f6}".into()
            };
            self.record_pill_cache("notifications", &text);
            self.notif_pill = PillData { visible: true, text, classes, ..Default::default() };
        }
        self.notif_pill.clone()
    }

    fn sample_telegram(&self) -> PillData {
        let running = fs::read_dir("/proc")
            .ok()
            .into_iter()
            .flatten()
            .flatten()
            .any(|ent| {
                let n = ent.file_name();
                if !n.to_string_lossy().bytes().all(|b| b.is_ascii_digit()) {
                    return false;
                }
                read_trimmed(ent.path().join("comm"))
                    .map(|c| matches!(c.to_ascii_lowercase().as_str(), "telegram" | "telegram-deskto" | "telegram-desktop"))
                    .unwrap_or(false)
            });
        if running {
            PillData {
                visible: true,
                text: "\u{e217}".into(),
                tooltip: "Telegram Desktop".into(),
                classes: vec!["module-nc".into()],
                ..Default::default()
            }
        } else {
            PillData { visible: false, classes: vec!["module-nc-empty".into()], ..Default::default() }
        }
    }

    fn sample_printers(&mut self) -> PillData {
        let up = Path::new("/run/cups/cups.sock").exists();
        let mut classes = vec!["module-nc".into()];
        if !up { classes.push("nc-dim".into()); }
        let text = "\u{f02f}".to_string();
        self.record_pill_cache("printers", &text);
        PillData { visible: true, text, tooltip: if up { "CUPS active".into() } else { "CUPS offline".into() }, classes, ..Default::default() }
    }

    fn sample_ups(&mut self, style: &BarStyle) -> PillData {
        // Direct NUT TCP 127.0.0.1:3493 query (ZERO upsc forks!).
        let addr: SocketAddr = "127.0.0.1:3493".parse().unwrap();
        let res = (|| -> Option<(Option<u32>, String)> {
            let mut stream = TcpStream::connect_timeout(&addr, Duration::from_millis(250)).ok()?;
            let _ = stream.set_read_timeout(Some(Duration::from_millis(300)));
            let _ = stream.set_write_timeout(Some(Duration::from_millis(200)));
            let mut reader = BufReader::new(stream.try_clone().ok()?);

            let ups_name = if !style.ups_target.is_empty() {
                style.ups_target.split('@').next().unwrap_or(&style.ups_target).to_string()
            } else {
                match self.ups_name_cache {
                    Some((ts, ref cached)) if ts.elapsed() < Duration::from_secs(30) => cached.clone()?,
                    _ => {
                        stream.write_all(b"LIST UPS\n").ok()?;
                        let mut found = None;
                        let mut ln = String::new();
                        while reader.read_line(&mut ln).ok().unwrap_or(0) > 0 {
                            if let Some(rest) = ln.strip_prefix("UPS ") {
                                found = rest.split_whitespace().next().map(str::to_string);
                            }
                            if ln.starts_with("END LIST UPS") || ln.starts_with("ERR ") {
                                break;
                            }
                            ln.clear();
                        }
                        self.ups_name_cache = Some((Instant::now(), found.clone()));
                        found?
                    }
                }
            };

            let mut get_var = |var: &str| -> Option<String> {
                stream.write_all(format!("GET VAR {ups_name} {var}\n").as_bytes()).ok()?;
                let mut ln = String::new();
                reader.read_line(&mut ln).ok()?;
                let start = ln.find('"')? + 1;
                let end = ln.rfind('"')?;
                (end >= start).then(|| ln[start..end].to_string())
            };
            let status = get_var("ups.status")?;
            let charge = get_var("battery.charge").and_then(|s| s.parse::<f64>().ok()).map(|f| f.round().clamp(0.0, 100.0) as u32);
            Some((charge, status))
        })();

        let Some((charge_opt, status)) = res else {
            let text = "\u{f244} ERR".to_string();
            self.record_pill_cache("ups", &text);
            return PillData { visible: true, text, tooltip: "UPS unreachable".into(), classes: vec!["module-nc".into(), "crit".into()], ..Default::default() };
        };
        let pct = charge_opt.unwrap_or(0);
        let on_batt = status.contains("OB");
        let low = status.contains("LB") || pct <= 20;
        let glyph = if pct >= 85 { "\u{f240}" } else if pct >= 60 { "\u{f241}" } else if pct >= 35 { "\u{f242}" } else if pct >= 15 { "\u{f243}" } else { "\u{f244}" };
        let mut classes = vec!["module-nc".into()];
        if low { classes.push("crit".into()); classes.push("low-battery".into()); }
        else if on_batt { classes.push("on-battery".into()); }
        let text = format!("{glyph} {pct}%");
        self.record_pill_cache("ups", &text);
        PillData { visible: true, text, tooltip: format!("UPS: {pct}% ({status})"), classes, percentage: pct as i32, alt: String::new() }
    }

    fn sample_audio(&mut self, style: &BarStyle, force: bool) -> PillData {
        if !force && !self.audio_dirty.swap(false, Ordering::Relaxed) {
            return self.audio_pill.clone();
        }
        let muted = Command::new("pactl")
            .args(["get-sink-mute", "@DEFAULT_SINK@"])
            .stderr(Stdio::null())
            .output()
            .map(|o| String::from_utf8_lossy(&o.stdout).contains("yes"))
            .unwrap_or(false);
        let vol = Command::new("pactl")
            .args(["get-sink-volume", "@DEFAULT_SINK@"])
            .stderr(Stdio::null())
            .output()
            .ok()
            .and_then(|o| {
                let s = String::from_utf8_lossy(&o.stdout);
                s.split('%').next()?.split_whitespace().last()?.parse::<u32>().ok()
            })
            .unwrap_or(50);
        let icon = if muted || vol == 0 { "\u{f026}" } else if vol < 55 { "\u{f027}" } else { "\u{f028}" };
        let text = if style.audio_show_bar_pct && !muted {
            format!("{icon} {vol}%")
        } else {
            icon.to_string()
        };
        let mut classes = vec!["module-nc".into()];
        if muted { classes.push("muted".into()); }
        self.record_pill_cache("audio", &text);
        self.audio_pill = PillData { visible: true, text, tooltip: format!("Volume: {vol}%"), classes, percentage: vol as i32, alt: String::new() };
        self.audio_pill.clone()
    }

    fn sample_media(&mut self) -> PillData {
        let out = Command::new("playerctl")
            .args(["-a", "metadata", "--format", "{{status}}\t{{artist}}\t{{title}}"])
            .stderr(Stdio::null())
            .output()
            .ok();
        if let Some(o) = out {
            if o.status.success() {
                for ln in String::from_utf8_lossy(&o.stdout).lines() {
                    let mut it = ln.splitn(3, '\t');
                    let st = it.next().unwrap_or("").trim();
                    let ar = it.next().unwrap_or("").trim();
                    let ti = it.next().unwrap_or("").trim();
                    if st == "Playing" && !ti.is_empty() {
                        let body = if ar.is_empty() { ti.to_string() } else { format!("{ar} - {ti}") };
                        let text = format!("\u{f001} {}", xml_escape(&body));
                        self.record_pill_cache("media", &text);
                        return PillData { visible: true, text, classes: vec!["module-nc-media".into()], ..Default::default() };
                    }
                }
            }
        }
        self.record_pill_cache("media", "");
        PillData { visible: false, classes: vec!["module-nc-media-empty".into()], ..Default::default() }
    }

    fn sample_w365(&mut self) -> PillData {
        let mut active_tty = String::new();
        let mut running = false;
        if let Ok(rd) = fs::read_dir("/proc") {
            for ent in rd.flatten() {
                if !ent.file_name().to_string_lossy().bytes().all(|b| b.is_ascii_digit()) {
                    continue;
                }
                let comm_ok = read_trimmed(ent.path().join("comm"))
                    .is_some_and(|c| c.to_ascii_lowercase().contains("freerdp"));
                if !comm_ok {
                    continue;
                }
                if let Ok(bytes) = fs::read(ent.path().join("cmdline")) {
                    let s = String::from_utf8_lossy(&bytes);
                    if s.contains("freerdp") && (s.contains("w365") || s.contains("windows.cloud") || s.contains("teams-redir")) {
                        running = true;
                        break;
                    }
                }
            }
        }
        if running {
            if let Ok(o) = Command::new("loginctl").args(["list-sessions", "--no-legend"]).output() {
                for ln in String::from_utf8_lossy(&o.stdout).lines() {
                    let cols: Vec<&str> = ln.split_whitespace().collect();
                    if let Some(tty) = cols.iter().find(|c| c.starts_with("tty")) {
                        let num = tty.trim_start_matches("tty");
                        if num != "1" {
                            active_tty = format!("T{num}");
                            break;
                        }
                    }
                }
            }
            let glow_smart = fs::read_to_string(nc_common::paths::ncui_config_dir().join("w365.json"))
                .ok()
                .and_then(|s| serde_json::from_str::<Value>(&s).ok())
                .and_then(|v| v.get("glow_style").and_then(Value::as_str).map(|x| x == "smart"))
                .unwrap_or(true);
            let mut classes = vec!["module-nc".into()];
            if glow_smart {
                classes.push("nc-glow-subtle".into());
            }
            let text = if active_tty.is_empty() { "\u{f17a} \u{25cf}".into() } else { format!("\u{f17a} {active_tty}") };
            self.record_pill_cache("w365", &text);
            PillData { visible: true, text, tooltip: String::new(), classes, ..Default::default() }
        } else {
            let text = "\u{f17a}".to_string();
            self.record_pill_cache("w365", &text);
            PillData { visible: true, text, tooltip: String::new(), classes: vec!["module-nc".into()], ..Default::default() }
        }
    }

    fn sample_ai(&mut self) -> PillData {
        let text = "\u{f0674}".to_string();
        let mut classes = vec!["module-nc".into()];
        let p = ncui_cache_dir().join("ai_status.json");
        if let Ok(raw) = fs::read_to_string(p) {
            if let Ok(v) = serde_json::from_str::<Value>(&raw) {
                if v.get("busy").and_then(Value::as_bool) == Some(true) {
                    classes.push("nc-glow".into());
                }
            }
        }
        self.record_pill_cache("ai", &text);
        PillData { visible: true, text, tooltip: "NC-AI".into(), classes, ..Default::default() }
    }

    fn sample_disk_sync(&mut self, style: &BarStyle) -> DiskSyncState {
        let (mut dirty_kb, mut wb_kb) = (0u64, 0u64);
        if let Ok(txt) = fs::read_to_string("/proc/meminfo") {
            for ln in txt.lines() {
                if let Some(r) = ln.strip_prefix("Dirty:") {
                    dirty_kb = r.split_whitespace().next().and_then(|x| x.parse().ok()).unwrap_or(0);
                } else if let Some(r) = ln.strip_prefix("Writeback:") {
                    wb_kb = r.split_whitespace().next().and_then(|x| x.parse().ok()).unwrap_or(0);
                }
            }
        }
        let dirty_b = dirty_kb * 1024;
        let wb_b = wb_kb * 1024;
        let pending_b = dirty_b + wb_b;
        let now = Instant::now();
        // Fast-path: zero /proc/<pid> or /sys/block walks while idle!
        if pending_b < 1024 * 1024 && wb_b == 0 && !self.ds_active {
            self.ds_prev_ts = Some(now);
            self.ds_prev_pend = pending_b;
            return DiskSyncState { dirty_bytes: dirty_b, writeback_bytes: wb_b, pending_bytes: pending_b, ..Default::default() };
        }
        let thresh_b = style.disk_sync_threshold_mb.max(1) * 1024 * 1024;
        let mut devs = Vec::new();
        let mut any_usb = false;
        if let Ok(rd) = fs::read_dir("/sys/block") {
            for ent in rd.flatten() {
                let name = ent.file_name().to_string_lossy().into_owned();
                if name.starts_with("loop") || name.starts_with("ram") || name.starts_with("zram") {
                    continue;
                }
                let infl = read_trimmed(ent.path().join("inflight"))
                    .and_then(|s| s.split_whitespace().nth(1)?.parse::<u64>().ok())
                    .unwrap_or(0);
                if infl > 0 {
                    if let Ok(link) = fs::read_link(ent.path()) {
                        if link.to_string_lossy().contains("usb") { any_usb = true; }
                    }
                    devs.push(name);
                }
            }
        }
        let active = pending_b >= thresh_b || (any_usb && pending_b >= 2 * 1024 * 1024);
        if active {
            if !self.ds_active {
                self.ds_active = true;
                self.ds_peak = pending_b;
                self.ds_ema = 0.0;
                self.ds_idle_since = None;
            } else {
                self.ds_peak = self.ds_peak.max(pending_b);
                self.ds_idle_since = None;
            }
            if let Some(pt) = self.ds_prev_ts {
                let dt = now.duration_since(pt).as_secs_f64();
                if dt >= 0.25 && self.ds_prev_pend > pending_b {
                    let rate = ((self.ds_prev_pend - pending_b) as f64 / (1024.0 * 1024.0)) / dt;
                    self.ds_ema = if self.ds_ema <= 0.0 { rate } else { 0.35 * rate + 0.65 * self.ds_ema };
                }
            }
        } else if self.ds_active {
            match self.ds_idle_since {
                None => self.ds_idle_since = Some(now),
                Some(t0) if now.duration_since(t0) > Duration::from_secs(6) => {
                    self.ds_active = false;
                    self.ds_peak = 0;
                    self.ds_ema = 0.0;
                }
                _ => {}
            }
        }
        self.ds_prev_ts = Some(now);
        self.ds_prev_pend = pending_b;
        let (indeterminate, progress_pct) = if active && self.ds_peak >= 4 * 1024 * 1024 && pending_b < (self.ds_peak as f64 * 0.985) as u64 {
            (false, (((self.ds_peak - pending_b) as f64 / self.ds_peak as f64) * 100.0).clamp(1.0, 99.0))
        } else {
            (true, 0.0)
        };
        let eta_sec = (active && self.ds_ema >= 0.15 && pending_b > 0)
            .then(|| (pending_b as f64 / (1024.0 * 1024.0)) / self.ds_ema);
        DiskSyncState {
            active,
            dirty_bytes: dirty_b,
            writeback_bytes: wb_b,
            pending_bytes: pending_b,
            progress_pct,
            indeterminate,
            rate_mb_s: self.ds_ema,
            eta_sec,
            has_sync_waiter: false,
            devices: devs,
        }
    }

    fn query_python_plugin(&mut self, panel_id: &str) -> PillData {
        if self.py_bridge.is_none() {
            self.py_bridge = PyPluginBridge::spawn();
        }
        if let Some(ref mut br) = self.py_bridge {
            if let Some(p) = br.query(panel_id) {
                self.record_pill_cache(panel_id, &p.text);
                return p;
            }
        }
        // Respawn once if broken pipe
        self.py_bridge = PyPluginBridge::spawn();
        if let Some(ref mut br) = self.py_bridge {
            if let Some(p) = br.query(panel_id) {
                self.record_pill_cache(panel_id, &p.text);
                return p;
            }
        }
        PillData {
            visible: true,
            text: format!("\u{f071} {panel_id}"),
            tooltip: format!("Plugin bridge failed: {panel_id}"),
            classes: vec!["module-nc".into(), "module-nc-error".into()],
            ..Default::default()
        }
    }

    fn run_exec(spec: &ModuleSpec) -> PillData {
        if !spec.exec_if.is_empty() {
            let ok = Command::new("/bin/sh")
                .args(["-c", &spec.exec_if])
                .stdout(Stdio::null())
                .stderr(Stdio::null())
                .status()
                .map(|s| s.success())
                .unwrap_or(false);
            if !ok {
                return PillData::default();
            }
        }
        if spec.exec_cmd.is_empty() {
            return PillData::default();
        }
        match Command::new("/bin/sh")
            .args(["-c", &spec.exec_cmd])
            .stderr(Stdio::null())
            .output()
        {
            Ok(o) if o.status.success() => {
                parse_custom_stdout(&String::from_utf8_lossy(&o.stdout), &spec.return_type, spec.escape)
            }
            _ => PillData::default(),
        }
    }
}

fn fmt_rate(bps: f64) -> String {
    if bps >= 1024.0 * 1024.0 {
        format!("{:.1}M", bps / (1024.0 * 1024.0))
    } else if bps >= 1024.0 {
        format!("{:.0}K", bps / 1024.0)
    } else {
        format!("{:.0}B", bps)
    }
}

pub struct StateStore {
    pub pills: HashMap<String, PillData>,
    pub disk_sync: DiskSyncState,
}

pub struct StateBus {
    pub store: Arc<Mutex<StateStore>>,
    specs: Arc<Mutex<Vec<ModuleSpec>>>,
    style: Arc<Mutex<BarStyle>>,
    wake: Arc<(Mutex<HashSet<String>>, Condvar)>,
    audio_dirty: Arc<AtomicBool>,
    stop: Arc<AtomicBool>,
}

impl StateBus {
    pub fn start<F>(
        initial_specs: Vec<ModuleSpec>,
        initial_style: BarStyle,
        comp: Arc<Mutex<CompositorSnapshot>>,
        stop: Arc<AtomicBool>,
        on_update: F,
    ) -> Self
    where
        F: Fn() + Send + Sync + 'static,
    {
        let store = Arc::new(Mutex::new(StateStore {
            pills: HashMap::new(),
            disk_sync: DiskSyncState::default(),
        }));
        let specs = Arc::new(Mutex::new(initial_specs));
        let style = Arc::new(Mutex::new(initial_style));
        let wake = Arc::new((Mutex::new(HashSet::<String>::new()), Condvar::new()));
        let audio_dirty = Arc::new(AtomicBool::new(true));

        // 1 lightweight event-driven watcher thread for PipeWire/PulseAudio sink changes (0 polling!)
        {
            let ad = Arc::clone(&audio_dirty);
            let wk = Arc::clone(&wake);
            let stp = Arc::clone(&stop);
            let _ = thread::Builder::new().name("nc-bar-audio".into()).spawn(move || {
                while !stp.load(Ordering::Relaxed) {
                    let Ok(mut ch) = Command::new("pactl")
                        .arg("subscribe")
                        .stdin(Stdio::null())
                        .stdout(Stdio::piped())
                        .stderr(Stdio::null())
                        .spawn()
                    else {
                        thread::sleep(Duration::from_secs(5));
                        continue;
                    };
                    if let Some(out) = ch.stdout.take() {
                        let reader = BufReader::new(out);
                        for ln in reader.lines().map_while(Result::ok) {
                            if stp.load(Ordering::Relaxed) { break; }
                            if ln.contains("sink") || ln.contains("server") {
                                ad.store(true, Ordering::Relaxed);
                                let (lk, cv) = &*wk;
                                lk.lock().unwrap().insert("audio".into());
                                cv.notify_one();
                            }
                        }
                    }
                    let _ = ch.kill();
                    let _ = ch.wait();
                    if !stp.load(Ordering::Relaxed) {
                        thread::sleep(Duration::from_secs(2));
                    }
                }
            });
        }

        // 1 single shared scheduler thread for ALL modules across ALL monitors!
        {
            let store_t = Arc::clone(&store);
            let specs_t = Arc::clone(&specs);
            let style_t = Arc::clone(&style);
            let wake_t = Arc::clone(&wake);
            let ad_t = Arc::clone(&audio_dirty);
            let stop_t = Arc::clone(&stop);
            let _ = thread::Builder::new().name("nc-bar-bus".into()).spawn(move || {
                let mut sampler = SamplerState::new(ad_t);
                let mut next_due: HashMap<String, Instant> = HashMap::new();
                let mut ran_once: HashSet<String> = HashSet::new();

                while !stop_t.load(Ordering::Relaxed) {
                    let forced: HashSet<String> = {
                        let (lk, _) = &*wake_t;
                        std::mem::take(&mut *lk.lock().unwrap())
                    };
                    let force_all = forced.contains("*");
                    let cur_specs = specs_t.lock().unwrap().clone();
                    let cur_style = style_t.lock().unwrap().clone();
                    let now = Instant::now();
                    let mut any_changed = false;
                    let mut earliest = now + Duration::from_secs(2);

                    for sp in &cur_specs {
                        if sp.is_once && ran_once.contains(&sp.mod_id) && !force_all && !forced.contains(&sp.mod_id) {
                            continue;
                        }
                        let is_forced = force_all
                            || forced.contains(&sp.mod_id)
                            || (!sp.panel_id.is_empty() && forced.contains(&sp.panel_id));
                        let due = next_due.get(&sp.mod_id).copied().unwrap_or(now);
                        if !is_forced && now < due {
                            if due < earliest { earliest = due; }
                            continue;
                        }
                        if sp.panel_id == "disk_sync" || sp.mod_id == "custom/disk_sync" {
                            let ds = sampler.sample_disk_sync(&cur_style);
                            let period = if ds.active { 1.0 } else { 2.0 };
                            let nxt = now + Duration::from_secs_f64(period);
                            next_due.insert(sp.mod_id.clone(), nxt);
                            if nxt < earliest { earliest = nxt; }
                            let mut sg = store_t.lock().unwrap();
                            if sg.disk_sync != ds {
                                sg.disk_sync = ds;
                                any_changed = true;
                            }
                            continue;
                        }
                        let pill = if !sp.panel_id.is_empty() {
                            match sp.panel_id.as_str() {
                                "cpu" => sampler.sample_cpu(),
                                "ram" => sampler.sample_ram(),
                                "gpu" => sampler.sample_gpu(),
                                "network" => sampler.sample_network(&cur_style),
                                "calendar" => sampler.sample_calendar(),
                                "notifications" => sampler.sample_notifications(),
                                "printers" => sampler.sample_printers(),
                                "ups" => sampler.sample_ups(&cur_style),
                                "audio" => sampler.sample_audio(&cur_style, is_forced),
                                "media" => sampler.sample_media(),
                                "w365" => sampler.sample_w365(),
                                "ai" => sampler.sample_ai(),
                                "display" => PillData { visible: true, text: "\u{f108}".into(), classes: vec!["module-nc".into()], ..Default::default() },
                                "kb_layout" => {
                                    let cg = comp.lock().unwrap();
                                    let short = if cg.kb_layout_short.is_empty() { "US" } else { &cg.kb_layout_short };
                                    PillData { visible: true, text: format!("\u{f11c} {short}"), tooltip: cg.kb_layout_full.clone(), classes: vec!["module-nc".into()], ..Default::default() }
                                }
                                other => sampler.query_python_plugin(other),
                            }
                        } else if sp.exec_cmd == "nc-telegram-status" || sp.mod_id == "custom/telegram" {
                            sampler.sample_telegram()
                        } else {
                            SamplerState::run_exec(sp)
                        };

                        if sp.is_once {
                            ran_once.insert(sp.mod_id.clone());
                        } else {
                            let iv = match sp.panel_id.as_str() {
                                "display" => 3600.0,
                                "kb_layout" => 30.0, // pushed instantaneously by Niri EventStream!
                                "audio" => 30.0,     // pushed instantaneously by pactl subscribe!
                                "calendar" => 1.0,
                                _ => sp.interval_sec.max(0.5),
                            };
                            let nxt = now + Duration::from_secs_f64(iv);
                            next_due.insert(sp.mod_id.clone(), nxt);
                            if nxt < earliest { earliest = nxt; }
                        }

                        let mut sg = store_t.lock().unwrap();
                        if sg.pills.get(&sp.mod_id) != Some(&pill) {
                            sg.pills.insert(sp.mod_id.clone(), pill);
                            any_changed = true;
                        }
                    }

                    sampler.maybe_flush_pill_cache();
                    if any_changed {
                        on_update();
                    }

                    let wait_dur = earliest.saturating_duration_since(Instant::now()).min(Duration::from_millis(950));
                    let (lk, cv) = &*wake_t;
                    let g = lk.lock().unwrap();
                    if g.is_empty() && !stop_t.load(Ordering::Relaxed) {
                        let _ = cv.wait_timeout(g, wait_dur.max(Duration::from_millis(50)));
                    }
                }
            });
        }

        Self { store, specs, style, wake, audio_dirty, stop }
    }

    pub fn update_config(&self, new_specs: Vec<ModuleSpec>, new_style: BarStyle) {
        *self.specs.lock().unwrap() = new_specs;
        *self.style.lock().unwrap() = new_style;
        self.wake_all();
    }

    pub fn wake_all(&self) {
        self.audio_dirty.store(true, Ordering::Relaxed);
        let (lk, cv) = &*self.wake;
        lk.lock().unwrap().insert("*".into());
        cv.notify_one();
    }

    pub fn wake_modules(&self, ids: &[String]) {
        if ids.is_empty() {
            self.wake_all();
            return;
        }
        let (lk, cv) = &*self.wake;
        let mut g = lk.lock().unwrap();
        for id in ids {
            if id == "audio" || id == "custom/audio" {
                self.audio_dirty.store(true, Ordering::Relaxed);
            }
            g.insert(id.clone());
            if let Some(stripped) = id.strip_prefix("custom/") {
                g.insert(stripped.to_string());
            }
        }
        cv.notify_one();
    }

    pub fn wake_signal(&self, sig_num: i32) {
        let specs = self.specs.lock().unwrap();
        let matches: Vec<String> = specs
            .iter()
            .filter(|s| s.signal_num == Some(sig_num))
            .map(|s| s.mod_id.clone())
            .collect();
        drop(specs);
        if !matches.is_empty() {
            self.wake_modules(&matches);
        }
    }

    #[allow(dead_code)]
    pub fn stop(&self) {
        self.stop.store(true, Ordering::Relaxed);
        let (_, cv) = &*self.wake;
        cv.notify_all();
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parse_waybar_json_and_text() {
        let p = parse_custom_stdout(r#"{"text":"OK","class":"module-nc online","tooltip":"hi","percentage":42}"#, "json", false);
        assert!(p.visible);
        assert_eq!(p.text, "OK");
        assert_eq!(p.classes, vec!["module-nc", "online"]);
        assert_eq!(p.percentage, 42);
        let t = parse_custom_stdout("hello\ntip\nwarn", "", false);
        assert_eq!(t.text, "hello");
        assert_eq!(t.tooltip, "tip");
        assert_eq!(t.classes, vec!["warn"]);
    }
}
