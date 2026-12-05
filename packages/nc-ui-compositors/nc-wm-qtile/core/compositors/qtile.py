#!/usr/bin/env python3
"""NC-UI Qtile (Wayland) Compatibility Pack (`nc-wm-qtile`)."""

import ast
import json
import os
import shutil
import subprocess
import time

from core.compositors.base import (
    CompositorBackend,
    WindowInfo,
    WorkspaceInfo,
    default_keyboard_state,
    default_mouse_state,
)


def _qtile_dir() -> str:
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip() or "~/.config"
    return os.path.join(os.path.expanduser(xdg), "qtile")


def _read_json(path: str) -> dict:
    if not os.path.isfile(path):
        return {}
    try:
        data = json.load(open(path, "r", encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _write_json(path: str, payload: dict) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
    os.replace(tmp, path)


class QtileBackend(CompositorBackend):
    """Qtile Wayland compatibility backend (`nc-wm-qtile`) via `qtile cmd-obj` + JSON state."""

    name = "qtile"
    display_name = "Qtile"
    capabilities = frozenset({
        "outputs",
        "dpms",
        "mouse",
        "keyboard",
        "autostart",
        "floating",
        "cursor",
        "workspaces",
        "windows",
        "setup",
    })

    def __init__(self) -> None:
        super().__init__()
        self._last_sig = ""

    def config_path(self) -> str:
        return os.path.join(_qtile_dir(), "ncui_compat.json")

    def _cmd_obj(self, *args: str) -> tuple[bool, str]:
        if not shutil.which("qtile"):
            return False, "qtile binary not found"
        try:
            r = subprocess.run(["qtile", "cmd-obj", *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=2.0, check=False)
            return r.returncode == 0, (r.stdout or "").strip()
        except Exception as e:
            return False, str(e)

    def _parse_py_literal(self, raw: str):
        if not raw:
            return None
        try:
            return ast.literal_eval(raw)
        except Exception:
            try:
                return json.loads(raw)
            except Exception:
                return None

    def reload_config(self) -> tuple[bool, str]:
        ok, out = self._cmd_obj("-o", "cmd", "-f", "reload_config")
        return ok, out or ("Qtile reloaded" if ok else "reload failed")

    def _run_stream_loop(self) -> None:
        while self._running:
            try:
                ok, out = self._cmd_obj("-o", "window", "-f", "info")
                if ok and out != self._last_sig:
                    self._last_sig = out
                    self._emit("window")
                    self._emit("workspaces")
            except Exception:
                pass
            time.sleep(1.5)

    def get_workspaces(self, output: str | None = None) -> list[WorkspaceInfo]:
        ok, out = self._cmd_obj("-o", "cmd", "-f", "groups")
        data = self._parse_py_literal(out) if ok else None
        if not isinstance(data, dict):
            return []
        res: list[WorkspaceInfo] = []
        for idx, (gname, info) in enumerate(data.items(), 1):
            if not isinstance(info, dict):
                continue
            scr = info.get("screen")
            res.append(WorkspaceInfo(
                id=str(gname),
                idx=idx,
                name=str(gname),
                output=str(output or ""),
                active=(scr is not None),
                focused=(scr == 0),
                windows=len(info.get("windows") or []),
            ))
        return res

    def list_windows(self) -> list[WindowInfo]:
        ok, out = self._cmd_obj("-o", "cmd", "-f", "windows")
        data = self._parse_py_literal(out) if ok else None
        if not isinstance(data, list):
            return []
        wins: list[WindowInfo] = []
        for w in data:
            if not isinstance(w, dict):
                continue
            wm_cls = w.get("wm_class") or []
            app_id = str(wm_cls[0] if isinstance(wm_cls, list) and wm_cls else (wm_cls or ""))
            wins.append(WindowInfo(
                id=str(w.get("id") or ""),
                title=str(w.get("name") or ""),
                app_id=app_id,
                workspace_id=str(w.get("group") or ""),
                x=int(w.get("x", 0) or 0),
                y=int(w.get("y", 0) or 0),
                width=int(w.get("width", 0) or 0),
                height=int(w.get("height", 0) or 0),
            ))
        return wins

    def get_active_window(self, output: str | None = None) -> WindowInfo | None:
        ok, out = self._cmd_obj("-o", "window", "-f", "info")
        w = self._parse_py_literal(out) if ok else None
        if not isinstance(w, dict):
            return None
        wm_cls = w.get("wm_class") or []
        app_id = str(wm_cls[0] if isinstance(wm_cls, list) and wm_cls else (wm_cls or ""))
        return WindowInfo(
            id=str(w.get("id") or ""),
            title=str(w.get("name") or ""),
            app_id=app_id,
            output=str(output or ""),
            workspace_id=str(w.get("group") or ""),
            x=int(w.get("x", 0) or 0),
            y=int(w.get("y", 0) or 0),
            width=int(w.get("width", 0) or 0),
            height=int(w.get("height", 0) or 0),
        )

    def get_focused_output(self) -> str:
        outs = self.get_outputs()
        return str(outs[0]["name"]) if outs else ""

    def focus_workspace(self, ws_ref: WorkspaceInfo | str | int) -> bool:
        name = ws_ref.name if isinstance(ws_ref, WorkspaceInfo) else str(ws_ref)
        ok, _ = self._cmd_obj("-o", "group", name, "-f", "toscreen")
        return ok

    def focus_window(self, win_id: str | int) -> bool:
        ok, _ = self._cmd_obj("-o", "window", str(win_id), "-f", "focus")
        return ok

    def get_mouse_state(self) -> dict:
        st = default_mouse_state()
        saved = _read_json(self.config_path()).get("mouse") or {}
        if isinstance(saved, dict):
            st.update({k: v for k, v in saved.items() if k in st})
        return st

    def set_mouse_option(self, key: str, value) -> tuple[bool, str]:
        cfg = _read_json(self.config_path())
        cfg.setdefault("mouse", {})[key] = value
        _write_json(self.config_path(), cfg)
        self.reload_config()
        return True, f"Qtile: {key} saved"

    def get_keyboard_state(self) -> dict:
        st = default_keyboard_state()
        saved = _read_json(self.config_path()).get("keyboard") or {}
        if isinstance(saved, dict):
            st.update({k: v for k, v in saved.items() if k in st})
        return st

    def set_keyboard_option(self, key: str, value) -> tuple[bool, str]:
        cfg = _read_json(self.config_path())
        cfg.setdefault("keyboard", {})[key] = value
        _write_json(self.config_path(), cfg)
        self.reload_config()
        return True, f"Qtile: {key} saved"

    def get_autostarts(self) -> list[dict]:
        items = _read_json(self.config_path()).get("autostart") or []
        return [x for x in items if isinstance(x, dict) and x.get("cmd")]

    def add_autostart(self, cmd: str) -> tuple[bool, str]:
        cfg = _read_json(self.config_path())
        items = list(cfg.get("autostart") or [])
        items.append({"cmd": cmd, "enabled": True, "source": "ncui_compat.json"})
        cfg["autostart"] = items
        _write_json(self.config_path(), cfg)
        return True, f"Qtile: added autostart '{cmd}'"

    def get_floating_rules(self) -> list[str]:
        return list(_read_json(self.config_path()).get("floating") or [])

    def toggle_floating_rule(self, app_id: str, enable: bool | None = None) -> tuple[bool, str]:
        cfg = _read_json(self.config_path())
        rules = list(cfg.get("floating") or [])
        want = (app_id not in rules) if enable is None else bool(enable)
        if want and app_id not in rules:
            rules.append(app_id)
        elif not want and app_id in rules:
            rules.remove(app_id)
        cfg["floating"] = rules
        _write_json(self.config_path(), cfg)
        self.reload_config()
        return True, f"Qtile: floating {'enabled' if want else 'disabled'} for {app_id}"

    def logout(self) -> bool:
        ok, _ = self._cmd_obj("-o", "cmd", "-f", "shutdown")
        return ok or super().logout()

    def setup_integration(self, bar_bin: str = "nc-bar", force: bool = False, dry_run: bool = False) -> tuple[bool, str]:
        cfg_py = os.path.join(_qtile_dir(), "config.py")
        if dry_run:
            return True, f"(dry-run) Would ensure nc-bar & nc-matrix autostart in {cfg_py}"
        if os.path.isfile(cfg_py):
            txt = open(cfg_py, "r", encoding="utf-8", errors="ignore").read()
            if "wallpaper" not in txt:
                txt = txt.rstrip() + '\n\n@hook.subscribe.startup_once\ndef _ncui_wallpaper():\n    subprocess.Popen(["nc-ctl", "wallpaper", "restore"])\n'
                with open(cfg_py, "w", encoding="utf-8") as f:
                    f.write(txt)
        return True, f"Configured Qtile autostart ({cfg_py})"
