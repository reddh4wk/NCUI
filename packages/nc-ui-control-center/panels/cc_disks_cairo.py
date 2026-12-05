#!/usr/bin/env python3
"""Shared Cairo visualization widgets & formatters for Control Center Storage & Disks."""

import math
import os
import re
import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("Pango", "1.0")
gi.require_version("PangoCairo", "1.0")
from gi.repository import Gdk, Gtk, Pango, PangoCairo  # noqa: E402

from core.config import THEME  # noqa: E402
from core.i18n import t  # noqa: E402
from ui.kit import (  # noqa: E402
    get_semantic_palette,
    hex_to_rgba_f as _hex_rgba,
    rounded_rect_path as _rounded_rect,
    temp_role,
)
from ui.markup import format_bytes_short  # noqa: E402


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


def _draw_pango_text(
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
        return _draw_pango_text(cr, text, x, y, font_desc, color_hex, alpha=alpha, max_w=max_w, align=align)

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
        io = d.get("io") or {}
        io_tot = float(io.get("read_mbs") or 0.0) + float(io.get("write_mbs") or 0.0)
        foot_s = f"{t_str} · {st_s}"
        if io_tot >= 0.2:
            foot_s = f"{foot_s} · {io_tot:.0f}M/s"
        self._draw_text(cr, foot_s, x + 8.0, y + 41.0, f_sub, st_c, alpha=0.92, max_w=w - 16.0)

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


class DiskHealthTelemetryWidget(Gtk.DrawingArea):
    """Cyber-TUI Cairo dashboard: 240-deg Endurance & Thermal arc gauges + live I/O sparkline."""

    def __init__(self, disk: dict, inset_x: float = 16.0) -> None:
        super().__init__()
        self._disk = dict(disk or {})
        self._inset_x = max(8.0, float(inset_x))
        self._widget_w = 860
        self._widget_h = 206
        self.set_size_request(360, self._widget_h)
        self.set_hexpand(True)
        self.connect("size-allocate", self._on_size_allocate)
        self.connect("draw", self._on_draw)

    def sync_from(self, other: "DiskHealthTelemetryWidget") -> None:
        """Update disk metrics in-place across periodic refreshes without rebuilding the Cairo widget."""
        self._disk = dict(other._disk)
        self._inset_x = other._inset_x
        self.queue_draw()

    def _on_size_allocate(self, _w, alloc) -> None:
        if alloc.width > 120 and abs(alloc.width - self._widget_w) > 1:
            self._widget_w = alloc.width
            self.queue_draw()

    @staticmethod
    def _draw_arc_gauge(
        cr,
        cx: float,
        cy: float,
        radius: float,
        frac: float,
        fg_hex: str,
        track_hex: str,
    ) -> None:
        start_a = math.radians(150.0)
        span_a = math.radians(240.0)
        end_a = start_a + span_a
        cr.save()
        cr.set_line_cap(1)  # CAIRO_LINE_CAP_ROUND
        cr.set_line_width(7.5)
        cr.new_sub_path()
        cr.set_source_rgba(*_hex_rgba(track_hex, 0.48))
        cr.arc(cx, cy, radius, start_a, end_a)
        cr.stroke()
        clamped = max(0.0, min(1.0, float(frac)))
        if clamped > 0.01:
            cr.new_sub_path()
            cr.set_source_rgba(*_hex_rgba(fg_hex, 0.96))
            cr.arc(cx, cy, radius, start_a, start_a + span_a * clamped)
            cr.stroke()
        cr.restore()

    def _on_draw(self, _w, cr) -> bool:
        alloc = self.get_allocation()
        w = max(480.0, float(alloc.width or self._widget_w))
        h = float(alloc.height or self._widget_h)
        bx = float(self._inset_x)
        bw = max(360.0, w - 2.0 * bx)

        pal = get_semantic_palette()
        surf_hex = str((THEME.get("colors") or {}).get("bg_panel") or pal["structure_bg"])
        font_family = str((THEME.get("typography") or {}).get("font_family", "monospace") or "monospace")
        base_pt = float((THEME.get("typography") or {}).get("font_size", 11) or 11)

        f_hdr = Pango.FontDescription()
        f_hdr.set_family(font_family)
        f_hdr.set_weight(Pango.Weight.BOLD)
        f_hdr.set_size(int(round(base_pt * 0.85 * Pango.SCALE)))

        f_big = Pango.FontDescription()
        f_big.set_family(font_family)
        f_big.set_weight(Pango.Weight.BOLD)
        f_big.set_size(int(round(base_pt * 1.18 * Pango.SCALE)))

        f_sub = Pango.FontDescription()
        f_sub.set_family(font_family)
        f_sub.set_size(int(round(base_pt * 0.80 * Pango.SCALE)))

        f_mini = Pango.FontDescription()
        f_mini.set_family(font_family)
        f_mini.set_size(int(round(base_pt * 0.68 * Pango.SCALE)))

        # Outer blueprint container
        _rounded_rect(cr, bx + 0.5, 0.5, bw - 1.0, h - 1.0, 6.0)
        cr.set_source_rgba(*_hex_rgba(pal["structure_bg"], 0.64))
        cr.fill_preserve()
        cr.set_source_rgba(*_hex_rgba(pal["structure"], 0.90))
        cr.set_line_width(1.0)
        cr.stroke()

        cr.save()
        _rounded_rect(cr, bx + 1.0, 1.0, bw - 2.0, h - 2.0, 5.5)
        cr.clip()

        # Subtle cyber dot grid
        cr.save()
        cr.set_source_rgba(*_hex_rgba(pal["structure"], 0.18))
        gx = bx + 16.0
        while gx < bx + bw - 12.0:
            gy = 24.0
            while gy < h - 10.0:
                cr.rectangle(gx, gy, 1.1, 1.1)
                gy += 18.0
            gx += 18.0
        cr.fill()
        cr.restore()

        pad_x = 14.0
        ux = bx + pad_x
        uw = bw - 2.0 * pad_x

        d = self._disk
        sm = d.get("smart") or {}
        io = d.get("io") or {}
        passed = sm.get("passed")
        wear_p = sm.get("wear_pct")
        spare_p = sm.get("spare_pct")
        bad_s = sm.get("bad_sectors")
        temp_c = sm.get("temp_c")

        # Top header bar
        _draw_pango_text(cr, t("cc_system.disks_hl_banner"), ux, 8.0, f_hdr, pal["intent"], alpha=0.95, max_w=uw * 0.65)
        if passed is True:
            st_txt, st_col = f"● {t('cc_system.disks_smart_ok')}", pal["vitality"]
        elif passed is False:
            st_txt, st_col = f"▲ {t('cc_system.disks_smart_fail')}", pal["fault"]
        else:
            st_txt, st_col = f"○ {t('cc_system.disks_smart_na')}", pal["schema"]
        _draw_pango_text(cr, st_txt, ux + uw * 0.65, 8.0, f_hdr, st_col, alpha=0.95, max_w=uw * 0.35, align=Pango.Alignment.RIGHT)

        # 3 equal framed telemetry panels
        gap = 10.0
        cw = (uw - 2.0 * gap) / 3.0
        cy = 30.0
        ch = h - cy - 12.0

        # Panel 1: Health & Endurance Arc
        x1 = ux
        if passed is False or (bad_s is not None and bad_s > 0):
            life_role = "fault"
            life_frac = 0.12 if passed is False else max(0.15, (100.0 - float(wear_p or 50)) / 100.0)
            life_center = f"{max(0, 100 - int(wear_p))}%" if wear_p is not None else "FAIL"
        elif wear_p is not None:
            rem = max(0, 100 - int(wear_p))
            life_role = "vitality" if rem >= 70 else ("attention" if rem >= 30 else "fault")
            life_frac = rem / 100.0
            life_center = f"{rem}%"
        elif passed is True:
            life_role = "vitality"
            life_frac = 1.0
            life_center = "100%"
        else:
            life_role = "schema"
            life_frac = 0.0
            life_center = t("cc_system.disks_smart_na")

        c1_fg = pal.get(life_role, pal["schema"])
        c1_bg = pal.get(f"{life_role}_bg", surf_hex)
        _rounded_rect(cr, x1 + 0.5, cy + 0.5, cw - 1.0, ch - 1.0, 5.0)
        cr.set_source_rgba(*_hex_rgba(c1_bg, 0.42))
        cr.fill_preserve()
        cr.set_source_rgba(*_hex_rgba(c1_fg, 0.65))
        cr.set_line_width(1.1)
        cr.stroke()

        _draw_pango_text(cr, t("cc_system.disks_map_life"), x1 + 10.0, cy + 7.0, f_sub, pal["schema"], alpha=0.95, max_w=cw - 20.0)
        arc_r = min(40.0, cw * 0.25, ch * 0.28)
        arc1_cx = x1 + cw * 0.5
        arc1_cy = cy + 68.0
        self._draw_arc_gauge(cr, arc1_cx, arc1_cy, arc_r, life_frac, c1_fg, pal["structure"])
        _draw_pango_text(cr, life_center, x1 + 8.0, arc1_cy - 11.0, f_big, pal["focus"], max_w=cw - 16.0, align=Pango.Alignment.CENTER)
        _draw_pango_text(cr, t("cc_system.disks_hl_endurance"), x1 + 8.0, arc1_cy + 14.0, f_mini, pal["schema"], max_w=cw - 16.0, align=Pango.Alignment.CENTER)

        sp_s = f"{t('cc_system.disks_spare_lbl', p0=spare_p)}" if spare_p is not None else t("cc_system.disks_smart_na")
        bad_n = bad_s if bad_s is not None else 0
        _draw_pango_text(cr, sp_s, x1 + 10.0, cy + ch - 36.0, f_sub, pal["focus_val"], alpha=0.92, max_w=cw - 20.0)
        _draw_pango_text(
            cr,
            f"Bad: {bad_n}",
            x1 + 10.0,
            cy + ch - 20.0,
            f_sub,
            pal["vitality"] if bad_n == 0 else pal["fault"],
            alpha=0.95,
            max_w=cw - 20.0,
        )

        # Panel 2: Thermal & Lifetime Arc
        x2 = ux + cw + gap
        t_role = _temp_role(temp_c)
        t_fg = pal.get(t_role, pal["schema"])
        t_bg = pal.get(f"{t_role}_bg", surf_hex)
        _rounded_rect(cr, x2 + 0.5, cy + 0.5, cw - 1.0, ch - 1.0, 5.0)
        cr.set_source_rgba(*_hex_rgba(t_bg, 0.42))
        cr.fill_preserve()
        cr.set_source_rgba(*_hex_rgba(t_fg, 0.65))
        cr.set_line_width(1.1)
        cr.stroke()

        _draw_pango_text(cr, t("cc_system.disks_map_thermal"), x2 + 10.0, cy + 7.0, f_sub, pal["schema"], alpha=0.95, max_w=cw - 20.0)
        t_frac = max(0.0, min(1.0, (float(temp_c) - 20.0) / 60.0)) if temp_c is not None else 0.0
        arc2_cx = x2 + cw * 0.5
        self._draw_arc_gauge(cr, arc2_cx, arc1_cy, arc_r, t_frac, t_fg, pal["structure"])
        t_center = f"{temp_c}°C" if temp_c is not None else t("cc_system.disks_smart_na")
        _draw_pango_text(cr, t_center, x2 + 8.0, arc1_cy - 11.0, f_big, pal["focus"], max_w=cw - 16.0, align=Pango.Alignment.CENTER)
        _draw_pango_text(cr, "20..80°C", x2 + 8.0, arc1_cy + 14.0, f_mini, pal["schema"], max_w=cw - 16.0, align=Pango.Alignment.CENTER)

        poh = sm.get("power_on_hours")
        pcyc = sm.get("power_cycles")
        tbw = format_bytes_short(sm["bytes_written"]) if sm.get("bytes_written") else "-"
        tbr = format_bytes_short(sm["bytes_read"]) if sm.get("bytes_read") else ""
        l2a = f"{poh}h" if poh is not None else "-"
        if pcyc is not None:
            l2a += f" · {pcyc} {t('cc_system.disks_cycles_lbl')}"
        l2b = f"TBW {tbw}" + (f" · R {tbr}" if tbr else "")
        _draw_pango_text(cr, l2a, x2 + 10.0, cy + ch - 36.0, f_sub, pal["focus_val"], alpha=0.92, max_w=cw - 20.0)
        _draw_pango_text(cr, l2b, x2 + 10.0, cy + ch - 20.0, f_sub, pal["schema"], alpha=0.92, max_w=cw - 20.0)

        # Panel 3: Live I/O Throughput & Benchmark Sparkline
        x3 = ux + 2.0 * (cw + gap)
        _rounded_rect(cr, x3 + 0.5, cy + 0.5, cw - 1.0, ch - 1.0, 5.0)
        cr.set_source_rgba(*_hex_rgba(surf_hex, 0.55))
        cr.fill_preserve()
        cr.set_source_rgba(*_hex_rgba(pal["intent"], 0.65))
        cr.set_line_width(1.1)
        cr.stroke()

        r_mbs = float(io.get("read_mbs") or 0.0)
        w_mbs = float(io.get("write_mbs") or 0.0)
        hr = list(io.get("hist_r") or [0.0, 0.0])
        hw = list(io.get("hist_w") or [0.0, 0.0])
        if len(hr) < 2:
            hr = [0.0, r_mbs]
        if len(hw) < 2:
            hw = [0.0, w_mbs]

        _draw_pango_text(cr, t("cc_system.disks_hl_io_graph"), x3 + 10.0, cy + 7.0, f_sub, pal["schema"], alpha=0.95, max_w=cw - 20.0)

        px = x3 + 10.0
        py = cy + 28.0
        pw = max(40.0, cw - 20.0)
        ph = max(48.0, ch - 76.0)
        _rounded_rect(cr, px, py, pw, ph, 3.0)
        cr.set_source_rgba(*_hex_rgba(pal["structure_bg"], 0.80))
        cr.fill_preserve()
        cr.set_source_rgba(*_hex_rgba(pal["structure"], 0.60))
        cr.set_line_width(0.8)
        cr.stroke()

        # Horizontal reference gridlines
        cr.save()
        cr.set_source_rgba(*_hex_rgba(pal["structure"], 0.40))
        cr.set_dash([2.0, 3.0])
        for frac_g in (0.33, 0.66):
            gy = py + ph * frac_g
            cr.move_to(px + 2.0, gy)
            cr.line_to(px + pw - 2.0, gy)
        cr.stroke()
        cr.restore()

        peak = max([10.0] + hr + hw) * 1.15

        def _plot_series(vals: list[float], col_hex: str, fill_alpha: float) -> None:
            pts: list[tuple[float, float]] = []
            n = len(vals)
            for idx, v in enumerate(vals):
                fx = px + 2.0 + (pw - 4.0) * (idx / float(max(1, n - 1)))
                fy = py + ph - 3.0 - (ph - 6.0) * max(0.0, min(1.0, float(v) / peak))
                pts.append((fx, fy))
            if len(pts) < 2:
                return
            cr.save()
            cr.move_to(pts[0][0], py + ph - 2.0)
            for fx, fy in pts:
                cr.line_to(fx, fy)
            cr.line_to(pts[-1][0], py + ph - 2.0)
            cr.close_path()
            cr.set_source_rgba(*_hex_rgba(col_hex, fill_alpha))
            cr.fill()
            cr.move_to(pts[0][0], pts[0][1])
            for fx, fy in pts[1:]:
                cr.line_to(fx, fy)
            cr.set_source_rgba(*_hex_rgba(col_hex, 0.95))
            cr.set_line_width(1.6)
            cr.stroke()
            cr.restore()

        _plot_series(hr, pal["vitality"], 0.16)
        _plot_series(hw, pal["attention"], 0.14)

        _draw_pango_text(cr, f"R: {r_mbs:.1f} MB/s", x3 + 10.0, cy + ch - 36.0, f_sub, pal["vitality"], alpha=0.95, max_w=(cw - 24.0) * 0.5)
        _draw_pango_text(cr, f"W: {w_mbs:.1f} MB/s", x3 + 10.0 + (cw - 20.0) * 0.5, cy + ch - 36.0, f_sub, pal["attention"], alpha=0.95, max_w=(cw - 20.0) * 0.5, align=Pango.Alignment.RIGHT)
        bench_v = d.get("bench_mbs")
        b_lbl = t("cc_system.disks_hl_bench_val", p0=f"{float(bench_v):.0f}") if bench_v is not None else t("cc_system.disks_hl_bench_idle")
        _draw_pango_text(cr, b_lbl, x3 + 10.0, cy + ch - 20.0, f_sub, pal["intent"] if bench_v is not None else pal["schema"], alpha=0.92, max_w=cw - 20.0)

        cr.restore()
        return False


def _fs_strip_palette(seg: dict, pal: dict, surf_hex: str) -> tuple[str, str]:
    """Return `(frame_hex, fill_hex)` for a partition slice in `DiskPartitionStripWidget`."""
    if seg.get("is_unalloc"):
        return pal["structure"], surf_hex
    fst = str(seg.get("fstype_low") or seg.get("fstype") or "").lower()
    if seg.get("protected") or seg.get("role") == "system":
        return pal["vitality"], pal["vitality_bg"]
    if fst in ("ext4", "ext3", "ext2"):
        return pal["vitality"], pal["vitality_bg"]
    if fst in ("ntfs", "ntfs3"):
        return pal["intent"], pal["intent_bg"]
    if fst in ("vfat", "fat32", "fat", "msdos", "exfat"):
        return pal["vitality_soft"], pal["vitality_bg"]
    if fst in ("btrfs", "xfs", "f2fs", "lvm2_member"):
        return pal["attention"], pal["attention_bg"]
    if fst in ("linux-swap", "swap"):
        return pal["interrupt"], pal["interrupt_bg"]
    if fst == "crypto_luks":
        return pal["attention"], pal["attention_bg"]
    brd, fill, _ = _part_palette(seg, pal, surf_hex)
    return brd, fill


def _draw_diag_hatch(cr, x: float, y: float, w: float, h: float, rad: float, col_hex: str, alpha: float = 0.28, step: float = 7.0) -> None:
    cr.save()
    _rounded_rect(cr, x, y, w, h, rad)
    cr.clip()
    cr.set_source_rgba(*_hex_rgba(col_hex, alpha))
    cr.set_line_width(1.0)
    span = w + h
    pos = -h
    while pos < span:
        cr.move_to(x + pos, y + h)
        cr.line_to(x + pos + h, y)
        pos += step
    cr.stroke()
    cr.restore()


class DiskPartitionStripWidget(Gtk.EventBox):
    """Interactive graphical Cairo partition strip for inspecting and selecting disk slices."""

    def __init__(
        self,
        disk: dict | None,
        pttype: str,
        segs: list[dict],
        sel_id: str,
        cc_panel,
        *,
        inset_x: float = 16.0,
        on_select_uri_prefix: str = "cc_sys:vol_sel:",
        click_unalloc: bool = False,
    ) -> None:
        super().__init__()
        self._disk = disk
        self._pttype = str(pttype or "-")
        self._segs = list(segs or [])
        self._sel_id = str(sel_id or "")
        self._cc_panel = cc_panel
        self._inset_x = max(8.0, float(inset_x))
        self._sel_uri_prefix = str(on_select_uri_prefix or "cc_sys:vol_sel:")
        self._click_unalloc = bool(click_unalloc)
        self._widget_w = 860
        self._hits: list[tuple[float, float, float, float, dict]] = []
        self._hover_seg: dict | None = None

        self._da = Gtk.DrawingArea()
        self._da.set_size_request(-1, 108)
        self._da.connect("draw", self._on_draw)
        self._da.connect("size-allocate", self._on_size_allocate)
        self.add(self._da)

        self.add_events(
            self.get_events()
            | Gdk.EventMask.BUTTON_PRESS_MASK
            | Gdk.EventMask.POINTER_MOTION_MASK
            | Gdk.EventMask.LEAVE_NOTIFY_MASK
        )
        self.connect("button-press-event", self._on_press)
        self.connect("motion-notify-event", self._on_motion)
        self.connect("leave-notify-event", self._on_leave)

    def _on_size_allocate(self, _w, alloc) -> None:
        if alloc.width > 120 and abs(alloc.width - self._widget_w) > 1:
            self._widget_w = alloc.width
            self._da.queue_draw()

    def _hit_test(self, x: float, y: float) -> dict | None:
        for rx, ry, rw, rh, s in self._hits:
            if rx <= x <= rx + rw and ry <= y <= ry + rh:
                return s
        return None

    def _is_clickable(self, seg: dict | None) -> bool:
        return bool(seg and (self._click_unalloc or not seg.get("is_unalloc")))

    def _on_motion(self, _w, ev) -> bool:
        seg = self._hit_test(ev.x, ev.y)
        prev_id = self._hover_seg.get("id") if self._hover_seg else None
        cur_id = seg.get("id") if seg else None
        if cur_id != prev_id:
            self._hover_seg = seg
            self._da.queue_draw()
        win = self.get_window()
        if win is not None:
            win.set_cursor(Gdk.Cursor.new_from_name(self.get_display(), "pointer" if self._is_clickable(seg) else "default"))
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
        if self._is_clickable(seg) and self._cc_panel is not None:
            from panels.cc_engine_disks import handle_cc_disks_link
            return handle_cc_disks_link(self._cc_panel, f"{self._sel_uri_prefix}{seg['id']}")
        return False

    def _on_draw(self, _w, cr) -> bool:
        alloc = self._da.get_allocation()
        w = max(320.0, float(alloc.width or self._widget_w))
        h = max(92.0, float(alloc.height or 108.0))

        pal = get_semantic_palette()
        c_cfg = THEME.get("colors", {})
        surf_hex = str(c_cfg.get("surface_bg") or "#0d1017")
        typo = THEME.get("typography", {})
        ff = str(typo.get("font_family") or "Courier")
        base_pt = float(typo.get("font_size_pt") or 12)
        f_title = Pango.FontDescription(f"{ff} Bold {max(8.5, base_pt - 1.5):.1f}")
        f_sub = Pango.FontDescription(f"{ff} {max(7.5, base_pt - 2.5):.1f}")
        f_mini = Pango.FontDescription(f"{ff} Bold {max(7.0, base_pt - 3.2):.1f}")

        cr.save()
        _rounded_rect(cr, 0.5, 0.5, w - 1.0, h - 1.0, 2.0)
        cr.set_source_rgba(*_hex_rgba(surf_hex, 0.01))
        cr.fill()

        ux = self._inset_x
        uw = max(240.0, w - 2.0 * ux)

        self._hits.clear()
        d = self._disk
        if d is not None:
            hdr_txt = f"{d['path']} · {d['model']} · {d['size_h']} · {d['pttype'] or self._pttype} · {d.get('log_sec', 512)}B"
            _draw_pango_text(cr, hdr_txt, ux, 6.0, f_sub, pal["focus_val"], alpha=0.92, max_w=uw * 0.64)

        leg_items = [
            (pal["vitality"], "ext4"),
            (pal["intent"], "NTFS"),
            (pal["vitality_soft"], "FAT"),
            (pal["interrupt"], "Swap"),
            (pal["structure"], "Free"),
        ]
        lx = ux + uw
        for l_hex, l_txt in reversed(leg_items):
            tw, _ = _draw_pango_text(cr, l_txt, lx - 48.0, 6.0, f_mini, pal["schema"], alpha=0.88, max_w=46.0, align=Pango.Alignment.RIGHT)
            dx = lx - tw - 9.0
            cr.set_source_rgba(*_hex_rgba(l_hex, 0.95))
            cr.new_sub_path()
            cr.arc(dx, 12.0, 3.0, 0.0, math.tau)
            cr.fill()
            lx = dx - 10.0

        bar_y = 24.0
        bar_h = 54.0
        if not self._segs:
            _rounded_rect(cr, ux + 0.5, bar_y + 0.5, uw - 1.0, bar_h - 1.0, 4.0)
            cr.set_source_rgba(*_hex_rgba(pal["structure_bg"], 0.65))
            cr.fill_preserve()
            cr.set_source_rgba(*_hex_rgba(pal["structure"], 0.70))
            cr.set_line_width(1.2)
            cr.stroke()
            _draw_pango_text(cr, t("cc_system.disks_none"), ux + 8.0, bar_y + 18.0, f_sub, pal["inactive"], max_w=uw - 16.0, align=Pango.Alignment.CENTER)
            cr.restore()
            return False

        widths = _calc_segment_widths(self._segs, uw, gap=4.0, min_w=54.0)
        cx = ux
        for seg, sw in zip(self._segs, widths):
            self._hits.append((cx, bar_y, sw, bar_h, seg))
            is_sel = (seg["id"] == self._sel_id)
            is_hov = bool(self._hover_seg and self._hover_seg["id"] == seg["id"])
            is_unalloc = bool(seg.get("is_unalloc"))
            brd_hex, fill_hex = _fs_strip_palette(seg, pal, surf_hex)

            _rounded_rect(cr, cx + 1.0, bar_y + 1.0, sw - 2.0, bar_h - 2.0, 4.0)
            cr.set_source_rgba(*_hex_rgba(fill_hex, 0.45 if is_unalloc else 0.78))
            cr.fill_preserve()

            if is_unalloc:
                _draw_diag_hatch(cr, cx + 2.0, bar_y + 2.0, sw - 4.0, bar_h - 4.0, 3.0, pal["structure"], alpha=0.25, step=8.0)
                cr.save()
                cr.set_dash([4.0, 3.0])
                cr.set_source_rgba(*_hex_rgba(pal["structure"], 0.95 if (is_sel or is_hov) else 0.72))
                cr.set_line_width(1.6 if is_sel else 1.1)
                cr.stroke()
                cr.restore()
            else:
                cr.set_source_rgba(*_hex_rgba(brd_hex, 0.96))
                cr.set_line_width(2.2)
                cr.stroke()

            if not is_unalloc and sw > 24.0:
                in_x = cx + 5.0
                in_y = bar_y + bar_h - 11.0
                in_w = max(8.0, sw - 10.0)
                in_h = 5.0
                _rounded_rect(cr, in_x, in_y, in_w, in_h, 2.0)
                cr.set_source_rgba(*_hex_rgba(pal["structure_bg"], 0.90))
                cr.fill()
                upct = float(seg.get("use_pct") or 0.0)
                if upct > 0.0:
                    ufill_w = max(4.0, in_w * max(0.0, min(1.0, upct / 100.0)))
                    _rounded_rect(cr, in_x, in_y, ufill_w, in_h, 2.0)
                    cr.set_source_rgba(*_hex_rgba(_usage_hex(upct, pal), 0.95))
                    cr.fill()

            if is_sel or (is_hov and self._is_clickable(seg)):
                _rounded_rect(cr, cx + 0.5, bar_y + 0.5, sw - 1.0, bar_h - 1.0, 4.5)
                cr.set_source_rgba(*_hex_rgba(pal["focus"] if is_sel else pal["intent"], 0.96 if is_sel else 0.72))
                cr.set_line_width(2.0 if is_sel else 1.3)
                cr.stroke()

            pad_tx = cx + 7.0
            max_tw = max(14.0, sw - 14.0)
            if is_unalloc:
                top_l = t("cc_system.disks_map_unalloc") if sw >= 82.0 else "Free"
                _draw_pango_text(cr, top_l, pad_tx, bar_y + 9.0, f_sub, pal["schema"], max_w=max_tw, align=Pango.Alignment.CENTER)
                _draw_pango_text(cr, seg["size_h"], pad_tx, bar_y + 26.0, f_mini, pal["focus_val"], max_w=max_tw, align=Pango.Alignment.CENTER)
            else:
                prefix = "\uf023 " if (seg.get("mounted") or seg.get("protected")) else ""
                nm = f"{prefix}{seg['name']}"
                right_tag = ""
                if seg.get("use_pct") is not None and seg.get("used_h") not in (None, "-"):
                    right_tag = f"{float(seg['use_pct']):.0f}%"
                if right_tag and sw >= 96.0:
                    _draw_pango_text(cr, right_tag, pad_tx, bar_y + 7.0, f_mini, pal["schema"], max_w=max_tw, align=Pango.Alignment.RIGHT)
                title_w = max_tw - (38.0 if (right_tag and sw >= 96.0) else 0.0)
                _draw_pango_text(cr, nm, pad_tx, bar_y + 6.0, f_title, pal["focus"] if is_sel else pal["focus_val"], max_w=max(12.0, title_w))
                sub_l = f"{seg['fstype']} · {seg['size_h']}"
                if seg.get("label") and sw >= 135.0:
                    sub_l = f"{seg['fstype']} · {seg['label']} ({seg['size_h']})"
                elif sw < 78.0:
                    sub_l = seg["size_h"]
                _draw_pango_text(cr, sub_l, pad_tx, bar_y + 23.0, f_sub, pal["schema"], alpha=0.92, max_w=max_tw)

            cx += sw + 4.0

        insp = self._hover_seg or next((s for s in self._segs if s["id"] == self._sel_id), self._segs[0])
        fl_txt = ", ".join(insp.get("flags") or ())
        mp_txt = f" · {insp['mountpoint']}" if insp.get("mountpoint") and insp["mountpoint"] != "-" else ""
        fl_suffix = f" · [{fl_txt}]" if fl_txt else ""
        det_left = f"{insp['name']} · {insp['start_mib']}–{insp['end_mib']} MiB · {insp['size_h']} · {insp['fstype']}{mp_txt}{fl_suffix}"
        _draw_pango_text(cr, det_left, ux, 86.0, f_sub, pal["intent"] if self._hover_seg else pal["focus_val"], alpha=0.92, max_w=uw)

        cr.restore()
        return False


class DdrescueMapWidget(Gtk.DrawingArea):
    """Cairo sector-recovery bitmap visualizer for GNU `ddrescue` mapfiles."""

    def __init__(self, map_info: dict, inset_x: float = 16.0) -> None:
        super().__init__()
        self._info = dict(map_info or {})
        self._inset_x = max(8.0, float(inset_x))
        self._widget_w = 860
        self.set_size_request(-1, 90)
        self.connect("draw", self._on_draw)
        self.connect("size-allocate", self._on_size_allocate)

    def _on_size_allocate(self, _w, alloc) -> None:
        if alloc.width > 120 and abs(alloc.width - self._widget_w) > 1:
            self._widget_w = alloc.width
            self.queue_draw()

    def _on_draw(self, _w, cr) -> bool:
        alloc = self.get_allocation()
        w = max(320.0, float(alloc.width or self._widget_w))
        ux = self._inset_x
        uw = max(240.0, w - 2.0 * ux)

        pal = get_semantic_palette()
        surf_hex = str(THEME.get("colors", {}).get("surface_bg") or "#0d1017")
        ff = str(THEME.get("typography", {}).get("font_family") or "Courier")
        base_pt = float(THEME.get("typography", {}).get("font_size_pt") or 12)
        f_sub = Pango.FontDescription(f"{ff} {max(7.5, base_pt - 2.5):.1f}")
        f_mini = Pango.FontDescription(f"{ff} Bold {max(7.0, base_pt - 3.2):.1f}")

        info = self._info
        map_name = os.path.basename(str(info.get("map_path") or "rescue.map"))
        _draw_pango_text(cr, f"MAPFILE: {map_name}", ux, 5.0, f_sub, pal["focus_val"], max_w=uw * 0.48)

        leg = [
            (pal["vitality"], t("cc_system.rec_map_leg_ok")),
            (pal["attention"], t("cc_system.rec_map_leg_retry")),
            (pal["fault"], t("cc_system.rec_map_leg_bad")),
            (pal["structure"], t("cc_system.rec_map_leg_wait")),
        ]
        lx = ux + uw
        for c_hex, lbl in reversed(leg):
            tw, _ = _draw_pango_text(cr, lbl, lx - 62.0, 5.0, f_mini, pal["schema"], max_w=60.0, align=Pango.Alignment.RIGHT)
            dx = lx - tw - 8.0
            cr.set_source_rgba(*_hex_rgba(c_hex, 0.95))
            cr.new_sub_path()
            cr.arc(dx, 11.5, 3.0, 0.0, math.tau)
            cr.fill()
            lx = dx - 9.0

        by, bh = 24.0, 34.0
        _rounded_rect(cr, ux + 0.5, by + 0.5, uw - 1.0, bh - 1.0, 4.0)
        cr.set_source_rgba(*_hex_rgba(pal["structure_bg"], 0.85))
        cr.fill()

        col_map = {
            "+": pal["vitality"],
            "*": pal["attention"],
            "/": pal["attention"],
            "-": pal["fault"],
            "?": pal["structure_bg"],
        }
        buckets = list(info.get("buckets") or [])
        cr.save()
        _rounded_rect(cr, ux + 1.5, by + 1.5, uw - 3.0, bh - 3.0, 3.0)
        cr.clip()
        if buckets:
            cx = ux + 1.5
            inner_w = max(10.0, uw - 3.0)
            for st_ch, frac in buckets:
                bw = max(1.2, inner_w * float(frac))
                c_hex = col_map.get(st_ch, pal["structure"])
                alpha = 0.92 if st_ch == "-" else (0.85 if st_ch != "?" else 0.40)
                cr.set_source_rgba(*_hex_rgba(c_hex, alpha))
                cr.rectangle(cx, by + 1.5, bw + 0.4, bh - 3.0)
                cr.fill()
                cx += inner_w * float(frac)
        cr.set_source_rgba(*_hex_rgba(surf_hex, 0.25))
        cr.set_line_width(1.0)
        for q in range(1, 8):
            gx = ux + (uw * q / 8.0)
            cr.move_to(gx, by + 1.5)
            cr.line_to(gx, by + bh - 1.5)
        cr.stroke()
        cr.restore()

        _rounded_rect(cr, ux + 0.5, by + 0.5, uw - 1.0, bh - 1.0, 4.0)
        cr.set_source_rgba(*_hex_rgba(pal["structure"], 0.85))
        cr.set_line_width(1.2)
        cr.stroke()

        tot_h = format_bytes_short(info.get("total_b") or 0)
        ok_h = format_bytes_short(info.get("rescued_b") or 0)
        ret_h = format_bytes_short(info.get("retry_b") or 0)
        bad_h = format_bytes_short(info.get("bad_b") or 0)
        pct_s = f"{float(info.get('rescued_pct') or 0.0):.1f}%"
        sum_l = t("cc_system.rec_map_summary", p0=pct_s, p1=ok_h, p2=tot_h, p3=ret_h, p4=bad_h)
        _draw_pango_text(cr, sum_l, ux, 66.0, f_sub, pal["focus_val"], alpha=0.92, max_w=uw)
        return False
