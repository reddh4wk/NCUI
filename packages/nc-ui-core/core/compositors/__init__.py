#!/usr/bin/env python3
"""NC-UI Multi-Compositor IPC Abstraction Layer (`core/compositors`)."""

import os
from core.compositors.base import CompositorBackend, WindowInfo, WorkspaceInfo


def detect_compositor() -> str:
    """Detect active Wayland/X11 compositor deterministically from runtime sockets/env."""
    if os.environ.get("NIRI_SOCKET"):
        return "niri"
    if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        return "hyprland"
    if os.environ.get("SWAYSOCK"):
        return "sway"
    if os.environ.get("I3SOCK"):
        return "i3"
    cur_desk = str(os.environ.get("XDG_CURRENT_DESKTOP") or "").strip().lower()
    if "niri" in cur_desk:
        return "niri"
    if "hyprland" in cur_desk:
        return "hyprland"
    if "sway" in cur_desk:
        return "sway"
    if "river" in cur_desk:
        return "river"
    if cur_desk == "i3" or "i3" in cur_desk:
        return "i3"
    return "generic"


def create_backend(kind: str | None = None) -> CompositorBackend:
    """Instantiate the compositor backend matching `kind` or auto-detected session."""
    resolved = str(kind or "").strip().lower() or detect_compositor()
    if resolved == "niri":
        from core.compositors.niri import NiriBackend
        return NiriBackend()
    if resolved == "hyprland":
        from core.compositors.hyprland import HyprlandBackend
        return HyprlandBackend()
    if resolved in ("sway", "i3"):
        from core.compositors.sway import SwayBackend
        return SwayBackend(kind=resolved)
    if resolved == "river":
        from core.compositors.river import RiverBackend
        return RiverBackend()
    from core.compositors.generic import GenericBackend
    return GenericBackend()


__all__ = [
    "CompositorBackend",
    "WindowInfo",
    "WorkspaceInfo",
    "create_backend",
    "detect_compositor",
]
