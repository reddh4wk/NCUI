#!/usr/bin/env python3
"""NC-UI Wayfire Compatibility Pack (`nc-wm-wayfire`): live `~/.config/wayfire.ini` management."""

import configparser
import os

from core.compositors.base import (
    CompositorBackend,
    WindowInfo,
    WorkspaceInfo,
    default_keyboard_state,
    default_mouse_state,
)


def _wayfire_ini() -> str:
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip() or "~/.config"
    return os.path.join(os.path.expanduser(xdg), "wayfire.ini")


def _load_ini(path: str) -> configparser.ConfigParser:
    cp = configparser.ConfigParser(interpolation=None)
    cp.optionxform = str  # preserve exact key case
    if os.path.isfile(path):
        try:
            cp.read(path, encoding="utf-8")
        except Exception:
            pass
    return cp


def _save_ini(path: str, cp: configparser.ConfigParser) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as f:
        cp.write(f)
    os.replace(tmp, path)


class WayfireBackend(CompositorBackend):
    """Wayfire Wayland compatibility backend (`nc-wm-wayfire`) with live INI hot-reload."""

    name = "wayfire"
    display_name = "Wayfire"
    capabilities = frozenset({
        "outputs",
        "dpms",
        "mouse",
        "keyboard",
        "shortcuts",
        "autostart",
        "cursor",
        "setup",
    })

    def config_path(self) -> str:
        return _wayfire_ini()

    def reload_config(self) -> tuple[bool, str]:
        return True, "Wayfire watches wayfire.ini automatically"

    def get_workspaces(self, output: str | None = None) -> list[WorkspaceInfo]:
        cp = _load_ini(self.config_path())
        vw = int(cp.get("core", "vwidth", fallback="3") or 3)
        vh = int(cp.get("core", "vheight", fallback="1") or 1)
        total = max(1, min(9, vw * vh))
        return [
            WorkspaceInfo(id=str(i), idx=i, name=str(i), output=str(output or ""), active=(i == 1), focused=(i == 1))
            for i in range(1, total + 1)
        ]

    def get_active_window(self, output: str | None = None) -> WindowInfo | None:
        return None

    def get_focused_output(self) -> str:
        outs = self.get_outputs()
        return str(outs[0]["name"]) if outs else ""

    def focus_workspace(self, ws_ref: WorkspaceInfo | str | int) -> bool:
        return False

    def focus_window(self, win_id: str | int) -> bool:
        return False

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
        cp = _load_ini(self.config_path())
        sec = f"output:{out_name}"
        if not cp.has_section(sec):
            cp.add_section(sec)
        if enabled is False:
            cp.set(sec, "mode", "off")
        else:
            if mode:
                cp.set(sec, "mode", str(mode))
            if scale is not None:
                cp.set(sec, "scale", f"{float(scale):g}")
            if isinstance(pos, tuple) and len(pos) == 2:
                cp.set(sec, "position", f"{int(pos[0])}, {int(pos[1])}")
            if transform:
                cp.set(sec, "transform", str(transform))
        _save_ini(self.config_path(), cp)
        return True, f"Wayfire: output {out_name} updated"

    def get_mouse_state(self) -> dict:
        st = default_mouse_state()
        cp = _load_ini(self.config_path())
        if cp.has_section("input"):
            st["left_handed"] = cp.get("input", "left_handed_mode", fallback="false").lower() == "true"
            st["natural_scroll"] = cp.get("input", "natural_scroll", fallback="false").lower() == "true"
            st["middle_emulation"] = cp.get("input", "middle_emulation", fallback="false").lower() == "true"
            st["tp_tap"] = cp.get("input", "tap_to_click", fallback="true").lower() == "true"
            st["tp_dwt"] = cp.get("input", "disable_while_typing", fallback="true").lower() == "true"
            st["tp_natural_scroll"] = st["natural_scroll"]
            try:
                st["scroll_factor"] = float(cp.get("input", "mouse_scroll_speed", fallback="1.0"))
            except ValueError:
                pass
            try:
                st["accel_speed"] = float(cp.get("input", "mouse_cursor_speed", fallback="0.0"))
            except ValueError:
                pass
            ap = cp.get("input", "mouse_accel_profile", fallback="default").lower()
            st["accel_profile"] = "flat" if ap == "flat" else "adaptive"
        return st

    def set_mouse_option(self, key: str, value) -> tuple[bool, str]:
        cp = _load_ini(self.config_path())
        if not cp.has_section("input"):
            cp.add_section("input")
        bstr = "true" if bool(value) else "false"
        mapping = {
            "left_handed": ("left_handed_mode", bstr),
            "natural_scroll": ("natural_scroll", bstr),
            "middle_emulation": ("middle_emulation", bstr),
            "scroll_factor": ("mouse_scroll_speed", f"{float(value):.2f}"),
            "accel_speed": ("mouse_cursor_speed", f"{float(value):.2f}"),
            "accel_profile": ("mouse_accel_profile", "flat" if str(value) == "flat" else "default"),
            "tp_tap": ("tap_to_click", bstr),
            "tp_dwt": ("disable_while_typing", bstr),
            "tp_natural_scroll": ("natural_scroll", bstr),
            "tp_middle_emulation": ("middle_emulation", bstr),
        }
        entry = mapping.get(key)
        if not entry:
            return False, f"Wayfire: unsupported mouse option '{key}'"
        cp.set("input", entry[0], entry[1])
        _save_ini(self.config_path(), cp)
        return True, f"Wayfire: {key} updated"

    def get_keyboard_state(self) -> dict:
        st = default_keyboard_state()
        cp = _load_ini(self.config_path())
        if cp.has_section("input"):
            st["layout"] = cp.get("input", "xkb_layout", fallback="")
            st["variant"] = cp.get("input", "xkb_variant", fallback="")
            st["options"] = cp.get("input", "xkb_options", fallback="")
            st["numlock"] = cp.get("input", "kb_numlock_default_state", fallback="false").lower() == "true"
            try:
                st["repeat_delay"] = int(cp.get("input", "kb_repeat_delay", fallback="400"))
                st["repeat_rate"] = int(cp.get("input", "kb_repeat_rate", fallback="40"))
            except ValueError:
                pass
        return st

    def set_keyboard_option(self, key: str, value) -> tuple[bool, str]:
        cp = _load_ini(self.config_path())
        if not cp.has_section("input"):
            cp.add_section("input")
        mapping = {
            "layout": ("xkb_layout", str(value or "")),
            "variant": ("xkb_variant", str(value or "")),
            "options": ("xkb_options", str(value or "")),
            "repeat_delay": ("kb_repeat_delay", str(int(value))),
            "repeat_rate": ("kb_repeat_rate", str(int(value))),
            "numlock": ("kb_numlock_default_state", "true" if bool(value) else "false"),
        }
        entry = mapping.get(key)
        if not entry:
            return False, f"Wayfire: unsupported keyboard option '{key}'"
        cp.set("input", entry[0], entry[1])
        _save_ini(self.config_path(), cp)
        return True, f"Wayfire: {key} updated"

    def get_shortcuts(self) -> list[dict]:
        cp = _load_ini(self.config_path())
        if not cp.has_section("command"):
            return []
        out: list[dict] = []
        for k, v in cp.items("command"):
            if k.startswith("binding_"):
                suf = k[len("binding_"):]
                cmd = cp.get("command", f"command_{suf}", fallback="")
                out.append({"combo": v, "action": cmd, "source": "wayfire.ini", "line": 0})
        return out

    def get_autostarts(self) -> list[dict]:
        cp = _load_ini(self.config_path())
        if not cp.has_section("autostart"):
            return []
        return [
            {"cmd": v, "enabled": True, "source": "wayfire.ini"}
            for k, v in cp.items("autostart")
            if k != "autostart_wf_shell"
        ]

    def add_autostart(self, cmd: str) -> tuple[bool, str]:
        cp = _load_ini(self.config_path())
        if not cp.has_section("autostart"):
            cp.add_section("autostart")
        key = f"ncui_{abs(hash(cmd)) % 100000}"
        cp.set("autostart", key, cmd)
        _save_ini(self.config_path(), cp)
        return True, f"Wayfire: added autostart '{cmd}'"

    def apply_cursor(self, theme: str, size: int) -> tuple[bool, str]:
        cp = _load_ini(self.config_path())
        if not cp.has_section("input"):
            cp.add_section("input")
        cp.set("input", "cursor_theme", str(theme))
        cp.set("input", "cursor_size", str(int(size)))
        _save_ini(self.config_path(), cp)
        return True, f"Wayfire: cursor {theme} ({size}px)"

    def setup_integration(self, bar_bin: str = "nc-bar", force: bool = False, dry_run: bool = False) -> tuple[bool, str]:
        if dry_run:
            return True, f"(dry-run) Would update {self.config_path()}"
        cp = _load_ini(self.config_path())
        if not cp.has_section("core"):
            cp.add_section("core")
        plugs = cp.get("core", "plugins", fallback="alpha animate autostart command decoration move place resize vswitch window-rules")
        if "autostart" not in plugs.split():
            plugs = (plugs + " autostart").strip()
        cp.set("core", "plugins", plugs)
        if not cp.has_section("autostart"):
            cp.add_section("autostart")
        cp.set("autostart", "autostart_wf_shell", "false")
        cp.set("autostart", "bar", bar_bin)
        cp.set("autostart", "wallpaper", "nc-ctl wallpaper restore")
        _save_ini(self.config_path(), cp)
        return True, f"Updated {self.config_path()} (nc-bar + nc-matrix wallpaper)"
