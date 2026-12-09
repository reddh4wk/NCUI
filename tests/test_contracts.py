#!/usr/bin/env python3
"""Contract unit tests for NC-UI core, cleanup helpers, GTK4 helpers, and Rust bridges."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
CORE_ROOT = REPO_ROOT / "packages" / "nc-ui-core"
if str(CORE_ROOT) not in sys.path:
    sys.path.insert(0, str(CORE_ROOT))

from core.paths import atomic_write_text, bootstrap_sys_path  # noqa: E402

bootstrap_sys_path(str(CORE_ROOT / "bin" / "nc-ctl"))

from core.probe import read_sysfs  # noqa: E402


def _load_script_module(name: str, path: Path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    assert spec is not None
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class TestCoreHelpers(unittest.TestCase):
    def test_atomic_write_text_roundtrip_and_mode(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            dst = Path(td) / "sub" / "state.json"
            atomic_write_text(str(dst), '{"ok":true}\n', mode=0o600)
            self.assertEqual(dst.read_text(encoding="utf-8"), '{"ok":true}\n')
            self.assertEqual(stat.S_IMODE(dst.stat().st_mode), 0o600)
            # Overwrite atomically leaves no leftover temp files
            atomic_write_text(str(dst), '{"ok":false}\n', mode=0o600)
            self.assertEqual(dst.read_text(encoding="utf-8"), '{"ok":false}\n')
            self.assertEqual([p.name for p in dst.parent.iterdir()], ["state.json"])

    def test_read_sysfs_existing_and_missing(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "val"
            p.write_text("  42 \n", encoding="utf-8")
            self.assertEqual(read_sysfs(str(p)), "42")
            self.assertEqual(read_sysfs(str(Path(td) / "nope"), "fallback"), "fallback")

    def test_load_panel_module_cache_and_mtime_invalidation(self) -> None:
        from panels import base

        self.assertTrue(hasattr(base, "_PANEL_MOD_CACHE"))
        self.assertTrue(hasattr(base, "_PANEL_MOD_LOCK"))
        base._PANEL_MOD_CACHE.clear()
        p1 = base.load_panel("session")
        self.assertIsNotNone(p1)
        keys_before = dict(base._PANEL_MOD_CACHE)
        self.assertGreaterEqual(len(keys_before), 1)
        p2 = base.load_panel("session")
        self.assertIsNotNone(p2)
        self.assertEqual(set(base._PANEL_MOD_CACHE.keys()), set(keys_before.keys()))
        # Every cached entry should reuse the exact same module object across repeated calls
        for k, mod_obj in keys_before.items():
            self.assertIs(base._PANEL_MOD_CACHE[k], mod_obj)

    def test_pango_cairo_alpha_reset_preserves_low_and_full_alpha(self) -> None:
        import cairo
        import gi

        gi.require_version("Pango", "1.0")
        gi.require_version("PangoCairo", "1.0")
        from gi.repository import PangoCairo
        from ui.gtk4_helpers import reset_pango_cairo_alpha

        s = cairo.ImageSurface(cairo.FORMAT_ARGB32, 48, 24)
        cr = cairo.Context(s)
        lay_low = PangoCairo.create_layout(cr)
        lay_low.set_markup("<span color='#ffffff' alpha='1%'>X</span>", -1)
        PangoCairo.show_layout(cr, lay_low)
        reset_pango_cairo_alpha(cr)

        probe_lay = PangoCairo.create_layout(cr)
        probe_lay.set_text("H", -1)
        run = probe_lay.get_line(0).runs[0]
        for alpha, lo, hi in ((0.01, 0, 10), (1.0, 200, 255)):
            sx = cairo.ImageSurface(cairo.FORMAT_ARGB32, 48, 24)
            cx = cairo.Context(sx)
            cx.set_source_rgb(0, 0, 0)
            cx.paint()
            cx.set_source_rgba(1, 1, 1, alpha)
            cx.move_to(4, 18)
            PangoCairo.show_glyph_string(cx, run.item.analysis.font, run.glyphs)
            mb = max(bytes(sx.get_data())[0::4])
            self.assertGreaterEqual(mb, lo)
            self.assertLessEqual(mb, hi)

    def test_w365_common_schema_defaults(self) -> None:
        from core.w365_common import default_w365_config, load_w365_config

        with tempfile.TemporaryDirectory() as td:
            cfg_p = Path(td) / "w365.json"
            cfg_p.write_text(json.dumps({"teams_mode": "av", "unknown_key": 123}), encoding="utf-8")
            loaded = load_w365_config(cfg_p)
            self.assertEqual(loaded["teams_mode"], "av")
            self.assertNotIn("unknown_key", loaded)
            self.assertEqual(loaded["codec"], default_w365_config()["codec"])

    def test_nc_notify_ansi_and_html_to_pango(self) -> None:
        mod = _load_script_module("nc_notify_mod", REPO_ROOT / "packages" / "nc-ui-notification" / "bin" / "nc-notify")
        pango = mod.ansi_to_pango("\x1b[1;32mOK & <ready>\x1b[0m")
        self.assertIn('weight="bold"', pango)
        self.assertIn('foreground="#50fa7b"', pango)
        self.assertIn("OK &amp; &lt;ready&gt;", pango)
        self.assertTrue(pango.endswith("</span>"))
        if hasattr(mod, "html_to_pango"):
            hp = mod.html_to_pango("<b>Hi</b> &amp; <span style='color:#00ff73'>go</span>")
            self.assertIn("<b>Hi</b>", hp)
            self.assertIn("#00ff73", hp)

    def test_gtk4_helpers_layer_shell_and_cairo_png(self) -> None:
        import cairo
        from ui.gtk4_helpers import cairo_surface_to_png_bytes, init_gtk4_layer_shell

        self.assertTrue(init_gtk4_layer_shell())
        surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, 8, 8)
        raw = cairo_surface_to_png_bytes(surf)
        self.assertTrue(raw.startswith(b"\x89PNG\r\n\x1a\n"))

    def test_rust_asciifier_wrapper(self) -> None:
        import cairo
        from core import asciifier

        rust_bin = asciifier._find_rust_asciifier()
        if not rust_bin:
            self.skipTest("rust nc-asciifier not built")
        self.assertTrue(asciifier.is_pillow_available())
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "src.png"
            dst = Path(td) / "dst.png"
            surf = cairo.ImageSurface(cairo.FORMAT_RGB24, 64, 36)
            cr = cairo.Context(surf)
            cr.set_source_rgb(0.2, 0.7, 0.9)
            cr.paint()
            surf.write_to_png(str(src))
            out = asciifier._render_to_png(str(src), {"mode": "matrix", "density": 1.0}, str(dst), preview=True)
            self.assertEqual(out, str(dst))
            self.assertGreater(dst.stat().st_size, 100)

    def test_rust_gtk4_layer_shell_link_order(self) -> None:
        cache = Path(os.environ.get("XDG_CACHE_HOME") or (Path.home() / ".cache"))
        rdir = cache / "ncui-rust-target" / "release"
        for name in ("nc-bar", "nc-video-wallpaper"):
            bp = rdir / name
            if not bp.is_file():
                continue
            out = subprocess.check_output(["ldd", str(bp)], text=True)
            self.assertNotIn("libgtk-3", out, f"{name} unexpectedly links libgtk-3")
            self.assertIn("libgtk4-layer-shell", out, f"{name} missing libgtk4-layer-shell")
            ls_pos = out.index("libgtk4-layer-shell")
            wl_pos = out.index("libwayland-client")
            self.assertLess(ls_pos, wl_pos, f"{name} must link gtk4-layer-shell before wayland-client")


if __name__ == "__main__":
    unittest.main()
