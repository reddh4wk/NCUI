//! Newline-delimited JSON Unix stream socket IPC client helpers.

use std::io::{self, BufRead, BufReader, Write};
use std::os::unix::net::UnixStream;
use std::path::Path;
use std::time::Duration;

pub fn send_unix_json(
    sock_path: &Path,
    payload: &serde_json::Value,
    timeout: Duration,
) -> io::Result<serde_json::Value> {
    let mut stream = UnixStream::connect(sock_path)?;
    let _ = stream.set_read_timeout(Some(timeout));
    let _ = stream.set_write_timeout(Some(timeout));
    let mut line = serde_json::to_string(payload)
        .map_err(|e| io::Error::new(io::ErrorKind::InvalidInput, e))?;
    line.push('\n');
    stream.write_all(line.as_bytes())?;
    stream.flush()?;

    let mut reader = BufReader::new(stream);
    let mut resp = String::new();
    let n = reader.read_line(&mut resp)?;
    if n == 0 {
        return Err(io::Error::new(io::ErrorKind::UnexpectedEof, "empty IPC reply"));
    }
    serde_json::from_str(resp.trim())
        .map_err(|e| io::Error::new(io::ErrorKind::InvalidData, e))
}

pub fn niri_request(req: &str, timeout: Duration) -> io::Result<serde_json::Value> {
    let sock = std::env::var_os("NIRI_SOCKET")
        .filter(|v| !v.is_empty())
        .ok_or_else(|| io::Error::new(io::ErrorKind::NotFound, "NIRI_SOCKET unset"))?;
    let mut stream = UnixStream::connect(sock)?;
    let _ = stream.set_read_timeout(Some(timeout));
    let _ = stream.set_write_timeout(Some(timeout));
    stream.write_all(req.as_bytes())?;
    if !req.ends_with('\n') {
        stream.write_all(b"\n")?;
    }
    stream.flush()?;
    let mut reader = BufReader::new(stream);
    let mut line = String::new();
    reader.read_line(&mut line)?;
    serde_json::from_str(line.trim())
        .map_err(|e| io::Error::new(io::ErrorKind::InvalidData, e))
}
