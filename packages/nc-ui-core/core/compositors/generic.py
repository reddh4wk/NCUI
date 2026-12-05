#!/usr/bin/env python3
"""Fallback compositor backend when no dedicated `nc-wm-<name>` compatibility pack is active."""

from core.compositors.base import CompositorBackend, WindowInfo, WorkspaceInfo


class GenericBackend(CompositorBackend):
    """Safe fallback backend allowing NC-UI & nc-bar to run on any Wayland compositor."""

    name = "generic"
    display_name = "Wayland"
    capabilities = frozenset({"outputs"})

    def get_workspaces(self, output: str | None = None) -> list[WorkspaceInfo]:
        return []

    def get_active_window(self, output: str | None = None) -> WindowInfo | None:
        return None

    def get_focused_output(self) -> str:
        outs = self.get_outputs()
        return str(outs[0]["name"]) if outs else ""

    def focus_workspace(self, ws_ref: WorkspaceInfo | str | int) -> bool:
        return False

    def focus_window(self, win_id: str | int) -> bool:
        return False
