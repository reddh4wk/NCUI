#!/usr/bin/env python3
"""Unix domain socket IPC server and client for `nc-bar` keyboard focus & reload."""

import json
import os
import socket

import gi

gi.require_version("GLib", "2.0")
from gi.repository import GLib


def get_bar_socket_path() -> str:
    runtime = os.environ.get("NC_BAR_SOCKET") or ""
    if runtime:
        return runtime
    xdg = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    return os.path.join(xdg, "nc-bar.sock")


def is_bar_running(sock_path: str | None = None) -> bool:
    resp = send_bar_ipc({"cmd": "status"}, sock_path=sock_path, timeout=0.25)
    return bool(resp and resp.get("ok"))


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


class BarIpcServer:
    """Non-blocking Unix socket listener attached directly to the GLib main loop."""

    def __init__(self, handler, sock_path: str | None = None) -> None:
        self._handler = handler
        self._sock_path = sock_path or get_bar_socket_path()
        self._srv: socket.socket | None = None
        self._watch_id: int | None = None

    @property
    def socket_path(self) -> str:
        return self._sock_path

    def start(self) -> None:
        os.makedirs(os.path.dirname(self._sock_path), exist_ok=True)
        try:
            if os.path.exists(self._sock_path):
                os.unlink(self._sock_path)
        except Exception:
            pass
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.setblocking(False)
        srv.bind(self._sock_path)
        os.chmod(self._sock_path, 0o600)
        srv.listen(16)
        self._srv = srv
        self._watch_id = GLib.io_add_watch(srv.fileno(), GLib.IO_IN, self._on_accept)

    def _on_accept(self, _fd, _cond) -> bool:
        if self._srv is None:
            return False
        while True:
            try:
                conn, _addr = self._srv.accept()
            except BlockingIOError:
                break
            except Exception:
                break
            try:
                conn.settimeout(0.25)
                buf = bytearray()
                while len(buf) < 16384:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    buf.extend(chunk)
                    if b"\n" in chunk:
                        break
                req_s = buf.decode("utf-8", errors="replace").strip()
                req = json.loads(req_s.splitlines()[0]) if req_s else {}
                resp = self._handler(req if isinstance(req, dict) else {})
                conn.sendall((json.dumps(resp or {"ok": True}) + "\n").encode("utf-8"))
            except Exception as exc:
                try:
                    conn.sendall((json.dumps({"ok": False, "error": str(exc)}) + "\n").encode("utf-8"))
                except Exception:
                    pass
            finally:
                try:
                    conn.close()
                except Exception:
                    pass
        return True

    def stop(self) -> None:
        if self._watch_id is not None:
            try:
                GLib.source_remove(self._watch_id)
            except Exception:
                pass
            self._watch_id = None
        if self._srv is not None:
            try:
                self._srv.close()
            except Exception:
                pass
            self._srv = None
        try:
            if os.path.exists(self._sock_path):
                os.unlink(self._sock_path)
        except Exception:
            pass
