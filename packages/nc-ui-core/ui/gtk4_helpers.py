#!/usr/bin/env python3
"""Shared GTK4 + gtk4-layer-shell runtime & offscreen snapshot helpers."""

from __future__ import annotations

import ctypes
import io
import os
import shutil
import socket
import subprocess
import tempfile
import time

_LAYER_SHELL_PRELOADED = False


def init_gtk4_layer_shell() -> bool:
    """Preload `libgtk4-layer-shell.so.0` with `RTLD_GLOBAL` before GTK4 loads.

    Eliminates any need for `LD_PRELOAD` wrapper scripts on Wayland.
    Returns True if `Gtk4LayerShell` GI typelib is available.
    """
    global _LAYER_SHELL_PRELOADED
    if not _LAYER_SHELL_PRELOADED:
        for soname in ("libgtk4-layer-shell.so.0", "libgtk4-layer-shell.so"):
            try:
                ctypes.CDLL(soname, mode=ctypes.RTLD_GLOBAL)
                _LAYER_SHELL_PRELOADED = True
                break
            except OSError:
                continue
    import gi

    try:
        gi.require_version("Gtk", "4.0")
        gi.require_version("Gdk", "4.0")
        gi.require_version("Gtk4LayerShell", "1.0")
        from gi.repository import Gtk4LayerShell  # noqa: F401
        return True
    except (ImportError, ValueError):
        return False


def iter_children(widget) -> list:
    """Return immediate child widgets of any GTK4 container widget."""
    out = []
    if widget is None:
        return out
    ch = widget.get_first_child()
    while ch is not None:
        out.append(ch)
        ch = ch.get_next_sibling()
    return out


def clear_children(widget) -> None:
    """Remove all immediate children from a GTK4 container (`Box`, `ListBox`, `Grid`, `FlowBox`, etc.)."""
    if widget is None:
        return
    if hasattr(widget, "remove_all"):
        widget.remove_all()
        return
    has_remove = hasattr(widget, "remove")
    ch = widget.get_first_child()
    while ch is not None:
        nxt = ch.get_next_sibling()
        if has_remove:
            try:
                widget.remove(ch)
            except Exception:
                ch.unparent()
        else:
            ch.unparent()
        ch = nxt


def pixbuf_to_texture(pixbuf):
    """Convert a `GdkPixbuf.Pixbuf` to a `Gdk.Texture` for `Gtk.Picture`/`Gtk.Image`."""
    import gi

    gi.require_version("Gdk", "4.0")
    from gi.repository import Gdk

    return Gdk.Texture.new_for_pixbuf(pixbuf)


def cairo_surface_to_png_bytes(surface) -> bytes:
    """Encode a `cairo.ImageSurface` directly to PNG bytes (replaces `Gdk.pixbuf_get_from_surface`)."""
    buf = io.BytesIO()
    surface.write_to_png(buf)
    return buf.getvalue()


def pango_context_default():
    """Return a fresh `Pango.Context` from the default `PangoCairo` font map."""
    import gi

    gi.require_version("PangoCairo", "1.0")
    from gi.repository import PangoCairo

    return PangoCairo.font_map_get_default().create_context()


def scroll_is_mouse_wheel(controller) -> bool:
    """Return True if a `Gtk.EventControllerScroll` event came from a discrete mouse wheel."""
    import gi

    gi.require_version("Gdk", "4.0")
    from gi.repository import Gdk

    try:
        ev = controller.get_current_event()
        if ev is not None:
            dev = ev.get_device()
            if dev is not None and dev.get_source() == Gdk.InputSource.TOUCHPAD:
                return False
            if hasattr(ev, "get_unit"):
                return ev.get_unit() == Gdk.ScrollUnit.WHEEL
    except Exception:
        pass
    return True


def drain_events(max_iters: int = 120) -> None:
    """Pump pending iterations of the default `GLib.MainContext` without blocking."""
    from gi.repository import GLib

    ctx = GLib.MainContext.default()
    for _ in range(max_iters):
        if not ctx.pending():
            break
        ctx.iteration(False)


def wait_main_loop(ms: int) -> None:
    """Run a temporary `GLib.MainLoop` for `ms` milliseconds."""
    from gi.repository import GLib

    loop = GLib.MainLoop()
    GLib.timeout_add(max(1, int(ms)), lambda: (loop.quit(), False)[1])
    loop.run()


def spawn_broadway(start_display: int = 5, end_display: int = 35) -> tuple[subprocess.Popen | None, str]:
    """Start `gtk4-broadwayd` on a free TCP port (`8080 + N`) for offscreen GTK4 rendering."""
    bw_bin = shutil.which("gtk4-broadwayd")
    if not bw_bin:
        return None, ""
    chosen = start_display
    for disp_num in range(start_display, end_display):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", 8080 + disp_num))
                chosen = disp_num
                break
            except OSError:
                continue
    disp_str = f":{chosen}"
    proc = subprocess.Popen(
        [bw_bin, disp_str],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    deadline = time.monotonic() + 2.5
    port = 8080 + chosen
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.05):
                break
        except OSError:
            time.sleep(0.02)
    return proc, disp_str


def stop_broadway(proc: subprocess.Popen | None) -> None:
    """Terminate a spawned `gtk4-broadwayd` subprocess cleanly."""
    if proc is None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=1.0)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def _snapshot_widget_node(widget, width: int, height: int):
    """Build a `Gsk.RenderNode` for `widget` even under headless `gtk4-broadwayd`."""
    import gi

    gi.require_version("Gtk", "4.0")
    gi.require_version("Gdk", "4.0")
    gi.require_version("Gsk", "4.0")
    from gi.repository import Gtk

    paintable = Gtk.WidgetPaintable.new(widget)
    snap = Gtk.Snapshot.new()
    paintable.snapshot(snap, float(width), float(height))
    node = snap.to_node()
    if node is not None:
        return node
    parent = widget.get_parent()
    if parent is not None:
        snap2 = Gtk.Snapshot.new()
        parent.snapshot_child(widget, snap2)
        node = snap2.to_node()
        if node is not None:
            return node
    # Direct Gtk.Widget.do_snapshot fallback for top-level windows without frame clock
    snap3 = Gtk.Snapshot.new()
    widget.do_snapshot(widget, snap3) if hasattr(widget, "do_snapshot") else None
    return snap3.to_node()


def reset_pango_cairo_alpha(cr=None) -> None:
    """Clear Pango 1.58's cached `PangoCairoRenderer` singleton alpha override."""
    import cairo
    import gi

    gi.require_version("PangoCairo", "1.0")
    from gi.repository import PangoCairo

    ctx = cr
    if ctx is None:
        surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, 1, 1)
        ctx = cairo.Context(surf)
    lay = PangoCairo.create_layout(ctx)
    lay.set_text(" ", -1)
    ctx.save()
    ctx.set_source_rgba(0.0, 0.0, 0.0, 0.0)
    PangoCairo.show_layout(ctx, lay)
    ctx.restore()


def render_widget_to_cairo(widget, cr, width: int, height: int) -> bool:
    """Snapshot a realized GTK4 widget onto a Cairo context."""
    node = _snapshot_widget_node(widget, width, height)
    if node is None:
        return False
    reset_pango_cairo_alpha()
    node.draw(cr)
    return True


def render_widget_to_png(
    widget,
    out_path: str,
    width: int,
    height: int,
    *,
    dev_scale: int = 1,
    bg_draw_cb=None,
) -> tuple[int, int]:
    """Render a realized GTK4 widget to an atomic PNG file on disk."""
    import cairo

    w = max(1, int(width))
    h = max(1, int(height))
    sc = max(1, int(dev_scale))
    out_dir = os.path.dirname(os.path.abspath(out_path)) or "/tmp"
    os.makedirs(out_dir, exist_ok=True)

    surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, w * sc, h * sc)
    if sc > 1:
        surface.set_device_scale(float(sc), float(sc))
    cr = cairo.Context(surface)
    if callable(bg_draw_cb):
        bg_draw_cb(cr, w, h)

    if not render_widget_to_cairo(widget, cr, w, h):
        import gi

        gi.require_version("Gdk", "4.0")
        gi.require_version("Gsk", "4.0")
        gi.require_version("Graphene", "1.0")
        from gi.repository import Gdk, Graphene, Gsk

        disp = Gdk.Display.get_default()
        node = _snapshot_widget_node(widget, w, h)
        if node is not None and disp is not None:
            renderer = Gsk.CairoRenderer.new()
            renderer.realize_for_display(disp)
            try:
                rect = Graphene.Rect().init(0.0, 0.0, float(w), float(h))
                tex = renderer.render_texture(node, rect)
                if tex is not None:
                    raw = tex.save_to_png_bytes().get_data()
                    fg_surf = cairo.ImageSurface.create_from_png(io.BytesIO(raw))
                    cr.set_source_surface(fg_surf, 0.0, 0.0)
                    cr.paint()
            finally:
                renderer.unrealize()

    fd, tmp_png = tempfile.mkstemp(dir=out_dir, prefix=".nc_shot_", suffix=".png")
    os.close(fd)
    try:
        surface.write_to_png(tmp_png)
        os.replace(tmp_png, out_path)
    except Exception:
        try:
            os.unlink(tmp_png)
        except OSError:
            pass
        raise
    return w, h
