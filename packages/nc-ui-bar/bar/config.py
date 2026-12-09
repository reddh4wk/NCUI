#!/usr/bin/env python3
"""Minimal pill-cache helper for legacy Waybar `nc-bar-agent` compatibility."""

import json
import os
import threading

from core.paths import atomic_write_text

PILL_CACHE_FILE = "/tmp/nc_bar_pills.json"
_PILL_CACHE_LOCK = threading.Lock()
_PILL_CACHE_MEM: dict[str, str] = {}


def save_pill_cache(panel_id: str, text: str) -> None:
    """Persist latest bar pill text atomically, skipping writes when unchanged in memory."""
    with _PILL_CACHE_LOCK:
        if _PILL_CACHE_MEM.get(panel_id) == text:
            return
        if not _PILL_CACHE_MEM and os.path.exists(PILL_CACHE_FILE):
            try:
                with open(PILL_CACHE_FILE, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                    if isinstance(loaded, dict):
                        _PILL_CACHE_MEM.update({str(k): str(v) for k, v in loaded.items()})
            except Exception:
                pass
            if _PILL_CACHE_MEM.get(panel_id) == text:
                return
        _PILL_CACHE_MEM[panel_id] = text
        try:
            atomic_write_text(PILL_CACHE_FILE, json.dumps(_PILL_CACHE_MEM))
        except Exception:
            pass
