#!/usr/bin/env python3
"""NC-UI Labwc Compatibility Pack (`nc-wm-labwc`): `rc.xml`, `autostart`, `environment` + `--reconfigure`."""

import os
import shutil
import subprocess
import xml.etree.ElementTree as ET

from core.compositors.base import (
    CompositorBackend,
    WindowInfo,
    WorkspaceInfo,
    default_keyboard_state,
    default_mouse_state,
)


def _labwc_dir() -> str:
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip() or "~/.config"
    return os.path.join(os.path.expanduser(xdg), "labwc")


def _load_rc(path: str) -> ET.ElementTree:
    if os.path.isfile(path):
        try:
            return ET.parse(path)
        except Exception:
            pass
    root = ET.Element("labwc_config")
    return ET.ElementTree(root)


def _save_rc(path: str, tree: ET.ElementTree) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    try:
        ET.indent(tree, space="  ")
    except Exception:
        pass
    tmp = f"{path}.tmp.{os.getpid()}"
    tree.write(tmp, encoding="utf-8", xml_declaration=True)
    os.replace(tmp, path)


def _ensure_el(parent: ET.Element, tag: str) -> ET.Element:
    el = parent.find(tag)
    if el is None:
        el = ET.SubElement(parent, tag)
    return el


def _read_env(path: str) -> dict[str, str]:
    out: dict[str, str] = {}
    if not os.path.isfile(path):
        return out
    try:
        for ln in open(path, "r", encoding="utf-8", errors="ignore"):
            s = ln.strip()
            if not s or s.startswith("#") or "=" not in s:
                continue
            k, v = s.split("=", 1)
            out[k.strip()] = v.strip()
    except OSError:
        pass
    return out


def _write_env(path: str, data: dict[str, str]) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as f:
        for k, v in sorted(data.items()):
            f.write(f"{k}={v}\n")
    os.replace(tmp, path)


class LabwcBackend(CompositorBackend):
    """Labwc Wayland compatibility backend (`nc-wm-labwc`)."""

    name = "labwc"
    display_name = "Labwc"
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
        return os.path.join(_labwc_dir(), "rc.xml")

    def _env_path(self) -> str:
        return os.path.join(_labwc_dir(), "environment")

    def _autostart_path(self) -> str:
        return os.path.join(_labwc_dir(), "autostart")

    def reload_config(self) -> tuple[bool, str]:
        if shutil.which("labwc"):
            r = subprocess.run(["labwc", "--reconfigure"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=2.0, check=False)
            return r.returncode == 0, ("Labwc reconfigured" if r.returncode == 0 else "reconfigure failed")
        return False, "labwc binary not found"

    def get_workspaces(self, output: str | None = None) -> list[WorkspaceInfo]:
        tree = _load_rc(self.config_path())
        desks = tree.getroot().find("desktops")
        num = 4
        if desks is not None:
            n_el = desks.find("number")
            if n_el is not None and (n_el.text or "").strip().isdigit():
                num = max(1, min(10, int(n_el.text.strip())))
        return [
            WorkspaceInfo(id=str(i), idx=i, name=str(i), output=str(output or ""), active=(i == 1), focused=(i == 1))
            for i in range(1, num + 1)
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

    def get_mouse_state(self) -> dict:
        st = default_mouse_state()
        root = _load_rc(self.config_path()).getroot()
        foc = root.find("focus")
        if foc is not None:
            fm = foc.find("followMouse")
            if fm is not None and fm.text:
                st["focus_follows_mouse"] = (fm.text.strip().lower() == "yes")
        lib = root.find("libinput")
        if lib is not None:
            dev = lib.find("device")
            if dev is not None:
                def _yn(tag: str) -> bool | None:
                    el = dev.find(tag)
                    return (el.text.strip().lower() == "yes") if (el is not None and el.text) else None
                for k, tag in (
                    ("left_handed", "leftHanded"),
                    ("natural_scroll", "naturalScroll"),
                    ("middle_emulation", "middleEmulation"),
                    ("tp_tap", "tap"),
                    ("tp_dwt", "disableWhileTyping"),
                ):
                    v = _yn(tag)
                    if v is not None:
                        st[k] = v
                st["tp_natural_scroll"] = st["natural_scroll"]
                st["tp_middle_emulation"] = st["middle_emulation"]
                el_sf = dev.find("scrollFactor")
                if el_sf is not None and el_sf.text:
                    try:
                        st["scroll_factor"] = float(el_sf.text.strip())
                    except ValueError:
                        pass
                el_as = dev.find("pointerSpeed")
                if el_as is not None and el_as.text:
                    try:
                        st["accel_speed"] = float(el_as.text.strip())
                    except ValueError:
                        pass
                el_ap = dev.find("accelProfile")
                if el_ap is not None and el_ap.text:
                    st["accel_profile"] = "flat" if el_ap.text.strip().lower() == "flat" else "adaptive"
        return st

    def set_mouse_option(self, key: str, value) -> tuple[bool, str]:
        tree = _load_rc(self.config_path())
        root = tree.getroot()
        yn = "yes" if bool(value) else "no"
        if key == "focus_follows_mouse":
            foc = _ensure_el(root, "focus")
            _ensure_el(foc, "followMouse").text = yn
        else:
            lib = _ensure_el(root, "libinput")
            dev = lib.find("device")
            if dev is None:
                dev = ET.SubElement(lib, "device", {"category": "default"})
            tag_map = {
                "left_handed": ("leftHanded", yn),
                "natural_scroll": ("naturalScroll", yn),
                "middle_emulation": ("middleEmulation", yn),
                "scroll_factor": ("scrollFactor", f"{float(value):.2f}"),
                "accel_speed": ("pointerSpeed", f"{float(value):.2f}"),
                "accel_profile": ("accelProfile", "flat" if str(value) == "flat" else "adaptive"),
                "tp_tap": ("tap", yn),
                "tp_dwt": ("disableWhileTyping", yn),
                "tp_natural_scroll": ("naturalScroll", yn),
                "tp_middle_emulation": ("middleEmulation", yn),
            }
            entry = tag_map.get(key)
            if not entry:
                return False, f"Labwc: unsupported mouse option '{key}'"
            _ensure_el(dev, entry[0]).text = entry[1]
        _save_rc(self.config_path(), tree)
        self.reload_config()
        return True, f"Labwc: {key} updated"

    def get_keyboard_state(self) -> dict:
        st = default_keyboard_state()
        root = _load_rc(self.config_path()).getroot()
        kbd = root.find("keyboard")
        if kbd is not None:
            for tag, k in (("repeatDelay", "repeat_delay"), ("repeatRate", "repeat_rate")):
                el = kbd.find(tag)
                if el is not None and el.text and el.text.strip().isdigit():
                    st[k] = int(el.text.strip())
            nl = kbd.find("numlock")
            if nl is not None and nl.text:
                st["numlock"] = (nl.text.strip().lower() == "on")
        env = _read_env(self._env_path())
        st["layout"] = env.get("XKB_DEFAULT_LAYOUT", "")
        st["variant"] = env.get("XKB_DEFAULT_VARIANT", "")
        st["options"] = env.get("XKB_DEFAULT_OPTIONS", "")
        return st

    def set_keyboard_option(self, key: str, value) -> tuple[bool, str]:
        if key in ("repeat_delay", "repeat_rate", "numlock"):
            tree = _load_rc(self.config_path())
            kbd = _ensure_el(tree.getroot(), "keyboard")
            if key == "repeat_delay":
                _ensure_el(kbd, "repeatDelay").text = str(int(value))
            elif key == "repeat_rate":
                _ensure_el(kbd, "repeatRate").text = str(int(value))
            elif key == "numlock":
                _ensure_el(kbd, "numlock").text = "on" if bool(value) else "off"
            _save_rc(self.config_path(), tree)
        elif key in ("layout", "variant", "options"):
            env = _read_env(self._env_path())
            env[f"XKB_DEFAULT_{key.upper()}"] = str(value or "")
            _write_env(self._env_path(), env)
        else:
            return False, f"Labwc: unsupported keyboard option '{key}'"
        self.reload_config()
        return True, f"Labwc: {key} updated"

    def get_shortcuts(self) -> list[dict]:
        root = _load_rc(self.config_path()).getroot()
        kbd = root.find("keyboard")
        if kbd is None:
            return []
        out: list[dict] = []
        for kb in kbd.findall("keybind"):
            key = str(kb.attrib.get("key") or "")
            act_el = kb.find("action")
            act = str(act_el.attrib.get("name") or "") if act_el is not None else ""
            if act_el is not None and act_el.attrib.get("command"):
                act = f"{act} {act_el.attrib.get('command')}"
            if key:
                out.append({"combo": key, "action": act, "source": "rc.xml", "line": 0})
        return out

    def get_autostarts(self) -> list[dict]:
        p = self._autostart_path()
        if not os.path.isfile(p):
            return []
        out: list[dict] = []
        for ln in open(p, "r", encoding="utf-8", errors="ignore"):
            s = ln.strip()
            if not s or s.startswith("#"):
                continue
            out.append({"cmd": s.rstrip("&").strip(), "enabled": True, "source": "autostart"})
        return out

    def add_autostart(self, cmd: str) -> tuple[bool, str]:
        p = self._autostart_path()
        os.makedirs(os.path.dirname(p), exist_ok=True)
        cur = open(p, "r", encoding="utf-8", errors="ignore").read() if os.path.isfile(p) else ""
        if cmd not in cur:
            with open(p, "w", encoding="utf-8") as f:
                f.write(cur.rstrip() + f"\n{cmd} &\n")
            os.chmod(p, 0o755)
        return True, f"Labwc: added autostart '{cmd}'"

    def apply_cursor(self, theme: str, size: int) -> tuple[bool, str]:
        env = _read_env(self._env_path())
        env["XCURSOR_THEME"] = str(theme)
        env["XCURSOR_SIZE"] = str(int(size))
        _write_env(self._env_path(), env)
        self.reload_config()
        return True, f"Labwc: cursor {theme} ({size}px)"

    def logout(self) -> bool:
        if shutil.which("labwc"):
            r = subprocess.run(["labwc", "--exit"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=2.0, check=False)
            if r.returncode == 0:
                return True
        return super().logout()

    def setup_integration(self, bar_bin: str = "nc-bar", force: bool = False, dry_run: bool = False) -> tuple[bool, str]:
        p = self._autostart_path()
        if dry_run:
            return True, f"(dry-run) Would update {p}"
        os.makedirs(os.path.dirname(p), exist_ok=True)
        cur = open(p, "r", encoding="utf-8", errors="ignore").read() if os.path.isfile(p) else ""
        lines = [ln for ln in cur.splitlines() if ln.strip()]
        if not any(bar_bin in ln for ln in lines):
            lines.append(f"{bar_bin} &")
        if not any("wallpaper restore" in ln for ln in lines):
            lines.append("nc-ctl wallpaper restore &")
        with open(p, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        os.chmod(p, 0o755)
        return True, f"Updated {p} (nc-bar + nc-matrix wallpaper)"
