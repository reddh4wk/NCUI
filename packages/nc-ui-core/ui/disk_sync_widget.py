#!/usr/bin/env python3
"""Shared Cairo Writeback & Sync Queue visual widget (`ui/disk_sync_widget.py`)."""

import math
import time
import cairo
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("GLib", "2.0")
gi.require_version("Pango", "1.0")
gi.require_version("PangoCairo", "1.0")
from gi.repository import GLib, Gtk, Pango, PangoCairo  # noqa: E402

from core.config import THEME, get_bar_pill_style, hex_to_rgba_f  # noqa: E402
from core.disk_sync import format_eta  # noqa: E402
from core.i18n import t  # noqa: E402
from ui.canvas import rounded_rect_path  # noqa: E402
from ui.kit import Badge, Box, StateBadge, Txt, get_semantic_palette  # noqa: E402
from ui.markup import format_bytes_short  # noqa: E402
from ui.widgets import AsciiCard  # noqa: E402


def draw_vector_sync_bar(
    cr,
    x: float,
    y: float,
    w: float,
    h: float,
    pct: float,
    *,
    active: bool,
    indeterminate: bool,
    phase: float,
    pal: dict[str, str],
    pill_style: str = "pill",
    show_glaze: bool = True,
    hovered: bool = False,
) -> None:
    """Paint a pure-Cairo height-adaptive vector writeback bar (zero ASCII chars)."""
    if w < 6.0 or h < 4.0:
        return
    rad = {
        "pill": h / 2.0,
        "rounded": min(4.0, h / 2.0),
        "flat": min(2.5, h / 2.0),
        "sharp": 0.0,
    }.get(pill_style, 0.0)

    # Recessed track
    rounded_rect_path(cr, x + 0.5, y + 0.5, w - 1.0, h - 1.0, rad)
    tr_r, tr_g, tr_b, _ = hex_to_rgba_f(pal["structure_bg"])
    cr.set_source_rgba(tr_r, tr_g, tr_b, 0.85 if active else 0.72)
    cr.fill_preserve()

    brd_hex = pal["attention_soft"] if active else (pal["focus_val"] if hovered else pal["schema"])
    br_r, br_g, br_b, _ = hex_to_rgba_f(brd_hex)
    cr.set_source_rgba(br_r, br_g, br_b, 0.82 if hovered else (0.55 if active else 0.65))
    cr.set_line_width(1.0)
    cr.stroke()

    if not active:
        dot_r = min(max(1.5, h * 0.16), 3.0)
        vr, vg, vb, _ = hex_to_rgba_f(pal["vitality"])
        if hovered:
            cr.set_source_rgba(vr, vg, vb, 0.28)
            cr.new_sub_path()
            cr.arc(x + h * 0.5, y + h * 0.5, dot_r + 1.8, 0.0, math.tau)
            cr.fill()
        cr.set_source_rgba(vr, vg, vb, 1.0 if hovered else 0.92)
        cr.new_sub_path()
        cr.arc(x + h * 0.5, y + h * 0.5, dot_r, 0.0, math.tau)
        cr.fill()
        return

    inner_x = x + 1.5
    inner_y = y + 1.5
    inner_w = max(2.0, w - 3.0)
    inner_h = max(2.0, h - 3.0)
    inner_r = max(0.0, rad - 1.0)

    cr.save()
    rounded_rect_path(cr, inner_x, inner_y, inner_w, inner_h, inner_r)
    cr.clip()

    c1 = hex_to_rgba_f(pal["attention"])
    c2 = hex_to_rgba_f(pal["vitality"] if pct >= 82.0 else pal["intent"])

    if indeterminate:
        seg_w = max(8.0, inner_w * 0.36)
        travel = inner_w + seg_w
        seg_x = inner_x - seg_w + (phase % 1.0) * travel
        pat = cairo.LinearGradient(seg_x, 0.0, seg_x + seg_w, 0.0)
        pat.add_color_stop_rgba(0.0, c1[0], c1[1], c1[2], 0.15)
        pat.add_color_stop_rgba(0.5, c2[0], c2[1], c2[2], 0.96)
        pat.add_color_stop_rgba(1.0, c1[0], c1[1], c1[2], 0.25)
        rounded_rect_path(cr, seg_x, inner_y, seg_w, inner_h, min(inner_r, seg_w * 0.5))
        cr.set_source(pat)
        cr.fill()
    else:
        frac = max(0.04, min(1.0, float(pct) / 100.0))
        fill_w = max(min(inner_w, inner_h), inner_w * frac)
        pat = cairo.LinearGradient(inner_x, 0.0, inner_x + fill_w, 0.0)
        pat.add_color_stop_rgba(0.0, c1[0], c1[1], c1[2], 0.95)
        pat.add_color_stop_rgba(1.0, c2[0], c2[1], c2[2], 0.96)
        rounded_rect_path(cr, inner_x, inner_y, fill_w, inner_h, inner_r)
        cr.set_source(pat)
        cr.fill()

        if show_glaze and inner_h >= 6.0:
            sheen = cairo.LinearGradient(0.0, inner_y, 0.0, inner_y + inner_h * 0.55)
            sheen.add_color_stop_rgba(0.0, 1.0, 1.0, 1.0, 0.26)
            sheen.add_color_stop_rgba(1.0, 1.0, 1.0, 1.0, 0.0)
            cr.rectangle(inner_x, inner_y, fill_w, inner_h * 0.55)
            cr.set_source(sheen)
            cr.fill()

        if fill_w > 3.0 and fill_w < inner_w - 1.0:
            edge_x = inner_x + fill_w - 1.5
            fr, fg, fb, _ = hex_to_rgba_f(pal["focus"])
            cr.set_source_rgba(fr, fg, fb, 0.72)
            cr.rectangle(edge_x, inner_y, 1.5, inner_h)
            cr.fill()

    cr.restore()


class DiskSyncDrainBarWidget(Gtk.DrawingArea):
    """Height-adaptive Cairo writeback drain bar embedded cleanly in `AsciiCard`."""

    def __init__(self, sync_state: dict, inset_x: float = 16.0) -> None:
        super().__init__()
        self._st = dict(sync_state or {})
        self._inset_x = max(8.0, float(inset_x))
        self._phase = (time.monotonic() * 0.85) % 1.0
        self._timer_id: int | None = None
        self.set_size_request(-1, 34)
        self.set_draw_func(self._on_draw)
        self.connect("map", self._on_map)
        self.connect("unrealize", self._on_destroy)
        self.connect("destroy", self._on_destroy)
        if self._st.get("active") and self._st.get("indeterminate"):
            self._timer_id = GLib.timeout_add(70, self._tick)

    def _on_map(self, *_args) -> None:
        if self._timer_id is None and self._st.get("active") and self._st.get("indeterminate"):
            self._timer_id = GLib.timeout_add(70, self._tick)

    def _on_destroy(self, *_args) -> None:
        if self._timer_id is not None:
            GLib.source_remove(self._timer_id)
            self._timer_id = None

    def _tick(self) -> bool:
        self._phase = (self._phase + 0.045) % 1.0
        self.queue_draw()
        return True

    def _on_draw(self, _w, cr, width: int, height: int) -> None:
        w, h = float(width), float(height)
        if w < 80 or h < 18:
            return

        pal = get_semantic_palette()
        typo = THEME.get("typography", {})
        ff = str(typo.get("font_family") or "Courier")
        base_pt = float(typo.get("font_size_pt") or 12)
        pctx = self.get_pango_context()
        fd = Pango.FontDescription(f"{ff} Bold {max(8.5, base_pt - 1.5):.1f}")

        layout = Pango.Layout.new(pctx)
        layout.set_font_description(fd)
        pending_h = format_bytes_short(self._st.get("pending_bytes") or 0)
        is_act = bool(self._st.get("active"))
        if not is_act:
            right_txt = f"{pending_h} · {t('disk_sync.badge_clean')}"
        elif self._st.get("indeterminate"):
            rate_s = f"{float(self._st.get('rate_mb_s') or 0.0):.1f} MB/s"
            right_txt = f"{pending_h} · {rate_s}"
        else:
            rate_s = f"{float(self._st.get('rate_mb_s') or 0.0):.1f} MB/s"
            right_txt = f"{float(self._st.get('progress_pct') or 0.0):.0f}% · {pending_h} · {rate_s}"
        layout.set_text(right_txt, -1)
        ink, _log = layout.get_extents()
        if ink.width > 0 and ink.height > 0:
            ink_x = float(ink.x) / Pango.SCALE
            ink_y = float(ink.y) / Pango.SCALE
            ink_w = float(ink.width) / Pango.SCALE
            ink_h = float(ink.height) / Pango.SCALE
        else:
            pw, ph = layout.get_pixel_size()
            ink_x, ink_y, ink_w, ink_h = 0.0, 0.0, float(pw), float(ph)

        pad_x = self._inset_x
        bar_h = max(10.0, min(14.0, h * 0.42))
        gap = 12.0
        bar_w = max(48.0, w - 2.0 * pad_x - ink_w - gap)
        bar_y = (h - bar_h) / 2.0

        draw_vector_sync_bar(
            cr,
            pad_x,
            bar_y,
            bar_w,
            bar_h,
            float(self._st.get("progress_pct") or 0.0),
            active=bool(self._st.get("active")),
            indeterminate=bool(self._st.get("indeterminate")),
            phase=self._phase,
            pal=pal,
            pill_style=get_bar_pill_style(),
        )

        tx = w - pad_x - ink_w - ink_x
        ty = (h - ink_h) / 2.0 - ink_y
        col_hex = (
            pal["schema"]
            if not is_act
            else (pal["attention"] if self._st.get("has_sync_waiter") else pal["focus_val"])
        )
        tr, tg, tb, _ = hex_to_rgba_f(col_hex)
        cr.set_source_rgba(tr, tg, tb, 0.96)
        cr.move_to(tx, ty)
        PangoCairo.show_layout(cr, layout)


def build_writeback_sync_card(
    canvas,
    sync_state: dict,
    *,
    compact: bool = False,
    fixed_cols: int = 0,
    extra_actions: list[str] | None = None,
    always_show: bool = False,
):
    """Build Cairo Writeback & Sync Queue card (returns `None` when idle unless `always_show`)."""
    st = dict(sync_state or {})
    is_active = bool(st.get("active"))
    if not is_active and not always_show:
        return None

    kw = max(12, 13 if compact else 18)
    has_waiter = bool(st.get("has_sync_waiter"))
    if is_active:
        st_badge = Badge(
            t("disk_sync.badge_syncing") if has_waiter else t("disk_sync.badge_flushing"),
            style="warn",
        )
    else:
        st_badge = StateBadge(True, t("disk_sync.badge_clean"))
    acts = [st_badge] + list(extra_actions or [])

    box_kw = {}
    if fixed_cols > 0:
        box_kw = {"fixed_width": True, "min_cols": fixed_cols, "max_cols": fixed_cols}

    title = t("disk_sync.title_short") if compact else t("disk_sync.title")
    hdr = Box(title, icon="\uf021", actions=acts, highlighted=is_active, open_bottom=True, **box_kw)
    hdr.add_row(" ")

    foot = Box("", highlighted=is_active, open_top=True, **box_kw)
    foot.add_row(" ")

    pend_h = format_bytes_short(st.get("pending_bytes") or 0)
    dirty_h = format_bytes_short(st.get("dirty_bytes") or 0)
    wb_h = format_bytes_short(st.get("writeback_bytes") or 0)

    if not is_active:
        foot.add_kv(
            t("disk_sync.pending_lbl"),
            Txt(pend_h, role="vitality"),
            right_markup=Txt(t("disk_sync.dirty_detail", p0=dirty_h, p1=wb_h), role="schema"),
            key_width=kw,
        )
        foot.add_row(f"  {Txt(t('disk_sync.idle_msg'), role='inactive')}")
        foot.add_row(" ")
        inset_px = max(14.0, float(canvas.char_w) * 2.0)
        return AsciiCard(hdr, canvas, embedded_widget=DiskSyncDrainBarWidget(st, inset_x=inset_px), footer_box_model=foot)

    peak_h = format_bytes_short(st.get("peak_bytes") or 0)
    rate_v = float(st.get("rate_mb_s") or 0.0)
    rate_s = f"{rate_v:.1f} MB/s" if rate_v >= 0.05 else t("disk_sync.stalled")
    eta_s = format_eta(st.get("eta_sec"))
    elap_s = format_eta(st.get("elapsed_sec"))

    if compact:
        foot.add_kv(
            t("disk_sync.pending_lbl"),
            f"{Txt(pend_h, role='attention')}  {Txt(f'({dirty_h} / {wb_h})', role='schema')}",
            key_width=kw,
        )
        foot.add_kv(
            t("disk_sync.speed_eta_lbl"),
            f"{Txt(rate_s, role='val')}  {Txt(f'· ETA {eta_s}', role='intent' if eta_s != '-' else 'schema')}",
            key_width=kw,
        )
    else:
        foot.add_kv(
            t("disk_sync.pending_lbl"),
            Txt(pend_h, role="attention"),
            right_markup=Txt(t("disk_sync.dirty_detail", p0=dirty_h, p1=wb_h), role="schema"),
            key_width=kw,
        )
        foot.add_kv(
            t("disk_sync.speed_eta_lbl"),
            f"{Txt(rate_s, role='val')}  {Txt(f'· ETA {eta_s}', role='intent' if eta_s != '-' else 'schema')}",
            right_markup=Txt(t("disk_sync.elapsed_peak", p0=elap_s, p1=peak_h), role="schema"),
            key_width=kw,
        )

    devs = list(st.get("devices") or [])
    if devs:
        t_rows = []
        mp_max = 18 if compact else 32
        for d in devs:
            mps = [mp for mp in (d.get("mountpoints") or ()) if mp]
            mp_s = canvas.truncate_plain(", ".join(mps), mp_max) if mps else canvas.truncate_plain(d.get("model") or "-", mp_max)
            d_rate = f"{float(d.get('write_mb_s') or 0.0):.1f}M/s"
            d_badge = (
                Badge(t("disk_sync.flushing_short"), style="warn")
                if (d.get("flushing") or (d.get("inflight_w") or 0) > 0)
                else Txt(t("disk_sync.active_short"), role="schema")
            )
            t_rows.append([
                Txt(f"{d['name']} ({d['bus']})", role="focus"),
                Txt(mp_s, role="val"),
                Txt(d_rate, role="val"),
                d_badge,
            ])
        foot.add_section(t("disk_sync.targets_lbl"))
        foot.add_table(
            headers=[
                t("disk_sync.col_dev"),
                t("disk_sync.col_target"),
                t("disk_sync.col_rate"),
                t("disk_sync.col_state"),
            ],
            widths=[14 if compact else 18, "flex", 9, 12],
            rows=t_rows,
            aligns=["left", "left", "right", "right"],
        )

    procs = list(st.get("procs") or [])
    if procs:
        foot.add_section(t("disk_sync.procs_lbl"))
        for p in procs[:3]:
            par = f"← {p['parent']} " if p.get("parent") else ""
            wch = f" · {p['wchan']}" if (not compact and p.get("wchan") and p["wchan"] != "0") else ""
            lbl = canvas.truncate_plain(f"{par}[{p['pid']}]{wch}".strip(), 24 if compact else 44)
            st_p = Badge(t("disk_sync.wait_badge"), style="warn") if p.get("is_sync") else Txt(t("disk_sync.dio_tag"), role="schema")
            foot.add_kv(p["comm"], Txt(lbl, role="val"), right_markup=st_p, key_width=kw)

    foot.add_row(" ")
    inset_px = max(14.0, float(canvas.char_w) * 2.0)
    bar_w = DiskSyncDrainBarWidget(st, inset_x=inset_px)
    return AsciiCard(hdr, canvas, embedded_widget=bar_w, footer_box_model=foot)
