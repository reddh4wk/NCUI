#!/usr/bin/env python3
"""Niri Wayland compositor IPC backend (Unix socket EventStream + requests)."""

import json
import os
import socket
import time

from core.compositors.base import CompositorBackend, WindowInfo, WorkspaceInfo


def _sock_readline(sock: socket.socket) -> str:
    buf = bytearray()
    while True:
        chunk = sock.recv(1)
        if not chunk:
            break
        if chunk == b"\n":
            break
        buf.extend(chunk)
    return buf.decode("utf-8", errors="replace")


class NiriBackend(CompositorBackend):
    """Native Unix socket Niri IPC client (translated from Waybar niri backend)."""

    name = "niri"

    def __init__(self, socket_path: str | None = None) -> None:
        super().__init__()
        self._socket_path = str(socket_path or os.environ.get("NIRI_SOCKET") or "").strip()
        self._workspaces: list[dict] = []
        self._windows: list[dict] = []
        self._focused_output: str = ""
        self._stream_sock: socket.socket | None = None
        self._seed_initial_state()

    def _resolve_socket_path(self) -> str:
        if not self._socket_path:
            self._socket_path = str(os.environ.get("NIRI_SOCKET") or "").strip()
        return self._socket_path

    def _connect(self, timeout: float = 2.0) -> socket.socket:
        spath = self._resolve_socket_path()
        if not spath:
            raise OSError("NIRI_SOCKET is not set")
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        sock.connect(spath)
        return sock

    def _request(self, payload: object, timeout: float = 2.0) -> dict | list | None:
        line_s = json.dumps(payload, separators=(",", ":")) + "\n"
        with self._connect(timeout=timeout) as sock:
            sock.sendall(line_s.encode("utf-8"))
            resp = _sock_readline(sock)
        if not resp:
            return None
        parsed = json.loads(resp)
        if isinstance(parsed, dict) and "Ok" in parsed:
            return parsed["Ok"]
        return parsed

    def _seed_initial_state(self) -> None:
        if not self._resolve_socket_path():
            return
        try:
            ws_resp = self._request("Workspaces", timeout=1.0)
            if isinstance(ws_resp, dict) and isinstance(ws_resp.get("Workspaces"), list):
                with self._lock:
                    self._workspaces = sorted(
                        ws_resp["Workspaces"],
                        key=lambda w: (str(w.get("output") or ""), int(w.get("idx", 0) or 0)),
                    )
            win_resp = self._request("Windows", timeout=1.0)
            if isinstance(win_resp, dict) and isinstance(win_resp.get("Windows"), list):
                with self._lock:
                    self._windows = list(win_resp["Windows"])
            out_resp = self._request("FocusedOutput", timeout=1.0)
            if isinstance(out_resp, dict):
                fo = out_resp.get("FocusedOutput") or {}
                if isinstance(fo, dict) and fo.get("name"):
                    with self._lock:
                        self._focused_output = str(fo["name"])
        except Exception:
            pass

    def parse_event_line(self, line: str) -> str | None:
        """Apply one Niri JSON EventStream line to internal state and return changed category."""
        ev = json.loads(line)
        if not isinstance(ev, dict) or len(ev) != 1:
            return None
        ev_name, payload = next(iter(ev.items()))
        if not isinstance(payload, dict):
            return None

        with self._lock:
            if ev_name == "WorkspacesChanged":
                vals = list(payload.get("workspaces") or [])
                self._workspaces = sorted(
                    vals,
                    key=lambda w: (str(w.get("output") or ""), int(w.get("idx", 0) or 0)),
                )
                return "workspaces"

            if ev_name == "WorkspaceActivated":
                ws_id = payload.get("id")
                is_foc = bool(payload.get("focused", False))
                target_out = None
                for ws in self._workspaces:
                    if ws.get("id") == ws_id:
                        target_out = ws.get("output")
                        break
                if target_out is not None:
                    for ws in self._workspaces:
                        got = (ws.get("id") == ws_id)
                        if ws.get("output") == target_out:
                            ws["is_active"] = got
                        if is_foc:
                            ws["is_focused"] = got
                            if got:
                                self._focused_output = str(target_out or "")
                return "workspaces"

            if ev_name == "WorkspaceActiveWindowChanged":
                ws_id = payload.get("workspace_id")
                aw_id = payload.get("active_window_id")
                for ws in self._workspaces:
                    if ws.get("id") == ws_id:
                        ws["active_window_id"] = aw_id
                        break
                return "window"

            if ev_name == "WorkspaceUrgencyChanged":
                ws_id = payload.get("id")
                urg = bool(payload.get("urgent", False))
                for ws in self._workspaces:
                    if ws.get("id") == ws_id:
                        ws["is_urgent"] = urg
                        break
                return "workspaces"

            if ev_name == "WindowsChanged":
                self._windows = list(payload.get("windows") or [])
                return "window"

            if ev_name == "WindowOpenedOrChanged":
                win = payload.get("window")
                if not isinstance(win, dict):
                    return None
                wid = win.get("id")
                replaced = False
                for idx, old in enumerate(self._windows):
                    if old.get("id") == wid:
                        self._windows[idx] = win
                        replaced = True
                        break
                if not replaced:
                    self._windows.append(win)
                if win.get("is_focused"):
                    for w in self._windows:
                        w["is_focused"] = (w.get("id") == wid)
                return "window"

            if ev_name == "WindowClosed":
                wid = payload.get("id")
                self._windows = [w for w in self._windows if w.get("id") != wid]
                return "window"

            if ev_name == "WindowFocusChanged":
                wid = payload.get("id")
                for w in self._windows:
                    w["is_focused"] = (wid is not None and w.get("id") == wid)
                return "window"

            if ev_name == "OutputsChanged":
                return "outputs"

        return None

    def _run_stream_loop(self) -> None:
        while self._running:
            try:
                sock = self._connect(timeout=5.0)
                with self._lock:
                    self._stream_sock = sock
                sock.sendall(b'"EventStream"\n')
                ack = _sock_readline(sock).strip()
                if '"Ok"' not in ack:
                    sock.close()
                    time.sleep(2.0)
                    continue
                sock.settimeout(None)
                f = sock.makefile("r", encoding="utf-8", errors="replace")
                for raw in f:
                    if not self._running:
                        break
                    s = raw.strip()
                    if not s:
                        continue
                    try:
                        cat = self.parse_event_line(s)
                        if cat:
                            self._emit(cat)
                    except Exception:
                        pass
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
        try:
            resp = self._request("Outputs", timeout=1.0)
        except Exception:
            return []
        raw = resp.get("Outputs") if isinstance(resp, dict) else {}
        if not isinstance(raw, dict):
            return []
        out: list[dict] = []
        for name, info in raw.items():
            if not isinstance(info, dict):
                continue
            log = info.get("logical")
            if not isinstance(log, dict):
                continue
            out.append({
                "name": str(name),
                "model": str(info.get("model") or ""),
                "x": int(log.get("x", 0) or 0),
                "y": int(log.get("y", 0) or 0),
                "width": int(log.get("width", 0) or 0),
                "height": int(log.get("height", 0) or 0),
            })
        return out

    def get_workspaces(self, output: str | None = None) -> list[WorkspaceInfo]:
        with self._lock:
            if not self._workspaces:
                self._seed_initial_state()
            win_counts: dict[str, int] = {}
            for w in self._windows:
                ws_id = str(w.get("workspace_id") or "")
                if ws_id:
                    win_counts[ws_id] = win_counts.get(ws_id, 0) + 1
            known_outs = {str(ws.get("output") or "") for ws in self._workspaces if ws.get("output")}
            use_filter = bool(output and (output in known_outs))
            out = []
            for ws in self._workspaces:
                ws_out = str(ws.get("output") or "")
                if use_filter and ws_out != output:
                    continue
                ws_id = str(ws.get("id") or "")
                idx = int(ws.get("idx", 0) or 0)
                name = str(ws.get("name") or "").strip() or str(idx)
                out.append(WorkspaceInfo(
                    id=ws_id,
                    idx=idx,
                    name=name,
                    output=ws_out,
                    active=bool(ws.get("is_active", False)),
                    focused=bool(ws.get("is_focused", False)),
                    urgent=bool(ws.get("is_urgent", False)),
                    windows=win_counts.get(ws_id, 0),
                ))
            return out

    def get_active_window(self, output: str | None = None) -> WindowInfo | None:
        with self._lock:
            if not self._windows:
                self._seed_initial_state()
            ws_by_id = {str(ws.get("id") or ""): ws for ws in self._workspaces}
            chosen = None
            if output:
                for ws in self._workspaces:
                    if str(ws.get("output") or "") == output and ws.get("is_active"):
                        aw_id = ws.get("active_window_id")
                        if aw_id is not None:
                            chosen = next((w for w in self._windows if w.get("id") == aw_id), None)
                        break
            if chosen is None:
                chosen = next((w for w in self._windows if w.get("is_focused")), None)
            if chosen is None:
                return None
            ws_id = str(chosen.get("workspace_id") or "")
            win_out = str(ws_by_id.get(ws_id, {}).get("output") or output or "")
            return WindowInfo(
                id=str(chosen.get("id") or ""),
                title=str(chosen.get("title") or ""),
                app_id=str(chosen.get("app_id") or ""),
                output=win_out,
                workspace_id=ws_id,
            )

    def get_focused_output(self) -> str:
        with self._lock:
            if not self._focused_output:
                self._seed_initial_state()
            if self._focused_output:
                return self._focused_output
            for ws in self._workspaces:
                if ws.get("is_focused") and ws.get("output"):
                    return str(ws["output"])
        return ""

    def focus_workspace(self, ws_ref: WorkspaceInfo | str | int) -> bool:
        try:
            if isinstance(ws_ref, WorkspaceInfo):
                ref = {"Id": int(ws_ref.id)} if str(ws_ref.id or "").strip().isdigit() else {"Index": int(ws_ref.idx)}
                req = {"Action": {"FocusWorkspace": {"reference": ref}}}
            elif isinstance(ws_ref, int) or (isinstance(ws_ref, str) and ws_ref.isdigit()):
                req = {"Action": {"FocusWorkspace": {"reference": {"Index": int(ws_ref)}}}}
            else:
                req = {"Action": {"FocusWorkspace": {"reference": {"Name": str(ws_ref)}}}}
            res = self._request(req, timeout=1.5)
            return res is not None
        except Exception:
            return False

    def focus_window(self, win_id: str | int) -> bool:
        try:
            res = self._request({"Action": {"FocusWindow": {"id": int(win_id)}}}, timeout=1.5)
            return res is not None
        except Exception:
            return False
