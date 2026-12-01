#!/usr/bin/env python3
"""NC-UI Control Center Tab: Disk Manager, USB Hub, User Mounts & Storage Topology (`cc_power_disks.py`)."""

import re
import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("Pango", "1.0")
gi.require_version("PangoCairo", "1.0")
from gi.repository import Gdk, Gtk, Pango, PangoCairo  # noqa: E402

from core import probe  # noqa: E402
from core.config import THEME  # noqa: E402
from core.i18n import t  # noqa: E402
from core.privileges import build_privilege_modal_card  # noqa: E402
from ui.canvas import Canvas  # noqa: E402
from ui.kit import (  # noqa: E402
    ActionBtn,
    Badge,
    Box,
    InlineField,
    InspectorCell,
    ProgressBar,
    SelectPill,
    StateBadge,
    Txt,
    get_semantic_palette,
    hex_to_rgba_f as _hex_rgba,
    rounded_rect_path as _rounded_rect,
    temp_role,
)
from ui.markup import format_bytes_short  # noqa: E402
from ui.widgets import AsciiCard  # noqa: E402
from panels.cc_engine_disks import (  # noqa: E402
    _collect_disks_data,
    _feedback_cards,
    ensure_disks_probed,
)


def _use_role(pct: float | None) -> str:
    if pct is None:
        return "inactive"
    if pct >= 90.0:
        return "fault"
    if pct >= 75.0:
        return "interrupt"
    if pct >= 50.0:
        return "attention"
    return "val"


def _temp_role(temp_c: int | None) -> str:
    return temp_role(temp_c, warn_c=60.0, fault_c=70.0, ok_role="vitality")


def _usage_hex(pct: float | None, pal: dict) -> str:
    if pct is None:
        return pal["structure"]
    if pct >= 90.0:
        return pal["fault"]
    if pct >= 75.0:
        return pal["interrupt"]
    if pct >= 50.0:
        return pal["attention"]
    return pal["vitality"]


def _part_palette(seg: dict, pal: dict, surf_hex: str) -> tuple[str, str, bool]:
    """Return `(border_hex, fill_hex, is_dashed)` for a physical partition or LV segment."""
    if seg.get("is_unalloc") or seg.get("is_vg_free"):
        return pal["structure"], surf_hex, True
    role = str(seg.get("role") or "")
    if seg.get("is_snap"):
        return pal["attention"], pal["attention_bg"], False
    if role in ("efi", "system") or seg.get("mountpoint") in ("/", "/boot", "/efi"):
        return pal["vitality"], pal["vitality_bg"], False
    if role in ("luks", "lvm_pv"):
        return pal["attention"], pal["attention_bg"], False
    if role in ("swap", "winre", "msr"):
        return pal["interrupt"], pal["interrupt_bg"], False
    if seg.get("mounted"):
        return pal["intent"], pal["intent_bg"], False
    return pal["schema"], pal["structure_bg"], False


def _short_part_num(name: str) -> str:
    m = re.search(r"(p?\d+)$", str(name or ""))
    return m.group(1) if m else str(name or "")[:6]


def _short_seg_label(seg: dict, narrow: bool = False) -> str:
    if seg.get("is_vg_free"):
        return "FREE"
    if seg.get("is_unalloc"):
        return t("cc_system.disks_map_unalloc")
    role = str(seg.get("role") or "")
    mp = str(seg.get("mountpoint") or "-")
    if mp in ("/", "/home", "/var", "/tmp", "/boot", "/efi"):
        return mp
    short = str(seg.get("lv_short") or seg.get("name") or "-")
    if seg.get("type") == "lvm":
        if short.startswith("snap_auto_"):
            return "sn_" + short[len("snap_auto_"):][:2]
        if short == "pacmancache":
            return "pacman"
        return short[:8]
    ptag = _short_part_num(short)
    if narrow:
        role_map = {"efi": "EFI", "msr": "MSR", "winre": "WinRE", "windows": "Win", "luks": "LUKS"}
        rt = role_map.get(role)
        if rt:
            return ptag if role in ("efi", "msr", "winre") else (f"{ptag}·{rt}" if ptag else rt)
        if seg.get("alias") and seg["alias"] != short:
            return str(seg["alias"])[:8]
        return ptag[:8] if ptag else short[:8]
    alias = str(seg.get("alias") or short)
    if alias and alias != short:
        return f"{alias} ({ptag})" if ptag and ptag != alias else alias
    if mp != "-":
        tail = mp.rstrip("/").rsplit("/", 1)[-1]
        return short if (tail == "tmp" or len(tail) > 10) else tail
    return short[:12]


def _calc_segment_widths(segs: list[dict], total_w: float, gap: float, min_w: float) -> list[float]:
    """Damped proportional widths guaranteeing legible cards even for small ESP/MSR/WinRE slices."""
    n = len(segs)
    if n == 0:
        return []
    avail_w = max(40.0, total_w - gap * max(0, n - 1))
    eff_min = min(min_w, avail_w / float(n))
    weights = [max(0.08, float(max(1, s.get("size_b") or 1)) ** 0.34) for s in segs]
    tot_wt = sum(weights) or 1.0
    widths = [max(eff_min, (wt / tot_wt) * avail_w) for wt in weights]
    scale = avail_w / (sum(widths) or 1.0)
    return [w * scale for w in widths]


class DiskPartitionMapWidget(Gtk.EventBox):
    """Interactive Windows Disk Management + GParted multi-disk Cairo topology widget."""

    def __init__(
        self,
        disks: list[dict],
        all_vols: list[dict],
        vgs: list[dict],
        selected_disk: str,
        selected_vol: str,
        map_mode: str,
        cc_panel,
        inset_x: float = 16.0,
    ) -> None:
        super().__init__()
        self._disks = list(disks or [])
        self._vols = list(all_vols or [])
        self._vgs = list(vgs or [])
        self._sel_disk = str(selected_disk or "")
        self._sel_vol = str(selected_vol or "")
        self._map_mode = map_mode if map_mode in ("all", "disk") else "all"
        self._cc_panel = cc_panel
        self._inset_x = max(8.0, float(inset_x))
        self._widget_w = 860
        self._footer_h = 28.0
        self._hits: list[tuple[float, float, float, float, dict]] = []
        self._hover_seg: dict | None = None

        self._render_disks = (
            self._disks
            if self._map_mode == "all"
            else [d for d in self._disks if d["name"] == self._sel_disk] or self._disks[:1]
        )
        self._widget_h = self._compute_height()

        self.set_visible_window(False)
        self.set_above_child(True)
        self.add_events(
            Gdk.EventMask.BUTTON_PRESS_MASK
            | Gdk.EventMask.POINTER_MOTION_MASK
            | Gdk.EventMask.LEAVE_NOTIFY_MASK
        )
        self.connect("button-press-event", self._on_press)
        self.connect("motion-notify-event", self._on_motion)
        self.connect("leave-notify-event", self._on_leave)

        self._da = Gtk.DrawingArea()
        self._da.set_size_request(360, self._widget_h)
        self._da.set_hexpand(True)
        self._da.connect("size-allocate", self._on_size_allocate)
        self._da.connect("draw", self._on_draw)
        self.add(self._da)

    def _nested_for_disk(self, dname: str) -> list[dict]:
        dvols = [v for v in self._vols if v["disk"] == dname]
        return [
            dict(v, clickable=True)
            for v in dvols
            if v["depth"] >= 1 and not (v["type"] == "crypt" and any(x["depth"] > v["depth"] for x in dvols))
        ]

    def _compute_height(self) -> int:
        if not self._render_disks:
            return 130
        h = 34.0
        for idx, d in enumerate(self._render_disks):
            h += 64.0
            if self._nested_for_disk(d["name"]):
                h += 86.0
            elif self._map_mode == "disk":
                h += 96.0
            if idx + 1 < len(self._render_disks):
                h += 12.0
        h += 10.0 + self._footer_h
        return int(round(h))

    def _on_size_allocate(self, _w, alloc) -> None:
        if alloc.width > 120 and abs(alloc.width - self._widget_w) > 1:
            self._widget_w = alloc.width
            self._da.queue_draw()

    def _hit_test(self, x: float, y: float) -> dict | None:
        for rx, ry, rw, rh, seg in self._hits:
            if rx <= x <= rx + rw and ry <= y <= ry + rh:
                return seg
        return None

    def _on_motion(self, _w, ev) -> bool:
        seg = self._hit_test(ev.x, ev.y)
        cur_k = (seg.get("hit_key") or seg.get("name")) if seg else None
        prev_k = (self._hover_seg.get("hit_key") or self._hover_seg.get("name")) if self._hover_seg else None
        if cur_k != prev_k:
            self._hover_seg = seg
            self._da.queue_draw()
        win = self.get_window()
        if win is not None:
            clickable = bool(seg and seg.get("clickable"))
            cur = Gdk.Cursor.new_from_name(self.get_display(), "pointer" if clickable else "default")
            win.set_cursor(cur)
        return False

    def _on_leave(self, _w, _ev) -> bool:
        if self._hover_seg is not None:
            self._hover_seg = None
            self._da.queue_draw()
        win = self.get_window()
        if win is not None:
            win.set_cursor(None)
        return False

    def _on_press(self, _w, ev) -> bool:
        if ev.button != 1:
            return False
        seg = self._hit_test(ev.x, ev.y)
        if seg and seg.get("clickable") and self._cc_panel is not None:
            from panels.cc_engine_disks import handle_cc_disks_link
            if seg.get("disk_click"):
                return handle_cc_disks_link(self._cc_panel, f"cc_sys:disk_sel:{seg['disk_click']}")
            return handle_cc_disks_link(self._cc_panel, f"cc_sys:vol_sel:{seg['name']}")
        return False

    @staticmethod
    def _draw_text(
        cr,
        text: str,
        x: float,
        y: float,
        font_desc,
        color_hex: str,
        alpha: float = 1.0,
        max_w: float = 0.0,
        align=None,
    ) -> tuple[float, float]:
        lay = PangoCairo.create_layout(cr)
        lay.set_font_description(font_desc)
        if max_w > 0.0:
            lay.set_width(int(max_w * Pango.SCALE))
            lay.set_ellipsize(Pango.EllipsizeMode.END)
        if align is not None:
            lay.set_alignment(align)
        lay.set_text(str(text), -1)
        _, ext = lay.get_pixel_extents()
        cr.set_source_rgba(*_hex_rgba(color_hex, alpha))
        cr.move_to(x, y)
        PangoCairo.show_layout(cr, lay)
        return float(ext.width), float(ext.height)

    def _draw_disk_header_block(
        self,
        cr,
        x: float,
        y: float,
        w: float,
        h: float,
        d: dict,
        pal: dict,
        surf_hex: str,
        f_title,
        f_sub,
    ) -> None:
        is_sel = d["name"] == self._sel_disk
        is_hov = bool(self._hover_seg and self._hover_seg.get("disk_click") == d["name"])
        b_col = pal["intent"] if (is_sel or is_hov) else pal["structure"]
        f_col = pal["intent_bg"] if is_sel else surf_hex

        cr.save()
        _rounded_rect(cr, x + 0.5, y + 0.5, w - 1.0, h - 1.0, 4.5)
        cr.set_source_rgba(*_hex_rgba(f_col, 0.72 if is_sel else 0.65))
        cr.fill_preserve()
        cr.set_source_rgba(*_hex_rgba(b_col, 0.96 if (is_sel or is_hov) else 0.85))
        cr.set_line_width(1.6 if is_sel else 1.1)
        cr.stroke()
        cr.restore()

        prefix = "▸ " if is_sel else "  "
        self._draw_text(
            cr, f"{prefix}{d['name']}", x + 8.0, y + 6.0, f_title,
            pal["intent"] if is_sel else pal["focus"], alpha=0.98, max_w=w - 16.0,
        )
        self._draw_text(
            cr, f"{d['size_h']} · {d['media']} · {d['pttype']}", x + 8.0, y + 24.0, f_sub,
            pal["focus_val"], alpha=0.90, max_w=w - 16.0,
        )
        sm = d.get("smart") or {}
        t_str = f"{sm['temp_c']}°C" if sm.get("temp_c") is not None else "-"
        passed = sm.get("passed")
        if passed is True:
            st_s, st_c = "OK", pal["vitality"]
        elif passed is False:
            st_s, st_c = "FAIL", pal["fault"]
        else:
            st_s = f"{d['mounted_cnt']}/{d['mountable_cnt']} mnt" if d["mountable_cnt"] else "N/A"
            st_c = pal["vitality"] if d["mounted_cnt"] > 0 else pal["schema"]
        self._draw_text(cr, f"{t_str} · {st_s}", x + 8.0, y + 41.0, f_sub, st_c, alpha=0.92, max_w=w - 16.0)

        self._hits.append((
            x, y, w, h,
            {"clickable": True, "disk_click": d["name"], "hit_key": f"disk:{d['name']}", "name": d["name"]},
        ))

    def _draw_cassette(
        self,
        cr,
        x: float,
        y: float,
        w: float,
        h: float,
        seg: dict,
        pal: dict,
        surf_hex: str,
        f_title,
        f_sub,
        compact: bool = False,
    ) -> None:
        bcol, fcol, is_dash = _part_palette(seg, pal, surf_hex)
        name = str(seg.get("name") or "")
        is_sel = bool(name and name == self._sel_vol)
        is_hov = bool(self._hover_seg and name and name == self._hover_seg.get("name") and not self._hover_seg.get("disk_click"))
        draw_border = pal["focus"] if (is_hov or is_sel) else bcol

        cr.save()
        _rounded_rect(cr, x + 0.5, y + 0.5, w - 1.0, h - 1.0, 4.5)
        cr.set_source_rgba(*_hex_rgba(fcol, 0.78 if is_sel else 0.58))
        cr.fill_preserve()
        cr.set_source_rgba(*_hex_rgba(draw_border, 0.98 if (is_hov or is_sel) else 0.85))
        cr.set_line_width(1.8 if (is_hov or is_sel) else 1.15)
        if is_dash:
            cr.set_dash([3.0, 3.0])
        cr.stroke()
        cr.restore()

        pad = 6.0 if compact else 7.0
        narrow = w < 126.0
        if compact:
            top_lbl = _short_seg_label(seg, narrow=True)
            self._draw_text(
                cr, top_lbl, x + pad, y + 4.0, f_title,
                pal["focus"] if not seg.get("is_vg_free") else pal["schema"], alpha=0.95, max_w=w - pad * 2.0,
            )
            self._draw_text(cr, seg.get("size_h", "-"), x + pad, y + 20.0, f_sub, pal["focus_val"], alpha=0.88, max_w=w - pad * 2.0)
            pct = seg.get("use_pct") if seg.get("use_pct") is not None else seg.get("cow_pct")
            bar_y = y + h - 10.0
            bar_w = max(10.0, w - pad * 2.0)
            if pct is not None:
                p_txt = f"C{pct:.0f}%" if seg.get("is_snap") else f"{pct:.0f}%"
                self._draw_text(cr, p_txt, x + pad, y + 35.0, f_sub, pal["schema"], alpha=0.92, max_w=bar_w)
                _rounded_rect(cr, x + pad, bar_y, bar_w, 4.5, 1.5)
                cr.set_source_rgba(*_hex_rgba(pal["structure"], 0.45))
                cr.fill()
                fill_w = max(3.0, bar_w * max(0.0, min(100.0, float(pct))) / 100.0)
                _rounded_rect(cr, x + pad, bar_y, fill_w, 4.5, 1.5)
                cr.set_source_rgba(*_hex_rgba(_usage_hex(pct, pal), 0.94))
                cr.fill()
            elif seg.get("is_vg_free"):
                self._draw_text(cr, t("cc_system.disks_map_vg_free"), x + pad, y + 35.0, f_sub, pal["schema"], alpha=0.80, max_w=bar_w)
            else:
                self._draw_text(cr, str(seg.get("fstype") or "-"), x + pad, y + 35.0, f_sub, pal["schema"], alpha=0.82, max_w=bar_w)
        else:
            title_txt = _short_seg_label(seg, narrow=narrow)
            sz_txt = str(seg.get("size_h") or "-")
            if narrow:
                role_sub = {"efi": "EFI", "msr": "MSR", "winre": "WinRE"}.get(str(seg.get("role") or ""), str(seg.get("fstype") or "-"))
                self._draw_text(cr, title_txt, x + pad, y + 5.0, f_title, pal["focus"], alpha=0.96, max_w=w - pad * 2.0)
                self._draw_text(cr, sz_txt, x + pad, y + 21.0, f_sub, pal["focus_val"], alpha=0.90, max_w=w - pad * 2.0)
                self._draw_text(cr, role_sub, x + pad, y + 35.0, f_sub, pal["schema"], alpha=0.88, max_w=w - pad * 2.0)
            else:
                sz_w = min(w * 0.36, max(40.0, float(len(sz_txt)) * 8.0 + 6.0))
                self._draw_text(cr, title_txt, x + pad, y + 6.0, f_title, pal["focus"], alpha=0.96, max_w=max(20.0, w - pad * 2.0 - sz_w - 4.0))
                self._draw_text(cr, sz_txt, x + w - pad - sz_w, y + 6.0, f_sub, pal["focus_val"], alpha=0.92, max_w=sz_w, align=Pango.Alignment.RIGHT)

                sub_parts = []
                if not seg.get("is_unalloc"):
                    sub_parts.append(str(seg.get("fstype") or "-"))
                    if seg.get("mountpoint") and seg["mountpoint"] != "-":
                        sub_parts.append(str(seg["mountpoint"]))
                    elif seg.get("is_mountable"):
                        sub_parts.append(t("cc_system.disks_map_unmounted"))
                    elif seg.get("flags") and seg["flags"] != "-":
                        sub_parts.append(str(seg["flags"]).split(",")[0].strip())
                    if seg.get("automount") or seg.get("in_fstab"):
                        sub_parts.append("AUTO")
                self._draw_text(cr, " · ".join(sub_parts) or "-", x + pad, y + 24.0, f_sub, pal["schema"], alpha=0.92, max_w=w - pad * 2.0)

            bar_y = y + h - 11.0
            bar_w = max(14.0, w - pad * 2.0)
            pct = seg.get("use_pct")
            _rounded_rect(cr, x + pad, bar_y, bar_w, 5.0, 2.0)
            cr.set_source_rgba(*_hex_rgba(pal["structure"], 0.42))
            cr.fill()
            if pct is not None:
                fill_w = max(4.0, bar_w * max(0.0, min(100.0, float(pct))) / 100.0)
                _rounded_rect(cr, x + pad, bar_y, fill_w, 5.0, 2.0)
                cr.set_source_rgba(*_hex_rgba(_usage_hex(pct, pal), 0.94))
                cr.fill()
            elif not seg.get("is_unalloc"):
                _rounded_rect(cr, x + pad, bar_y, bar_w, 5.0, 2.0)
                cr.set_source_rgba(*_hex_rgba(bcol, 0.35))
                cr.fill()

        if seg.get("clickable"):
            self._hits.append((x, y, w, h, seg))

    def _on_draw(self, _widget, cr) -> bool:
        alloc = self._da.get_allocation()
        w = max(480.0, float(alloc.width or self._widget_w))
        h = max(130.0, float(alloc.height or self._widget_h))
        bx = float(self._inset_x)
        bw = max(360.0, w - 2.0 * bx)
        footer_h = float(self._footer_h)
        stage_h = h - footer_h
        self._hits = []

        pal = get_semantic_palette()
        surf_hex = str((THEME.get("colors") or {}).get("bg_panel") or pal["structure_bg"])
        font_family = str((THEME.get("typography") or {}).get("font_family", "monospace") or "monospace")

        base_pt = float((THEME.get("typography") or {}).get("font_size", 11) or 11)
        f_hdr = Pango.FontDescription()
        f_hdr.set_family(font_family)
        f_hdr.set_weight(Pango.Weight.BOLD)
        f_hdr.set_size(int(round(base_pt * 0.86 * Pango.SCALE)))

        f_title = Pango.FontDescription()
        f_title.set_family(font_family)
        f_title.set_weight(Pango.Weight.BOLD)
        f_title.set_size(int(round(base_pt * 0.92 * Pango.SCALE)))

        f_sub = Pango.FontDescription()
        f_sub.set_family(font_family)
        f_sub.set_size(int(round(base_pt * 0.82 * Pango.SCALE)))

        _rounded_rect(cr, bx + 0.5, 0.5, bw - 1.0, h - 1.0, 6.0)
        cr.set_source_rgba(*_hex_rgba(pal["structure_bg"], 0.64))
        cr.fill_preserve()
        cr.set_source_rgba(*_hex_rgba(pal["structure"], 0.90))
        cr.set_line_width(1.0)
        cr.stroke()

        cr.save()
        _rounded_rect(cr, bx + 1.0, 1.0, bw - 2.0, h - 2.0, 5.5)
        cr.clip()

        cr.save()
        cr.set_source_rgba(*_hex_rgba(pal["structure"], 0.20))
        gx = bx + 18.0
        while gx < bx + bw - 12.0:
            gy = 22.0
            while gy < stage_h - 8.0:
                cr.rectangle(gx, gy, 1.1, 1.1)
                gy += 18.0
            gx += 18.0
        cr.fill()
        cr.restore()

        pad_x = 14.0
        ux = bx + pad_x
        uw = bw - 2.0 * pad_x

        hdr_txt = t("cc_system.disks_map_t1_all") if self._map_mode == "all" else t("cc_system.disks_map_t1")
        self._draw_text(cr, hdr_txt, ux, 8.0, f_hdr, pal["intent"], alpha=0.95, max_w=uw * 0.44)

        legend_items = [
            (pal["intent"], t("cc_system.disks_leg_user")),
            (pal["vitality"], t("cc_system.disks_leg_sys")),
            (pal["attention"], t("cc_system.disks_leg_lvm")),
            (pal["interrupt"], t("cc_system.disks_leg_res")),
            (pal["schema"], t("cc_system.disks_leg_free")),
        ]
        lx = ux + uw
        for col_hex, leg_lbl in reversed(legend_items):
            lay_m = PangoCairo.create_layout(cr)
            lay_m.set_font_description(f_sub)
            lay_m.set_text(leg_lbl, -1)
            _, ext_m = lay_m.get_pixel_extents()
            lw = float(ext_m.width) + 20.0
            lx -= lw
            if lx < ux + uw * 0.43:
                break
            _rounded_rect(cr, lx, 11.0, 8.0, 8.0, 2.0)
            cr.set_source_rgba(*_hex_rgba(col_hex, 0.90))
            cr.fill()
            self._draw_text(cr, leg_lbl, lx + 12.0, 8.0, f_sub, pal["schema"], alpha=0.92, max_w=lw - 12.0)

        cy = 34.0
        hdr_w = min(162.0, uw * 0.24)
        ribbon_x = ux + hdr_w + 8.0
        ribbon_w = uw - hdr_w - 8.0

        for d in self._render_disks:
            t1_h = 62.0
            self._draw_disk_header_block(cr, ux, cy, hdr_w, t1_h, d, pal, surf_hex, f_title, f_sub)

            top_segs = []
            for v in self._vols:
                if v["disk"] == d["name"] and v["depth"] == 0:
                    s_copy = dict(v)
                    s_copy["clickable"] = True
                    top_segs.append(s_copy)
            unalloc_b = max(0, int(d.get("size_b", 0)) - int(d.get("alloc_b", 0)))
            if unalloc_b > 1024 ** 3 or not top_segs:
                top_segs.append({
                    "name": f"{d['name']}-unalloc",
                    "size_b": max(1, unalloc_b or int(d.get("size_b", 0))),
                    "size_h": format_bytes_short(unalloc_b or int(d.get("size_b", 0))),
                    "fstype": "free",
                    "mountpoint": "-",
                    "flags": "-",
                    "is_unalloc": True,
                    "clickable": False,
                })

            gap1 = 5.0
            t1_widths = _calc_segment_widths(top_segs, ribbon_w, gap1, 78.0)
            cx = ribbon_x
            container_rect = None
            for seg, sw in zip(top_segs, t1_widths):
                self._draw_cassette(cr, cx, cy, sw, t1_h, seg, pal, surf_hex, f_title, f_sub, compact=False)
                fl = str(seg.get("flags") or "").upper()
                if ("LUKS" in fl or "LVM" in fl) and container_rect is None:
                    container_rect = (cx, cy + t1_h, sw)
                cx += sw + gap1

            cy += t1_h

            nested = self._nested_for_disk(d["name"])
            if nested:
                t2_bar_y = cy + 24.0
                t2_bar_h = 60.0
                if container_rect is not None:
                    px0, py0, pw0 = container_rect
                    cr.save()
                    cr.set_source_rgba(*_hex_rgba(pal["attention"], 0.55))
                    cr.set_line_width(1.0)
                    cr.set_dash([3.0, 3.0])
                    cr.move_to(px0 + 4.0, py0 + 1.0)
                    cr.line_to(ribbon_x + 2.0, t2_bar_y - 1.0)
                    cr.move_to(px0 + pw0 - 4.0, py0 + 1.0)
                    cr.line_to(ribbon_x + ribbon_w - 2.0, t2_bar_y - 1.0)
                    cr.stroke()
                    cr.restore()

                vg_names = sorted({v["vg_name"] for v in nested if v.get("vg_name")})
                vg_objs = [vg for vg in self._vgs if vg["vg_name"] in vg_names]
                vg_sum = " · ".join(f"{vg['vg_name']} ({vg['free_h']} {t('cc_system.disks_map_vg_free').lower()})" for vg in vg_objs)
                t2_hdr = t("cc_system.disks_map_t2_lvm")
                if vg_sum:
                    t2_hdr = f"{t2_hdr} — {vg_sum}"
                self._draw_text(cr, t2_hdr, ribbon_x, cy + 5.0, f_hdr, pal["attention"], alpha=0.95, max_w=ribbon_w - 16.0)

                t2_segs = list(nested)
                for vg in vg_objs:
                    if vg["free_b"] > 1024 ** 3:
                        t2_segs.append({
                            "name": f"{vg['vg_name']}-free",
                            "lv_short": "FREE",
                            "size_b": vg["free_b"],
                            "size_h": vg["free_h"],
                            "fstype": "free",
                            "mountpoint": "-",
                            "flags": "-",
                            "is_vg_free": True,
                            "clickable": False,
                        })
                gap2 = 4.0
                t2_widths = _calc_segment_widths(t2_segs, ribbon_w, gap2, 54.0)
                cx2 = ribbon_x
                for seg, sw in zip(t2_segs, t2_widths):
                    self._draw_cassette(cr, cx2, t2_bar_y, sw, t2_bar_h, seg, pal, surf_hex, f_title, f_sub, compact=True)
                    cx2 += sw + gap2
                cy += 86.0
            elif self._map_mode == "disk":
                sm = d.get("smart") or {}
                self._draw_text(cr, t("cc_system.disks_map_t2_smart"), ux, cy + 8.0, f_hdr, pal["vitality"], alpha=0.95, max_w=uw)
                gw = (uw - 24.0) / 3.0
                gy = cy + 26.0
                gh = 66.0
                temp_c = sm.get("temp_c")
                wear_p = sm.get("wear_pct")
                spare_p = sm.get("spare_pct")
                bad_s = sm.get("bad_sectors")
                gauges = [
                    (
                        t("cc_system.disks_map_thermal"),
                        f"{temp_c}°C / 70°C" if temp_c is not None else t("cc_system.disks_smart_na"),
                        min(100.0, max(0.0, (float(temp_c or 0) / 70.0) * 100.0)) if temp_c is not None else 0.0,
                        _temp_role(temp_c),
                    ),
                    (
                        t("cc_system.disks_map_life"),
                        f"{max(0, 100 - int(wear_p))}%" if wear_p is not None else t("cc_system.disks_smart_na"),
                        float(max(0, 100 - int(wear_p))) if wear_p is not None else 0.0,
                        "vitality" if (wear_p or 0) < 75 else "attention",
                    ),
                    (
                        t("cc_system.disks_map_spare"),
                        f"{spare_p}% · {bad_s or 0} {t('cc_system.disks_bad_lbl')}" if spare_p is not None else t("cc_system.disks_smart_na"),
                        float(spare_p) if spare_p is not None else (100.0 if bad_s == 0 else 0.0),
                        "vitality" if (bad_s or 0) == 0 else "fault",
                    ),
                ]
                for g_idx, (g_lbl, g_val, g_pct, g_role) in enumerate(gauges):
                    gx0 = ux + g_idx * (gw + 12.0)
                    g_col = pal.get(g_role, pal["schema"])
                    g_bg = pal.get(f"{g_role}_bg", pal["structure_bg"])
                    _rounded_rect(cr, gx0 + 0.5, gy + 0.5, gw - 1.0, gh - 1.0, 4.5)
                    cr.set_source_rgba(*_hex_rgba(g_bg, 0.55))
                    cr.fill_preserve()
                    cr.set_source_rgba(*_hex_rgba(g_col, 0.78))
                    cr.set_line_width(1.1)
                    cr.stroke()
                    self._draw_text(cr, g_lbl, gx0 + 10.0, gy + 7.0, f_sub, pal["schema"], alpha=0.95, max_w=gw - 20.0)
                    self._draw_text(cr, g_val, gx0 + 10.0, gy + 24.0, f_title, pal["focus"], alpha=0.96, max_w=gw - 20.0)
                    bw_in = max(24.0, gw - 20.0)
                    _rounded_rect(cr, gx0 + 10.0, gy + gh - 14.0, bw_in, 5.5, 2.0)
                    cr.set_source_rgba(*_hex_rgba(pal["structure"], 0.45))
                    cr.fill()
                    _rounded_rect(cr, gx0 + 10.0, gy + gh - 14.0, max(4.0, bw_in * max(0.0, min(100.0, g_pct)) / 100.0), 5.5, 2.0)
                    cr.set_source_rgba(*_hex_rgba(g_col, 0.94))
                    cr.fill()
                cy += 96.0
            cy += 12.0

        fy = stage_h
        cr.set_source_rgba(*_hex_rgba(surf_hex, 0.84))
        cr.rectangle(bx + 1.0, fy, bw - 2.0, footer_h)
        cr.fill()
        cr.set_source_rgba(*_hex_rgba(pal["structure"], 0.72))
        cr.set_line_width(1.0)
        cr.move_to(bx + 1.0, fy + 0.5)
        cr.line_to(bx + bw - 1.0, fy + 0.5)
        cr.stroke()

        hov = self._hover_seg if (self._hover_seg and not self._hover_seg.get("disk_click")) else None
        active_seg = hov or next((v for v in self._vols if v["name"] == self._sel_vol), None)
        if active_seg:
            seg_pct = active_seg.get("use_pct") if active_seg.get("use_pct") is not None else active_seg.get("cow_pct")
            p_str = f" · {'CoW ' if active_seg.get('is_snap') else ''}{seg_pct:.1f}%" if seg_pct is not None else ""
            alias_s = f" ({active_seg['alias']})" if active_seg.get("alias") and active_seg["alias"] != active_seg["name"] else ""
            mp_s = active_seg["mountpoint"] if (active_seg.get("mountpoint") and active_seg["mountpoint"] != "-") else (
                f"→ {active_seg['target_mp']}" if active_seg.get("is_mountable") else ""
            )
            hud_l = f"{active_seg.get('path', active_seg['name'])}{alias_s} · {active_seg.get('size_h', '-')} · {active_seg.get('fstype', '-')}{p_str}"
            if mp_s:
                hud_l += f" · {mp_s}"
            hud_r = str(active_seg.get("flags") or "-")
            if active_seg.get("automount") or active_seg.get("in_fstab"):
                hud_r = f"AUTO · {hud_r}" if hud_r != "-" else "AUTO"
            self._draw_text(cr, hud_l, bx + 12.0, fy + 6.0, f_sub, pal["focus_val"], alpha=0.95, max_w=bw * 0.74)
            self._draw_text(cr, hud_r, bx + bw * 0.74, fy + 6.0, f_sub, pal["attention"], alpha=0.92, max_w=bw * 0.26 - 12.0, align=Pango.Alignment.RIGHT)
        else:
            self._draw_text(cr, t("cc_system.disks_map_footer_hint"), bx + 12.0, fy + 6.0, f_sub, pal["schema"], alpha=0.90, max_w=bw - 24.0)

        cr.restore()
        return False


def _role_label(role: str) -> str:
    return t(f"cc_system.disks_role_{role}")


def _desktop_access_summary(v: dict, settings: dict) -> str:
    vis = str(settings.get("visibility") or "both").lower()
    if vis == "none":
        return t("cc_system.vault_access_hidden")
    if vis == "filemanager":
        return t("cc_system.disks_access_fm_only", p0=v["alias"])
    sym_raw = str(settings.get("symlink_dir") or "~/Disks").rstrip("/")
    sym_name = v["symlink_path"].rsplit("/", 1)[-1] if v["symlink_path"] else v["alias"]
    sym_disp = f"{sym_raw}/{sym_name}"
    sym_s = f"{sym_disp} -> {v['target_mp']}"
    if vis == "both":
        return f"{sym_s} · x-gvfs-show"
    return sym_s


def _build_usb_card(cc_panel, canvas: Canvas, dm: dict, mnt_lbl: str, umnt_lbl: str) -> Box:
    usb = dm["usb_hub"]
    items = usb["items"]
    sel_disk = dm["selected_disk"]

    u_acts = []
    if usb["usbguard_installed"]:
        u_acts.append(StateBadge(usb["usbguard_active"], "USBGuard"))
        if usb["usbguard_active"] and not usb["usbguard_priv_ok"]:
            u_acts.append(ActionBtn(t("cc_system.btn_authorize"), "cc_auth:usb_auth", tone="apply"))
    u_acts.append(ActionBtn(t("cc_system.disks_usb_rescan_btn"), "cc_sys:usb_rescan", tone="neutral"))

    u_box = Box(
        t("cc_system.disks_usb_title", p0=len(items)),
        icon="\uf287",
        actions=u_acts,
        highlighted=False,
    )
    u_box.add_row(" ")

    if items:
        u_rows = []
        for u in items:
            kind = u["kind"]
            if kind == "online":
                d_lbl = canvas.truncate_plain(f"{u['name']} ({u['dev_tag']})", 21)
                dev_cell = InspectorCell(d_lbl, f"cc_sys:disk_sel:{u['disk_name']}", selected=(u["disk_name"] == sel_disk))
                mp_disp = u["mountpoint"] if u["mounted"] else f"○ {u['mountpoint']}"
                tgt_cell = Txt(canvas.truncate_plain(f"{u['size_h']} · {u['fstype']} · {mp_disp}", 26), role="val" if u["mounted"] else "schema")
                st_cell = StateBadge(True, t("common.on")) if u["mounted"] else Txt(f"○ {t('cc_system.disks_usb_ready')}", role="schema")
                act_parts = []
                if u["mounted"] and u["vol_name"]:
                    act_parts.append(ActionBtn(umnt_lbl, f"cc_sys:vol_umount:{u['vol_name']}", tone="danger_soft"))
                elif u["is_mountable"] and u["vol_name"]:
                    act_parts.append(ActionBtn(mnt_lbl, f"cc_sys:vol_mount:{u['vol_name']}", tone="apply"))
                if u["is_ejectable"]:
                    act_parts.append(ActionBtn(t("cc_system.disks_usb_eject_short"), f"cc_sys:disk_eject:{u['disk_name']}", tone="danger_soft"))
                act_cell = " ".join(act_parts) if act_parts else Txt("-", role="inactive")
            elif kind == "blocked":
                dev_cell = Txt(canvas.truncate_plain(u["name"], 21), role="focus")
                tgt_cell = Txt(u["fstype"], role="schema")
                st_cell = Badge(t("cc_system.disks_usb_blocked"), style="crit")
                did = u["usbguard_id"]
                if did:
                    allow_p = ActionBtn(t("cc_system.disks_usb_allow_btn"), f"cc_sys:usb_guard:allow:perm:{did}", tone="apply")
                    allow_t = ActionBtn(t("cc_system.disks_usb_temp_btn"), f"cc_sys:usb_guard:allow:temp:{did}", tone="neutral")
                    act_cell = f"{allow_p} {allow_t}"
                else:
                    act_cell = ActionBtn(t("cc_system.btn_authorize"), "cc_auth:usb_auth", tone="apply")
            else:
                dev_cell = Txt(canvas.truncate_plain(u["name"], 21), role="focus")
                tgt_cell = Txt(u["fstype"], role="schema")
                st_cell = Txt(f"○ {t('cc_system.disks_usb_standby')}", role="inactive")
                w_btn = ActionBtn(t("cc_system.disks_usb_wake_btn"), f"cc_sys:usb_wake:{u['port']}", tone="apply")
                did = u["usbguard_id"]
                if did:
                    b_btn = ActionBtn(t("cc_system.disks_usb_block_btn"), f"cc_sys:usb_guard:block:perm:{did}", tone="danger_soft")
                    act_cell = f"{w_btn} {b_btn}"
                else:
                    act_cell = w_btn

            u_rows.append([
                dev_cell,
                Txt(canvas.truncate_plain(u["bus_lbl"], 13), role="schema"),
                tgt_cell,
                st_cell,
                act_cell,
            ])

        u_box.add_table(
            headers=[
                t("cc_system.device"),
                t("cc_system.disks_col_bus"),
                t("cc_system.disks_usb_col_target"),
                t("cc_system.col_state"),
                t("cc_system.col_actions"),
            ],
            widths=[18, 13, "flex", 10, 24],
            rows=u_rows,
            aligns=["left", "left", "left", "left", "right"],
        )
    else:
        u_box.add_row(f"  {Txt(t('cc_system.disks_usb_empty'), role='inactive')}")

    online_usb = [u for u in items if u["kind"] == "online" and u["is_usb_disk"]]
    active_usb = next((u for u in online_usb if u["disk_name"] == sel_disk), None)
    if active_usb is None and len(online_usb) == 1:
        active_usb = online_usb[0]

    if active_usb is not None:
        dname = active_usb["disk_name"]
        vname = active_usb["vol_name"]
        tools: list[str] = []
        if active_usb["mounted"] and vname:
            if probe.has_bin("xdg-open"):
                tools.append(ActionBtn(t("cc_system.vault_open_btn"), f"cc_sys:vol_open_fm:{vname}", tone="neutral"))
            if probe.has_bin("yazi"):
                tools.append(ActionBtn("Yazi", f"cc_sys:vol_open_yazi:{vname}", tone="neutral"))
        if active_usb["can_label"] and vname:
            tools.append(ActionBtn(t("cc_system.disks_usb_label_btn"), f"cc_sys:usb_label_open:{vname}", tone="neutral"))
        if usb["avail_formats"]:
            tools.append(ActionBtn(t("cc_system.disks_usb_fmt_btn"), f"cc_sys:usb_fmt_toggle:{dname}", tone="warn"))
        if probe.has_bin("dd"):
            tools.append(ActionBtn(t("cc_system.disks_usb_iso_btn"), f"cc_sys:usb_flash_iso:{dname}", tone="warn"))

        if tools:
            u_box.add_row(" ")
            u_box.add_kv(
                t("cc_system.disks_usb_tools_lbl", p0=dname),
                "  ".join(tools),
            )

        if dm["usb_fmt_disk"] == dname and usb["avail_formats"]:
            cur_fs = dm["usb_fmt_fs"]
            fs_pills = " ".join(
                SelectPill(lbl, f"cc_sys:usb_fmt_fs:{code}", selected=(cur_fs == code))
                for code, lbl in usb["avail_formats"]
            )
            lbl_fld = InlineField(
                "usb_fmt_lbl",
                f"cc_sys:usb_fmt_lbl_open:{dname}",
                value=dm["usb_fmt_lbl"],
                placeholder="USB_DRIVE",
                width=16,
            )
            if dm["usb_fmt_confirm"] == dname:
                do_btn = ActionBtn(t("cc_system.disks_usb_fmt_confirm"), f"cc_sys:usb_fmt_do:{dname}", tone="danger_soft")
                cx_btn = ActionBtn(t("common.cancel"), "cc_sys:usb_fmt_cancel", tone="neutral")
                fmt_right = f"{do_btn} {cx_btn}"
            else:
                fmt_right = ActionBtn(t("cc_system.disks_usb_fmt_wipe", p0=dname), f"cc_sys:usb_fmt_ask:{dname}", tone="danger_soft")
            u_box.add_kv(
                t("cc_system.disks_usb_fmt_row", p0=dname),
                f"{fs_pills}   {lbl_fld}",
                right_markup=fmt_right,
            )

    if dm["empty_rm"]:
        def _build_rm(bx: Box):
            has_eject = probe.has_bin("eject")
            rm_rows = []
            for r in dm["empty_rm"]:
                opt_act = (
                    ActionBtn(t("cc_system.disks_usb_eject_short"), f"cc_sys:usb_eject_opt:{r['path']}", tone="neutral")
                    if (r.get("is_optical") and has_eject)
                    else Txt("-", role="inactive")
                )
                rm_rows.append([
                    Txt(r["path"], role="schema"),
                    Txt(r["tran"], role="schema"),
                    Txt(r["model"], role="val"),
                    opt_act,
                ])
            bx.add_table(
                headers=[
                    t("cc_system.device"),
                    t("cc_system.disks_col_bus"),
                    t("cc_system.disks_col_model"),
                    t("cc_system.col_actions"),
                ],
                widths=[13, 8, "flex", 10],
                rows=rm_rows,
                aligns=["left", "left", "left", "right"],
            )

        rm_names = [r["name"] for r in dm["empty_rm"]]
        rm_sum = ", ".join(rm_names[:5]) + (f" +{len(rm_names) - 5}" if len(rm_names) > 5 else "")
        u_box.add_collapsible(
            cc_panel,
            "disks_empty_rm",
            t("cc_system.disks_empty_rm_sec", p0=len(dm["empty_rm"])),
            _build_rm,
            summary=rm_sum,
        )

    u_box.add_row(" ")
    return u_box


def build_cards(cc_panel, canvas: Canvas) -> list:
    ensure_disks_probed(cc_panel)
    dm = _collect_disks_data()
    disks = dm["physical_disks"]
    cards = _feedback_cards() + build_privilege_modal_card(cc_panel, canvas)

    sel_disk = dm["selected_disk"]
    sel_obj = next((d for d in disks if d["name"] == sel_disk), None)
    any_failed = any(d["smart"].get("passed") is False or (d["smart"].get("bad_sectors") or 0) > 0 for d in disks)
    any_probed = any(d["smart"].get("supported") for d in disks)

    # ── Card 1: Storage Topology Blueprint + Compact Hardware/SMART Footer ────
    map_mode = dm["map_mode"]
    top_acts = []
    if dm["disks_busy"]:
        top_acts.append(Badge(dm["disks_busy"], style="warn"))
    elif any_failed:
        top_acts.append(Badge(t("cc_system.disks_badge_warn"), style="crit"))
    elif any_probed:
        top_acts.append(StateBadge(True, t("cc_system.disks_badge_ok")))
    if sel_obj is not None:
        top_acts.append(SelectPill(t("cc_system.disks_scope_all"), "cc_sys:disks_map_mode:all", selected=(map_mode == "all")))
        top_acts.append(SelectPill(sel_obj["name"], "cc_sys:disks_map_mode:disk", selected=(map_mode == "disk")))
    if not dm["priv_disks_ok"] or not dm["helper_synced"]:
        top_acts.append(ActionBtn(t("cc_system.btn_authorize"), "priv:request:disks_inspect", tone="apply"))
    top_acts.append(ActionBtn(t("cc_system.disks_probe_short"), "cc_sys:disks_probe", tone="neutral"))

    if sel_obj is not None:
        sm = sel_obj["smart"]
        bd = sm.get("bad_detail") if isinstance(sm.get("bad_detail"), dict) else {}

        i_hdr = Box(
            t("cc_system.disks_topo_title", p0=len(disks)),
            icon="\uf0a0",
            actions=top_acts,
            highlighted=False,
            open_bottom=True,
        )
        i_hdr.add_row(" ")

        i_foot = Box("", highlighted=False, open_top=True)
        i_foot.add_row(" ")

        fw = sm.get("firmware") or "-"
        bus_info = sel_obj["media"] if sel_obj["tran"].lower() == sel_obj["media"].lower() else f"{sel_obj['tran']} ({sel_obj['media']})"
        hw_tools = []
        if sel_obj["is_ejectable"]:
            hw_tools.append(ActionBtn(t("cc_system.disks_eject_btn"), f"cc_sys:disk_eject:{sel_obj['name']}", tone="danger_soft"))
        if probe.has_bin("cfdisk"):
            hw_tools.append(ActionBtn(t("cc_system.disks_cfdisk_btn"), f"cc_sys:disk_cfdisk:{sel_obj['path']}", tone="warn"))
        if probe.has_bin("smartctl"):
            hw_tools.append(ActionBtn("smartctl", f"cc_sys:disk_smart_term:{sel_obj['path']}", tone="neutral"))
        i_foot.add_kv(
            t("cc_system.disks_insp_sel_drive"),
            Txt(canvas.truncate_plain(f"{sel_obj['model']} · FW {fw} · {bus_info}", 36), role="val"),
            right_markup=" ".join(hw_tools),
        )

        passed = sm.get("passed")
        bad_n = sm.get("bad_sectors")
        if passed is True:
            sm_badge = StateBadge(True, t("cc_system.disks_smart_ok"))
        elif passed is False:
            sm_badge = Badge(t("cc_system.disks_smart_fail"), style="crit")
        else:
            sm_badge = Txt(t("cc_system.disks_smart_na"), role="inactive")

        tele_parts = []
        if bad_n is not None:
            if bad_n > 0:
                u_err = bd.get("media", 0) or bd.get("uncorr", 0)
                tele_parts.append(Txt(f"Bad {bad_n} (R:{bd.get('realloc', 0)}·P:{bd.get('pending', 0)}·U:{u_err})", role="fault"))
            else:
                tele_parts.append(Txt("Bad 0", role="vitality"))
        if sm.get("temp_c") is not None:
            tele_parts.append(Txt(f"{sm['temp_c']}°C", role=_temp_role(sm["temp_c"])))
        if sm.get("wear_pct") is not None:
            tele_parts.append(Txt(t("cc_system.disks_wear_lbl", p0=sm["wear_pct"]), role="val"))
        tele_mid = " · ".join(tele_parts) if tele_parts else Txt(t("cc_system.disks_smart_hint"), role="schema")

        spare = sm.get("spare_pct")
        tbw = format_bytes_short(sm["bytes_written"]) if sm.get("bytes_written") else ""
        r_parts = []
        if sm.get("power_on_hours") is not None:
            r_parts.append(Txt(f"{sm['power_on_hours']}h", role="schema"))
        if tbw:
            r_parts.append(Txt(tbw, role="schema"))
        if spare is not None:
            r_parts.append(Txt(f"S:{spare}%", role="vitality" if spare > 20 else "attention"))
        elif dm["smart_updated_at"]:
            r_parts.append(Txt(dm["smart_updated_at"][5:16], role="schema"))
        tele_right = " · ".join(r_parts)
        i_foot.add_kv(
            t("cc_system.disks_insp_smart"),
            f"{sm_badge}  {tele_mid}",
            right_markup=tele_right,
        )
        i_foot.add_row(" ")

        inset_px = max(14.0, float(canvas.char_w) * 2.0)
        map_w = DiskPartitionMapWidget(
            disks,
            dm["volumes"],
            dm["vgs"],
            sel_disk,
            dm["selected_volume"],
            map_mode,
            cc_panel,
            inset_x=inset_px,
        )
        cards.append(AsciiCard(i_hdr, canvas, embedded_widget=map_w, footer_box_model=i_foot))
    else:
        empty_box = Box(t("cc_system.disks_topo_title", p0=0), icon="\uf0a0", actions=top_acts, highlighted=False)
        empty_box.add_row(" ")
        empty_box.add_row(f"  {Txt(t('cc_system.disks_none'), role='inactive')}")
        empty_box.add_row(" ")
        cards.append(empty_box)

    mnt_lbl = t("cc_system.vault_mount_short")
    umnt_lbl = t("cc_system.vault_umount_short")
    act_w = max(len(mnt_lbl), len(umnt_lbl), 7)

    # ── Card 2: USB & Removable Media Hub ─────────────────────────────────────
    cards.append(_build_usb_card(cc_panel, canvas, dm, mnt_lbl, umnt_lbl))

    # ── Card 3: Volumes, Partitions & User Mounts ─────────────────────────────
    scope = dm["scope"]
    if scope == "all":
        vols = dm["volumes"]
    elif scope == "mountable":
        vols = [v for v in dm["volumes"] if v["is_mountable"] or v["is_luks_locked"] or v["is_luks_unlocked"]]
    else:
        vols = [v for v in dm["volumes"] if v["disk"] == sel_disk]
    sel_vol = dm["selected_volume"]

    scope_pills = [
        SelectPill(t("cc_system.disks_scope_all"), "cc_sys:disks_scope:all", selected=(scope == "all")),
        SelectPill(t("cc_system.disks_scope_sel", p0=sel_disk or "-"), "cc_sys:disks_scope:disk", selected=(scope == "disk")),
        SelectPill(t("cc_system.disks_scope_mountable"), "cc_sys:disks_scope:mountable", selected=(scope == "mountable")),
    ]
    v_box = Box(
        t("cc_system.disks_vols_title", p0=len(vols)),
        icon="\uf0ce",
        actions=scope_pills,
        highlighted=False,
    )
    v_box.add_row(" ")

    v_rows = []
    for v in vols[:28]:
        indent = "  " * min(2, v["depth"])
        ptag = _short_part_num(v["name"])
        if v["is_mountable"] and v["alias"] != v["name"]:
            vol_lbl = f"{indent}{v['alias']} ({ptag})"
        else:
            vol_lbl = f"{indent}{v['name']}"

        if v["mounted"]:
            mp_cell = Txt(canvas.truncate_plain(v["mountpoint"], 24), role="val")
        elif v["is_mountable"]:
            mp_cell = Txt(canvas.truncate_plain(f"○ {v['target_mp']}", 24), role="inactive")
        else:
            mp_cell = Txt("-", role="inactive")

        if v["is_mountable"]:
            auto_cell = SelectPill(
                t("common.on") if v["automount"] else t("common.off"),
                f"cc_sys:vol_auto_toggle:{v['name']}",
                selected=v["automount"],
                style="secondary",
            )
        elif v["in_fstab"]:
            auto_cell = Txt(t("cc_system.disks_boot_tag"), role="schema")
        else:
            auto_cell = Txt("-", role="inactive")

        up = v["use_pct"]
        cp = v.get("cow_pct")
        if up is not None:
            use_cell = f"{ProgressBar(up, width=5)} {Txt(f'{up:3.0f}%', role=_use_role(up))}"
        elif cp is not None:
            use_cell = f"{ProgressBar(cp, width=5)} {Txt(f'C{cp:2.0f}%', role='attention' if cp >= 60 else 'val')}"
        else:
            use_cell = Txt("-", role="inactive")

        if v["is_protected"]:
            act_cell = Txt(t("cc_system.disks_tag_system"), role="schema")
        elif v["mounted"] and v["is_mountable"]:
            act_cell = ActionBtn(umnt_lbl, f"cc_sys:vol_umount:{v['name']}", tone="danger_soft", min_chars=act_w)
        elif v["is_mountable"]:
            act_cell = ActionBtn(mnt_lbl, f"cc_sys:vol_mount:{v['name']}", tone="apply", min_chars=act_w)
        elif v["is_luks_locked"]:
            act_cell = ActionBtn(t("cc_system.disks_unlock_btn"), f"cc_sys:vol_luks_unlock:{v['name']}", tone="apply")
        elif v["is_luks_unlocked"]:
            act_cell = ActionBtn(t("cc_system.disks_lock_btn"), f"cc_sys:vol_luks_lock:{v['name']}", tone="danger_soft")
        else:
            act_cell = Txt("-", role="inactive")

        v_is_sel = bool(v["name"] == sel_vol)
        v_rows.append([
            InspectorCell(canvas.truncate_plain(vol_lbl, 21), f"cc_sys:vol_sel:{v['name']}", selected=v_is_sel),
            Txt(f"{v['size_h']} · {v['fstype']}", role="val"),
            mp_cell,
            auto_cell,
            use_cell,
            act_cell,
        ])
    if v_rows:
        v_box.add_table(
            headers=[
                t("cc_system.disks_col_volume"),
                t("cc_system.disks_col_size_fs"),
                t("cc_system.mountpoint"),
                t("cc_system.vault_col_auto"),
                t("cc_system.use"),
                t("cc_system.col_actions"),
            ],
            widths=[22, 13, "flex", 7, 13, 11],
            rows=v_rows,
            aligns=["left", "left", "left", "center", "right", "right"],
        )
    else:
        v_box.add_row(f"  {Txt(t('cc_system.disks_vols_empty'), role='inactive')}")

    if dm["lvs"]:
        def _build_lvm(bx: Box):
            lv_rows = [
                [
                    Txt(r["vg_name"], role="schema"),
                    Txt(r["lv_name"], role="focus"),
                    Txt(r["size_h"], role="val"),
                    Txt(r["lv_attr"], role="schema"),
                    Txt(r["data_pct_s"], role="inactive" if r["data_pct_s"] == "-" else "val"),
                ]
                for r in dm["lvs"][:16]
            ]
            bx.add_table(
                headers=["VG", t("cc_system.lv"), t("cc_system.size"), "ATTR", t("cc_system.data")],
                widths=[10, "flex", 10, 12, 10],
                rows=lv_rows,
            )

        vg_sum = " · ".join(f"{vg['vg_name']} {vg['size_h']} ({vg['free_h']} {t('cc_system.disks_map_vg_free').lower()})" for vg in dm["vgs"])
        v_box.add_collapsible(
            cc_panel,
            "sys_lvm",
            t("cc_system.lvm_logical_volumes", p0=len(dm["lvs"])),
            _build_lvm,
            summary=vg_sum,
        )

    v_box.add_row(" ")
    cards.append(v_box)

    # ── Card 4: Selected Volume Inspector & User Mount Controls ───────────────
    sel_v = next((v for v in dm["volumes"] if v["name"] == sel_vol), None)
    if sel_v is not None:
        v_acts = []
        if sel_v["mounted"]:
            v_acts.append(StateBadge(True, t("cc_system.disks_state_mounted")))
        else:
            v_acts.append(Txt(f"○ {t('cc_system.disks_state_unmounted')}", role="inactive"))
        if sel_v["is_mountable"]:
            if sel_v["mounted"]:
                v_acts.append(ActionBtn(t("cc_system.disks_remount_btn"), f"cc_sys:vol_remount:{sel_v['name']}", tone="neutral"))
                v_acts.append(ActionBtn(t("cc_system.disks_umount_btn"), f"cc_sys:vol_umount:{sel_v['name']}", tone="danger_soft"))
            else:
                v_acts.append(ActionBtn(t("cc_system.disks_mount_btn"), f"cc_sys:vol_mount:{sel_v['name']}", tone="apply"))
        if sel_v["mounted"] and sel_v["active_mp"] and sel_v["active_mp"] != "[SWAP]":
            if probe.has_bin("xdg-open"):
                v_acts.append(ActionBtn(t("cc_system.vault_open_btn"), f"cc_sys:vol_open_fm:{sel_v['name']}", tone="neutral"))
            if probe.has_bin("yazi"):
                v_acts.append(ActionBtn("Yazi", f"cc_sys:vol_open_yazi:{sel_v['name']}", tone="neutral"))
        if sel_v["is_luks_locked"]:
            v_acts.append(ActionBtn(t("cc_system.disks_unlock_btn"), f"cc_sys:vol_luks_unlock:{sel_v['name']}", tone="apply"))
        elif sel_v["is_luks_unlocked"]:
            v_acts.append(ActionBtn(t("cc_system.disks_lock_btn"), f"cc_sys:vol_luks_lock:{sel_v['name']}", tone="danger_soft"))

        disp_title = sel_v["alias"] if (sel_v["alias"] != sel_v["name"]) else sel_v["name"]
        vi_box = Box(
            t("cc_system.disks_vol_insp_title", p0=canvas.truncate_plain(disp_title, 26)),
            icon="\uf07c",
            actions=v_acts,
            highlighted=False,
        )
        vi_box.add_row(" ")

        uuid_right = ""
        if sel_v["uuid"]:
            u_short = sel_v["uuid"][:12] + ("…" if len(sel_v["uuid"]) > 12 else "")
            u_txt = Txt(u_short, role="schema")
            u_btn = ActionBtn(t("cc_system.disks_copy_btn"), f"cc_sys:vol_copy_uuid:{sel_v['name']}", tone="neutral")
            uuid_right = f"{u_txt}  {u_btn}"
        vi_box.add_kv(
            t("cc_system.disks_insp_dev_type"),
            Txt(canvas.truncate_plain(f"{sel_v['path']} · {sel_v['fstype']} · {_role_label(sel_v['role'])}", 28), role="val"),
            right_markup=uuid_right,
        )

        up = sel_v["use_pct"]
        if sel_v["mounted"] and up is not None:
            free_lbl = t("cc_system.disks_free_lbl")
            cap_str = f"{sel_v['fsused_h']} / {sel_v['size_h']} ({sel_v['fsavail_h']} {free_lbl} · {up:.0f}%)"
            cap_val = f"{ProgressBar(up, width=10)}  {Txt(cap_str, role=_use_role(up))}"
            cap_right = (
                ActionBtn("TRIM", f"cc_sys:vol_trim:{sel_v['name']}", tone="warn")
                if (sel_v["is_ssd"] and sel_v["rw_mode"] != "ro" and probe.has_bin("fstrim"))
                else ""
            )
        else:
            cap_val = Txt(f"{sel_v['size_h']}  ({sel_v['flags']})", role="val")
            cap_right = (
                ActionBtn(t("cc_system.disks_fsck_btn"), f"cc_sys:vol_fsck_term:{sel_v['name']}", tone="warn")
                if (sel_v["is_mountable"] and not sel_v["mounted"])
                else ""
            )
        vi_box.add_kv(t("cc_system.disks_insp_cap_use"), cap_val, right_markup=cap_right)

        if sel_v["is_mountable"]:
            alias_fld = InlineField(
                "disk_vol_alias",
                f"cc_sys:vol_edit_alias:{sel_v['name']}",
                value=sel_v["alias"],
                placeholder="Windows..",
                width=24,
            )
            own_sub = []
            if sel_v["can_label"] and not sel_v["mounted"]:
                own_sub.append(ActionBtn(t("cc_system.disks_usb_label_btn"), f"cc_sys:usb_label_open:{sel_v['name']}", tone="neutral"))
            if sel_v["posix_root_owned"]:
                own_sub.append(ActionBtn(t("cc_system.disks_take_own_btn"), f"cc_sys:vol_take_own:{sel_v['name']}", tone="apply"))
            vi_box.add_kv(t("cc_system.disks_insp_alias"), alias_fld, right_markup=" ".join(own_sub))

            mp_fld = InlineField(
                "disk_vol_mp",
                f"cc_sys:vol_edit_mp:{sel_v['name']}",
                value=sel_v["target_mp"],
                placeholder="/mnt/..",
                width=30,
            )
            rst_mp_btn = (
                ActionBtn(t("cc_system.vault_insp_reset_btn"), f"cc_sys:vol_reset_mp:{sel_v['name']}", tone="warn")
                if sel_v["is_custom_mp"]
                else ""
            )
            vi_box.add_kv(t("cc_system.vault_insp_mp"), mp_fld, right_markup=rst_mp_btn)

            am_on = bool(sel_v["automount"])
            rw_is = sel_v["rw_mode"] == "rw"
            boot_acc = " ".join([
                SelectPill(t("cc_system.disks_auto_boot_opt"), f"cc_sys:vol_auto_set:{sel_v['name']}:1", selected=am_on),
                SelectPill(t("cc_system.disks_manual_opt"), f"cc_sys:vol_auto_set:{sel_v['name']}:0", selected=not am_on),
                " ",
                SelectPill(t("cc_system.disks_rw_opt"), f"cc_sys:vol_rw_set:{sel_v['name']}:rw", selected=rw_is),
                SelectPill(t("cc_system.disks_ro_opt"), f"cc_sys:vol_rw_set:{sel_v['name']}:ro", selected=not rw_is),
            ])
            rst_cfg_btn = (
                ActionBtn(t("cc_system.disks_reset_cfg_btn"), f"cc_sys:vol_reset:{sel_v['name']}", tone="warn")
                if sel_v["is_configured"]
                else ""
            )
            vi_box.add_kv(t("cc_system.disks_insp_boot_acc"), boot_acc, right_markup=rst_cfg_btn)

            acc_s = _desktop_access_summary(sel_v, dm["settings"])
            vi_box.add_kv(t("cc_system.vault_insp_access"), Txt(canvas.truncate_plain(acc_s, 62), role="schema"))

            def _build_defaults(bx: Box):
                st = dm["settings"]
                cur_vis = st["visibility"]
                vis_pills = " ".join(
                    SelectPill(t(lbl_k), f"cc_sys:disks_vis_set:{vid}", selected=(cur_vis == vid))
                    for vid, lbl_k in (
                        ("symlink", "cc_system.disks_vis_symlink"),
                        ("filemanager", "cc_system.vault_vis_filemanager"),
                        ("both", "cc_system.vault_vis_both"),
                        ("none", "cc_system.vault_vis_none"),
                    )
                )
                bx.add_kv(t("cc_system.vault_cfg_visibility"), vis_pills)

                base_fld = InlineField(
                    "disks_base_mp",
                    "cc_sys:disks_edit_base_mp",
                    value=st["base_mountpoint"],
                    placeholder="/mnt",
                    width=18,
                )
                sym_fld = InlineField(
                    "disks_symdir",
                    "cc_sys:disks_edit_symdir",
                    value=st["symlink_dir"],
                    placeholder="~/Disks",
                    width=18,
                )
                bx.add_kv(t("cc_system.disks_cfg_base_sym"), f"{base_fld}   {Txt('·', role='schema')}   {sym_fld}")

                opts_fld = InlineField(
                    "disk_vol_opts",
                    f"cc_sys:vol_edit_opts:{sel_v['name']}",
                    value=sel_v["extra_opts"],
                    placeholder=t("cc_system.vault_ph_mopts"),
                    width=32,
                )
                bx.add_kv(t("cc_system.vault_cfg_mount_opts"), opts_fld)

            vi_box.add_collapsible(
                cc_panel,
                "disks_user_defaults",
                t("cc_system.disks_defaults_sec"),
                _build_defaults,
                summary=f"{dm['settings']['base_mountpoint']} · {dm['settings']['symlink_dir']}",
            )
        elif sel_v["is_protected"]:
            vi_box.add_kv(t("cc_system.disks_insp_protection"), Txt(t("cc_system.disks_protected_note"), role="schema"))

        vi_box.add_row(" ")
        cards.append(vi_box)

    return cards
