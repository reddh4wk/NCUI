#!/usr/bin/env python3
"""River Wayland compositor backend (`riverctl` controls + lightweight status probe)."""

import shutil
import subprocess
import time

from core.compositors.base import CompositorBackend, WindowInfo, WorkspaceInfo


class RiverBackend(CompositorBackend):
    """Lightweight River backend using `riverctl` tag commands and `lswt` if present."""

    name = "river"

    def __init__(self, tags_count: int = 9) -> None:
        super().__init__()
        self._tags_count = max(1, min(32, int(tags_count)))
        self._focused_tag = 1
        self._last_title = ""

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
        return ""

    def focus_workspace(self, ws_ref: WorkspaceInfo | str | int) -> bool:
        try:
            tag_num = ws_ref.idx if isinstance(ws_ref, WorkspaceInfo) else int(ws_ref)
            mask = 1 << max(0, tag_num - 1)
            res = subprocess.run(["riverctl", "set-focused-tags", str(mask)], timeout=1.5)
            if res.returncode == 0:
                self._focused_tag = tag_num
                self._emit("workspaces")
                return True
        except Exception:
            pass
        return False

    def focus_window(self, win_id: str | int) -> bool:
        return False
