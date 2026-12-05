#!/usr/bin/env python3
"""NC-UI River Compatibility Pack (`nc-wm-river`): riverctl live controls & `~/.config/river/ncui.sh`."""

import os
import re
import shlex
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


def _river_dir() -> str:
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip() or "~/.config"
    return os.path.join(os.path.expanduser(xdg), "river")


def _read_text(path: str) -> str:
    if not os.path.isfile(path):
        return ""
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            return f.read()
    except OSError:
        return ""


def _write_text(path: str, content: str, executable: bool = False) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(content)
    if executable:
        os.chmod(tmp, 0o755)
    os.replace(tmp, path)


def _upsert_sh(path: str, tag: str, line: str | None) -> None:
    marker = f"# ncui:{tag}"
    lines = _read_text(path).splitlines()
    if not lines or not lines[0].startswith("#!"):
        lines = ["#!/bin/sh", "# Managed by NC-UI (nc-wm-river)"] + [ln for ln in lines if ln.strip()]
    kept = [ln for ln in lines if marker not in ln]
    if line is not None:
        kept.append(f"{line} {marker}")
    _write_text(path, "\n".join(kept).rstrip() + "\n", executable=True)


class RiverBackend(CompositorBackend):
    """River Wayland compatibility backend (`nc-wm-river`)."""

    name = "river"
    display_name = "River"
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
        "workspaces",
        "setup",
    })

    def __init__(self, tags_count: int = 9) -> None:
        super().__init__()
        self._tags_count = max(1, min(32, int(tags_count)))
        self._focused_tag = 1
        self._last_title = ""

    def config_path(self) -> str:
        return os.path.join(_river_dir(), "ncui.sh")

    def _init_path(self) -> str:
        return os.path.join(_river_dir(), "init")

    def _ensure_sourced(self) -> None:
        ncui_sh = self.config_path()
        if not os.path.isfile(ncui_sh):
            _write_text(ncui_sh, "#!/bin/sh\n# Managed by NC-UI (nc-wm-river)\n", executable=True)
        init_p = self._init_path()
        txt = _read_text(init_p)
        if "ncui.sh" not in txt:
            base = txt.rstrip() if txt.strip() else "#!/bin/sh"
            _write_text(init_p, base + '\n[ -x "$HOME/.config/river/ncui.sh" ] && "$HOME/.config/river/ncui.sh" &\n', executable=True)

    def _riverctl(self, *args: str) -> tuple[bool, str]:
        if not shutil.which("riverctl"):
            return False, "riverctl not found"
        r = subprocess.run(["riverctl", *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=2.0, check=False)
        if r.returncode == 0:
            return True, "OK"
        return False, (r.stderr or r.stdout or "riverctl failed").strip()

    def _run_stream_loop(self) -> None:
        has_lswt = shutil.which("lswt") is not None
        while self._running:
            if has_lswt:
                try:
                    r = subprocess.run(["lswt"], capture_output=True, text=True, timeout=1.0)
                    title = ""
                    for ln in (r.stdout or "").splitlines():
                        if "*" in ln:
                            title = ln.split("*", 1)[-1].strip()
                            break
                    if title != self._last_title:
                        self._last_title = title
                        self._emit("window")
                except Exception:
                    pass
            time.sleep(1.0)

    def get_workspaces(self, output: str | None = None) -> list[WorkspaceInfo]:
        return [
            WorkspaceInfo(
                id=str(t_idx),
                idx=t_idx,
                name=str(t_idx),
                output=str(output or ""),
                active=(t_idx == self._focused_tag),
                focused=(t_idx == self._focused_tag),
            )
            for t_idx in range(1, self._tags_count + 1)
        ]

    def get_active_window(self, output: str | None = None) -> WindowInfo | None:
        if not self._last_title:
            return None
        return WindowInfo(id="river-focused", title=self._last_title, output=str(output or ""))

    def get_focused_output(self) -> str:
        outs = self.get_outputs()
        return str(outs[0]["name"]) if outs else ""

    def focus_workspace(self, ws_ref: WorkspaceInfo | str | int) -> bool:
        try:
            tag_num = ws_ref.idx if isinstance(ws_ref, WorkspaceInfo) else int(ws_ref)
            mask = 1 << max(0, tag_num - 1)
            ok, _ = self._riverctl("set-focused-tags", str(mask))
            if ok:
                self._focused_tag = tag_num
                self._emit("workspaces")
                return True
        except Exception:
            pass
        return False

    def focus_window(self, win_id: str | int) -> bool:
        return False

    def reload_config(self) -> tuple[bool, str]:
        p = self.config_path()
        if os.path.isfile(p):
            r = subprocess.run(["sh", p], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=3.0, check=False)
            return r.returncode == 0, (r.stderr or "River config reloaded").strip()
        return False, "ncui.sh not found"

    # ── Mouse / Touchpad ──────────────────────────────────────────────────────

    def get_mouse_state(self) -> dict:
        st = default_mouse_state()
        txt = _read_text(self.config_path())
        for key, pat in (
            ("left_handed", r"left-handed\s+(enabled|disabled)"),
            ("natural_scroll", r"pointer-\*\s+natural-scroll\s+(enabled|disabled)"),
            ("middle_emulation", r"pointer-\*\s+middle-emulation\s+(enabled|disabled)"),
            ("tp_tap", r"touchpad-\*\s+tap\s+(enabled|disabled)"),
            ("tp_dwt", r"touchpad-\*\s+disable-while-typing\s+(enabled|disabled)"),
            ("tp_natural_scroll", r"touchpad-\*\s+natural-scroll\s+(enabled|disabled)"),
            ("tp_middle_emulation", r"touchpad-\*\s+middle-emulation\s+(enabled|disabled)"),
        ):
            m = re.search(pat, txt)
            if m:
                st[key] = (m.group(1) == "enabled")
        m_ffm = re.search(r"focus-follows-cursor\s+(normal|disabled)", txt)
        if m_ffm:
            st["focus_follows_mouse"] = (m_ffm.group(1) == "normal")
        m_sf = re.search(r"scroll-factor\s+([0-9.]+)", txt)
        if m_sf:
            st["scroll_factor"] = float(m_sf.group(1))
        m_as = re.search(r"pointer-accel\s+(-?[0-9.]+)", txt)
        if m_as:
            st["accel_speed"] = float(m_as.group(1))
        m_ap = re.search(r"accel-profile\s+(flat|adaptive)", txt)
        if m_ap:
            st["accel_profile"] = m_ap.group(1)
        return st

    def set_mouse_option(self, key: str, value) -> tuple[bool, str]:
        self._ensure_sourced()
        en = "enabled" if bool(value) else "disabled"
        mapping = {
            "left_handed": ("input", "pointer-*", "left-handed", en),
            "natural_scroll": ("input", "pointer-*", "natural-scroll", en),
            "middle_emulation": ("input", "pointer-*", "middle-emulation", en),
            "focus_follows_mouse": ("focus-follows-cursor", "normal" if bool(value) else "disabled"),
            "scroll_factor": ("input", "pointer-*", "scroll-factor", f"{float(value):.2f}"),
            "accel_speed": ("input", "pointer-*", "pointer-accel", f"{float(value):.2f}"),
            "accel_profile": ("input", "pointer-*", "accel-profile", "flat" if str(value) == "flat" else "adaptive"),
            "tp_tap": ("input", "touchpad-*", "tap", en),
            "tp_dwt": ("input", "touchpad-*", "disable-while-typing", en),
            "tp_natural_scroll": ("input", "touchpad-*", "natural-scroll", en),
            "tp_middle_emulation": ("input", "touchpad-*", "middle-emulation", en),
        }
        args = mapping.get(key)
        if not args:
            return False, f"River: unsupported mouse option '{key}'"
        cmd_line = "riverctl " + " ".join(shlex.quote(a) for a in args)
        _upsert_sh(self.config_path(), f"mouse:{key}", cmd_line)
        ok, err = self._riverctl(*args)
        return (True, f"River: {key} updated") if ok else (True, f"River: saved {key} ({err})")

    # ── Keyboard ──────────────────────────────────────────────────────────────

    def get_keyboard_state(self) -> dict:
        st = default_keyboard_state()
        txt = _read_text(self.config_path())
        m_rep = re.search(r"set-repeat\s+(\d+)\s+(\d+)", txt)
        if m_rep:
            st["repeat_rate"] = int(m_rep.group(1))
            st["repeat_delay"] = int(m_rep.group(2))
        m_lay = re.search(r"keyboard-layout\s+([^\n#]+)", txt)
        if m_lay:
            raw = m_lay.group(1).strip()
            parts = shlex.split(raw)
            if parts:
                st["layout"] = parts[-1]
        return st

    def set_keyboard_option(self, key: str, value) -> tuple[bool, str]:
        self._ensure_sourced()
        st = self.get_keyboard_state()
        if key in ("repeat_delay", "repeat_rate"):
            st[key] = int(value)
            args = ("set-repeat", str(st["repeat_rate"]), str(st["repeat_delay"]))
            _upsert_sh(self.config_path(), "kbd:repeat", "riverctl " + " ".join(args))
            self._riverctl(*args)
            return True, f"River: repeat {st['repeat_rate']}Hz / {st['repeat_delay']}ms"
        if key in ("layout", "variant", "options"):
            st[key] = str(value or "")
            args_list = ["keyboard-layout"]
            if st.get("options"):
                args_list.extend(["-options", st["options"]])
            if st.get("variant"):
                args_list.extend(["-variant", st["variant"]])
            args_list.append(st.get("layout") or "us")
            _upsert_sh(self.config_path(), "kbd:layout", "riverctl " + " ".join(shlex.quote(a) for a in args_list))
            self._riverctl(*args_list)
            return True, f"River: layout {st.get('layout') or 'us'}"
        return False, f"River: unsupported keyboard option '{key}'"

    # ── Shortcuts / Autostart / Floating / Cursor / Theme / Logout / Setup ────

    def get_shortcuts(self) -> list[dict]:
        out: list[dict] = []
        for p in (self._init_path(), self.config_path()):
            for idx, ln in enumerate(_read_text(p).splitlines(), 1):
                m = re.match(r"^\s*riverctl\s+map\s+normal\s+(\S+)\s+(\S+)\s+(.+)$", ln)
                if m:
                    act = re.sub(r"\s*#\s*ncui:.*$", "", m.group(3)).strip()
                    out.append({"combo": f"{m.group(1)}+{m.group(2)}", "action": act, "source": os.path.basename(p), "line": idx})
        return out

    def get_autostarts(self) -> list[dict]:
        out: list[dict] = []
        for p in (self._init_path(), self.config_path()):
            for ln in _read_text(p).splitlines():
                s = ln.strip()
                if s.endswith("&") and not s.startswith("#"):
                    out.append({"cmd": re.sub(r"\s*#\s*ncui:.*$", "", s).rstrip("&").strip(), "enabled": True, "source": os.path.basename(p)})
        return out

    def add_autostart(self, cmd: str) -> tuple[bool, str]:
        self._ensure_sourced()
        tag = f"exec:{abs(hash(cmd)) % 1000000}"
        _upsert_sh(self.config_path(), tag, f"{cmd} &")
        return True, f"River: added autostart '{cmd}'"

    def get_floating_rules(self) -> list[str]:
        rules: list[str] = []
        for p in (self._init_path(), self.config_path()):
            for m in re.finditer(r"rule-add\s+-app-id\s+['\"]?([^'\"\s]+)['\"]?\s+float", _read_text(p)):
                if m.group(1) not in rules:
                    rules.append(m.group(1))
        return rules

    def toggle_floating_rule(self, app_id: str, enable: bool | None = None) -> tuple[bool, str]:
        self._ensure_sourced()
        cur = app_id in self.get_floating_rules()
        want = (not cur) if enable is None else bool(enable)
        _upsert_sh(self.config_path(), f"float:{app_id}", f"riverctl rule-add -app-id {shlex.quote(app_id)} float" if want else None)
        if want:
            self._riverctl("rule-add", "-app-id", app_id, "float")
        return True, f"River: floating {'enabled' if want else 'disabled'} for {app_id}"

    def apply_cursor(self, theme: str, size: int) -> tuple[bool, str]:
        self._ensure_sourced()
        _upsert_sh(self.config_path(), "cursor", f"riverctl xcursor-theme {shlex.quote(theme)} {int(size)}")
        self._riverctl("xcursor-theme", str(theme), str(int(size)))
        return True, f"River: cursor {theme} ({size}px)"

    def is_theme_applied(self) -> bool:
        return "# ncui:theme:" in _read_text(self.config_path())

    def apply_theme(self, theme_spec: dict) -> tuple[bool, str]:
        self._ensure_sourced()
        accent = "0x" + str(theme_spec.get("accent") or "#00f0ff").lstrip("#")
        inactive = "0x" + str(theme_spec.get("inactive") or "#30363d").lstrip("#")
        border = int(theme_spec.get("border", 2) or 2)
        for tag, args in (
            ("theme:focused", ("border-color-focused", accent)),
            ("theme:unfocused", ("border-color-unfocused", inactive)),
            ("theme:width", ("border-width", str(border))),
        ):
            _upsert_sh(self.config_path(), tag, "riverctl " + " ".join(args))
            self._riverctl(*args)
        return True, "River theme synced"

    def logout(self) -> bool:
        ok, _ = self._riverctl("exit")
        return ok or super().logout()

    def setup_integration(self, bar_bin: str = "nc-bar", force: bool = False, dry_run: bool = False) -> tuple[bool, str]:
        if dry_run:
            return True, f"(dry-run) Would link {self.config_path()}"
        self._ensure_sourced()
        _upsert_sh(self.config_path(), "autostart:bar", f"pgrep -u $(id -u) -f {shlex.quote(bar_bin)} >/dev/null || {bar_bin} &")
        _upsert_sh(self.config_path(), "autostart:wallpaper", "nc-ctl wallpaper restore &")
        return True, f"Linked {self.config_path()} (nc-bar + nc-matrix wallpaper)"
