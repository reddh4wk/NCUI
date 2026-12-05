#!/usr/bin/env python3
"""NC-UI Multi-Compositor IPC & Compatibility Pack Loader (`core/compositors`)."""

import importlib
import importlib.util
import os
import pkgutil
import shutil
import subprocess

# Extend package __path__ so split compositor packs (`packages/nc-ui-compositors/nc-wm-*`)
# work seamlessly both in the monorepo and when installed into `/usr/lib/ncui/core/compositors`.
__path__ = pkgutil.extend_path(__path__, __name__)

from core.compositors.base import CompositorBackend, WindowInfo, WorkspaceInfo

KNOWN_COMPOSITOR_PACKS: tuple[str, ...] = (
    "niri",
    "sway",
    "hyprland",
    "river",
    "qtile",
    "wayfire",
    "labwc",
)

_BACKEND_CLASSES: dict[str, tuple[str, str]] = {
    "niri": ("core.compositors.niri", "NiriBackend"),
    "sway": ("core.compositors.sway", "SwayBackend"),
    "hyprland": ("core.compositors.hyprland", "HyprlandBackend"),
    "river": ("core.compositors.river", "RiverBackend"),
    "qtile": ("core.compositors.qtile", "QtileBackend"),
    "wayfire": ("core.compositors.wayfire", "WayfireBackend"),
    "labwc": ("core.compositors.labwc", "LabwcBackend"),
}

_BACKEND_SINGLETON: tuple[str, CompositorBackend] | None = None


def compositor_pack_name(kind: str) -> str:
    """Return split package name for compositor `kind` (e.g. `nc-wm-sway`)."""
    k = str(kind or "").strip().lower()
    return f"nc-wm-{k}" if k in _BACKEND_CLASSES else ""


def is_compositor_pack_installed(kind: str) -> bool:
    """Return True if the `nc-wm-<kind>` compatibility module is importable."""
    entry = _BACKEND_CLASSES.get(str(kind or "").strip().lower())
    if not entry:
        return False
    try:
        return importlib.util.find_spec(entry[0]) is not None
    except Exception:
        return False


def list_installed_compositor_packs() -> list[str]:
    """Return sorted list of compositor kinds whose `nc-wm-*` pack is installed."""
    return [k for k in KNOWN_COMPOSITOR_PACKS if is_compositor_pack_installed(k)]


def _probe_wm_proc() -> str:
    """Fallback WM check for bare tty1 sessions without XDG_CURRENT_DESKTOP."""
    uid = str(os.getuid())
    checks = (
        ("niri", "niri"),
        ("Hyprland", "hyprland"),
        ("sway", "sway"),
        ("river", "river"),
        ("qtile", "qtile"),
        ("wayfire", "wayfire"),
        ("labwc", "labwc"),
    )
    if not shutil.which("pgrep"):
        return ""
    for proc, kind in checks:
        try:
            r = subprocess.run(
                ["pgrep", "-u", uid, "-x", proc],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=0.4,
                check=False,
            )
            if r.returncode == 0:
                return kind
        except Exception:
            pass
    return ""


def detect_compositor() -> str:
    """Detect active Wayland compositor deterministically from runtime sockets/env."""
    if os.environ.get("NIRI_SOCKET"):
        return "niri"
    if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        return "hyprland"
    if os.environ.get("SWAYSOCK"):
        return "sway"
    cur_desk = " ".join(
        str(os.environ.get(k) or "") for k in ("XDG_CURRENT_DESKTOP", "XDG_SESSION_DESKTOP", "DESKTOP_SESSION")
    ).strip().lower()
    for key in KNOWN_COMPOSITOR_PACKS:
        if key in cur_desk:
            return key
    if os.environ.get("WAYLAND_DISPLAY"):
        found = _probe_wm_proc()
        if found:
            return found
    return "generic"


def detect_compositor_version() -> str:
    """Return human-readable active compositor name & version."""
    kind = detect_compositor()
    cmds = {
        "niri": ["niri", "--version"],
        "hyprland": ["Hyprland", "--version"],
        "sway": ["sway", "--version"],
        "river": ["river", "-version"],
        "qtile": ["qtile", "--version"],
        "wayfire": ["wayfire", "--version"],
        "labwc": ["labwc", "--version"],
    }
    cmd = cmds.get(kind)
    if cmd and shutil.which(cmd[0]):
        try:
            r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=0.8, check=False)
            line = (r.stdout or "").strip().splitlines()[0].strip() if (r.stdout or "").strip() else ""
            if line:
                if kind == "hyprland" and " built from " in line:
                    line = line.split(" built from ", 1)[0].strip()
                if kind in ("river", "qtile", "wayfire") and not line.lower().startswith(kind):
                    return f"{kind} {line}"
                return line
        except Exception:
            pass
    if kind != "generic":
        return kind
    return os.environ.get("XDG_CURRENT_DESKTOP") or os.environ.get("WAYLAND_DISPLAY") or "-"


def create_backend(kind: str | None = None) -> CompositorBackend:
    """Instantiate the compositor backend matching `kind` or auto-detected session."""
    resolved = str(kind or "").strip().lower() or detect_compositor()
    entry = _BACKEND_CLASSES.get(resolved)
    if entry:
        mod_name, cls_name = entry
        try:
            mod = importlib.import_module(mod_name)
            cls = getattr(mod, cls_name)
            return cls()
        except Exception:
            pass
    from core.compositors.generic import GenericBackend
    return GenericBackend()


def get_backend(kind: str | None = None, refresh: bool = False) -> CompositorBackend:
    """Return cached singleton compositor backend for UI/engine queries (no event stream)."""
    global _BACKEND_SINGLETON
    resolved = str(kind or "").strip().lower() or detect_compositor()
    if not refresh and _BACKEND_SINGLETON is not None and _BACKEND_SINGLETON[0] == resolved:
        return _BACKEND_SINGLETON[1]
    backend = create_backend(resolved)
    _BACKEND_SINGLETON = (resolved, backend)
    return backend


__all__ = [
    "CompositorBackend",
    "KNOWN_COMPOSITOR_PACKS",
    "WindowInfo",
    "WorkspaceInfo",
    "compositor_pack_name",
    "create_backend",
    "detect_compositor",
    "detect_compositor_version",
    "get_backend",
    "is_compositor_pack_installed",
    "list_installed_compositor_packs",
]
