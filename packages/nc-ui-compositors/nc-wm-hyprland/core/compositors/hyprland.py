#!/usr/bin/env python3
"""NC-UI Hyprland Compatibility Pack (`nc-wm-hyprland`): IPC sockets, live keywords & config."""

import json
import os
import re
import shutil
import socket
import subprocess
import time

from core.compositors.base import (
    CompositorBackend,
    WindowInfo,
    WorkspaceInfo,
    default_keyboard_state,
    default_mouse_state,
)


def parse_hyprland_socket2_line(line: str) -> tuple[str, str]:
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


def _hypr_dir() -> str:
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip() or "~/.config"
    return os.path.join(os.path.expanduser(xdg), "hypr")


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


def _upsert_kv(path: str, tag: str, line: str | None) -> None:
    marker = f"# ncui:{tag}"
    lines = _read_text(path).splitlines()
    kept = [ln for ln in lines if marker not in ln]
    if line is not None:
        kept.append(f"{line} {marker}")
    _write_text(path, "\n".join(kept).rstrip() + "\n")


class HyprlandBackend(CompositorBackend):
    """Full Hyprland Wayland compatibility backend (`nc-wm-hyprland`)."""

    name = "hyprland"
    display_name = "Hyprland"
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
        "workspaces",
        "windows",
        "setup",
    })

    def __init__(self, socket_dir: str | None = None) -> None:
        super().__init__()
        self._socket_dir = str(socket_dir or "").strip()
        self._stream_sock: socket.socket | None = None

    def config_path(self) -> str:
        return os.path.join(_hypr_dir(), "ncui.conf")

    def _dir(self) -> str:
        return self._socket_dir or _hypr_socket_dir()

    def _query_raw(self, cmd: str, timeout: float = 1.5) -> str:
        sdir = self._dir()
        if not sdir:
            return ""
        spath = os.path.join(sdir, ".socket.sock")
        try:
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
        except Exception:
            return ""

    def _query_json(self, endpoint: str):
        raw = self._query_raw(f"j/{endpoint}")
        if not raw:
            return None
        try:
            return json.loads(raw)
        except Exception:
            return None

    def _keyword(self, key: str, val: str) -> tuple[bool, str]:
        res = self._query_raw(f"keyword {key} {val}").strip()
        if "ok" in res.lower():
            return True, f"Hyprland: {key} = {val}"
        return False, res or "Hyprland IPC unavailable"

    def reload_config(self) -> tuple[bool, str]:
        res = self._query_raw("reload").strip()
        return ("ok" in res.lower()), (res or "reloaded")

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

    # ── Outputs ───────────────────────────────────────────────────────────────

    def get_outputs_rich(self) -> dict[str, dict]:
        mons = self._query_json("monitors")
        if not isinstance(mons, list) or not mons:
            return super().get_outputs_rich()
        tr_map = {0: "normal", 1: "90", 2: "180", 3: "270", 4: "flipped", 5: "flipped-90", 6: "flipped-180", 7: "flipped-270"}
        out: dict[str, dict] = {}
        for m in mons:
            if not isinstance(m, dict):
                continue
            name = str(m.get("name") or "").strip()
            if not name:
                continue
            cur_w = int(m.get("width") or 1920)
            cur_h = int(m.get("height") or 1080)
            cur_hz = int(round(float(m.get("refreshRate") or 60.0) * 1000))
            modes_out: list[dict] = []
            cur_idx = 0
            for ms in m.get("availableModes") or []:
                mm = re.match(r"(\d+)x(\d+)@([0-9.]+)", str(ms))
                if mm:
                    mw, mh, mhz = int(mm.group(1)), int(mm.group(2)), int(round(float(mm.group(3)) * 1000))
                    if mw == cur_w and mh == cur_h and abs(mhz - cur_hz) < 1500:
                        cur_idx = len(modes_out)
                    modes_out.append({"width": mw, "height": mh, "refresh_rate": mhz})
            if not modes_out:
                modes_out.append({"width": cur_w, "height": cur_h, "refresh_rate": cur_hz})
            sc = float(m.get("scale") or 1.0)
            out[name] = {
                "name": name,
                "make": str(m.get("make") or ""),
                "model": str(m.get("model") or m.get("description") or name),
                "modes": modes_out,
                "current_mode": cur_idx,
                "logical": None if m.get("disabled") else {
                    "x": int(m.get("x", 0) or 0),
                    "y": int(m.get("y", 0) or 0),
                    "width": int(round(cur_w / sc)),
                    "height": int(round(cur_h / sc)),
                    "scale": sc,
                    "transform": tr_map.get(int(m.get("transform", 0) or 0), "normal"),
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
        if enabled is False:
            spec = f"{out_name},disable"
        else:
            cur = self.get_outputs_rich().get(out_name) or {}
            log = cur.get("logical") or {}
            m_spec = mode or "preferred"
            if isinstance(pos, tuple) and len(pos) == 2:
                p_spec = f"{int(pos[0])}x{int(pos[1])}"
            elif pos == "auto":
                p_spec = "auto"
            else:
                p_spec = f"{int(log.get('x', 0))}x{int(log.get('y', 0))}"
            s_spec = f"{float(scale if scale is not None else log.get('scale', 1.0)):g}"
            spec = f"{out_name},{m_spec},{p_spec},{s_spec}"
            if transform:
                tr_inv = {"normal": 0, "90": 1, "180": 2, "270": 3, "flipped": 4, "flipped-90": 5, "flipped-180": 6, "flipped-270": 7}
                spec += f",transform,{tr_inv.get(str(transform), 0)}"
        _upsert_kv(self.config_path(), f"mon:{out_name}", f"monitor = {spec}")
        return self._keyword("monitor", spec)

    def dpms_commands(self) -> tuple[str, str]:
        return ("hyprctl dispatch dpms off", "hyprctl dispatch dpms on")

    # ── Workspaces & Windows ──────────────────────────────────────────────────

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

    def list_windows(self) -> list[WindowInfo]:
        clients = self._query_json("clients") or []
        out: list[WindowInfo] = []
        for c in clients:
            if not isinstance(c, dict) or not c.get("address"):
                continue
            at = c.get("at") or [0, 0]
            sz = c.get("size") or [0, 0]
            out.append(WindowInfo(
                id=str(c.get("address") or ""),
                title=str(c.get("title") or ""),
                app_id=str(c.get("class") or c.get("initialClass") or ""),
                output=str(c.get("monitor") or ""),
                workspace_id=str((c.get("workspace") or {}).get("id") or ""),
                x=int(at[0] if len(at) >= 2 else 0),
                y=int(at[1] if len(at) >= 2 else 0),
                width=int(sz[0] if len(sz) >= 2 else 0),
                height=int(sz[1] if len(sz) >= 2 else 0),
            ))
        return out

    def get_active_window(self, output: str | None = None) -> WindowInfo | None:
        aw = self._query_json("activewindow")
        if not isinstance(aw, dict) or not aw.get("address"):
            return None
        at = aw.get("at") or [0, 0]
        sz = aw.get("size") or [0, 0]
        return WindowInfo(
            id=str(aw.get("address") or ""),
            title=str(aw.get("title") or ""),
            app_id=str(aw.get("class") or aw.get("initialClass") or ""),
            output=str(output or ""),
            workspace_id=str((aw.get("workspace") or {}).get("id") or ""),
            x=int(at[0] if len(at) >= 2 else 0),
            y=int(at[1] if len(at) >= 2 else 0),
            width=int(sz[0] if len(sz) >= 2 else 0),
            height=int(sz[1] if len(sz) >= 2 else 0),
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

    # ── Mouse / Touchpad ──────────────────────────────────────────────────────

    def _get_opt(self, opt: str):
        data = self._query_json(f"getoption {opt}")
        if isinstance(data, dict):
            for k in ("int", "float", "str"):
                if k in data and data[k] is not None:
                    return data[k]
        return None

    def get_mouse_state(self) -> dict:
        st = default_mouse_state()
        for opt, key, kind in (
            ("input:left_handed", "left_handed", "bool"),
            ("input:natural_scroll", "natural_scroll", "bool"),
            ("input:follow_mouse", "focus_follows_mouse", "bool"),
            ("input:scroll_factor", "scroll_factor", "float"),
            ("input:sensitivity", "accel_speed", "float"),
            ("input:accel_profile", "accel_profile", "str"),
            ("input:touchpad:tap-to-click", "tp_tap", "bool"),
            ("input:touchpad:disable_while_typing", "tp_dwt", "bool"),
            ("input:touchpad:natural_scroll", "tp_natural_scroll", "bool"),
            ("input:touchpad:middle_button_emulation", "tp_middle_emulation", "bool"),
        ):
            v = self._get_opt(opt)
            if v is None:
                continue
            if kind == "bool":
                st[key] = bool(int(v)) if str(v).lstrip("-").isdigit() else bool(v)
            elif kind == "float":
                st[key] = float(v)
            elif kind == "str" and str(v):
                st[key] = str(v)
        return st

    def set_mouse_option(self, key: str, value) -> tuple[bool, str]:
        mapping = {
            "left_handed": ("input:left_handed", "true" if value else "false"),
            "natural_scroll": ("input:natural_scroll", "true" if value else "false"),
            "middle_emulation": ("input:emulate_discrete_scroll", "1" if value else "0"),
            "focus_follows_mouse": ("input:follow_mouse", "1" if value else "0"),
            "scroll_factor": ("input:scroll_factor", f"{float(value):.2f}"),
            "accel_speed": ("input:sensitivity", f"{float(value):.2f}"),
            "accel_profile": ("input:accel_profile", "flat" if str(value) == "flat" else "adaptive"),
            "tp_tap": ("input:touchpad:tap-to-click", "true" if value else "false"),
            "tp_dwt": ("input:touchpad:disable_while_typing", "true" if value else "false"),
            "tp_natural_scroll": ("input:touchpad:natural_scroll", "true" if value else "false"),
            "tp_middle_emulation": ("input:touchpad:middle_button_emulation", "true" if value else "false"),
        }
        entry = mapping.get(key)
        if not entry:
            return False, f"Hyprland: unsupported mouse option '{key}'"
        opt, val = entry
        _upsert_kv(self.config_path(), f"mouse:{key}", f"{opt} = {val}")
        return self._keyword(opt, val)

    # ── Keyboard & Live Layouts ───────────────────────────────────────────────

    def get_keyboard_state(self) -> dict:
        st = default_keyboard_state()
        for opt, key, kind in (
            ("input:repeat_delay", "repeat_delay", "int"),
            ("input:repeat_rate", "repeat_rate", "int"),
            ("input:numlock_by_default", "numlock", "bool"),
            ("input:kb_layout", "layout", "str"),
            ("input:kb_variant", "variant", "str"),
            ("input:kb_options", "options", "str"),
        ):
            v = self._get_opt(opt)
            if v is None:
                continue
            if kind == "int":
                st[key] = int(v)
            elif kind == "bool":
                st[key] = bool(int(v)) if str(v).isdigit() else bool(v)
            elif kind == "str" and str(v) != "[[EMPTY]]":
                st[key] = str(v)
        return st

    def set_keyboard_option(self, key: str, value) -> tuple[bool, str]:
        mapping = {
            "repeat_delay": ("input:repeat_delay", str(int(value))),
            "repeat_rate": ("input:repeat_rate", str(int(value))),
            "numlock": ("input:numlock_by_default", "true" if value else "false"),
            "layout": ("input:kb_layout", str(value or "")),
            "variant": ("input:kb_variant", str(value or "")),
            "options": ("input:kb_options", str(value or "")),
        }
        entry = mapping.get(key)
        if not entry:
            return False, f"Hyprland: unsupported keyboard option '{key}'"
        opt, val = entry
        _upsert_kv(self.config_path(), f"kbd:{key}", f"{opt} = {val}")
        return self._keyword(opt, val)

    def get_live_keyboard_layouts(self) -> tuple[list[str], int]:
        devs = self._query_json("devices")
        if isinstance(devs, dict):
            for kb in devs.get("keyboards") or []:
                if isinstance(kb, dict) and kb.get("main"):
                    layouts = [x.strip() for x in str(kb.get("layout") or "").split(",") if x.strip()]
                    idx = int(kb.get("active_layout_index", 0) or 0)
                    if layouts:
                        return layouts, idx
        return [], 0

    def switch_keyboard_layout(self, idx: int) -> bool:
        if not shutil.which("hyprctl"):
            return False
        r = subprocess.run(["hyprctl", "switchxkblayout", "all", str(int(idx))], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=1.5, check=False)
        return r.returncode == 0

    def cycle_keyboard_layout(self) -> bool:
        if not shutil.which("hyprctl"):
            return False
        r = subprocess.run(["hyprctl", "switchxkblayout", "all", "next"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=1.5, check=False)
        return r.returncode == 0

    # ── Shortcuts / Autostart / Floating / Cursor / Theme / Logout / Setup ────

    def get_shortcuts(self) -> list[dict]:
        binds = self._query_json("binds") or []
        out: list[dict] = []
        for b in binds:
            if not isinstance(b, dict):
                continue
            key = str(b.get("key") or "")
            disp = str(b.get("dispatcher") or "")
            arg = str(b.get("arg") or "")
            if key:
                out.append({"combo": key, "action": f"{disp} {arg}".strip(), "source": "hyprland", "line": 0})
        return out

    def set_shortcut(self, combo: str, action: str, old_combo: str = "") -> tuple[bool, str]:
        if old_combo and old_combo != combo:
            _upsert_kv(self.config_path(), f"bind:{old_combo}", None)
        _upsert_kv(self.config_path(), f"bind:{combo}", f"bind = {combo}, {action}")
        return self._keyword("bind", f"{combo}, {action}")

    def delete_shortcut(self, combo: str) -> tuple[bool, str]:
        _upsert_kv(self.config_path(), f"bind:{combo}", None)
        return self._keyword("unbind", combo)

    def get_autostarts(self) -> list[dict]:
        out: list[dict] = []
        for fn in ("hyprland.conf", "ncui.conf"):
            p = os.path.join(_hypr_dir(), fn)
            for ln in _read_text(p).splitlines():
                s = ln.strip()
                m_on = re.match(r"^exec-once\s*=\s*(.+)$", s)
                m_off = re.match(r"^#\s*ncui-disabled:\s*exec-once\s*=\s*(.+)$", s)
                if m_on:
                    out.append({"cmd": re.sub(r"\s*#\s*ncui:.*$", "", m_on.group(1)).strip(), "enabled": True, "source": fn})
                elif m_off:
                    out.append({"cmd": re.sub(r"\s*#\s*ncui:.*$", "", m_off.group(1)).strip(), "enabled": False, "source": fn})
        return out

    def add_autostart(self, cmd: str) -> tuple[bool, str]:
        tag = f"exec:{abs(hash(cmd)) % 1000000}"
        _upsert_kv(self.config_path(), tag, f"exec-once = {cmd}")
        return True, f"Hyprland: added autostart '{cmd}'"

    def toggle_autostart(self, cmd: str, enabled: bool) -> tuple[bool, str]:
        p = self.config_path()
        lines = _read_text(p).splitlines()
        changed = False
        new_lines = []
        for ln in lines:
            s = ln.strip()
            if enabled and s.startswith("# ncui-disabled:") and cmd in s:
                new_lines.append(re.sub(r"^#\s*ncui-disabled:\s*", "", s))
                changed = True
            elif (not enabled) and s.startswith("exec-once") and cmd in s:
                new_lines.append(f"# ncui-disabled: {s}")
                changed = True
            else:
                new_lines.append(ln)
        if changed:
            _write_text(p, "\n".join(new_lines).rstrip() + "\n")
            return True, f"Hyprland: autostart {'enabled' if enabled else 'disabled'}"
        return False, "Autostart entry not found"

    def delete_autostart(self, cmd: str) -> tuple[bool, str]:
        p = self.config_path()
        lines = _read_text(p).splitlines()
        kept = [ln for ln in lines if not (cmd in ln and "exec-once" in ln)]
        if len(kept) != len(lines):
            _write_text(p, "\n".join(kept).rstrip() + "\n")
            return True, "Hyprland: autostart removed"
        return False, "Autostart entry not found"

    def get_floating_rules(self) -> list[str]:
        rules: list[str] = []
        for fn in ("hyprland.conf", "ncui.conf"):
            txt = _read_text(os.path.join(_hypr_dir(), fn))
            for m in re.finditer(r"windowrulev2\s*=\s*float\s*,\s*class:\^?\(?([^)$,\s]+)\)?\$?", txt):
                if m.group(1) not in rules:
                    rules.append(m.group(1))
        return rules

    def toggle_floating_rule(self, app_id: str, enable: bool | None = None) -> tuple[bool, str]:
        cur = app_id in self.get_floating_rules()
        want = (not cur) if enable is None else bool(enable)
        safe = app_id.replace(",", "")
        rule = f"float, class:^({safe})$"
        _upsert_kv(self.config_path(), f"float:{safe}", f"windowrulev2 = {rule}" if want else None)
        if want:
            self._keyword("windowrulev2", rule)
        return True, f"Hyprland: floating {'enabled' if want else 'disabled'} for {app_id}"

    def apply_cursor(self, theme: str, size: int) -> tuple[bool, str]:
        if shutil.which("hyprctl"):
            subprocess.run(["hyprctl", "setcursor", str(theme), str(int(size))], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=1.5, check=False)
        return True, f"Hyprland: cursor {theme} ({size}px)"

    def is_theme_applied(self) -> bool:
        return "# ncui:theme:" in _read_text(self.config_path())

    def apply_theme(self, theme_spec: dict) -> tuple[bool, str]:
        accent = str(theme_spec.get("accent") or "#00f0ff").lstrip("#")
        inactive = str(theme_spec.get("inactive") or "#30363d").lstrip("#")
        gaps = int(theme_spec.get("gaps", 8) or 8)
        border = int(theme_spec.get("border", 2) or 2)
        radius = int(theme_spec.get("radius", 6) or 6)
        ops = (
            ("general:gaps_in", str(gaps)),
            ("general:border_size", str(border)),
            ("general:col.active_border", f"rgba({accent}ee)"),
            ("general:col.inactive_border", f"rgba({inactive}aa)"),
            ("decoration:rounding", str(radius)),
        )
        for k, v in ops:
            _upsert_kv(self.config_path(), f"theme:{k}", f"{k} = {v}")
            self._keyword(k, v)
        return True, "Hyprland theme synced"

    def logout(self) -> bool:
        if "ok" in self._query_raw("dispatch exit").lower():
            return True
        return super().logout()

    def setup_integration(self, bar_bin: str = "nc-bar", force: bool = False, dry_run: bool = False) -> tuple[bool, str]:
        if dry_run:
            return True, f"(dry-run) Would update {self.config_path()}"
        _upsert_kv(self.config_path(), "autostart:bar", f"exec-once = {bar_bin}")
        _upsert_kv(self.config_path(), "autostart:wallpaper", "exec-once = nc-ctl wallpaper restore")
        hconf = os.path.join(_hypr_dir(), "hyprland.conf")
        if os.path.isfile(hconf) and "ncui.conf" not in _read_text(hconf):
            _write_text(hconf, _read_text(hconf).rstrip() + "\nsource = ~/.config/hypr/ncui.conf\n")
        return True, f"Updated {self.config_path()} (nc-bar + nc-matrix wallpaper)"
