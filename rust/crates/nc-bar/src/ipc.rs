//! Unix stream socket IPC server (`$XDG_RUNTIME_DIR/nc-bar.sock`, mode `0600`).
//! Supports the exact 8 newline-delimited JSON commands of legacy `bar/ipc.py`.

use serde_json::{json, Value};
use std::fs;
use std::io::{self, Read, Write};
use std::os::fd::AsRawFd;
use std::os::unix::fs::PermissionsExt;
use std::os::unix::net::UnixListener;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::thread;
use std::time::Duration;

#[derive(Debug, Clone)]
pub enum BarCommand {
    Reload,
    ReloadCss,
    Refresh(Vec<String>),
    Signal(i32),
    FocusExit,
    FocusEnter(String),
    FocusToggle(String),
}

pub struct IpcStatus {
    pub compositor: String,
    pub windows: usize,
    pub focused: bool,
}

pub struct IpcServer {
    sock_path: PathBuf,
    stop: Arc<AtomicBool>,
}

impl IpcServer {
    pub fn start<F, S>(sock_path: PathBuf, on_cmd: F, get_status: S) -> io::Result<Self>
    where
        F: Fn(BarCommand) + Send + Sync + 'static,
        S: Fn() -> IpcStatus + Send + Sync + 'static,
    {
        if let Some(p) = sock_path.parent().filter(|p| !p.as_os_str().is_empty()) {
            fs::create_dir_all(p)?;
        }
        let _ = fs::remove_file(&sock_path);
        let listener = UnixListener::bind(&sock_path)?;
        let _ = fs::set_permissions(&sock_path, fs::Permissions::from_mode(0o600));
        listener.set_nonblocking(true)?;

        let stop = Arc::new(AtomicBool::new(false));
        let stop_t = Arc::clone(&stop);
        let sp_clone = sock_path.clone();

        thread::Builder::new()
            .name("nc-bar-ipc".into())
            .spawn(move || {
                let lfd = listener.as_raw_fd();
                while !stop_t.load(Ordering::Relaxed) {
                    let mut pfd = libc::pollfd {
                        fd: lfd,
                        events: libc::POLLIN,
                        revents: 0,
                    };
                    let prc = unsafe { libc::poll(&mut pfd, 1, 250) };
                    if prc <= 0 {
                        continue;
                    }
                    match listener.accept() {
                        Ok((mut stream, _)) => {
                            let _ = stream.set_read_timeout(Some(Duration::from_millis(250)));
                            let _ = stream.set_write_timeout(Some(Duration::from_millis(250)));
                            let mut buf = [0u8; 16384];
                            let reply = match stream.read(&mut buf) {
                                Ok(n) if n > 0 => {
                                    let raw = String::from_utf8_lossy(&buf[..n]);
                                    let line = raw.lines().next().unwrap_or("").trim();
                                    dispatch_json(line, &on_cmd, &get_status)
                                }
                                _ => json!({"ok": false, "error": "empty payload"}),
                            };
                            let mut out = reply.to_string();
                            out.push('\n');
                            let _ = stream.write_all(out.as_bytes());
                            let _ = stream.flush();
                        }
                        Err(ref e) if e.kind() == io::ErrorKind::WouldBlock => continue,
                        Err(_) => break,
                    }
                }
                let _ = fs::remove_file(&sp_clone);
            })?;

        Ok(Self { sock_path, stop })
    }

    pub fn stop(&self) {
        self.stop.store(true, Ordering::Relaxed);
        let _ = fs::remove_file(&self.sock_path);
    }

    #[allow(dead_code)]
    pub fn path(&self) -> &Path {
        &self.sock_path
    }
}

impl Drop for IpcServer {
    fn drop(&mut self) {
        self.stop();
    }
}

pub fn dispatch_json<F, S>(line: &str, on_cmd: &F, get_status: &S) -> Value
where
    F: Fn(BarCommand),
    S: Fn() -> IpcStatus,
{
    let val: Value = match serde_json::from_str::<Value>(line) {
        Ok(v) if v.is_object() => v,
        Ok(_) => return json!({"ok": false, "error": "payload must be JSON object"}),
        Err(e) => return json!({"ok": false, "error": format!("{e}")}),
    };
    let cmd = val.get("cmd").and_then(Value::as_str).unwrap_or("");
    match cmd {
        "status" => {
            let st = get_status();
            json!({
                "ok": true,
                "compositor": st.compositor,
                "windows": st.windows,
                "focused": st.focused,
            })
        }
        "reload" => {
            on_cmd(BarCommand::Reload);
            json!({"ok": true})
        }
        "reload-css" => {
            on_cmd(BarCommand::ReloadCss);
            json!({"ok": true})
        }
        "refresh" => {
            let mods: Vec<String> = val
                .get("modules")
                .and_then(Value::as_array)
                .map(|a| a.iter().filter_map(Value::as_str).map(str::to_string).collect())
                .unwrap_or_default();
            on_cmd(BarCommand::Refresh(mods));
            json!({"ok": true})
        }
        "signal" => {
            let num = val.get("num").and_then(Value::as_i64).unwrap_or(0) as i32;
            on_cmd(BarCommand::Signal(num));
            json!({"ok": true})
        }
        "focus-exit" => {
            on_cmd(BarCommand::FocusExit);
            json!({"ok": true})
        }
        "focus-enter" => {
            let tgt = val.get("target").and_then(Value::as_str).unwrap_or("").to_string();
            on_cmd(BarCommand::FocusEnter(tgt));
            json!({"ok": true})
        }
        "focus-toggle" => {
            let tgt = val.get("target").and_then(Value::as_str).unwrap_or("").to_string();
            on_cmd(BarCommand::FocusToggle(tgt));
            json!({"ok": true})
        }
        other => json!({"ok": false, "error": format!("Unknown cmd: {other}")}),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::Mutex;

    #[test]
    fn ipc_dispatch_handles_all_commands() {
        let log = Mutex::new(Vec::<String>::new());
        let on_cmd = |c: BarCommand| log.lock().unwrap().push(format!("{c:?}"));
        let status = || IpcStatus { compositor: "niri".into(), windows: 2, focused: false };

        let r = dispatch_json(r#"{"cmd":"status"}"#, &on_cmd, &status);
        assert_eq!(r["ok"], true);
        assert_eq!(r["windows"], 2);
        assert_eq!(dispatch_json(r#"{"cmd":"reload"}"#, &on_cmd, &status)["ok"], true);
        assert_eq!(dispatch_json(r#"{"cmd":"reload-css"}"#, &on_cmd, &status)["ok"], true);
        assert_eq!(dispatch_json(r#"{"cmd":"refresh","modules":["audio"]}"#, &on_cmd, &status)["ok"], true);
        assert_eq!(dispatch_json(r#"{"cmd":"signal","num":8}"#, &on_cmd, &status)["ok"], true);
        assert_eq!(dispatch_json(r#"{"cmd":"focus-enter","target":"custom/settings"}"#, &on_cmd, &status)["ok"], true);
        assert_eq!(dispatch_json(r#"{"cmd":"focus-toggle","target":"last"}"#, &on_cmd, &status)["ok"], true);
        assert_eq!(dispatch_json(r#"{"cmd":"focus-exit"}"#, &on_cmd, &status)["ok"], true);
        assert_eq!(dispatch_json(r#"{"cmd":"nope"}"#, &on_cmd, &status)["ok"], false);
        assert_eq!(log.lock().unwrap().len(), 7);
    }
}
