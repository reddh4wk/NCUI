#!/usr/bin/env python3
"""Pure-stdlib Unix domain socket IPC client for Rust `nc-bar`."""

import json
import os
import socket


def get_bar_socket_path() -> str:
    runtime = os.environ.get("NC_BAR_SOCKET") or ""
    if runtime:
        return runtime
    xdg = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    return os.path.join(xdg, "nc-bar.sock")


def send_bar_ipc(payload: dict, sock_path: str | None = None, timeout: float = 0.6) -> dict | None:
    spath = sock_path or get_bar_socket_path()
    if not os.path.exists(spath):
        return None
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as cs:
            cs.settimeout(timeout)
            cs.connect(spath)
            cs.sendall((json.dumps(payload, separators=(",", ":")) + "\n").encode("utf-8"))
            chunks = []
            while True:
                data = cs.recv(4096)
                if not data:
                    break
                chunks.append(data)
                if b"\n" in data:
                    break
        raw = b"".join(chunks).decode("utf-8", errors="replace").strip()
        if raw:
            parsed = json.loads(raw.splitlines()[0])
            return parsed if isinstance(parsed, dict) else {"ok": True}
        return {"ok": True}
    except Exception:
        return None
