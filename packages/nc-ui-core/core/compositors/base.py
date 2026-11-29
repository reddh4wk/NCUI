#!/usr/bin/env python3
"""Base interface and normalized data models for compositor IPC backends."""

from abc import ABC, abstractmethod
from dataclasses import dataclass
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
    """Normalized active/focused window snapshot."""

    id: str
    title: str = ""
    app_id: str = ""
    output: str = ""
    workspace_id: str = ""


class CompositorBackend(ABC):
    """Abstract IPC backend shared across Niri, Hyprland, Sway/i3, and River."""

    name: str = "generic"

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._listeners: list[Callable[[str], None]] = []
        self._running = False
        self._thread: threading.Thread | None = None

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

    def get_outputs(self) -> list[dict]:
        """Return active outputs with `{name, model, x, y, width, height}` when supported."""
        return []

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

    @abstractmethod
    def get_workspaces(self, output: str | None = None) -> list[WorkspaceInfo]:
        """Return ordered workspaces, optionally filtered to a single output."""

    @abstractmethod
    def get_active_window(self, output: str | None = None) -> WindowInfo | None:
        """Return currently focused window (or active window on `output`)."""

    @abstractmethod
    def get_focused_output(self) -> str:
        """Return connector name of the currently focused output (e.g. `DP-1`)."""

    @abstractmethod
    def focus_workspace(self, ws_ref: WorkspaceInfo | str | int) -> bool:
        """Focus a workspace by object, ID, index, or name."""

    @abstractmethod
    def focus_window(self, win_id: str | int) -> bool:
        """Focus a window by compositor ID."""
