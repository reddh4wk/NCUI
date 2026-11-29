#!/usr/bin/env python3
"""Fallback compositor backend when no supported Wayland/X11 IPC is active."""

from core.compositors.base import CompositorBackend, WindowInfo, WorkspaceInfo


class GenericBackend(CompositorBackend):
    """Safe no-op backend allowing NC-UI & nc-bar to run on unsupported/headless hosts."""

    name = "generic"

    def get_workspaces(self, output: str | None = None) -> list[WorkspaceInfo]:
        return []

    def get_active_window(self, output: str | None = None) -> WindowInfo | None:
        return None

    def get_focused_output(self) -> str:
        return ""

    def focus_workspace(self, ws_ref: WorkspaceInfo | str | int) -> bool:
        return False

    def focus_window(self, win_id: str | int) -> bool:
        return False
