#!/usr/bin/env python3
"""NC-UI Sway Compatibility Pack (`nc-wm-sway`): native i3-ipc, config sync & full panel support."""

import json
import os
import re
import shutil
import socket
import struct
import subprocess
import time

from core.compositors.base import (
    CompositorBackend,
    WindowInfo,
    WorkspaceInfo,
    default_keyboard_state,
    default_mouse_state,
)

IPC_MAGIC = b"i3-ipc"
_HEADER_STRUCT = struct.Struct("<6sII")

IPC_COMMAND = 0
IPC_GET_WORKSPACES = 1
IPC_SUBSCRIBE = 2
IPC_GET_OUTPUTS = 3
IPC_GET_TREE = 4
IPC_GET_INPUTS = 100  # Sway extension

IPC_EVENT_WORKSPACE = (1 << 31) | 0
IPC_EVENT_OUTPUT = (1 << 31) | 1
IPC_EVENT_WINDOW = (1 << 31) | 3


def encode_i3_ipc(msg_type: int, payload: str | bytes = b"") -> bytes:
    """Encode an `i3-ipc` binary message (`magic + uint32 len + uint32 type + payload`)."""
    raw = payload.encode("utf-8") if isinstance(payload, str) else bytes(payload)
    return _HEADER_STRUCT.pack(IPC_MAGIC, len(raw), int(msg_type) & 0xFFFFFFFF) + raw


def decode_i3_ipc_header(header_bytes: bytes) -> tuple[int, int]:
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


def _walk_tree_windows(node: dict, out_list: list[WindowInfo], cur_output: str = "", cur_ws: str = "") -> None:
    if not isinstance(node, dict):
        return
    ntype = node.get("type")
    if ntype == "output":
        cur_output = str(node.get("name") or cur_output)
    elif ntype == "workspace":
        cur_ws = str(node.get("name") or cur_ws)
    if ntype in ("con", "floating_con") and (node.get("pid") or node.get("app_id") or node.get("window_properties")):
        wprops = node.get("window_properties") or {}
        app_id = str(node.get("app_id") or wprops.get("class") or "")
        rect = node.get("rect") if isinstance(node.get("rect"), dict) else {}
        out_list.append(WindowInfo(
            id=str(node.get("id") or ""),
            title=str(node.get("name") or ""),
            app_id=app_id,
            output=cur_output,
            workspace_id=cur_ws,
            x=int(rect.get("x", 0) or 0),
            y=int(rect.get("y", 0) or 0),
            width=int(rect.get("width", 0) or 0),
            height=int(rect.get("height", 0) or 0),
        ))
    for key in ("nodes", "floating_nodes"):
        for ch in node.get(key) or ():
            _walk_tree_windows(ch, out_list, cur_output, cur_ws)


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


def _sway_dir() -> str:
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip() or "~/.config"
    return os.path.join(os.path.expanduser(xdg), "sway")


def _read_text(path: str) -> str:
    if not os.path.isfile(path):
        return ""
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            return f.read()
    except OSError:
        return ""


def _write_text(path: str, content: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(content)
    os.replace(tmp, path)


def _upsert_managed_line(path: str, tag: str, line: str | None) -> None:
    """Replace or remove a `# ncui:<tag>` managed directive in `ncui.conf` (Sway forbids inline `#`)."""
    marker = f"# ncui:{tag}"
    lines = _read_text(path).splitlines()
    kept: list[str] = []
    skip_next = False
    for ln in lines:
        if skip_next:
            skip_next = False
            continue
        if ln.strip() == marker:
            skip_next = True
            continue
        if marker in ln:
            continue
        kept.append(ln)
    if line is not None:
        kept.append(marker)
        kept.append(line)
    _write_text(path, "\n".join(kept).rstrip() + "\n")


class SwayBackend(CompositorBackend):
    """Full Sway Wayland compatibility backend (`nc-wm-sway`)."""

    name = "sway"
    display_name = "Sway"
    capabilities = frozenset({
        "outputs",
        "dpms",
        "mouse",
        "keyboard",
        "shortcuts",
        "autostart",
        "floating",
        "cursor",
        "theme",
        "capture_window",
        "validate",
        "workspaces",
        "windows",
        "setup",
    })

    def __init__(self, kind: str = "sway", socket_path: str | None = None) -> None:
        super().__init__()
        self.name = kind
        self._socket_path = str(socket_path or os.environ.get("SWAYSOCK") or "").strip()
        self._stream_sock: socket.socket | None = None

    def config_path(self) -> str:
        return os.path.join(_sway_dir(), "ncui.conf")

    def _main_config_path(self) -> str:
        return os.path.join(_sway_dir(), "config")

    def _theme_config_path(self) -> str:
        return os.path.join(_sway_dir(), "ncui-theme.conf")

    def _ensure_include_linked(self) -> None:
        main_cfg = self._main_config_path()
        ncui_cfg = self.config_path()
        if not os.path.isfile(ncui_cfg):
            _write_text(ncui_cfg, "# Managed by NC-UI (nc-wm-sway)\n")
        txt = _read_text(main_cfg)
        if "ncui.conf" not in txt:
            new_txt = (txt.rstrip() + "\n\n# NC-UI integration\ninclude ncui.conf\n").lstrip("\n")
            _write_text(main_cfg, new_txt)

    def _sock_path(self) -> str:
        if not self._socket_path:
            self._socket_path = str(os.environ.get("SWAYSOCK") or "").strip()
        return self._socket_path

    def _ipc_request(self, msg_type: int, payload: str = "", timeout: float = 1.5):
        spath = self._sock_path()
        if not spath:
            return None
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
                sock.settimeout(timeout)
                sock.connect(spath)
                sock.sendall(encode_i3_ipc(msg_type, payload))
                _rt, raw = recv_i3_ipc(sock)
            if not raw:
                return None
            return json.loads(raw.decode("utf-8", errors="replace"))
        except Exception:
            return None

    def _sway_cmd(self, cmd: str) -> tuple[bool, str]:
        res = self._ipc_request(IPC_COMMAND, cmd)
        if isinstance(res, list) and res:
            ok = all(bool(item.get("success")) for item in res if isinstance(item, dict))
            err = "; ".join(str(item.get("error") or "") for item in res if isinstance(item, dict) and not item.get("success"))
            return ok, err or "OK"
        return False, "Sway IPC unavailable"

    def validate_config(self) -> tuple[bool, str]:
        if not shutil.which("sway"):
            return False, "sway binary not found"
        r = subprocess.run(["sway", "-C"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=3.0, check=False)
        if r.returncode == 0:
            return True, "Sway config valid"
        return False, (r.stderr or r.stdout or "sway -C failed").strip()

    def reload_config(self) -> tuple[bool, str]:
        return self._sway_cmd("reload")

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

    # ── Outputs ───────────────────────────────────────────────────────────────

    def get_outputs_rich(self) -> dict[str, dict]:
        outputs = self._ipc_request(IPC_GET_OUTPUTS)
        if not isinstance(outputs, list) or not outputs:
            return super().get_outputs_rich()
        out: dict[str, dict] = {}
        for o in outputs:
            if not isinstance(o, dict):
                continue
            name = str(o.get("name") or "").strip()
            if not name:
                continue
            active = bool(o.get("active", True)) and bool(o.get("dpms", True))
            rect = o.get("rect") if isinstance(o.get("rect"), dict) else {}
            cur_mode = o.get("current_mode") if isinstance(o.get("current_mode"), dict) else {}
            modes_out: list[dict] = []
            cur_idx = 0
            for m in o.get("modes") or []:
                if not isinstance(m, dict):
                    continue
                mw, mh = int(m.get("width") or 0), int(m.get("height") or 0)
                hz = int(m.get("refresh") or 60000)
                if mw > 0 and mh > 0:
                    if mw == cur_mode.get("width") and mh == cur_mode.get("height") and hz == cur_mode.get("refresh"):
                        cur_idx = len(modes_out)
                    modes_out.append({"width": mw, "height": mh, "refresh_rate": hz})
            if not modes_out and cur_mode:
                modes_out.append({
                    "width": int(cur_mode.get("width") or 1920),
                    "height": int(cur_mode.get("height") or 1080),
                    "refresh_rate": int(cur_mode.get("refresh") or 60000),
                })
            out[name] = {
                "name": name,
                "make": str(o.get("make") or ""),
                "model": str(o.get("model") or name),
                "modes": modes_out or [{"width": 1920, "height": 1080, "refresh_rate": 60000}],
                "current_mode": cur_idx if modes_out else 0,
                "logical": None if not active else {
                    "x": int(rect.get("x", 0) or 0),
                    "y": int(rect.get("y", 0) or 0),
                    "width": int(rect.get("width", 1920) or 1920),
                    "height": int(rect.get("height", 1080) or 1080),
                    "scale": float(o.get("scale") or 1.0),
                    "transform": str(o.get("transform") or "normal").lower(),
                },
            }
        return out

    def set_output_config(
        self,
        out_name: str,
        *,
        mode: str | None = None,
        scale: float | None = None,
        pos: tuple[int, int] | str | None = None,
        transform: str | None = None,
        enabled: bool | None = None,
        primary: bool | None = None,
    ) -> tuple[bool, str]:
        self._ensure_include_linked()
        parts: list[str] = []
        if enabled is False:
            parts.append("disable")
        else:
            if enabled is True:
                parts.append("enable")
            if mode:
                spec = str(mode)
                if "@" in spec and not spec.lower().endswith("hz"):
                    spec += "Hz"
                parts.append(f"mode {spec}")
            if scale is not None:
                parts.append(f"scale {float(scale):g}")
            if isinstance(pos, tuple) and len(pos) == 2:
                parts.append(f"pos {int(pos[0])} {int(pos[1])}")
            if transform:
                parts.append(f"transform {transform}")
        if not parts:
            return True, f"{out_name}: unchanged"
        cmd_str = f'output "{out_name}" ' + " ".join(parts)
        ok, err = self._sway_cmd(cmd_str)
        if ok:
            # Persist individual output directives
            for idx, p in enumerate(parts):
                key = p.split()[0]
                _upsert_managed_line(self.config_path(), f"out:{out_name}:{key}", f'output "{out_name}" {p}')
            return True, f"{out_name}: applied"
        return False, err

    def dpms_commands(self) -> tuple[str, str]:
        return ('swaymsg "output * power off"', 'swaymsg "output * power on"')

    # ── Workspaces & Windows ──────────────────────────────────────────────────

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

    def list_windows(self) -> list[WindowInfo]:
        tree = self._ipc_request(IPC_GET_TREE)
        wins: list[WindowInfo] = []
        if isinstance(tree, dict):
            _walk_tree_windows(tree, wins)
        return wins

    def get_active_window(self, output: str | None = None) -> WindowInfo | None:
        tree = self._ipc_request(IPC_GET_TREE)
        node = _find_focused_tree_node(tree) if isinstance(tree, dict) else None
        if node is None:
            return None
        wprops = node.get("window_properties") or {}
        app_id = str(node.get("app_id") or wprops.get("class") or "")
        rect = node.get("rect") if isinstance(node.get("rect"), dict) else {}
        return WindowInfo(
            id=str(node.get("id") or ""),
            title=str(node.get("name") or ""),
            app_id=app_id,
            output=str(output or ""),
            x=int(rect.get("x", 0) or 0),
            y=int(rect.get("y", 0) or 0),
            width=int(rect.get("width", 0) or 0),
            height=int(rect.get("height", 0) or 0),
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
        ok, _ = self._sway_cmd(f'workspace "{safe}"')
        return ok

    def focus_window(self, win_id: str | int) -> bool:
        ok, _ = self._sway_cmd(f"[con_id={int(win_id)}] focus")
        return ok

    # ── Mouse / Touchpad ──────────────────────────────────────────────────────

    def get_mouse_state(self) -> dict:
        st = default_mouse_state()
        inputs = self._ipc_request(IPC_GET_INPUTS) or []
        for inp in inputs:
            if not isinstance(inp, dict):
                continue
            itype = str(inp.get("type") or "")
            lib = inp.get("libinput") if isinstance(inp.get("libinput"), dict) else {}
            if itype == "pointer" and lib:
                st["left_handed"] = (lib.get("left_handed") == "enabled")
                st["natural_scroll"] = (lib.get("natural_scroll") == "enabled")
                st["middle_emulation"] = (lib.get("middle_emulation") == "enabled")
                if "accel_speed" in lib:
                    st["accel_speed"] = float(lib.get("accel_speed") or 0.0)
                if lib.get("accel_profile") in ("flat", "adaptive"):
                    st["accel_profile"] = str(lib["accel_profile"])
                if "scroll_factor" in inp:
                    st["scroll_factor"] = float(inp.get("scroll_factor") or 1.0)
            elif itype == "touchpad" and lib:
                st["tp_tap"] = (lib.get("tap") == "enabled")
                st["tp_dwt"] = (lib.get("dwt") == "enabled")
                st["tp_natural_scroll"] = (lib.get("natural_scroll") == "enabled")
                st["tp_middle_emulation"] = (lib.get("middle_emulation") == "enabled")
        # Also overlay persisted directives from ncui.conf
        txt = _read_text(self.config_path())
        m = re.search(r"(?m)^\s*focus_follows_mouse\s+(yes|no|always)", txt)
        if m:
            st["focus_follows_mouse"] = (m.group(1) != "no")
        m_sf = re.search(r"(?m)^\s*input\s+type:pointer\s+scroll_factor\s+([0-9.]+)", txt)
        if m_sf:
            st["scroll_factor"] = float(m_sf.group(1))
        return st

    def set_mouse_option(self, key: str, value) -> tuple[bool, str]:
        self._ensure_include_linked()
        sw_bool = "enabled" if bool(value) else "disabled"
        mapping = {
            "left_handed": f"input type:pointer left_handed {sw_bool}",
            "natural_scroll": f"input type:pointer natural_scroll {sw_bool}",
            "middle_emulation": f"input type:pointer middle_emulation {sw_bool}",
            "focus_follows_mouse": f"focus_follows_mouse {'yes' if bool(value) else 'no'}",
            "scroll_factor": f"input type:pointer scroll_factor {float(value):.2f}",
            "accel_speed": f"input type:pointer pointer_accel {float(value):.2f}",
            "accel_profile": f"input type:pointer accel_profile {'flat' if str(value) == 'flat' else 'adaptive'}",
            "tp_tap": f"input type:touchpad tap {sw_bool}",
            "tp_dwt": f"input type:touchpad dwt {sw_bool}",
            "tp_natural_scroll": f"input type:touchpad natural_scroll {sw_bool}",
            "tp_middle_emulation": f"input type:touchpad middle_emulation {sw_bool}",
        }
        cmd = mapping.get(key)
        if not cmd:
            return False, f"Sway: unsupported mouse option '{key}'"
        _upsert_managed_line(self.config_path(), f"mouse:{key}", cmd)
        ok, err = self._sway_cmd(cmd)
        return (True, f"Sway: {key} updated") if ok else (False, err)

    # ── Keyboard & Live Layouts ───────────────────────────────────────────────

    def get_keyboard_state(self) -> dict:
        st = default_keyboard_state()
        inputs = self._ipc_request(IPC_GET_INPUTS) or []
        for inp in inputs:
            if isinstance(inp, dict) and inp.get("type") == "keyboard":
                if inp.get("repeat_delay") is not None:
                    st["repeat_delay"] = int(inp["repeat_delay"])
                if inp.get("repeat_rate") is not None:
                    st["repeat_rate"] = int(inp["repeat_rate"])
                break
        txt = _read_text(self.config_path())
        for k, pat in (
            ("layout", r'input\s+type:keyboard\s+xkb_layout\s+"([^"]*)"'),
            ("variant", r'input\s+type:keyboard\s+xkb_variant\s+"([^"]*)"'),
            ("options", r'input\s+type:keyboard\s+xkb_options\s+"([^"]*)"'),
        ):
            m = re.search(pat, txt)
            if m:
                st[k] = m.group(1)
        m_nl = re.search(r"input\s+type:keyboard\s+xkb_numlock\s+(enabled|disabled)", txt)
        if m_nl:
            st["numlock"] = (m_nl.group(1) == "enabled")
        return st

    def set_keyboard_option(self, key: str, value) -> tuple[bool, str]:
        self._ensure_include_linked()
        if key == "repeat_delay":
            cmd = f"input type:keyboard repeat_delay {int(value)}"
        elif key == "repeat_rate":
            cmd = f"input type:keyboard repeat_rate {int(value)}"
        elif key == "numlock":
            cmd = f"input type:keyboard xkb_numlock {'enabled' if bool(value) else 'disabled'}"
        elif key in ("layout", "variant", "options"):
            safe = str(value or "").replace('"', "")
            cmd = f'input type:keyboard xkb_{key} "{safe}"'
        else:
            return False, f"Sway: unsupported keyboard option '{key}'"
        _upsert_managed_line(self.config_path(), f"kbd:{key}", cmd)
        ok, err = self._sway_cmd(cmd)
        return (True, f"Sway: {key} updated") if ok else (False, err)

    def get_live_keyboard_layouts(self) -> tuple[list[str], int]:
        inputs = self._ipc_request(IPC_GET_INPUTS) or []
        for inp in inputs:
            if isinstance(inp, dict) and inp.get("type") == "keyboard":
                names = [str(n) for n in (inp.get("xkb_layout_names") or [])]
                idx = int(inp.get("xkb_active_layout_index", 0) or 0)
                if names:
                    return names, idx
        return [], 0

    def switch_keyboard_layout(self, idx: int) -> bool:
        ok, _ = self._sway_cmd(f"input type:keyboard xkb_switch_layout {int(idx)}")
        return ok

    def cycle_keyboard_layout(self) -> bool:
        ok, _ = self._sway_cmd("input type:keyboard xkb_switch_layout next")
        return ok

    # ── Shortcuts / Autostart / Floating / Cursor / Theme / Session / Setup ───

    def get_shortcuts(self) -> list[dict]:
        out: list[dict] = []
        for p in (self._main_config_path(), self.config_path()):
            if not os.path.isfile(p):
                continue
            for idx, ln in enumerate(_read_text(p).splitlines(), 1):
                s = ln.strip()
                if not s or s.startswith("#"):
                    continue
                m = re.match(r"^bindsym\s+(?:--[a-z-]+\s+)*(\S+)\s+(.+)$", s)
                if m:
                    act = re.sub(r"\s*#\s*ncui:.*$", "", m.group(2)).strip()
                    out.append({"combo": m.group(1), "action": act, "source": os.path.basename(p), "line": idx})
        return out

    def set_shortcut(self, combo: str, action: str, old_combo: str = "") -> tuple[bool, str]:
        self._ensure_include_linked()
        if old_combo and old_combo != combo:
            _upsert_managed_line(self.config_path(), f"bind:{old_combo}", None)
        _upsert_managed_line(self.config_path(), f"bind:{combo}", f"bindsym {combo} {action}")
        return self.reload_config()

    def delete_shortcut(self, combo: str) -> tuple[bool, str]:
        self._ensure_include_linked()
        _upsert_managed_line(self.config_path(), f"bind:{combo}", None)
        return self.reload_config()

    def get_autostarts(self) -> list[dict]:
        out: list[dict] = []
        for p in (self._main_config_path(), self.config_path()):
            if not os.path.isfile(p):
                continue
            for ln in _read_text(p).splitlines():
                s = ln.strip()
                m_on = re.match(r"^exec(?:_always)?\s+(.+)$", s)
                m_off = re.match(r"^#\s*ncui-disabled:\s*exec(?:_always)?\s+(.+)$", s)
                if m_on:
                    cmd = re.sub(r"\s*#\s*ncui:.*$", "", m_on.group(1)).strip()
                    out.append({"cmd": cmd, "enabled": True, "source": os.path.basename(p)})
                elif m_off:
                    cmd = re.sub(r"\s*#\s*ncui:.*$", "", m_off.group(1)).strip()
                    out.append({"cmd": cmd, "enabled": False, "source": os.path.basename(p)})
        return out

    def add_autostart(self, cmd: str) -> tuple[bool, str]:
        self._ensure_include_linked()
        tag = f"exec:{abs(hash(cmd)) % 1000000}"
        _upsert_managed_line(self.config_path(), tag, f"exec {cmd}")
        return True, f"Sway: added autostart '{cmd}'"

    def toggle_autostart(self, cmd: str, enabled: bool) -> tuple[bool, str]:
        for p in (self.config_path(), self._main_config_path()):
            lines = _read_text(p).splitlines()
            changed = False
            new_lines = []
            for ln in lines:
                s = ln.strip()
                if enabled and re.match(r"^#\s*ncui-disabled:\s*exec(?:_always)?\s+", s) and cmd in s:
                    new_lines.append(re.sub(r"^#\s*ncui-disabled:\s*", "", s))
                    changed = True
                elif (not enabled) and re.match(r"^exec(?:_always)?\s+", s) and cmd in s:
                    new_lines.append(f"# ncui-disabled: {s}")
                    changed = True
                else:
                    new_lines.append(ln)
            if changed:
                _write_text(p, "\n".join(new_lines).rstrip() + "\n")
                return True, f"Sway: autostart {'enabled' if enabled else 'disabled'}"
        return False, "Autostart entry not found"

    def delete_autostart(self, cmd: str) -> tuple[bool, str]:
        for p in (self.config_path(), self._main_config_path()):
            lines = _read_text(p).splitlines()
            kept = [ln for ln in lines if not (cmd in ln and ("exec " in ln or "exec_always " in ln))]
            if len(kept) != len(lines):
                _write_text(p, "\n".join(kept).rstrip() + "\n")
                return True, "Sway: autostart removed"
        return False, "Autostart entry not found"

    def get_floating_rules(self) -> list[str]:
        rules: list[str] = []
        for p in (self._main_config_path(), self.config_path()):
            for m in re.finditer(r'for_window\s+\[app_id="\^?([^"$]+)\$?"\]\s+floating\s+enable', _read_text(p)):
                aid = m.group(1)
                if aid not in rules:
                    rules.append(aid)
        return rules

    def toggle_floating_rule(self, app_id: str, enable: bool | None = None) -> tuple[bool, str]:
        self._ensure_include_linked()
        cur = app_id in self.get_floating_rules()
        want = (not cur) if enable is None else bool(enable)
        safe = app_id.replace('"', "")
        _upsert_managed_line(
            self.config_path(),
            f"float:{safe}",
            f'for_window [app_id="^{safe}$"] floating enable' if want else None,
        )
        if want:
            self._sway_cmd(f'[app_id="^{safe}$"] floating enable')
        return True, f"Sway: floating {'enabled' if want else 'disabled'} for {app_id}"

    def apply_cursor(self, theme: str, size: int) -> tuple[bool, str]:
        self._ensure_include_linked()
        cmd = f'seat seat0 xcursor_theme "{theme}" {int(size)}'
        _upsert_managed_line(self.config_path(), "cursor", cmd)
        self._sway_cmd(cmd)
        return True, f"Sway: cursor {theme} ({size}px)"

    def is_theme_applied(self) -> bool:
        return os.path.isfile(self._theme_config_path()) and "ncui-theme.conf" in _read_text(self.config_path())

    def apply_theme(self, theme_spec: dict) -> tuple[bool, str]:
        self._ensure_include_linked()
        bg = str(theme_spec.get("bg") or "#101218")
        fg = str(theme_spec.get("fg") or "#e6edf3")
        accent = str(theme_spec.get("accent") or "#00f0ff")
        inactive = str(theme_spec.get("inactive") or "#30363d")
        urgent = str(theme_spec.get("urgent") or "#ff3b5c")
        gaps = int(theme_spec.get("gaps", 8) or 8)
        border = int(theme_spec.get("border", 2) or 2)
        body = (
            "# Generated by NC-UI (nc-wm-sway)\n"
            f"gaps inner {gaps}\n"
            f"default_border pixel {border}\n"
            f"client.focused          {accent} {bg} {fg} {accent} {accent}\n"
            f"client.focused_inactive {inactive} {bg} {fg} {inactive} {inactive}\n"
            f"client.unfocused        {inactive} {bg} {fg} {inactive} {inactive}\n"
            f"client.urgent           {urgent} {bg} {fg} {urgent} {urgent}\n"
        )
        _write_text(self._theme_config_path(), body)
        _upsert_managed_line(self.config_path(), "theme", "include ncui-theme.conf")
        return self.reload_config()

    def logout(self) -> bool:
        ok, _ = self._sway_cmd("exit")
        return ok or super().logout()

    def setup_integration(self, bar_bin: str = "nc-bar", force: bool = False, dry_run: bool = False) -> tuple[bool, str]:
        if dry_run:
            return True, f"(dry-run) Would link {self.config_path()} in {self._main_config_path()}"
        self._ensure_include_linked()
        _upsert_managed_line(self.config_path(), "autostart:bar", f"exec {bar_bin}")
        _upsert_managed_line(self.config_path(), "autostart:wallpaper", "exec nc-ctl wallpaper restore")
        return True, f"Linked {self.config_path()} (nc-bar + nc-matrix wallpaper)"
