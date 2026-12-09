#!/usr/bin/env python3
"""Vector Hero Banner widget for UI Settings (`ui/hero_banner.py`)."""

from __future__ import annotations

import os
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Pango", "1.0")
gi.require_version("PangoCairo", "1.0")
from gi.repository import Gtk, Pango, PangoCairo  # noqa: E402

try:
    gi.require_version("Rsvg", "2.0")
    from gi.repository import Rsvg  # noqa: E402
except (ImportError, ValueError):
    Rsvg = None

from core.config import THEME, hex_to_rgba_f  # noqa: E402
from core.i18n import t  # noqa: E402
from core.paths import CORE_ROOT, find_package_file  # noqa: E402
from ui.canvas import Canvas  # noqa: E402
from ui.kit import Box, get_semantic_palette  # noqa: E402
from ui.widgets import AsciiCard  # noqa: E402

_WORDMARK_BOX = (230.0, 1516.0, 1539.0, 392.0)
_EMBLEM_BOX = (248.0, 122.0, 1510.0, 1272.0)
_SVG_VIEWBOX = 2048.0
_SVG_HANDLE_CACHE: dict[str, object] = {}


def _find_logo_svg() -> str | None:
    """Locate bundled `logo.svg` cleanly across installed, split-package, or repo-root paths."""
    pkg = find_package_file("assets", "logo.svg")
    if pkg and os.path.isfile(pkg):
        return pkg
    local = os.path.join(CORE_ROOT, "assets", "logo.svg")
    if os.path.isfile(local):
        return local
    repo_root = os.path.abspath(os.path.join(CORE_ROOT, "..", "..", "logo.svg"))
    if os.path.isfile(repo_root):
        return repo_root
    return None


def _load_svg_handle():
    """Return cached Rsvg.Handle for `logo.svg`, or None if unavailable."""
    if Rsvg is None:
        return None
    path = _find_logo_svg()
    if not path:
        return None
    handle = _SVG_HANDLE_CACHE.get(path)
    if handle is None:
        handle = Rsvg.Handle.new_from_file(path)
        _SVG_HANDLE_CACHE[path] = handle
    return handle


def _draw_svg_crop(
    cr,
    handle,
    src_box: tuple[float, float, float, float],
    dst_box: tuple[float, float, float, float],
) -> None:
    """Render a sub-region of `logo.svg` centered inside `dst_box` via vector scaling."""
    if handle is None:
        return
    sx, sy, sw, sh = src_box
    dx, dy, dw, dh = dst_box
    if dw <= 1.0 or dh <= 1.0 or sw <= 1.0 or sh <= 1.0:
        return
    scale = min(dw / sw, dh / sh)
    ox = dx + (dw - sw * scale) * 0.5
    oy = dy + (dh - sh * scale) * 0.5
    cr.save()
    cr.rectangle(dx, dy, dw, dh)
    cr.clip()
    vp = Rsvg.Rectangle()
    vp.x = ox - sx * scale
    vp.y = oy - sy * scale
    vp.width = _SVG_VIEWBOX * scale
    vp.height = _SVG_VIEWBOX * scale
    handle.render_document(cr, vp)
    cr.restore()


class NcHeroBannerWidget(Gtk.DrawingArea):
    """Centered 3-column vector hero banner: `NC-UI` wordmark, tags/actions, eagle emblem."""

    def __init__(
        self,
        tags: tuple[str, ...],
        buttons: tuple[tuple[str, str, str], ...],
        base_pango_size: int,
        line_h: float,
        inset_x: float = 16.0,
    ) -> None:
        super().__init__()
        self._tags = tuple(tags)
        self._buttons = tuple(buttons)
        self._base_pango_size = max(1024, int(base_pango_size))
        self._line_h = max(12.0, float(line_h))
        self._inset_x = max(8.0, float(inset_x))
        self._hitboxes: list[tuple[float, float, float, float, str]] = []
        self._hover_uri: str | None = None

        self.set_size_request(-1, int(round(max(166.0, self._line_h * 8.6))))
        self.set_draw_func(self._on_draw)
        mot = Gtk.EventControllerMotion()
        mot.connect("motion", self._on_motion)
        mot.connect("leave", self._on_leave)
        self.add_controller(mot)
        click = Gtk.GestureClick()
        click.set_button(1)
        click.connect("released", self._on_button_release)
        self.add_controller(click)

    def sync_from(self, other: "NcHeroBannerWidget") -> None:
        if not isinstance(other, NcHeroBannerWidget):
            return
        self._tags = other._tags
        self._buttons = other._buttons
        self._base_pango_size = other._base_pango_size
        self._line_h = other._line_h
        self._inset_x = other._inset_x
        self.set_size_request(-1, int(round(max(166.0, self._line_h * 8.6))))
        self.queue_draw()

    def _hit_uri(self, x: float, y: float) -> str | None:
        for x0, y0, x1, y1, uri in self._hitboxes:
            if x0 <= x <= x1 and y0 <= y <= y1:
                return uri
        return None

    def _set_cursor(self, pointer: bool) -> None:
        if pointer:
            self.set_cursor_from_name("pointer")
        else:
            self.set_cursor(None)

    def _on_motion(self, _ctrl, x: float, y: float) -> None:
        uri = self._hit_uri(float(x), float(y))
        if uri != self._hover_uri:
            self._hover_uri = uri
            self._set_cursor(uri is not None)
            self.queue_draw()

    def _on_leave(self, _ctrl) -> None:
        if self._hover_uri is not None:
            self._hover_uri = None
            self._set_cursor(False)
            self.queue_draw()

    def _on_button_release(self, _gesture, _n_press: int, x: float, y: float) -> None:
        uri = self._hit_uri(float(x), float(y))
        if not uri:
            return
        card = self.get_ancestor(AsciiCard)
        on_link = getattr(card, "on_link", None) if card is not None else None
        if callable(on_link):
            on_link(uri)

    def _make_layout(self, pctx, fd: Pango.FontDescription, text: str) -> tuple[Pango.Layout, float, float]:
        lay = Pango.Layout.new(pctx)
        lay.set_font_description(fd)
        lay.set_text(text, -1)
        pw, ph = lay.get_pixel_size()
        return lay, float(pw), float(ph)

    def _on_draw(self, _w, cr, width: int, height: int) -> None:
        w, h = float(width), float(height)
        if w < 120.0 or h < 48.0:
            return

        pal = get_semantic_palette()
        typo = THEME.get("typography", {})
        ff = str(typo.get("font_family") or "Courier")
        pctx = self.get_pango_context()

        hero_pango_size = int(round(self._base_pango_size * 1.12))
        fd_reg = Pango.FontDescription()
        fd_reg.set_family(ff)
        fd_reg.set_size(hero_pango_size)
        fd_btn = fd_reg.copy()
        fd_btn.set_weight(Pango.Weight.SEMIBOLD)

        tag_lays = [self._make_layout(pctx, fd_reg, txt) for txt in self._tags]
        tag_line_h = max([lh for _, _, lh in tag_lays] + [self._line_h * 1.12])
        tag_gap_h = max(6.0, tag_line_h * 0.65)

        btn_parts = []
        btn_sep = "  "
        sep_w = self._make_layout(pctx, fd_reg, btn_sep)[1] if len(self._buttons) > 1 else 0.0
        for label, uri, tone in self._buttons:
            lay_l, wl, hl = self._make_layout(pctx, fd_btn, "[")
            lay_m, wm, hm = self._make_layout(pctx, fd_btn, label)
            lay_r, wr, hr = self._make_layout(pctx, fd_btn, "]")
            btn_parts.append((lay_l, wl, hl, lay_m, wm, hm, lay_r, wr, hr, uri, tone))

        btn_row_w = sum(bp[1] + bp[4] + bp[7] for bp in btn_parts) + sep_w * max(0, len(btn_parts) - 1)
        if btn_parts:
            btn_base = max(
                max(bp[0].get_baseline(), bp[3].get_baseline(), bp[6].get_baseline())
                for bp in btn_parts
            ) / Pango.SCALE
            btn_below = max(
                max(
                    bp[2] - bp[0].get_baseline() / Pango.SCALE,
                    bp[5] - bp[3].get_baseline() / Pango.SCALE,
                    bp[8] - bp[6].get_baseline() / Pango.SCALE,
                )
                for bp in btn_parts
            )
            btn_row_h = max(tag_line_h, btn_base + btn_below)
        else:
            btn_base = tag_line_h * 0.8
            btn_row_h = tag_line_h

        text_w = max([lw for _, lw, _ in tag_lays] + [btn_row_w, 1.0])
        text_h = len(tag_lays) * tag_line_h + tag_gap_h + btn_row_h

        wm_aspect = _WORDMARK_BOX[2] / _WORDMARK_BOX[3]
        emb_aspect = _EMBLEM_BOX[2] / _EMBLEM_BOX[3]

        pad_y = 6.0
        emb_h = max(136.0, h - 2.0 * pad_y)
        emb_w = emb_h * emb_aspect
        wm_h = min(h - 2.0 * pad_y, max(84.0, h * 0.56))
        wm_w = wm_h * wm_aspect

        avail_w = max(80.0, w - 2.0 * self._inset_x)
        gap = max(24.0, min(72.0, avail_w * 0.068))

        gfx_w = wm_w + emb_w
        if wm_w + text_w + emb_w + 2.0 * gap > avail_w and gfx_w > 1.0:
            gap = max(20.0, min(gap, (avail_w - text_w - gfx_w) * 0.5))
            rem = max(40.0, avail_w - text_w - 2.0 * gap)
            ratio = min(1.0, rem / gfx_w)
            wm_w *= ratio
            wm_h *= ratio
            emb_w *= ratio
            emb_h *= ratio

        block_w = wm_w + gap + text_w + gap + emb_w
        start_x = max(self._inset_x, (w - block_w) * 0.5)
        wm_x = start_x
        text_x = wm_x + wm_w + gap
        emb_x = text_x + text_w + gap

        handle = _load_svg_handle()
        _draw_svg_crop(cr, handle, _WORDMARK_BOX, (wm_x, (h - wm_h) * 0.5, wm_w, wm_h))
        _draw_svg_crop(cr, handle, _EMBLEM_BOX, (emb_x, (h - emb_h) * 0.5, emb_w, emb_h))

        text_y = max(2.0, (h - text_h) * 0.5)
        vr, vg, vb, _ = hex_to_rgba_f(pal["focus_val"])
        cr.set_source_rgba(vr, vg, vb, 1.0)
        for idx, (lay, _lw, _lh) in enumerate(tag_lays):
            cr.move_to(text_x, text_y + idx * tag_line_h)
            PangoCairo.show_layout(cr, lay)

        btn_y = text_y + len(tag_lays) * tag_line_h + tag_gap_h
        self._hitboxes = []
        bx = text_x
        sr, sg, sb, _ = hex_to_rgba_f(pal["structure"])
        hr, hg, hb, _ = hex_to_rgba_f(pal["focus"])
        for lay_l, wl, _hl, lay_m, wm, _hm, lay_r, wr, _hr, uri, tone in btn_parts:
            hovered = self._hover_uri == uri
            tone_key = "vitality" if tone == "apply" else "schema"
            lr, lg, lb, _ = (hr, hg, hb, 1.0) if hovered else hex_to_rgba_f(pal[tone_key])

            cr.set_source_rgba(sr, sg, sb, 1.0)
            cr.move_to(bx, btn_y + btn_base - lay_l.get_baseline() / Pango.SCALE)
            PangoCairo.show_layout(cr, lay_l)

            cr.set_source_rgba(lr, lg, lb, 1.0)
            cr.move_to(bx + wl, btn_y + btn_base - lay_m.get_baseline() / Pango.SCALE)
            PangoCairo.show_layout(cr, lay_m)

            cr.set_source_rgba(sr, sg, sb, 1.0)
            cr.move_to(bx + wl + wm, btn_y + btn_base - lay_r.get_baseline() / Pango.SCALE)
            PangoCairo.show_layout(cr, lay_r)

            bw = wl + wm + wr
            self._hitboxes.append((bx - 2.0, btn_y - 2.0, bx + bw + 2.0, btn_y + btn_row_h + 2.0, uri))
            bx += bw + sep_w


def build_hero_banner_card(canvas: Canvas) -> AsciiCard:
    """Build the UI Settings vector hero banner inside a continuous `Box` frame."""
    hdr = Box("", highlighted=False, open_bottom=True)
    foot = Box("", highlighted=False, open_top=True)
    inset_px = max(14.0, float(canvas.char_w) * 2.0)
    tags = (
        t("cc_settings.hero_tag_1"),
        t("cc_settings.hero_tag_2"),
        t("cc_settings.hero_tag_3"),
    )
    buttons = (
        (t("cc_settings.hero_online"), "cc:section:sysinfo", "neutral"),
        (t("cc_settings.hero_deterministic"), "cc:section:personalization:theme", "apply"),
    )
    banner = NcHeroBannerWidget(
        tags=tags,
        buttons=buttons,
        base_pango_size=int(canvas.base_pango_size),
        line_h=float(canvas.base_row_h_px),
        inset_x=inset_px,
    )
    return AsciiCard(hdr, canvas, embedded_widget=banner, footer_box_model=foot)
