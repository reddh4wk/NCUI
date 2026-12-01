#!/usr/bin/env python3
"""Multi-monitor LayerShell bar window with native keyboard focus navigation."""

import json
import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, Gtk

try:
    gi.require_version("GtkLayerShell", "0.1")
    from gi.repository import GtkLayerShell
    HAS_LAYER_SHELL = True
except ValueError:
    HAS_LAYER_SHELL = False

from bar.modules import build_module_widget
from core.config import get_bar_center_mode, get_bar_layout_style


class BarWindow(Gtk.Window):
    """Single-monitor LayerShell top/bottom bar matching Waybar CSS DOM and NC-UI focus."""

    def __init__(
        self,
        bar_cfg: dict,
        backend,
        monitor: Gdk.Monitor | None = None,
        output_name: str = "",
        on_focus_exit=None,
        on_last_target=None,
        offscreen: bool = False,
    ) -> None:
        super().__init__(title="nc-bar")
        self.bar_cfg = dict(bar_cfg or {})
        self.backend = backend
        self.monitor = monitor
        self.output_name = str(output_name or "")
        self._on_focus_exit = on_focus_exit
        self._on_last_target = on_last_target
        self._offscreen = bool(offscreen)

        self._kbd_focused = False
        self._focus_idx = -1
        self._focus_widget: Gtk.Widget | None = None
        self._modules: list[object] = []
        self._mod_cache: dict[str, tuple[str, Gtk.Widget]] = {}

        self.set_name("nc-bar")
        self.set_decorated(False)
        self.set_skip_taskbar_hint(True)
        self.set_skip_pager_hint(True)
        screen = self.get_screen()
        visual = screen.get_rgba_visual()
        if visual and screen.is_composited():
            self.set_visual(visual)

        if HAS_LAYER_SHELL and not self._offscreen:
            GtkLayerShell.init_for_window(self)
            GtkLayerShell.set_anchor(self, GtkLayerShell.Edge.LEFT, True)
            GtkLayerShell.set_anchor(self, GtkLayerShell.Edge.RIGHT, True)
            if self.monitor is not None:
                GtkLayerShell.set_monitor(self, self.monitor)
            self._apply_layer_shell_props()
            GtkLayerShell.auto_exclusive_zone_enable(self)
            GtkLayerShell.set_keyboard_mode(self, GtkLayerShell.KeyboardMode.NONE)

        height = int(self.bar_cfg.get("height") or 30)
        if height > 0:
            self.set_size_request(-1, height)

        spacing = int(self.bar_cfg.get("spacing") or 6)
        self.root_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=spacing)
        self.root_box.get_style_context().add_class("horizontal")
        self.left_half = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=spacing)
        self.right_half = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=spacing)
        self.left_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=spacing)
        self.left_box.get_style_context().add_class("modules-left")
        self.center_pre_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=spacing)
        self.center_pre_box.get_style_context().add_class("modules-center")
        self.center_pre_box.set_no_show_all(True)
        self.center_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=spacing)
        self.center_box.get_style_context().add_class("modules-center")
        self.center_post_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=spacing)
        self.center_post_box.get_style_context().add_class("modules-center")
        self.center_post_box.set_no_show_all(True)
        self.right_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=spacing)
        self.right_box.get_style_context().add_class("modules-right")

        self.left_half.pack_start(self.left_box, False, False, 0)
        self.left_half.pack_end(self.center_pre_box, False, False, 0)
        self.right_half.pack_start(self.center_post_box, False, False, 0)
        self.right_half.pack_end(self.right_box, False, False, 0)

        self.root_box.pack_start(self.left_half, True, True, 0)
        self.root_box.set_center_widget(self.center_box)
        self.root_box.pack_end(self.right_half, True, True, 0)
        self.add(self.root_box)

        self.add_events(Gdk.EventMask.KEY_PRESS_MASK | Gdk.EventMask.FOCUS_CHANGE_MASK)
        self.connect("key-press-event", self._on_key_press)
        self.connect("focus-out-event", self._on_focus_out)

        self.rebuild_modules()

    def _apply_layer_shell_props(self) -> None:
        """Apply LayerShell layer, edge anchors, and outer margins from `self.bar_cfg`."""
        if not (HAS_LAYER_SHELL and not self._offscreen):
            return
        layer_name = str(self.bar_cfg.get("layer") or "top").lower()
        layer = {
            "bottom": GtkLayerShell.Layer.BOTTOM,
            "overlay": GtkLayerShell.Layer.OVERLAY,
        }.get(layer_name, GtkLayerShell.Layer.TOP)
        GtkLayerShell.set_layer(self, layer)
        pos = str(self.bar_cfg.get("position") or "top").lower()
        is_bottom = (pos == "bottom")
        GtkLayerShell.set_anchor(self, GtkLayerShell.Edge.TOP, not is_bottom)
        GtkLayerShell.set_anchor(self, GtkLayerShell.Edge.BOTTOM, is_bottom)
        if get_bar_layout_style() == "docked":
            m_top = m_bot = m_left = m_right = 0
        elif is_bottom:
            m_top = 0
            m_bot = int(self.bar_cfg.get("margin-bottom") or self.bar_cfg.get("margin-top") or 0)
            m_left = int(self.bar_cfg.get("margin-left") or 0)
            m_right = int(self.bar_cfg.get("margin-right") or 0)
        else:
            m_top = int(self.bar_cfg.get("margin-top") or 0)
            m_bot = 0
            m_left = int(self.bar_cfg.get("margin-left") or 0)
            m_right = int(self.bar_cfg.get("margin-right") or 0)
        GtkLayerShell.set_margin(self, GtkLayerShell.Edge.TOP, m_top)
        GtkLayerShell.set_margin(self, GtkLayerShell.Edge.BOTTOM, m_bot)
        GtkLayerShell.set_margin(self, GtkLayerShell.Edge.LEFT, m_left)
        GtkLayerShell.set_margin(self, GtkLayerShell.Edge.RIGHT, m_right)

    def apply_config(self, new_cfg: dict) -> None:
        """Apply updated bar geometry, margins, spacing, and modules in-place."""
        self.bar_cfg = dict(new_cfg or {})
        self._apply_layer_shell_props()

        height = int(self.bar_cfg.get("height") or 30)
        if height > 0:
            self.set_size_request(-1, height)
            self.set_default_size(-1, height)
            try:
                cur_w, _cur_h = self.get_size()
                self.resize(max(1, cur_w), height)
            except Exception:
                pass
            self.queue_resize()

        spacing = int(self.bar_cfg.get("spacing") or 6)
        for box in (
            self.root_box,
            self.left_half,
            self.right_half,
            self.left_box,
            self.center_pre_box,
            self.center_box,
            self.center_post_box,
            self.right_box,
        ):
            box.set_spacing(spacing)

        self.rebuild_modules()

    def _split_center_modules(self, center_mods: list[str]) -> tuple[list[str], list[str], list[str]]:
        if get_bar_center_mode() == "block":
            return [], center_mods, []
        cal_idx = next((i for i, m in enumerate(center_mods) if m in ("custom/calendar", "clock")), -1)
        if cal_idx < 0:
            return [], center_mods, []
        return center_mods[:cal_idx], [center_mods[cal_idx]], center_mods[cal_idx + 1:]

    def rebuild_modules(self) -> None:
        self.exit_focus(notify=False)
        old_cache = dict(self._mod_cache)
        self._mod_cache.clear()
        old_mods = list(self._modules)

        for box in (self.left_box, self.center_pre_box, self.center_box, self.center_post_box, self.right_box):
            for ch in list(box.get_children()):
                box.remove(ch)
        self._modules.clear()

        left_mods = [str(m) for m in (self.bar_cfg.get("modules-left") or [])]
        center_mods = [str(m) for m in (self.bar_cfg.get("modules-center") or [])]
        right_mods = [str(m) for m in (self.bar_cfg.get("modules-right") or [])]
        pre_mods, anchor_mods, post_mods = self._split_center_modules(center_mods)

        for mod_list, container in (
            (left_mods, self.left_box),
            (pre_mods, self.center_pre_box),
            (anchor_mods, self.center_box),
            (post_mods, self.center_post_box),
            (right_mods, self.right_box),
        ):
            for mod_id in mod_list:
                sig = json.dumps(self.bar_cfg.get(mod_id) or {}, sort_keys=True, ensure_ascii=False)
                cached = old_cache.get(mod_id)
                if cached is not None and cached[0] == sig and mod_id not in self._mod_cache:
                    w = old_cache.pop(mod_id)[1]
                    if mod_id in ("niri/workspaces", "hyprland/workspaces", "sway/workspaces", "i3/workspaces", "river/tags") and hasattr(w, "refresh_now"):
                        w.refresh_now()
                else:
                    w = build_module_widget(
                        mod_id,
                        self.bar_cfg,
                        self.backend,
                        output_name=self.output_name,
                        on_change=self._refresh_focus_ring_after_layout,
                    )
                if w is None:
                    continue
                if mod_id not in self._mod_cache:
                    self._mod_cache[mod_id] = (sig, w)
                self._modules.append(w)
                container.pack_start(w, False, False, 0)

        active_set = set(self._modules)
        for _sig, old_w in old_cache.values():
            if old_w not in active_set:
                try:
                    old_w.destroy()
                except Exception:
                    pass
        for old_w in old_mods:
            if old_w not in active_set:
                try:
                    old_w.destroy()
                except Exception:
                    pass
        self.root_box.show_all()
        self.show_all()
        for flank_box in (self.center_pre_box, self.center_post_box):
            if flank_box.get_children():
                flank_box.show()
            else:
                flank_box.hide()

    def refresh_modules(self, mod_ids: list[str] | None = None) -> None:
        """Trigger immediate in-place data refresh on matching modules (or all if empty)."""
        wanted = {str(x).strip() for x in (mod_ids or []) if str(x).strip()}
        for m in self._modules:
            m_id = str(getattr(m, "module_id", "") or "")
            agent_id = str(getattr(m, "_agent_panel", "") or "")
            if not wanted or m_id in wanted or agent_id in wanted or (agent_id and f"custom/{agent_id}" in wanted):
                if hasattr(m, "refresh_now"):
                    m.refresh_now()

    def _collect_focus_items(self) -> list[tuple[str, Gtk.Widget, object]]:
        items: list[tuple[str, Gtk.Widget, object]] = []
        for m in self._modules:
            if hasattr(m, "get_focus_items"):
                items.extend(m.get_focus_items())
        return items

    def _clear_focus_css(self) -> None:
        if self._focus_widget is not None:
            try:
                self._focus_widget.get_style_context().remove_class("nc-kbd-focus")
            except Exception:
                pass
            self._focus_widget = None

    def _apply_focus_idx(self, idx: int) -> bool:
        items = self._collect_focus_items()
        if not items:
            self._clear_focus_css()
            self._focus_idx = -1
            return False
        clamped = idx % len(items)
        self._focus_idx = clamped
        _item_id, widget, _ctrl = items[clamped]
        self._clear_focus_css()
        self._focus_widget = widget
        widget.get_style_context().add_class("nc-kbd-focus")
        widget.queue_draw()
        return True

    def _refresh_focus_ring_after_layout(self) -> None:
        if not self._kbd_focused:
            return
        if self._focus_widget is not None and self._focus_widget.get_parent() is not None:
            return
        items = self._collect_focus_items()
        if items:
            self._apply_focus_idx(max(0, min(len(items) - 1, self._focus_idx)))

    @property
    def is_kbd_focused(self) -> bool:
        return self._kbd_focused

    def enter_focus(self, target_id: str = "custom/settings") -> bool:
        items = self._collect_focus_items()
        if not items:
            return False
        chosen_idx = 0
        want = str(target_id or "").strip()
        if want:
            exact = next((i for i, it in enumerate(items) if it[0] == want), -1)
            if exact < 0:
                exact = next((i for i, it in enumerate(items) if it[0].startswith(want)), -1)
            if exact >= 0:
                chosen_idx = exact
        self._kbd_focused = True
        if HAS_LAYER_SHELL and not self._offscreen:
            GtkLayerShell.set_keyboard_mode(self, GtkLayerShell.KeyboardMode.EXCLUSIVE)
        if not self._offscreen:
            self.present()
        return self._apply_focus_idx(chosen_idx)

    def exit_focus(self, notify: bool = True) -> None:
        was = self._kbd_focused
        self._kbd_focused = False
        self._focus_idx = -1
        self._clear_focus_css()
        if HAS_LAYER_SHELL and not self._offscreen:
            GtkLayerShell.set_keyboard_mode(self, GtkLayerShell.KeyboardMode.NONE)
        if was and notify and callable(self._on_focus_exit):
            self._on_focus_exit()

    def trigger_signal(self, sig_num: int) -> None:
        for m in self._modules:
            if hasattr(m, "trigger_signal"):
                m.trigger_signal(sig_num)

    def _on_focus_out(self, *_args) -> bool:
        if self._kbd_focused:
            self.exit_focus()
        return False

    def _activate_item(self, item_id: str, ctrl, secondary: bool = False) -> None:
        if callable(self._on_last_target):
            base_id = item_id.split(":", 1)[0] if item_id.startswith("niri/workspaces:") else item_id
            self._on_last_target(base_id)
        self.exit_focus()
        if secondary:
            ctrl.trigger_secondary(via_kbd=True)
        else:
            ctrl.trigger_primary(via_kbd=True)

    def _on_key_press(self, _widget, event) -> bool:
        if not self._kbd_focused:
            return False
        kv = event.keyval
        is_shift = bool(event.state & Gdk.ModifierType.SHIFT_MASK)
        is_ctrl = bool(event.state & Gdk.ModifierType.CONTROL_MASK)
        is_alt = bool(event.state & Gdk.ModifierType.MOD1_MASK)

        if kv == Gdk.KEY_Escape:
            self.exit_focus()
            return True

        if (kv == Gdk.KEY_slash and not is_shift and not is_alt) or (is_ctrl and kv in (Gdk.KEY_f, Gdk.KEY_F)):
            self.exit_focus()
            import os
            import sys
            from core import probe
            from core.paths import CORE_ROOT, find_bin

            nc_ctl = find_bin("nc-ctl") or os.path.join(CORE_ROOT, "bin", "nc-ctl")
            probe.spawn_bg([sys.executable, nc_ctl, "settings", "--kbd", "--search"])
            return True

        items = self._collect_focus_items()
        if not items:
            self.exit_focus()
            return True

        if kv in (Gdk.KEY_Right, Gdk.KEY_KP_Right) or (kv in (Gdk.KEY_Tab, Gdk.KEY_KP_Tab) and not is_shift):
            self._apply_focus_idx(self._focus_idx + 1)
            return True
        if kv in (Gdk.KEY_Left, Gdk.KEY_KP_Left) or kv == Gdk.KEY_ISO_Left_Tab or (kv in (Gdk.KEY_Tab, Gdk.KEY_KP_Tab) and is_shift):
            self._apply_focus_idx(self._focus_idx - 1)
            return True
        if kv in (Gdk.KEY_Home, Gdk.KEY_KP_Home):
            self._apply_focus_idx(0)
            return True
        if kv in (Gdk.KEY_End, Gdk.KEY_KP_End):
            self._apply_focus_idx(len(items) - 1)
            return True

        if 0 <= self._focus_idx < len(items):
            item_id, _w, ctrl = items[self._focus_idx]
            if kv in (Gdk.KEY_Return, Gdk.KEY_KP_Enter, Gdk.KEY_space):
                self._activate_item(item_id, ctrl, secondary=is_shift)
                return True
            pos = str(self.bar_cfg.get("position") or "top").lower()
            open_kv = (Gdk.KEY_Up, Gdk.KEY_KP_Up) if pos == "bottom" else (Gdk.KEY_Down, Gdk.KEY_KP_Down)
            if kv in open_kv and not (hasattr(ctrl, "has_scroll_action") and ctrl.has_scroll_action()):
                self._activate_item(item_id, ctrl, secondary=False)
                return True
            if kv == Gdk.KEY_Menu:
                ctrl.trigger_secondary(via_kbd=True)
                return True
            if kv in (Gdk.KEY_plus, Gdk.KEY_equal, Gdk.KEY_KP_Add, Gdk.KEY_Up, Gdk.KEY_KP_Up):
                ctrl.trigger_scroll("up")
                return True
            if kv in (Gdk.KEY_minus, Gdk.KEY_KP_Subtract, Gdk.KEY_Down, Gdk.KEY_KP_Down):
                ctrl.trigger_scroll("down")
                return True
        return True
