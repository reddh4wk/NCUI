#!/usr/bin/env python3
"""NC-UI Bar Plugin & Popup — Writeback & Disk Sync Queue (`panels/plugin_disk_sync.py`)."""

from core.disk_sync import (
    collect_disk_sync_state,
    get_disk_sync_bar_mode,
)
from core.i18n import t
from ui.canvas import Canvas
from ui.disk_sync_widget import build_writeback_sync_card
from ui.kit import ActionBtn
from ui.markup import format_bytes_short
from panels.base import BasePanel

POPUP_COLS = 80


class Panel(BasePanel):
    """Popup and Waybar-compat pill provider for kernel writeback & disk sync telemetry."""

    id = "disk_sync"
    icon = "\uf0a0"
    hover_highlight = True
    refresh_ms = 1000

    def __init__(self, shell=None):
        self.title = t("disk_sync.popup_title") if shell is not None else self.id
        super().__init__(shell)

    def get_cols(self, force_expanded: bool = False) -> int:
        return POPUP_COLS

    def get_bar_pill(self) -> dict:
        st = collect_disk_sync_state()
        mode = get_disk_sync_bar_mode()
        active = bool(st.get("active"))
        if mode == "auto" and not active:
            return {"text": "", "tooltip": "", "class": "module-nc-empty"}
        if not active:
            return {"text": f"{self.icon} OK", "tooltip": t("disk_sync.idle_msg"), "class": "module-nc idle"}
        pend_s = format_bytes_short(st.get("pending_bytes") or 0)
        icon_c = "\uf287" if st.get("primary_usb") else self.icon
        if st.get("indeterminate"):
            txt = f"{icon_c} {pend_s}"
        else:
            txt = f"{icon_c} {float(st.get('progress_pct') or 0.0):.0f}% · {pend_s}"
        cls = "module-nc flushing sync-wait" if st.get("has_sync_waiter") else "module-nc flushing"
        return {"text": txt, "tooltip": pend_s, "class": cls}

    def build_cards(self, canvas: Canvas, force_expanded: bool = False) -> list:
        canvas.set_cols(POPUP_COLS)
        st = collect_disk_sync_state()

        hdr_acts = [
            ActionBtn("\uf021", "disk_sync:refresh", tone="neutral"),
            ActionBtn(t("disk_sync.open_disks_short"), "ui:open_settings:disks:overview", tone="neutral"),
            ActionBtn("\uf013", "ui:open_settings:bar:options", tone="neutral"),
        ]

        card = build_writeback_sync_card(
            canvas,
            st,
            compact=False,
            fixed_cols=POPUP_COLS,
            extra_actions=hdr_acts,
            always_show=True,
        )
        return [card]

    def on_link(self, uri: str) -> None:
        if uri == "disk_sync:refresh" and self.shell:
            self.shell.refresh_view()


def create_panel(panel_id: str, shell=None) -> BasePanel:
    return Panel(shell)
