#!/usr/bin/env python3
"""Hyprland Wayland compositor IPC backend (.socket.sock + .socket2.sock)."""

import json
import os
import socket
import time

from core.compositors.base import CompositorBackend, WindowInfo, WorkspaceInfo


def parse_hyprland_socket2_line(line: str) -> tuple[str, str]:
    """Split a Hyprland `.socket2.sock` `event>>payload` line into `(event, payload)`."""
    s = str(line or "").rstrip("\r\n")
    if ">>" not in s:
        return s, ""
    ev, payload = s.split(">>", 1)
    return ev.strip(), payload


def _hypr_socket_dir() -> str:
    his = str(os.environ.get("HYPRLAND_INSTANCE_SIGNATURE") or "").strip()
    if not his:
        return ""
    xdg = str(os.environ.get("XDG_RUNTIME_DIR") or "").strip()
    if xdg and os.path.isdir(os.path.join(xdg, "hypr", his)):
        return os.path.join(xdg, "hypr", his)
    return os.path.join("/tmp", "hypr", his)


class HyprlandBackend(CompositorBackend):
    """Native Unix socket client for Hyprland IPC (socket1 queries + socket2 stream)."""

    name = "hyprland"

    def __init__(self, socket_dir: str | None = None) -> None:
        super().__init__()
        self._socket_dir = str(socket_dir or "").strip()
        self._stream_sock: socket.socket | None = None

    def _dir(self) -> str:
        return self._socket_dir or _hypr_socket_dir()

    def _query_raw(self, cmd: str, timeout: float = 1.5) -> str:
        sdir = self._dir()
        if not sdir:
            return ""
        spath = os.path.join(sdir, ".socket.sock")
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(timeout)
            sock.connect(spath)
            sock.sendall(cmd.encode("utf-8"))
            chunks = []
            while True:
                data = sock.recv(65536)
                if not data:
                    break
                chunks.append(data)
        return b"".join(chunks).decode("utf-8", errors="replace")

    def _query_json(self, endpoint: str):
        raw = self._query_raw(f"j/{endpoint}")
        if not raw:
            return None
        try:
            return json.loads(raw)
        except Exception:
            return None

    @staticmethod
    def categorize_event(ev_name: str) -> str | None:
        if ev_name in (
            "workspace", "workspacev2", "createworkspace", "createworkspacev2",
            "destroyworkspace", "destroyworkspacev2", "moveworkspace", "renameworkspace",
            "urgent", "focusedmon", "focusedmonv2",
        ):
            return "workspaces"
        if ev_name in ("activewindow", "activewindowv2", "openwindow", "closewindow", "windowtitlev2"):
            return "window"
        if ev_name in ("monitoradded", "monitorremoved", "monitoraddedv2"):
            return "outputs"
        return None

    def _run_stream_loop(self) -> None:
        while self._running:
            sdir = self._dir()
            if not sdir:
                time.sleep(2.0)
                continue
            sock2 = os.path.join(sdir, ".socket2.sock")
            try:
                sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                sock.settimeout(5.0)
                sock.connect(sock2)
                sock.settimeout(None)
                with self._lock:
                    self._stream_sock = sock
                f = sock.makefile("r", encoding="utf-8", errors="replace")
                for raw in f:
                    if not self._running:
                        break
                    ev, _payload = parse_hyprland_socket2_line(raw)
                    cat = self.categorize_event(ev)
                    if cat:
                        self._emit(cat)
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
        mons = self._query_json("monitors") or []
        out: list[dict] = []
        for m in mons:
            if not isinstance(m, dict):
                continue
            out.append({
                "name": str(m.get("name") or ""),
                "model": str(m.get("model") or ""),
                "x": int(m.get("x", 0) or 0),
                "y": int(m.get("y", 0) or 0),
                "width": int(m.get("width", 0) or 0),
                "height": int(m.get("height", 0) or 0),
            })
        return out

    def get_workspaces(self, output: str | None = None) -> list[WorkspaceInfo]:
        ws_list = self._query_json("workspaces") or []
        mons = self._query_json("monitors") or []
        active_by_mon = {}
        focused_ws_id = None
        for m in mons:
            if isinstance(m, dict):
                aw = (m.get("activeWorkspace") or {}).get("id")
                if aw is not None:
                    active_by_mon[str(m.get("name") or "")] = aw
                if m.get("focused") and aw is not None:
                    focused_ws_id = aw
        out = []
        for ws in sorted(ws_list, key=lambda w: int(w.get("id", 0) or 0)):
            ws_out = str(ws.get("monitor") or "")
            if output and ws_out != output:
                continue
            wid = ws.get("id")
            if wid is None or int(wid) < 0:
                continue
            out.append(WorkspaceInfo(
                id=str(wid),
                idx=int(wid),
                name=str(ws.get("name") or wid),
                output=ws_out,
                active=(active_by_mon.get(ws_out) == wid),
                focused=(focused_ws_id == wid),
                urgent=False,
                windows=int(ws.get("windows", 0) or 0),
            ))
        return out

    def get_active_window(self, output: str | None = None) -> WindowInfo | None:
        aw = self._query_json("activewindow")
        if not isinstance(aw, dict) or not aw.get("address"):
            return None
        return WindowInfo(
            id=str(aw.get("address") or ""),
            title=str(aw.get("title") or ""),
            app_id=str(aw.get("class") or aw.get("initialClass") or ""),
            output=str(output or ""),
            workspace_id=str((aw.get("workspace") or {}).get("id") or ""),
        )

    def get_focused_output(self) -> str:
        mons = self._query_json("monitors") or []
        for m in mons:
            if isinstance(m, dict) and m.get("focused"):
                return str(m.get("name") or "")
        return ""

    def focus_workspace(self, ws_ref: WorkspaceInfo | str | int) -> bool:
        target = ws_ref.idx if isinstance(ws_ref, WorkspaceInfo) else str(ws_ref)
        return "ok" in self._query_raw(f"dispatch workspace {target}").lower()

    def focus_window(self, win_id: str | int) -> bool:
        return "ok" in self._query_raw(f"dispatch focuswindow address:{win_id}").lower()
