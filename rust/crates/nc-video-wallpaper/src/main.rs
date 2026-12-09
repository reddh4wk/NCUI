//! Native Wayland GTK4 + `gtk4-layer-shell` Video & YouTube Wallpaper Engine.
//! Uses zero-copy `GdkMemoryTexture` (`GDK_MEMORY_R8G8B8`, 25% less pipe traffic than `bgr0`)
//! with GPU-accelerated `GtkPicture` scaling and SIMD-friendly `s16le` PCM volume scaling.

mod ffi;

use libc::{c_int, c_void};
use nc_common::ipc::niri_request;
use nc_common::paths::{atomic_write_text, home_dir, xdg_config_home, xdg_runtime_dir};
use nc_common::sys::{find_in_path, set_process_name};
use regex_lite::Regex;
use serde_json::Value;
use std::env;
use std::ffi::{CStr, CString};
use std::fs;
use std::io::{self, Read, Write};
use std::os::fd::{FromRawFd, RawFd};
use std::os::unix::fs::MetadataExt;
use std::os::unix::net::UnixListener;
use std::os::unix::process::CommandExt;
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, AtomicI32, AtomicU64, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

const VIDEO_EXTS: &[&str] = &[".mp4", ".mkv", ".webm", ".mov", ".avi", ".m4v"];

struct Args {
    output: String,
    target: String,
    fit: String,
    align: String,
    loop_mode: String,
    order: String,
    mute: bool,
    volume: i32,
    fps: u32,
    width: u32,
    height: u32,
    max_height: u32,
    ipc_socket: String,
}

struct Procs {
    ff: Option<Child>,
    yt: Option<Child>,
    au: Option<Child>,
}

struct Shared {
    output: String,
    target: String,
    fit: String,
    align: String,
    loop_mode: String,
    order: String,
    fps: u32,
    target_h: u32,
    dec_w: usize,
    dec_h: usize,
    ipc_socket: String,
    sock_ino: AtomicU64,
    running: AtomicBool,
    paused: AtomicBool,
    mute: AtomicBool,
    volume: AtomicI32,
    track_delta: AtomicI32,
    v_frames: AtomicU64,
    a_bytes: AtomicU64,
    procs: Mutex<Procs>,
    pic_ptr: AtomicUsize,
    loop_ptr: AtomicUsize,
}

fn ensure_wayland_env() {
    let rt = xdg_runtime_dir();
    env::set_var("XDG_RUNTIME_DIR", &rt);
    if env::var_os("WAYLAND_DISPLAY").filter(|v| !v.is_empty()).is_none() {
        if let Ok(rd) = fs::read_dir(&rt) {
            let mut socks: Vec<String> = rd
                .flatten()
                .filter_map(|e| {
                    let s = e.file_name().to_string_lossy().into_owned();
                    (s.starts_with("wayland-") && !s.ends_with(".lock")).then_some(s)
                })
                .collect();
            socks.sort();
            if let Some(first) = socks.first() {
                env::set_var("WAYLAND_DISPLAY", first);
            }
        }
    }
    if env::var_os("NIRI_SOCKET").filter(|v| !v.is_empty()).is_none() {
        if let Ok(rd) = fs::read_dir(&rt) {
            let mut ns: Vec<PathBuf> = rd
                .flatten()
                .filter_map(|e| {
                    let s = e.file_name().to_string_lossy().into_owned();
                    (s.starts_with("niri") && s.ends_with(".sock")).then(|| e.path())
                })
                .collect();
            ns.sort();
            if let Some(first) = ns.first() {
                env::set_var("NIRI_SOCKET", first);
            }
        }
    }
}

fn query_niri_output(out_name: &str) -> Value {
    if let Ok(v) = niri_request("\"Outputs\"", Duration::from_secs(2)) {
        if let Some(o) = v.pointer(&format!("/Ok/Outputs/{out_name}")) {
            if o.is_object() {
                return o.clone();
            }
        }
    }
    let cfg_p = xdg_config_home().join("niri/config.kdl");
    if let Ok(txt) = fs::read_to_string(cfg_p) {
        let pat = format!(r#"output\s+"{}"\s*\{{([^}}]*)\}}"#, regex_lite::escape(out_name));
        if let Ok(re) = Regex::new(&pat) {
            if let Some(cap) = re.captures(&txt) {
                let blk = cap.get(1).map(|m| m.as_str()).unwrap_or("");
                let (w, h) = Regex::new(r#"mode\s+"(\d+)x(\d+)"#)
                    .ok()
                    .and_then(|r| r.captures(blk))
                    .map(|c| (c[1].parse::<u32>().unwrap_or(1920), c[2].parse::<u32>().unwrap_or(1080)))
                    .unwrap_or((1920, 1080));
                return serde_json::json!({
                    "modes": [{"width": w, "height": h}],
                    "current_mode": 0,
                    "logical": {"width": w, "height": h, "scale": 1.0}
                });
            }
        }
    }
    Value::Null
}

fn extract_niri_res(niri_out: &Value) -> (u32, u32) {
    if let Some(modes) = niri_out.get("modes").and_then(Value::as_array) {
        if let Some(ci) = niri_out.get("current_mode").and_then(Value::as_u64) {
            if let Some(m) = modes.get(ci as usize) {
                let w = m.get("width").and_then(Value::as_u64).unwrap_or(0) as u32;
                let h = m.get("height").and_then(Value::as_u64).unwrap_or(0) as u32;
                if w >= 320 && h >= 240 {
                    return (w, h);
                }
            }
        }
    }
    if let Some(lg) = niri_out.get("logical") {
        let w = lg.get("width").and_then(Value::as_f64).unwrap_or(0.0);
        let h = lg.get("height").and_then(Value::as_f64).unwrap_or(0.0);
        let sc = lg.get("scale").and_then(Value::as_f64).unwrap_or(1.0);
        if w >= 320.0 && h >= 240.0 {
            return ((w * sc).round() as u32, (h * sc).round() as u32);
        }
    }
    (0, 0)
}

fn target_yt_height(w: u32, h: u32) -> u32 {
    let short = w.max(320).min(h.max(240));
    for tier in [720, 1080, 1440, 2160] {
        if short <= tier + 120 {
            return tier;
        }
    }
    2160
}

fn compute_dec_size(w: u32, h: u32) -> (usize, usize) {
    let mw = w.max(320) as f64;
    let mh = h.max(240) as f64;
    let sc = 1.0f64.min(5120.0 / mw).min(2160.0 / mh);
    let dw = (((mw * sc).round() as usize) / 2 * 2).max(320);
    let dh = (((mh * sc).round() as usize) / 2 * 2).max(240);
    (dw, dh)
}

fn build_vf(fit: &str, w: usize, h: usize, align: &str) -> String {
    match fit {
        "fit" => format!("scale={w}:{h}:force_original_aspect_ratio=decrease:flags=bicubic,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:black"),
        "stretch" => format!("scale={w}:{h}:flags=bicubic"),
        "center" => format!("scale=min(iw\\,{w}):min(ih\\,{h}):force_original_aspect_ratio=decrease:flags=bicubic,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:black"),
        _ => match align {
            "top" => format!("scale={w}:{h}:force_original_aspect_ratio=increase:flags=bicubic,crop={w}:{h}:(iw-{w})/2:0"),
            "bottom" => format!("scale={w}:{h}:force_original_aspect_ratio=increase:flags=bicubic,crop={w}:{h}:(iw-{w})/2:ih-{h}"),
            _ => format!("scale={w}:{h}:force_original_aspect_ratio=increase:flags=bicubic,crop={w}:{h}"),
        },
    }
}

/// Fast SIMD-friendly in-place `s16le` PCM volume scaling (replaces Python 88k iter/s loop).
pub fn scale_pcm_s16le_inplace(buf: &mut [u8], vol_pct: i32) {
    if vol_pct <= 0 {
        buf.fill(0);
        return;
    }
    if vol_pct >= 100 || buf.len() < 2 {
        return;
    }
    let gain_q15 = (vol_pct.clamp(0, 100) * 32768) / 100;
    #[allow(unknown_lints, clippy::chunks_exact_to_as_chunks)]
    for pair in buf.chunks_exact_mut(2) {
        let s = i16::from_le_bytes([pair[0], pair[1]]) as i32;
        let scaled = ((s * gain_q15) >> 15).clamp(i16::MIN as i32, i16::MAX as i32) as i16;
        let b = scaled.to_le_bytes();
        pair[0] = b[0];
        pair[1] = b[1];
    }
}

fn shuffle_vec(items: &mut [String]) {
    let mut seed = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_nanos() as u64)
        .unwrap_or(0x9e37_79b9_7f4a_7c15)
        ^ (std::process::id() as u64);
    for i in (1..items.len()).rev() {
        seed ^= seed << 13;
        seed ^= seed >> 7;
        seed ^= seed << 17;
        let j = (seed as usize) % (i + 1);
        items.swap(i, j);
    }
}

fn resolve_playlist(target: &str, order: &str) -> Vec<String> {
    let t = target.trim();
    if t.is_empty() {
        return Vec::new();
    }
    if t.starts_with("http://") || t.starts_with("https://") {
        if t.contains("list=") {
            if let Ok(out) = Command::new("yt-dlp")
                .args(["--flat-playlist", "--no-warnings", "--print", "url", t])
                .stderr(Stdio::null())
                .output()
            {
                if out.status.success() {
                    let mut items: Vec<String> = String::from_utf8_lossy(&out.stdout)
                        .lines()
                        .map(|l| l.trim().to_string())
                        .filter(|l| !l.is_empty())
                        .collect();
                    if !items.is_empty() {
                        if order == "shuffle" {
                            shuffle_vec(&mut items);
                        }
                        return items;
                    }
                }
            }
        }
        return vec![t.to_string()];
    }
    let expanded = if let Some(rest) = t.strip_prefix("~/") {
        home_dir().join(rest)
    } else {
        PathBuf::from(t)
    };
    if expanded.is_dir() {
        let mut items: Vec<String> = fs::read_dir(&expanded)
            .ok()
            .into_iter()
            .flatten()
            .flatten()
            .filter_map(|e| {
                let p = e.path();
                let low = p.file_name()?.to_string_lossy().to_ascii_lowercase();
                VIDEO_EXTS.iter().any(|ext| low.ends_with(ext)).then(|| p.to_string_lossy().into_owned())
            })
            .collect();
        items.sort();
        if order == "shuffle" {
            shuffle_vec(&mut items);
        }
        return items;
    }
    if expanded.is_file() {
        return vec![expanded.to_string_lossy().into_owned()];
    }
    Vec::new()
}

fn attach_pdeathsig(cmd: &mut Command) {
    unsafe {
        cmd.pre_exec(|| {
            libc::prctl(libc::PR_SET_PDEATHSIG, libc::SIGKILL);
            Ok(())
        });
    }
}

fn term_child(mut ch: Child) {
    let pid = ch.id() as libc::pid_t;
    unsafe {
        libc::kill(pid, libc::SIGCONT);
        libc::kill(pid, libc::SIGTERM);
    }
    for _ in 0..10 {
        if matches!(ch.try_wait(), Ok(Some(_))) {
            return;
        }
        thread::sleep(Duration::from_millis(30));
    }
    let _ = ch.kill();
    let _ = ch.wait();
}

fn resolve_audio_url(item: &str) -> String {
    if !(item.starts_with("http://") || item.starts_with("https://")) {
        return item.to_string();
    }
    if let Ok(out) = Command::new("yt-dlp")
        .args(["--no-playlist", "--no-warnings", "-f", "ba/b", "-g", item])
        .stderr(Stdio::null())
        .output()
    {
        if out.status.success() {
            if let Some(u) = String::from_utf8_lossy(&out.stdout)
                .lines()
                .map(str::trim)
                .find(|l| l.starts_with("http"))
            {
                return u.to_string();
            }
        }
    }
    String::new()
}

fn resolve_stream_urls(item: &str, target_h: u32) -> (String, String) {
    if !(item.starts_with("http://") || item.starts_with("https://")) {
        return (item.to_string(), item.to_string());
    }
    let fmts = [
        format!("bv*[height<={target_h}][protocol^=http][protocol!*=m3u8]+ba[protocol^=http]/bv*[height<={target_h}]+ba/b[height<={target_h}]/b"),
        format!("bv*[height<={target_h}]/b[height<={target_h}]/b"),
    ];
    for fmt in fmts {
        if let Ok(out) = Command::new("yt-dlp")
            .args(["--no-playlist", "--no-warnings", "-S", &format!("res:{target_h},fps"), "-f", &fmt, "-g", item])
            .stderr(Stdio::null())
            .output()
        {
            if out.status.success() {
                let urls: Vec<String> = String::from_utf8_lossy(&out.stdout)
                    .lines()
                    .map(str::trim)
                    .filter(|l| l.starts_with("http"))
                    .map(str::to_string)
                    .collect();
                if urls.len() >= 2 {
                    return (urls[0].clone(), urls[1].clone());
                }
                if urls.len() == 1 {
                    let au = resolve_audio_url(item);
                    return (urls[0].clone(), if au.is_empty() { urls[0].clone() } else { au });
                }
            }
        }
    }
    (String::new(), String::new())
}

fn has_audio_stream(src: &str) -> bool {
    if src.is_empty() {
        return false;
    }
    if src.starts_with("http://") || src.starts_with("https://") {
        return true;
    }
    if find_in_path("ffprobe").is_none() {
        return true;
    }
    Command::new("ffprobe")
        .args(["-v", "error", "-select_streams", "a:0", "-show_entries", "stream=index", "-of", "csv=p=0", src])
        .stderr(Stdio::null())
        .output()
        .map(|o| o.status.success() && !String::from_utf8_lossy(&o.stdout).trim().is_empty())
        .unwrap_or(false)
}

struct FrameUpload {
    pic_ptr: usize,
    width: usize,
    height: usize,
    buf: Vec<u8>,
}

extern "C" fn free_boxed_vec(ptr: *mut c_void) {
    if !ptr.is_null() {
        unsafe { drop(Box::from_raw(ptr as *mut Vec<u8>)) };
    }
}

extern "C" fn apply_frame_idle(data: *mut c_void) -> c_int {
    let up = unsafe { Box::from_raw(data as *mut FrameUpload) };
    if up.pic_ptr != 0 {
        let len = up.buf.len();
        let boxed = Box::new(up.buf);
        let raw_data = boxed.as_ptr() as *const c_void;
        let user_data = Box::into_raw(boxed) as *mut c_void;
        unsafe {
            let gbytes = ffi::g_bytes_new_with_free_func(raw_data, len, free_boxed_vec, user_data);
            let tex = ffi::gdk_memory_texture_new(
                up.width as c_int,
                up.height as c_int,
                ffi::GDK_MEMORY_R8G8B8,
                gbytes,
                up.width * 3,
            );
            ffi::g_bytes_unref(gbytes);
            if !tex.is_null() {
                ffi::gtk_picture_set_paintable(up.pic_ptr as *mut c_void, tex);
                ffi::g_object_unref(tex);
            }
        }
    }
    0 // G_SOURCE_REMOVE
}

extern "C" fn quit_main_loop_idle(data: *mut c_void) -> c_int {
    if !data.is_null() {
        unsafe { ffi::g_main_loop_quit(data) };
    }
    0
}

impl Shared {
    fn pid_file(&self) -> PathBuf {
        home_dir().join(format!(".local/nc-desktop/pids/video_{}.pid", self.output))
    }

    fn cleanup_files(&self) {
        let pf = self.pid_file();
        if let Ok(s) = fs::read_to_string(&pf) {
            if s.trim() == std::process::id().to_string() {
                let _ = fs::remove_file(&pf);
            }
        }
        if !self.ipc_socket.is_empty() {
            let want = self.sock_ino.load(Ordering::Relaxed);
            if want != 0 {
                if let Ok(meta) = fs::metadata(&self.ipc_socket) {
                    if meta.ino() == want {
                        let _ = fs::remove_file(&self.ipc_socket);
                    }
                }
            }
        }
    }

    fn kill_media(&self) {
        self.paused.store(false, Ordering::Relaxed);
        let (ff, yt, au) = {
            let mut g = self.procs.lock().unwrap();
            (g.ff.take(), g.yt.take(), g.au.take())
        };
        if let Some(c) = ff { term_child(c); }
        if let Some(c) = yt { term_child(c); }
        if let Some(c) = au { term_child(c); }
    }

    fn set_paused(&self, val: bool) {
        let old = self.paused.swap(val, Ordering::Relaxed);
        if old == val {
            return;
        }
        let sig = if val { libc::SIGSTOP } else { libc::SIGCONT };
        let g = self.procs.lock().unwrap();
        for ch in [&g.ff, &g.au].into_iter().flatten() {
            unsafe { libc::kill(ch.id() as libc::pid_t, sig) };
        }
    }

    fn spawn_audio_sink(&self) -> bool {
        let mut g = self.procs.lock().unwrap();
        if let Some(ref mut c) = g.au {
            if matches!(c.try_wait(), Ok(None)) {
                return true;
            }
            g.au = None;
        }
        let mut cmd = if let Some(p) = find_in_path("pacat") {
            let mut c = Command::new(p);
            c.args([
                "--playback", "--raw", "--format=s16le", "--rate=44100", "--channels=2",
                "--latency-msec=40", "--process-time-msec=20",
                &format!("--client-name=nc-vidwp-audio-{}", self.output),
            ]);
            c
        } else if let Some(p) = find_in_path("ffplay") {
            let mut c = Command::new(p);
            c.args([
                "-nodisp", "-vn", "-loglevel", "quiet",
                "-window_title", &format!("nc-vidwp-audio-{}", self.output),
                "-fflags", "nobuffer", "-flags", "low_delay",
                "-f", "s16le", "-ar", "44100", "-ch_layout", "stereo", "-i", "pipe:0",
            ]);
            c
        } else {
            return false;
        };
        cmd.stdin(Stdio::piped()).stdout(Stdio::null()).stderr(Stdio::null());
        attach_pdeathsig(&mut cmd);
        if let Ok(ch) = cmd.spawn() {
            if self.running.load(Ordering::Relaxed) {
                g.au = Some(ch);
                return true;
            }
            term_child(ch);
        }
        false
    }

    fn audio_pump(&self, aud_r: fs::File) {
        let mut r = aud_r;
        let mut raw = [0u8; 4096];
        let mut rem: Vec<u8> = Vec::with_capacity(8192);
        let mut sink_failed = false;
        let fps = self.fps.max(1) as f64;
        while self.running.load(Ordering::Relaxed) && self.track_delta.load(Ordering::Relaxed) == 0 {
            let n = match r.read(&mut raw) {
                Ok(0) | Err(_) => break,
                Ok(n) => n,
            };
            rem.extend_from_slice(&raw[..n]);
            let usable = (rem.len() / 4) * 4;
            if usable == 0 {
                continue;
            }
            let mut chunk: Vec<u8> = rem.drain(..usable).collect();
            let ab = self.a_bytes.fetch_add(usable as u64, Ordering::Relaxed) + usable as u64;
            let a_pts = ab as f64 / 176_400.0;
            while self.running.load(Ordering::Relaxed) && self.track_delta.load(Ordering::Relaxed) == 0 {
                if self.paused.load(Ordering::Relaxed) {
                    thread::sleep(Duration::from_millis(40));
                    continue;
                }
                let vn = self.v_frames.load(Ordering::Relaxed);
                if (vn == 0 && a_pts > 0.08) || (vn > 0 && (a_pts - vn as f64 / fps) > 0.06) {
                    thread::sleep(Duration::from_millis(15));
                    continue;
                }
                break;
            }
            let vn = self.v_frames.load(Ordering::Relaxed);
            if vn > 0 && ((vn as f64 / fps) - a_pts) > 0.10 {
                continue;
            }
            let vol = self.volume.load(Ordering::Relaxed);
            let silent = self.mute.load(Ordering::Relaxed) || self.paused.load(Ordering::Relaxed) || vol <= 0;
            if silent {
                chunk.fill(0);
                let mut g = self.procs.lock().unwrap();
                if let Some(ref mut au) = g.au {
                    if let Some(ref mut sin) = au.stdin {
                        if sin.write_all(&chunk).is_err() {
                            g.au = None;
                        }
                    }
                }
                continue;
            }
            if sink_failed {
                continue;
            }
            if !self.spawn_audio_sink() {
                sink_failed = true;
                continue;
            }
            scale_pcm_s16le_inplace(&mut chunk, vol);
            let mut g = self.procs.lock().unwrap();
            if let Some(ref mut au) = g.au {
                if let Some(ref mut sin) = au.stdin {
                    if sin.write_all(&chunk).is_err() {
                        g.au = None;
                    }
                }
            }
        }
    }

    fn run_ffmpeg(self: &Arc<Self>, prefix: Vec<String>, vid_src: &str, aud_src: &str, vf: &str, single_loop: bool, stdin_pipe: Option<Stdio>) -> bool {
        self.v_frames.store(0, Ordering::Relaxed);
        self.a_bytes.store(0, Ordering::Relaxed);
        let has_aud = !aud_src.is_empty() && has_audio_stream(aud_src);
        let mut args = prefix;
        let mut aud_map = "0:a:0?";
        if has_aud && aud_src != vid_src {
            args.push("-re".into());
            if single_loop {
                args.extend(["-stream_loop".into(), "-1".into()]);
            }
            if aud_src.starts_with("http") {
                args.extend(["-reconnect".into(), "1".into(), "-reconnect_streamed".into(), "1".into(), "-reconnect_delay_max".into(), "5".into()]);
            }
            args.extend(["-i".into(), aud_src.into()]);
            aud_map = "1:a:0?";
        }
        args.extend([
            "-map".into(), "0:v:0".into(),
            "-vf".into(), format!("{vf},fps={}", self.fps),
            "-pix_fmt".into(), "rgb24".into(),
            "-f".into(), "rawvideo".into(),
            "pipe:1".into(),
        ]);

        let mut pipe_fds: [RawFd; 2] = [-1, -1];
        if has_aud {
            if unsafe { libc::pipe(pipe_fds.as_mut_ptr()) } == 0 {
                args.extend([
                    "-map".into(), aud_map.into(),
                    "-vn".into(), "-ac".into(), "2".into(), "-ar".into(), "44100".into(),
                    "-f".into(), "s16le".into(), format!("pipe:{}", pipe_fds[1]),
                ]);
            } else {
                pipe_fds = [-1, -1];
            }
        }

        let mut cmd = Command::new("ffmpeg");
        cmd.args(&args)
            .stdin(stdin_pipe.unwrap_or_else(Stdio::null))
            .stdout(Stdio::piped())
            .stderr(Stdio::null());
        let aud_w = pipe_fds[1];
        unsafe {
            cmd.pre_exec(move || {
                libc::prctl(libc::PR_SET_PDEATHSIG, libc::SIGKILL);
                if aud_w >= 0 {
                    let fl = libc::fcntl(aud_w, libc::F_GETFD);
                    if fl >= 0 {
                        libc::fcntl(aud_w, libc::F_SETFD, fl & !libc::FD_CLOEXEC);
                    }
                }
                Ok(())
            });
        }
        let Ok(mut child) = cmd.spawn() else {
            for fd in pipe_fds {
                if fd >= 0 { unsafe { libc::close(fd) }; }
            }
            return false;
        };
        if pipe_fds[1] >= 0 {
            unsafe { libc::close(pipe_fds[1]) };
        }
        let mut stdout = match child.stdout.take() {
            Some(s) => s,
            None => return false,
        };
        {
            self.procs.lock().unwrap().ff = Some(child);
        }
        let au_handle = if pipe_fds[0] >= 0 {
            let f = unsafe { fs::File::from_raw_fd(pipe_fds[0]) };
            let me = Arc::clone(self);
            Some(thread::spawn(move || me.audio_pump(f)))
        } else {
            None
        };

        let frame_bytes = self.dec_w * self.dec_h * 3;
        let mut got_any = false;
        while self.running.load(Ordering::Relaxed) && self.track_delta.load(Ordering::Relaxed) == 0 {
            if self.paused.load(Ordering::Relaxed) {
                thread::sleep(Duration::from_millis(80));
                continue;
            }
            let mut buf = vec![0u8; frame_bytes];
            if stdout.read_exact(&mut buf).is_err() {
                break;
            }
            got_any = true;
            self.v_frames.fetch_add(1, Ordering::Relaxed);
            let up = Box::new(FrameUpload {
                pic_ptr: self.pic_ptr.load(Ordering::Relaxed),
                width: self.dec_w,
                height: self.dec_h,
                buf,
            });
            unsafe { ffi::g_idle_add(apply_frame_idle, Box::into_raw(up) as *mut c_void) };
        }
        self.kill_media();
        if let Some(h) = au_handle {
            let _ = h.join();
        }
        got_any
    }

    fn player_loop(self: Arc<Self>) {
        let playlist = resolve_playlist(&self.target, &self.order);
        if playlist.is_empty() {
            return;
        }
        let vf = build_vf(&self.fit, self.dec_w, self.dec_h, &self.align);
        let mut idx: usize = 0;
        while self.running.load(Ordering::Relaxed) {
            let delta = self.track_delta.swap(0, Ordering::Relaxed);
            if delta != 0 {
                let len = playlist.len() as isize;
                idx = ((idx as isize + delta as isize).rem_euclid(len)) as usize;
            }
            let item = &playlist[idx];
            let single_loop = self.loop_mode == "loop" && playlist.len() == 1;
            let (vid_src, aud_src) = resolve_stream_urls(item, self.target_h);
            let mut ok = false;
            if !vid_src.is_empty() {
                let mut pre = vec!["-nostdin".into(), "-v".into(), "error".into(), "-re".into()];
                if single_loop {
                    pre.extend(["-stream_loop".into(), "-1".into()]);
                }
                if vid_src.starts_with("http") {
                    pre.extend(["-reconnect".into(), "1".into(), "-reconnect_streamed".into(), "1".into(), "-reconnect_delay_max".into(), "5".into()]);
                }
                pre.extend(["-i".into(), vid_src.clone()]);
                ok = self.run_ffmpeg(pre, &vid_src, &aud_src, &vf, single_loop, None);
            }
            if !ok && (item.starts_with("http://") || item.starts_with("https://"))
                && self.running.load(Ordering::Relaxed)
                && self.track_delta.load(Ordering::Relaxed) == 0
            {
                let mut yt = Command::new("yt-dlp");
                yt.args([
                    "--no-playlist", "--no-warnings",
                    "-S", &format!("res:{},fps", self.target_h),
                    "-f", &format!("bv*[height<={}]/b[height<={}]/b", self.target_h, self.target_h),
                    "-o", "-", item,
                ])
                .stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::null());
                attach_pdeathsig(&mut yt);
                if let Ok(mut ytc) = yt.spawn() {
                    let ytout = ytc.stdout.take().map(Stdio::from);
                    self.procs.lock().unwrap().yt = Some(ytc);
                    let af = if aud_src.is_empty() { resolve_audio_url(item) } else { aud_src };
                    let pre = vec!["-nostdin".into(), "-v".into(), "error".into(), "-re".into(), "-i".into(), "pipe:0".into()];
                    ok = self.run_ffmpeg(pre, "pipe:0", &af, &vf, single_loop, ytout);
                }
            }
            if !self.running.load(Ordering::Relaxed) {
                break;
            }
            if self.track_delta.load(Ordering::Relaxed) != 0 {
                continue;
            }
            if self.loop_mode == "once" {
                if idx + 1 < playlist.len() {
                    idx += 1;
                    continue;
                }
                while self.running.load(Ordering::Relaxed) && self.track_delta.load(Ordering::Relaxed) == 0 {
                    thread::sleep(Duration::from_millis(250));
                }
                continue;
            }
            if !ok {
                thread::sleep(Duration::from_millis(1500));
            }
            idx = (idx + 1) % playlist.len();
        }
    }

    fn ipc_loop(self: Arc<Self>) {
        if self.ipc_socket.is_empty() {
            return;
        }
        let _ = fs::remove_file(&self.ipc_socket);
        let Ok(srv) = UnixListener::bind(&self.ipc_socket) else { return };
        if let Ok(meta) = fs::metadata(&self.ipc_socket) {
            self.sock_ino.store(meta.ino(), Ordering::Relaxed);
        }
        let _ = srv.set_nonblocking(true);
        while self.running.load(Ordering::Relaxed) {
            match srv.accept() {
                Ok((mut conn, _)) => {
                    let _ = conn.set_read_timeout(Some(Duration::from_millis(400)));
                    let mut buf = [0u8; 4096];
                    if let Ok(n) = conn.read(&mut buf) {
                        let txt = String::from_utf8_lossy(&buf[..n]);
                        for ln in txt.lines() {
                            let cmd: Vec<String> = serde_json::from_str::<Value>(ln)
                                .ok()
                                .and_then(|v| v.get("command")?.as_array().cloned())
                                .map(|a| a.into_iter().map(|x| x.as_str().map(str::to_string).unwrap_or_else(|| x.to_string())).collect())
                                .unwrap_or_else(|| ln.split_whitespace().map(str::to_string).collect());
                            let Some(op) = cmd.first().map(String::as_str) else { continue };
                            match op {
                                "playlist-next" => { self.track_delta.store(1, Ordering::Relaxed); self.kill_media(); }
                                "playlist-prev" => { self.track_delta.store(-1, Ordering::Relaxed); self.kill_media(); }
                                "cycle" if cmd.get(1).map(String::as_str) == Some("pause") => {
                                    self.set_paused(!self.paused.load(Ordering::Relaxed));
                                }
                                "pause" => self.set_paused(true),
                                "resume" => self.set_paused(false),
                                "set_mute" => {
                                    let raw = cmd.get(1).map(String::as_str).unwrap_or("true").to_ascii_lowercase();
                                    let m = !matches!(raw.as_str(), "0" | "false" | "no" | "off");
                                    self.mute.store(m, Ordering::Relaxed);
                                }
                                "set_volume" => {
                                    if let Some(v) = cmd.get(1).and_then(|s| s.parse::<i32>().ok()) {
                                        self.volume.store(v.clamp(0, 100), Ordering::Relaxed);
                                    }
                                }
                                "quit" => {
                                    self.running.store(false, Ordering::Relaxed);
                                    self.kill_media();
                                    let lp = self.loop_ptr.load(Ordering::Relaxed) as *mut c_void;
                                    unsafe { ffi::g_idle_add(quit_main_loop_idle, lp) };
                                }
                                _ => {}
                            }
                        }
                    }
                }
                Err(ref e) if e.kind() == io::ErrorKind::WouldBlock => {
                    thread::sleep(Duration::from_millis(120));
                }
                Err(_) => break,
            }
        }
    }
}

fn find_gdk_monitor(out_name: &str, niri_out: &Value) -> *mut c_void {
    unsafe {
        let disp = ffi::gdk_display_get_default();
        if disp.is_null() {
            return std::ptr::null_mut();
        }
        let model = ffi::gdk_display_get_monitors(disp);
        let n = ffi::g_list_model_get_n_items(model);
        let mut first: *mut c_void = std::ptr::null_mut();
        for i in 0..n {
            let m = ffi::g_list_model_get_item(model, i);
            if m.is_null() { continue; }
            let conn = ffi::gdk_monitor_get_connector(m);
            let matched_conn = !conn.is_null() && CStr::from_ptr(conn).to_string_lossy() == out_name;
            let matched_model = niri_out.get("model").and_then(Value::as_str).is_some_and(|nm| {
                let gm = ffi::gdk_monitor_get_model(m);
                !gm.is_null() && CStr::from_ptr(gm).to_string_lossy() == nm
            });
            if matched_conn || matched_model {
                if !first.is_null() {
                    ffi::g_object_unref(first);
                }
                return m;
            }
            if first.is_null() {
                first = m;
            } else {
                ffi::g_object_unref(m);
            }
        }
        first
    }
}

fn parse_args() -> Option<Args> {
    let mut a = Args {
        output: String::new(),
        target: String::new(),
        fit: "fill".into(),
        align: "center".into(),
        loop_mode: "loop".into(),
        order: "sequential".into(),
        mute: true,
        volume: 60,
        fps: 24,
        width: 0,
        height: 0,
        max_height: 0,
        ipc_socket: String::new(),
    };
    let argv: Vec<String> = env::args().skip(1).collect();
    if argv.iter().any(|x| x == "--check-layer-shell") {
        ensure_wayland_env();
        let ok = unsafe { ffi::gtk_init_check() != 0 && ffi::gtk_layer_is_supported() != 0 };
        println!("gtk4_layer_shell_supported={ok}");
        std::process::exit(if ok { 0 } else { 1 });
    }
    let mut i = 0;
    while i < argv.len() {
        let k = argv[i].as_str();
        let next = argv.get(i + 1).map(String::as_str).unwrap_or("");
        match k {
            "--output" => { a.output = next.into(); i += 2; }
            "--target" => { a.target = next.into(); i += 2; }
            "--fit" => { a.fit = next.into(); i += 2; }
            "--align" => { a.align = next.into(); i += 2; }
            "--loop" => { a.loop_mode = next.into(); i += 2; }
            "--order" => { a.order = next.into(); i += 2; }
            "--mute" => { a.mute = next != "0" && !next.eq_ignore_ascii_case("false"); i += 2; }
            "--volume" => { a.volume = next.parse().unwrap_or(60).clamp(0, 100); i += 2; }
            "--fps" => { a.fps = next.parse().unwrap_or(24).clamp(1, 60); i += 2; }
            "--width" => { a.width = next.parse().unwrap_or(0); i += 2; }
            "--height" => { a.height = next.parse().unwrap_or(0); i += 2; }
            "--max-height" => { a.max_height = next.parse().unwrap_or(0); i += 2; }
            "--ipc-socket" => { a.ipc_socket = next.into(); i += 2; }
            _ => i += 1,
        }
    }
    (!a.output.is_empty() && !a.target.is_empty()).then_some(a)
}

fn main() {
    set_process_name("nc-video-wallp");
    let Some(args) = parse_args() else {
        eprintln!("Usage: nc-video-wallpaper --output <OUT> --target <PATH_OR_URL> [options]");
        std::process::exit(2);
    };
    ensure_wayland_env();
    if unsafe { ffi::gtk_init_check() } == 0 {
        eprintln!("nc-video-wallpaper: failed to initialize GTK4 Wayland");
        std::process::exit(1);
    }

    let niri_out = query_niri_output(&args.output);
    let (mut mon_w, mut mon_h) = if args.width > 0 && args.height > 0 {
        (args.width, args.height)
    } else {
        extract_niri_res(&niri_out)
    };
    let gdk_mon = find_gdk_monitor(&args.output, &niri_out);
    if (mon_w == 0 || mon_h == 0) && !gdk_mon.is_null() {
        let mut g = ffi::GdkRectangle::default();
        unsafe { ffi::gdk_monitor_get_geometry(gdk_mon, &mut g) };
        mon_w = g.width.max(320) as u32;
        mon_h = g.height.max(240) as u32;
    }
    if mon_w == 0 || mon_h == 0 {
        mon_w = 1920;
        mon_h = 1080;
    }
    let target_h = if args.max_height > 0 { args.max_height } else { target_yt_height(mon_w, mon_h) };
    let (dec_w, dec_h) = compute_dec_size(mon_w, mon_h);

    let (win, pic, main_loop) = unsafe {
        let w = ffi::gtk_window_new();
        let title = CString::new(format!("nc-video-wallpaper-{}", args.output)).unwrap();
        let ns = CString::new(format!("nc-video-{}", args.output)).unwrap();
        ffi::gtk_window_set_title(w, title.as_ptr());
        ffi::gtk_layer_init_for_window(w);
        ffi::gtk_layer_set_layer(w, ffi::LAYER_BACKGROUND);
        ffi::gtk_layer_set_exclusive_zone(w, -1);
        ffi::gtk_layer_set_keyboard_mode(w, ffi::KEYBOARD_NONE);
        ffi::gtk_layer_set_namespace(w, ns.as_ptr());
        for edge in [ffi::EDGE_TOP, ffi::EDGE_BOTTOM, ffi::EDGE_LEFT, ffi::EDGE_RIGHT] {
            ffi::gtk_layer_set_anchor(w, edge, 1);
        }
        if !gdk_mon.is_null() {
            ffi::gtk_layer_set_monitor(w, gdk_mon);
        }
        let p = ffi::gtk_picture_new();
        ffi::gtk_picture_set_content_fit(p, ffi::GTK_CONTENT_FIT_FILL);
        ffi::gtk_picture_set_can_shrink(p, 1);
        ffi::gtk_window_set_child(w, p);
        let lp = ffi::g_main_loop_new(std::ptr::null_mut(), 0);
        ffi::g_unix_signal_add(libc::SIGTERM, quit_main_loop_idle, lp);
        ffi::g_unix_signal_add(libc::SIGINT, quit_main_loop_idle, lp);
        ffi::gtk_window_present(w);
        (w, p, lp)
    };

    let shared = Arc::new(Shared {
        output: args.output,
        target: args.target,
        fit: args.fit,
        align: args.align,
        loop_mode: args.loop_mode,
        order: args.order,
        fps: args.fps,
        target_h,
        dec_w,
        dec_h,
        ipc_socket: args.ipc_socket,
        sock_ino: AtomicU64::new(0),
        running: AtomicBool::new(true),
        paused: AtomicBool::new(false),
        mute: AtomicBool::new(args.mute),
        volume: AtomicI32::new(args.volume),
        track_delta: AtomicI32::new(0),
        v_frames: AtomicU64::new(0),
        a_bytes: AtomicU64::new(0),
        procs: Mutex::new(Procs { ff: None, yt: None, au: None }),
        pic_ptr: AtomicUsize::new(pic as usize),
        loop_ptr: AtomicUsize::new(main_loop as usize),
    });

    let _ = atomic_write_text(&shared.pid_file(), &format!("{}\n", std::process::id()), None);
    let s_ipc = Arc::clone(&shared);
    thread::spawn(move || s_ipc.ipc_loop());
    let s_pl = Arc::clone(&shared);
    thread::spawn(move || s_pl.player_loop());

    unsafe {
        ffi::g_main_loop_run(main_loop);
        shared.pic_ptr.store(0, Ordering::Relaxed);
        shared.running.store(false, Ordering::Relaxed);
        shared.kill_media();
        shared.cleanup_files();
        ffi::gtk_window_destroy(win);
        ffi::g_main_loop_unref(main_loop);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn pcm_s16le_scaling() {
        let mut buf = [0u8; 4];
        buf[0..2].copy_from_slice(&1000i16.to_le_bytes());
        buf[2..4].copy_from_slice(&(-2000i16).to_le_bytes());
        scale_pcm_s16le_inplace(&mut buf, 50);
        assert_eq!(i16::from_le_bytes([buf[0], buf[1]]), 500);
        assert_eq!(i16::from_le_bytes([buf[2], buf[3]]), -1000);
        scale_pcm_s16le_inplace(&mut buf, 0);
        assert_eq!(buf, [0, 0, 0, 0]);
    }
}
