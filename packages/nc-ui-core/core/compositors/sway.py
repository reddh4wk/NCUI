#!/usr/bin/env python3
"""Sway & i3 binary i3-ipc backend (translated from Waybar sway/ipc/client.cpp)."""

import json
import os
import socket
import struct
import time

from core.compositors.base import CompositorBackend, WindowInfo, WorkspaceInfo

IPC_MAGIC = b"i3-ipc"
_HEADER_STRUCT = struct.Struct("<6sII")

IPC_COMMAND = 0
IPC_GET_WORKSPACES = 1
IPC_SUBSCRIBE = 2
IPC_GET_OUTPUTS = 3
IPC_GET_TREE = 4

IPC_EVENT_WORKSPACE = (1 << 31) | 0
IPC_EVENT_OUTPUT = (1 << 31) | 1
IPC_EVENT_WINDOW = (1 << 31) | 3


def encode_i3_ipc(msg_type: int, payload: str | bytes = b"") -> bytes:
    """Encode an `i3-ipc` binary message (`magic + uint32 len + uint32 type + payload`)."""
    raw = payload.encode("utf-8") if isinstance(payload, str) else bytes(payload)
    return _HEADER_STRUCT.pack(IPC_MAGIC, len(raw), int(msg_type) & 0xFFFFFFFF) + raw


def decode_i3_ipc_header(header_bytes: bytes) -> tuple[int, int]:
    """Decode a 14-byte `i3-ipc` header into `(payload_len, msg_type)`."""
    if len(header_bytes) != _HEADER_STRUCT.size:
        raise ValueError("Invalid i3-ipc header size")
    magic, length, msg_type = _HEADER_STRUCT.unpack(header_bytes)
    if magic != IPC_MAGIC:
        raise ValueError("Invalid i3-ipc magic")
    return length, msg_type


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise EOFError("i3-ipc socket closed")
        buf.extend(chunk)
    return bytes(buf)


def recv_i3_ipc(sock: socket.socket) -> tuple[int, bytes]:
    hdr = _recv_exact(sock, _HEADER_STRUCT.size)
    length, msg_type = decode_i3_ipc_header(hdr)
    payload = _recv_exact(sock, length) if length > 0 else b""
    return msg_type, payload


def _find_focused_tree_node(node: dict) -> dict | None:
    if not isinstance(node, dict):
        return None
    if node.get("focused") and node.get("type") in ("con", "floating_con"):
        return node
    for key in ("nodes", "floating_nodes"):
        for ch in node.get(key) or ():
            found = _find_focused_tree_node(ch)
            if found is not None:
                return found
    return None


class SwayBackend(CompositorBackend):
    """Native binary i3-ipc backend supporting both Sway and i3."""

    def __init__(self, kind: str = "sway", socket_path: str | None = None) -> None:
        super().__init__()
        self.name = kind
        self._socket_path = str(socket_path or os.environ.get("SWAYSOCK") or os.environ.get("I3SOCK") or "").strip()
        self._stream_sock: socket.socket | None = None

    def _sock_path(self) -> str:
        if not self._socket_path:
            self._socket_path = str(os.environ.get("SWAYSOCK") or os.environ.get("I3SOCK") or "").strip()
        return self._socket_path

    def _ipc_request(self, msg_type: int, payload: str = "", timeout: float = 1.5):
        spath = self._sock_path()
        if not spath:
            return None
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(timeout)
            sock.connect(spath)
            sock.sendall(encode_i3_ipc(msg_type, payload))
            _rt, raw = recv_i3_ipc(sock)
        if not raw:
            return None
        return json.loads(raw.decode("utf-8", errors="replace"))

    def _run_stream_loop(self) -> None:
        while self._running:
            spath = self._sock_path()
            if not spath:
                time.sleep(2.0)
                continue
            try:
                sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                sock.settimeout(5.0)
                sock.connect(spath)
                sock.sendall(encode_i3_ipc(IPC_SUBSCRIBE, '["workspace","window","output"]'))
                _rt, ack_raw = recv_i3_ipc(sock)
                ack = json.loads(ack_raw.decode("utf-8", errors="replace"))
                if not isinstance(ack, dict) or not ack.get("success", False):
                    sock.close()
                    time.sleep(2.0)
                    continue
                sock.settimeout(None)
                with self._lock:
                    self._stream_sock = sock
                while self._running:
                    ev_type, _ev_raw = recv_i3_ipc(sock)
                    if ev_type == IPC_EVENT_WORKSPACE:
                        self._emit("workspaces")
                    elif ev_type == IPC_EVENT_WINDOW:
                        self._emit("window")
                    elif ev_type == IPC_EVENT_OUTPUT:
                        self._emit("outputs")
            except Exception:
                pass
            finally:
                with self._lock:
                    if self._stream_sock is not None:
                        try:
                            self._stream_sock.close()
                        except Exception:
                            pass
                        self._stream_sock = None
            if self._running:
                time.sleep(2.0)

    def stop_stream(self) -> None:
        super().stop_stream()
        with self._lock:
            if self._stream_sock is not None:
                try:
                    self._stream_sock.shutdown(socket.SHUT_RDWR)
                except Exception:
                    pass

    def get_outputs(self) -> list[dict]:
        outputs = self._ipc_request(IPC_GET_OUTPUTS) or []
        out: list[dict] = []
        for o in outputs:
            if not isinstance(o, dict) or not o.get("active", True):
                continue
            rect = o.get("rect") if isinstance(o.get("rect"), dict) else {}
            out.append({
                "name": str(o.get("name") or ""),
                "model": str(o.get("model") or ""),
                "x": int(rect.get("x", 0) or 0),
                "y": int(rect.get("y", 0) or 0),
                "width": int(rect.get("width", 0) or 0),
                "height": int(rect.get("height", 0) or 0),
            })
        return out

    def get_workspaces(self, output: str | None = None) -> list[WorkspaceInfo]:
        ws_list = self._ipc_request(IPC_GET_WORKSPACES) or []
        out = []
        for ws in ws_list:
            ws_out = str(ws.get("output") or "")
            if output and ws_out != output:
                continue
            num = ws.get("num")
            idx = int(num) if isinstance(num, int) and num >= 0 else len(out) + 1
            out.append(WorkspaceInfo(
                id=str(ws.get("id") or ws.get("name") or idx),
                idx=idx,
                name=str(ws.get("name") or idx),
                output=ws_out,
                active=bool(ws.get("visible", False)),
                focused=bool(ws.get("focused", False)),
                urgent=bool(ws.get("urgent", False)),
            ))
        return out

    def get_active_window(self, output: str | None = None) -> WindowInfo | None:
        tree = self._ipc_request(IPC_GET_TREE)
        node = _find_focused_tree_node(tree) if isinstance(tree, dict) else None
        if node is None:
            return None
        wprops = node.get("window_properties") or {}
        app_id = str(node.get("app_id") or wprops.get("class") or "")
        return WindowInfo(
            id=str(node.get("id") or ""),
            title=str(node.get("name") or ""),
            app_id=app_id,
            output=str(output or ""),
        )

    def get_focused_output(self) -> str:
        outputs = self._ipc_request(IPC_GET_OUTPUTS) or []
        for o in outputs:
            if isinstance(o, dict) and o.get("focused"):
                return str(o.get("name") or "")
        return ""

    def focus_workspace(self, ws_ref: WorkspaceInfo | str | int) -> bool:
        name = ws_ref.name if isinstance(ws_ref, WorkspaceInfo) else str(ws_ref)
        safe = name.replace('"', '\\"')
        res = self._ipc_request(IPC_COMMAND, f'workspace "{safe}"')
        return isinstance(res, list) and bool(res and res[0].get("success"))

    def focus_window(self, win_id: str | int) -> bool:
        res = self._ipc_request(IPC_COMMAND, f"[con_id={int(win_id)}] focus")
        return isinstance(res, list) and bool(res and res[0].get("success"))
