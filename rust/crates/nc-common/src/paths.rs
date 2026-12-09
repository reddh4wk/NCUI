//! XDG directory resolution (with legacy `nc-ui` fallback) and atomic writes.

use std::env;
use std::fs::{self, OpenOptions};
use std::io::{self, Write};
use std::os::unix::fs::OpenOptionsExt;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};

static TMP_SEQ: AtomicU64 = AtomicU64::new(0);

pub fn home_dir() -> PathBuf {
    env::var_os("HOME")
        .filter(|v| !v.is_empty())
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from("/"))
}

pub fn xdg_config_home() -> PathBuf {
    env::var_os("XDG_CONFIG_HOME")
        .filter(|v| !v.is_empty())
        .map(PathBuf::from)
        .unwrap_or_else(|| home_dir().join(".config"))
}

pub fn xdg_cache_home() -> PathBuf {
    env::var_os("XDG_CACHE_HOME")
        .filter(|v| !v.is_empty())
        .map(PathBuf::from)
        .unwrap_or_else(|| home_dir().join(".cache"))
}

pub fn xdg_data_home() -> PathBuf {
    env::var_os("XDG_DATA_HOME")
        .filter(|v| !v.is_empty())
        .map(PathBuf::from)
        .unwrap_or_else(|| home_dir().join(".local/share"))
}

pub fn xdg_runtime_dir() -> PathBuf {
    env::var_os("XDG_RUNTIME_DIR")
        .filter(|v| !v.is_empty())
        .map(PathBuf::from)
        .unwrap_or_else(|| {
            let uid = unsafe { libc::geteuid() };
            PathBuf::from(format!("/run/user/{uid}"))
        })
}

pub fn ncui_config_dir() -> PathBuf {
    let base = xdg_config_home();
    let modern = base.join("ncui");
    if modern.exists() {
        return modern;
    }
    let legacy = base.join("nc-ui");
    if legacy.exists() {
        return legacy;
    }
    modern
}

pub fn ncui_cache_dir() -> PathBuf {
    xdg_cache_home().join("ncui")
}

pub fn bar_socket_path() -> PathBuf {
    if let Some(p) = env::var_os("NC_BAR_SOCKET").filter(|v| !v.is_empty()) {
        return PathBuf::from(p);
    }
    xdg_runtime_dir().join("nc-bar.sock")
}

pub fn bar_lock_path() -> PathBuf {
    xdg_runtime_dir().join("nc-bar.lock")
}

pub fn ui_socket_path() -> PathBuf {
    if let Some(p) = env::var_os("NC_UI_SOCKET").filter(|v| !v.is_empty()) {
        return PathBuf::from(p);
    }
    xdg_runtime_dir().join("nc-ui.sock")
}

pub fn ui_popup_marker_path() -> PathBuf {
    let sp = ui_socket_path();
    sp.parent().unwrap_or_else(|| Path::new("/tmp")).join("nc-ui-popup.open")
}

/// Atomically write `bytes` via sibling temp file + `rename(2)`.
pub fn atomic_write_bytes(path: &Path, bytes: &[u8], mode: Option<u32>) -> io::Result<()> {
    let parent = path.parent().filter(|p| !p.as_os_str().is_empty()).unwrap_or_else(|| Path::new("."));
    fs::create_dir_all(parent)?;
    let pid = std::process::id();
    let seq = TMP_SEQ.fetch_add(1, Ordering::Relaxed);
    let fname = path.file_name().and_then(|s| s.to_str()).unwrap_or("file");
    let tmp = parent.join(format!(".{fname}.tmp.{pid}.{seq}"));

    let mut opts = OpenOptions::new();
    opts.write(true).create_new(true);
    if let Some(m) = mode {
        opts.mode(m);
    }
    let res = (|| -> io::Result<()> {
        let mut f = opts.open(&tmp)?;
        f.write_all(bytes)?;
        f.flush()?;
        drop(f);
        fs::rename(&tmp, path)?;
        Ok(())
    })();
    if res.is_err() {
        let _ = fs::remove_file(&tmp);
    }
    res
}

pub fn atomic_write_text(path: &Path, text: &str, mode: Option<u32>) -> io::Result<()> {
    atomic_write_bytes(path, text.as_bytes(), mode)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn atomic_write_roundtrip() {
        let base = xdg_cache_home().join("ncui-tmp");
        let _ = fs::create_dir_all(&base);
        let p = base.join(format!("test_atomic_{}.txt", std::process::id()));
        atomic_write_text(&p, "hello ncui", Some(0o600)).unwrap();
        assert_eq!(fs::read_to_string(&p).unwrap(), "hello ncui");
        let _ = fs::remove_file(&p);
    }
}
