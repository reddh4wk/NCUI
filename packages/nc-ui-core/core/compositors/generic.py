#!/usr/bin/env python3
"""Fallback compositor backend when no dedicated `nc-wm-<name>` compatibility pack is active."""

from core.compositors.base import CompositorBackend


class GenericBackend(CompositorBackend):
    """Safe fallback backend allowing NC-UI & nc-bar to run on any Wayland compositor."""

    name = "generic"
    display_name = "Wayland"
    capabilities = frozenset({"outputs"})
