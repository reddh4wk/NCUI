#!/usr/bin/env python3
"""Base interface, normalized data models, and safe wlroots fallbacks for compositor backends."""

from abc import ABC, abstractmethod
from dataclasses import dataclass
import json
import os
import shutil
import subprocess
import threading
from typing import Callable


@dataclass
class WorkspaceInfo:
    """Normalized compositor workspace/tag snapshot."""

    id: str
    idx: int
    name: str
    output: str = ""
    active: bool = False
    focused: bool = False
    urgent: bool = False
    windows: int = 0


@dataclass
class WindowInfo:
    """Normalized window snapshot."""

    id: str
    title: str = ""
    app_id: str = ""
    output: str = ""
    workspace_id: str = ""
    x: int = 0
    y: int = 0
    width: int = 0
    height: int = 0


def _wlr_randr_outputs_rich() -> dict[str, dict]:
    """Universal wlroots output discovery via `wlr-randr --json` (Sway/River/Wayfire/Labwc/Qtile)."""
    if not shutil.which("wlr-randr"):
        return {}
    try:
        r = subprocess.run(
            ["wlr-randr", "--json"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=1.5,
            check=False,
        )
        if r.returncode != 0 or not (r.stdout or "").strip():
            return {}
        raw = json.loads(r.stdout)
        if not isinstance(raw, list):
            return {}
    except Exception:
        return {}

    out: dict[str, dict] = {}
    for item in raw:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        enabled = bool(item.get("enabled", True))
        modes_out: list[dict] = []
        cur_idx = 0
        for idx, m in enumerate(item.get("modes") or []):
            if not isinstance(m, dict):
                continue
            mw = int(m.get("width") or 0)
            mh = int(m.get("height") or 0)
            hz = int(round(float(m.get("refresh") or 60.0) * 1000))
            if mw > 0 and mh > 0:
                if m.get("current"):
                    cur_idx = len(modes_out)
                modes_out.append({"width": mw, "height": mh, "refresh_rate": hz})
        pos = item.get("position") if isinstance(item.get("position"), dict) else {}
        sc = float(item.get("scale") or 1.0)
        tr = str(item.get("transform") or "normal").lower()
        cw = modes_out[cur_idx]["width"] if modes_out else 1920
        ch = modes_out[cur_idx]["height"] if modes_out else 1080
        if tr in ("90", "270", "flipped-90", "flipped-270"):
            lw, lh = int(round(ch / sc)), int(round(cw / sc))
        else:
            lw, lh = int(round(cw / sc)), int(round(ch / sc))
        out[name] = {
            "name": name,
            "make": str(item.get("make") or ""),
            "model": str(item.get("model") or item.get("description") or name),
            "modes": modes_out or [{"width": 1920, "height": 1080, "refresh_rate": 60000}],
            "current_mode": cur_idx if modes_out else 0,
            "logical": None if not enabled else {
                "x": int(pos.get("x") or 0),
                "y": int(pos.get("y") or 0),
                "width": lw,
                "height": lh,
                "scale": sc,
                "transform": tr,
            },
        }
    return out


def _gdk_outputs_rich() -> dict[str, dict]:
    """Last-resort output geometry discovery via GTK/GDK display monitors."""
    try:
        import gi
        gi.require_version("Gdk", "3.0")
        from gi.repository import Gdk
        disp = Gdk.Display.get_default()
        if disp is None:
            return {}
        out: dict[str, dict] = {}
        for i in range(disp.get_n_monitors()):
            mon = disp.get_monitor(i)
            if mon is None:
                continue
            geom = mon.get_geometry()
            sc = float(mon.get_scale_factor() or 1)
            model = str(mon.get_model() or f"Monitor-{i + 1}")
            name = str(getattr(mon, "get_connector", lambda: "")() or model or f"Virtual-{i + 1}")
            w = max(320, int(geom.width))
            h = max(240, int(geom.height))
            pw, ph = int(round(w * sc)), int(round(h * sc))
            hz = int(mon.get_refresh_rate() or 60000)
            out[name] = {
                "name": name,
                "make": str(mon.get_manufacturer() or ""),
                "model": model,
                "modes": [{"width": pw, "height": ph, "refresh_rate": hz}],
                "current_mode": 0,
                "logical": {
                    "x": int(geom.x),
                    "y": int(geom.y),
                    "width": w,
                    "height": h,
                    "scale": sc,
                    "transform": "normal",
                },
            }
        return out
    except Exception:
        return {}


def default_mouse_state() -> dict:
    """Normalized default mouse/touchpad config structure."""
    return {
        "left_handed": False,
        "natural_scroll": False,
        "middle_emulation": False,
        "focus_follows_mouse": False,
        "scroll_factor": 1.0,
        "accel_speed": 0.0,
        "accel_profile": "adaptive",
        "tp_tap": False,
        "tp_dwt": False,
        "tp_natural_scroll": False,
        "tp_middle_emulation": False,
        "wheel_nav": {"mode": "off", "mod": "Mod", "reversed": False, "cooldown_ms": 150},
    }


def default_keyboard_state() -> dict:
    """Normalized default keyboard config structure."""
    return {
        "repeat_delay": 600,
        "repeat_rate": 25,
        "numlock": False,
        "track_layout": "global",
        "layout": "",
        "variant": "",
        "options": "",
    }


class CompositorBackend(ABC):
    """Abstract IPC & configuration backend shared across NC-UI compositor compatibility packs."""

    name: str = "generic"
    display_name: str = "Wayland"
    capabilities: frozenset[str] = frozenset()

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._listeners: list[Callable[[str], None]] = []
        self._running = False
        self._thread: threading.Thread | None = None

    def has_cap(self, cap: str) -> bool:
        return cap in self.capabilities

    def config_path(self) -> str:
        return ""

    def reload_config(self) -> tuple[bool, str]:
        return False, f"{self.display_name}: reload not supported"

    def validate_config(self) -> tuple[bool, str]:
        return True, f"{self.display_name}: no static validator required"

    def subscribe(self, on_event: Callable[[str], None]) -> None:
        """Register an event listener called with event category (`workspaces`, `window`, `outputs`)."""
        with self._lock:
            if on_event not in self._listeners:
                self._listeners.append(on_event)

    def unsubscribe(self, on_event: Callable[[str], None]) -> None:
        with self._lock:
            self._listeners = [cb for cb in self._listeners if cb is not on_event]

    def _emit(self, category: str) -> None:
        with self._lock:
            cbs = list(self._listeners)
        for cb in cbs:
            try:
                cb(category)
            except Exception:
                pass

    def start_stream(self) -> None:
        """Start background IPC event stream listener once."""
        with self._lock:
            if self._running:
                return
            self._running = True
            self._thread = threading.Thread(target=self._run_stream_loop, daemon=True)
            self._thread.start()

    def stop_stream(self) -> None:
        with self._lock:
            self._running = False

    def _run_stream_loop(self) -> None:
        return

    # ── Outputs / Monitors ────────────────────────────────────────────────────

    def get_outputs_rich(self) -> dict[str, dict]:
        """Return rich outputs dict keyed by connector name (Niri-compatible schema)."""
        outs = _wlr_randr_outputs_rich()
        if outs:
            return outs
        return _gdk_outputs_rich()

    def get_outputs(self) -> list[dict]:
        """Return active outputs with `{name, model, x, y, width, height}`."""
        rich = self.get_outputs_rich()
        out: list[dict] = []
        for name, info in rich.items():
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

    def resolve_output_name(self, model: str = "", geom: tuple[int, int, int, int] | None = None) -> str:
        """Resolve compositor connector name (e.g. `DP-1`) from GTK monitor geometry/model."""
        outputs = self.get_outputs() or []
        if geom is not None and len(geom) == 4:
            gx, gy, gw, gh = geom
            for o in outputs:
                if (o.get("x"), o.get("y"), o.get("width"), o.get("height")) == (gx, gy, gw, gh):
                    return str(o.get("name") or "")
            for o in outputs:
                if (o.get("x"), o.get("y")) == (gx, gy):
                    return str(o.get("name") or "")
        m_low = str(model or "").strip().lower()
        if m_low:
            for o in outputs:
                if str(o.get("model") or "").strip().lower() == m_low:
                    return str(o.get("name") or "")
        return str(model or "")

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
        """Apply live output change via `wlr-randr` fallback when backend doesn't override."""
        if not shutil.which("wlr-randr"):
            return False, f"{self.display_name}: wlr-randr not installed"
        cmd = ["wlr-randr", "--output", str(out_name)]
        if enabled is False:
            cmd.append("--off")
        else:
            if enabled is True:
                cmd.append("--on")
            if mode:
                cmd.extend(["--mode", str(mode)])
            if scale is not None:
                cmd.extend(["--scale", f"{float(scale):g}"])
            if isinstance(pos, tuple) and len(pos) == 2:
                cmd.extend(["--pos", f"{int(pos[0])},{int(pos[1])}"])
            if transform:
                cmd.extend(["--transform", str(transform)])
        try:
            r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=3.0, check=False)
            if r.returncode == 0:
                return True, f"{out_name}: updated via wlr-randr"
            return False, (r.stderr or r.stdout or "wlr-randr failed").strip()
        except Exception as e:
            return False, str(e)

    def dpms_commands(self) -> tuple[str, str]:
        """Return `(power_off_cmd, power_on_cmd)` shell commands for swayidle/hypridle."""
        if shutil.which("wlopm"):
            return ("wlopm --off '*'", "wlopm --on '*'")
        return ("", "")

    def power_off_monitors(self) -> bool:
        off_cmd, _ = self.dpms_commands()
        if not off_cmd:
            return False
        try:
            r = subprocess.run(["sh", "-c", off_cmd], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=2.0, check=False)
            return r.returncode == 0
        except Exception:
            return False

    # ── Workspaces & Windows ──────────────────────────────────────────────────

    @abstractmethod
    def get_workspaces(self, output: str | None = None) -> list[WorkspaceInfo]:
        """Return ordered workspaces, optionally filtered to a single output."""

    @abstractmethod
    def get_active_window(self, output: str | None = None) -> WindowInfo | None:
        """Return currently focused window (or active window on `output`)."""

    def list_windows(self) -> list[WindowInfo]:
        """Return all open compositor windows."""
        aw = self.get_active_window()
        return [aw] if aw is not None else []

    @abstractmethod
    def get_focused_output(self) -> str:
        """Return connector name of the currently focused output (e.g. `DP-1`)."""

    @abstractmethod
    def focus_workspace(self, ws_ref: WorkspaceInfo | str | int) -> bool:
        """Focus a workspace by object, ID, index, or name."""

    @abstractmethod
    def focus_window(self, win_id: str | int) -> bool:
        """Focus a window by compositor ID."""

    # ── Mouse / Touchpad ──────────────────────────────────────────────────────

    def get_mouse_state(self) -> dict:
        return default_mouse_state()

    def set_mouse_option(self, key: str, value) -> tuple[bool, str]:
        return False, f"{self.display_name}: mouse config unsupported"

    # ── Keyboard & Live Layouts ───────────────────────────────────────────────

    def get_keyboard_state(self) -> dict:
        return default_keyboard_state()

    def set_keyboard_option(self, key: str, value) -> tuple[bool, str]:
        return False, f"{self.display_name}: keyboard config unsupported"

    def get_live_keyboard_layouts(self) -> tuple[list[str], int]:
        return [], 0

    def switch_keyboard_layout(self, idx: int) -> bool:
        return False

    def cycle_keyboard_layout(self) -> bool:
        return False

    # ── Shortcuts / Keybinds ──────────────────────────────────────────────────

    def get_shortcuts(self) -> list[dict]:
        return []

    def set_shortcut(self, combo: str, action: str, old_combo: str = "") -> tuple[bool, str]:
        return False, f"{self.display_name}: shortcuts config unsupported"

    def delete_shortcut(self, combo: str) -> tuple[bool, str]:
        return False, f"{self.display_name}: shortcuts config unsupported"

    # ── Autostart ─────────────────────────────────────────────────────────────

    def get_autostarts(self) -> list[dict]:
        return []

    def add_autostart(self, cmd: str) -> tuple[bool, str]:
        return False, f"{self.display_name}: autostart config unsupported"

    def toggle_autostart(self, cmd: str, enabled: bool) -> tuple[bool, str]:
        return False, f"{self.display_name}: autostart config unsupported"

    def delete_autostart(self, cmd: str) -> tuple[bool, str]:
        return False, f"{self.display_name}: autostart config unsupported"

    # ── Floating Window Rules ─────────────────────────────────────────────────

    def get_floating_rules(self) -> list[str]:
        return []

    def toggle_floating_rule(self, app_id: str, enable: bool | None = None) -> tuple[bool, str]:
        return False, f"{self.display_name}: floating rules unsupported"

    # ── Cursor & Theme Sync ───────────────────────────────────────────────────

    def read_cursor(self) -> tuple[str, int] | None:
        return None

    def apply_cursor(self, theme: str, size: int) -> tuple[bool, str]:
        return True, f"{self.display_name}: GTK/XCursor env updated"

    def is_theme_applied(self) -> bool:
        return False

    def apply_theme(self, theme_spec: dict) -> tuple[bool, str]:
        return False, f"{self.display_name}: compositor theme sync unsupported"

    # ── Session, Capture & Setup ──────────────────────────────────────────────

    def logout(self) -> bool:
        user = os.environ.get("USER", "").strip()
        if user and shutil.which("loginctl"):
            try:
                r = subprocess.run(["loginctl", "terminate-user", user], timeout=3.0, check=False)
                return r.returncode == 0
            except Exception:
                pass
        return False

    def capture_window(self, win_id: str, out_path: str) -> tuple[bool, str]:
        """Default geometry-based window screenshot via `grim -g` if window rect is known."""
        if not shutil.which("grim"):
            return False, "grim not installed"
        target = None
        if win_id:
            for w in self.list_windows():
                if str(w.id) == str(win_id):
                    target = w
                    break
        if target is None:
            target = self.get_active_window()
        if target is None or target.width <= 0 or target.height <= 0:
            return False, f"{self.display_name}: active window geometry unavailable"
        geom = f"{int(target.x)},{int(target.y)} {int(target.width)}x{int(target.height)}"
        try:
            r = subprocess.run(["grim", "-g", geom, out_path], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=5.0, check=False)
            if r.returncode == 0 and os.path.isfile(out_path):
                return True, out_path
            return False, (r.stderr or "grim failed").strip()
        except Exception as e:
            return False, str(e)

    def setup_integration(self, bar_bin: str = "nc-bar", force: bool = False, dry_run: bool = False) -> tuple[bool, str]:
        """Provision compositor-specific autostart/include files for `nc-ctl setup`."""
        return True, f"{self.display_name}: manual autostart ({bar_bin} & nc-ctl wallpaper restore)"
