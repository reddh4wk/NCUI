#!/usr/bin/env python3
"""NC-UI Control Center Tab: Windows 365 Cloud PC & Multi-Monitor TTY Studio (`cc_windows_w365.py`)."""

from __future__ import annotations

from core.i18n import t
from core.privileges import build_privilege_modal_card
from panels.cc_engine_windows import build_w365_cards
from ui.canvas import Canvas
from ui.kit import feedback_cards


def _refresh_panel(cc_panel) -> None:
    if cc_panel and cc_panel.shell:
        cc_panel.shell.refresh_view()


def build_cards(cc_panel, canvas: Canvas) -> list:
    cols = canvas.inner_cols
    cards = feedback_cards("w365", "cc_w365.status_title") + build_privilege_modal_card(cc_panel, canvas)
    w365_cards, _ = build_w365_cards(
        canvas,
        cols,
        owner=cc_panel,
        uri_prefix="cc_w365",
        key_width=15,
        foot_key_width=13,
        session_title=t("cc_w365.card_session"),
        account_max_cols=max(28, cols - 34),
        side_emblem=True,
        show_tty_controls=True,
        show_custom_winsize=True,
        show_bg_ai=True,
        collapsible_key="w365_advanced",
        advanced_devices=True,
        map_height=220,
        font_scale=1.22,
        on_refresh=lambda: _refresh_panel(cc_panel),
    )
    cards.extend(w365_cards)
    return cards
