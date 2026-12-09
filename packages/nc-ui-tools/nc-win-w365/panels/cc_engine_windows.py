#!/usr/bin/env python3
"""NC-UI Windows Tools Engine — Windows 365 Cloud PC, Topology Map & Dedicated TTY (`panels/cc_engine_windows.py`)."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import signal
import subprocess
import time
from typing import Any

from core import probe
from core.i18n import t
from core.paths import atomic_write_text, find_bin, find_libexec_helper
from core.privileges import (
    SBIN_DST_DIR,
    get_privileged_action,
    request_privilege_modal,
)
from core.resilience import exec_priv_helper
from core.state import STATE
from core.w365_common import (
    AUTH_PERSISTENCE_MODES,
    BG_PROFILES,
    CODEC_MODES,
    DATA_DIR,
    GLOW_STYLES,
    SCALE_MODES,
    SEC_MODES,
    TEAMS_MODES,
    TEAMS_PLUGIN_SO,
    TTY_RANGE,
    WINDOW_PRESETS,
    clear_all_auth_stores as _clear_all_auth,
    clear_auth_store as _clear_auth_mode,
    config_file_path as _config_path,
    default_w365_config as default_cfg,
    detect_tty_context,
    find_active_w365_pids as find_active_pids,
    is_auth_expired,
    load_w365_config as load_cfg,
    resolve_auth_paths as _auth_store_paths,
    resolve_topology as resolve_topo,
    slice_widths,
)
from ui.canvas import Canvas
from ui.kit import (
    ActionBtn,
    Badge,
    Box,
    SelectPill,
    StateBadge,
    Txt,
    get_semantic_palette,
    hex_to_rgba_f as _hex_rgba,
    rounded_rect_path as _rounded_rect_path,
    set_feedback,
    stroke_styled_frame as _stroke_styled_frame,
    sync_boxes_width,
)
from ui.widgets import AsciiCard

SESSION_RDP_FILE = DATA_DIR / "rdp" / "session.rdp"

RVM_RESNET50_URL = "https://github.com/PeterL1n/RobustVideoMatting/releases/download/v1.0.0/rvm_resnet50_fp32.onnx"
_CUDA_EP_SO = Path("/usr/lib/libonnxruntime_providers_cuda.so")
_SYS_MODEL_DIR = Path("/usr/share/ncui/w365")
_USER_MODEL_DIR = DATA_DIR / "models"

_OUTPUTS_CACHE: tuple[float, dict[str, dict]] = (0.0, {})


def save_cfg(cfg: dict[str, Any]) -> None:
    target = _config_path()
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    merged = default_cfg()
    merged.update(cfg)
    atomic_write_text(str(target), json.dumps(merged, indent=2) + "\n", mode=0o600)


def _has_model_file(name: str) -> bool:
    xdg = os.environ.get("XDG_DATA_HOME", "").strip()
    user_dir = (Path(xdg).expanduser() / "w365" / "models") if xdg else _USER_MODEL_DIR
    return (user_dir / name).is_file() or (_SYS_MODEL_DIR / name).is_file()


def detect_bg_capabilities() -> dict[str, Any]:
    has_plugin = TEAMS_PLUGIN_SO.is_file()
    has_cuda_ort = _CUDA_EP_SO.is_file()
    has_gpu_hw = Path("/dev/nvidia0").exists() or Path("/sys/module/nvidia").is_dir()
    has_resnet50 = _has_model_file("rvm_resnet50_fp32.onnx")
    cpu_cores = os.cpu_count() or 1
    can_choose = has_plugin and (has_cuda_ort or has_gpu_hw or has_resnet50 or cpu_cores >= 8)
    return {
        "has_plugin": has_plugin,
        "has_cuda_ort": has_cuda_ort,
        "has_gpu_hw": has_gpu_hw,
        "has_resnet50": has_resnet50,
        "cpu_cores": cpu_cores,
        "can_choose": can_choose,
    }


def effective_bg_profile(cfg: dict[str, Any], caps: dict[str, Any]) -> str:
    raw = str(cfg.get("bg_profile") or "auto")
    if raw in ("quality", "fast"):
        return raw
    return "quality" if caps.get("has_cuda_ort") else "fast"


def bg_status_hint(eff: str, caps: dict[str, Any]) -> str:
    if eff == "fast":
        return t("cc_w365.bg_hint_cpu_fast")
    if caps.get("has_cuda_ort"):
        return t("cc_w365.bg_hint_cuda_r50" if caps.get("has_resnet50") else "cc_w365.bg_hint_cuda_mb")
    if caps.get("has_resnet50"):
        return t("cc_w365.bg_hint_cpu_r50_cuda" if caps.get("has_gpu_hw") else "cc_w365.bg_hint_cpu_r50")
    return t("cc_w365.bg_hint_cpu_hq_cuda" if caps.get("has_gpu_hw") else "cc_w365.bg_hint_cpu_hq")


def download_resnet50_model() -> bool:
    xdg = os.environ.get("XDG_DATA_HOME", "").strip()
    dst_dir = (Path(xdg).expanduser() / "w365" / "models") if xdg else _USER_MODEL_DIR
    dst_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    dst = dst_dir / "rvm_resnet50_fp32.onnx"
    tmp = dst_dir / "rvm_resnet50_fp32.onnx.tmp"
    ok, _, _ = probe.run_cmd_full(["curl", "-fsSL", "--max-time", "120", "-o", str(tmp), RVM_RESNET50_URL], timeout=125.0)
    if ok and tmp.is_file() and tmp.stat().st_size > 80_000_000:
        os.chmod(tmp, 0o600)
        os.replace(tmp, dst)
        return True
    tmp.unlink(missing_ok=True)
    return False


def get_niri_outputs(force: bool = False) -> dict[str, dict]:
    global _OUTPUTS_CACHE
    now = time.monotonic()
    if not force and (now - _OUTPUTS_CACHE[0]) < 1.5 and _OUTPUTS_CACHE[1]:
        return _OUTPUTS_CACHE[1]
    try:
        from panels.cc_engine_display import get_niri_outputs_data

        data = {k: v for k, v in (get_niri_outputs_data() or {}).items() if isinstance(v, dict) and v.get("logical")}
    except Exception:
        data = {}
    _OUTPUTS_CACHE = (now, data)
    return data


def read_session_info(cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    cfg = cfg if cfg is not None else load_cfg()
    mode = str(cfg.get("auth_persistence") or "until_expired")
    tok_f, _, _ = _auth_store_paths(mode)
    upn = ""
    has_token = False
    try:
        tok = json.loads(tok_f.read_text(encoding="utf-8"))
        if isinstance(tok, dict) and not is_auth_expired(mode, tok, tok_f):
            upn = str(tok.get("upn") or "").strip()
            has_token = bool(tok.get("refresh_token"))
    except Exception:
        pass

    has_auth_data = any(
        p.exists()
        for m in ("until_expired", "boot", "every_connect")
        for p in _auth_store_paths(m)
    )

    host = ""
    try:
        raw = SESSION_RDP_FILE.read_bytes()
        text = raw.decode("utf-16" if b"\x00" in raw[:64] else "utf-8-sig", errors="replace")
        fallback_host = ""
        for ln in text.splitlines():
            low = ln.lower()
            if low.startswith("remotedesktopname:"):
                val = ln.split(":", 2)[-1].strip()
                host = val.split()[-1] if "vcpu/" in val.lower() else val
                break
            if low.startswith("full address:"):
                addr = ln.split(":", 2)[-1].strip().split(".", 1)[0]
                if not addr.lower().startswith(("rdgateway", "afdfp")):
                    fallback_host = addr
        if not host:
            host = fallback_host
    except Exception:
        pass

    return {"upn": upn, "has_token": has_token, "has_auth_data": has_auth_data, "host": host}


def _tty_helper_exists() -> bool:
    return bool(find_libexec_helper("nc-w365-tty") or os.path.isfile(os.path.join(SBIN_DST_DIR, "nc-w365-tty")))


def detect_tty_state(cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """Inspect active VTs via loginctl/sysfs without elevated privileges and resolve target TTY."""
    cfg = cfg if cfg is not None else load_cfg()
    ctx = detect_tty_context()
    ncui_tty, used_ttys, active_tty = ctx["ncui_tty"], ctx["used_ttys"], ctx["active_tty"]

    order = [n for n in range(ncui_tty + 1, 7)] + [n for n in range(1, ncui_tty)]
    default_free_tty = next((n for n in order if n not in used_ttys or n == active_tty), 0)

    req_tty = int(cfg.get("tty_num") or 0)
    if req_tty in TTY_RANGE and req_tty != ncui_tty and (req_tty not in used_ttys or req_tty == active_tty):
        effective_tty = req_tty
    else:
        effective_tty = default_free_tty

    priv = get_privileged_action("w365_tty")
    return {
        **ctx,
        "default_free_tty": default_free_tty,
        "effective_tty": effective_tty,
        "helper_available": _tty_helper_exists(),
        "priv_ok": bool(priv and priv.check_installed()),
    }


def find_w365_bin() -> str | None:
    found = find_bin("w365")
    if found:
        return found
    local_w = Path.home() / ".local/bin/w365"
    if local_w.is_file() and os.access(local_w, os.X_OK):
        return str(local_w)
    repo_w = Path(__file__).resolve().parents[1] / "bin" / "w365"
    return str(repo_w) if repo_w.is_file() else None


def spawn_w365(subcmd: list[str]) -> bool:
    bin_path = find_w365_bin()
    if not bin_path:
        return False
    cmd = [bin_path, *subcmd] if os.access(bin_path, os.X_OK) else ["python3", bin_path, *subcmd]
    subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    return True


class _W365TopologyMapMixin:
    def __init__(
        self,
        outputs_data: dict[str, dict],
        topo: dict[str, Any],
        selected_id: str,
        *,
        on_select,
        on_primary,
        on_toggle_enabled,
        map_width: int = 480,
        inset_x: int = 12,
        padding: int = 14,
        fixed_height: int = 212,
        font_px: float = 11.0,
    ) -> None:
        super().__init__()
        self.outputs_data = outputs_data
        self.topo = topo
        self.selected_id = selected_id
        self.on_select = on_select
        self.on_primary = on_primary
        self.on_toggle_enabled = on_toggle_enabled
        self.map_width = max(200, int(map_width))
        self.inset_x = max(0, int(inset_x))
        self.padding = max(8, int(padding))
        self.map_h = max(140, int(fixed_height))
        self.font_px = max(8.5, float(font_px))
        self.footer_h = max(24, int(round(self.font_px * 2.15)))
        self._hovered_id: str | None = None
        self._slice_rects: dict[str, tuple[float, float, float, float]] = {}
        self._out_rects: dict[str, tuple[float, float, float, float]] = {}
        self._recompute(self.map_width)

        from gi.repository import Gtk

        self.set_hexpand(True)
        self.set_size_request(-1, self.map_h)
        self.connect("resize", self._on_resize)
        self.set_draw_func(self._on_draw)
        click = Gtk.GestureClick.new()
        click.set_button(0)
        click.connect("pressed", self._on_press)
        self.add_controller(click)
        motion = Gtk.EventControllerMotion.new()
        motion.connect("motion", self._on_motion)
        motion.connect("leave", self._on_leave)
        self.add_controller(motion)

    def _recompute(self, target_w: int) -> None:
        self._slice_rects = {}
        self._out_rects = {}
        outs = self.topo.get("outputs") or []
        if not outs:
            return
        min_x = min(o["x"] for o in outs)
        min_y = min(o["y"] for o in outs)
        max_x = max(o["x"] + o["w"] for o in outs)
        max_y = max(o["y"] + o["h"] for o in outs)
        span_w = max(1, max_x - min_x)
        span_h = max(1, max_y - min_y)

        inner_w = max(100, target_w - (2 * self.inset_x))
        canvas_h = max(80, self.map_h - self.footer_h)
        usable_w = max(60, inner_w - (self.padding * 2))
        usable_h = max(48, canvas_h - (self.padding * 2))
        scale = min(usable_w / float(span_w), usable_h / float(span_h)) * 0.92

        used_w = span_w * scale
        used_h = span_h * scale
        off_x = self.inset_x + (inner_w - used_w) / 2.0
        off_y = (canvas_h - used_h) / 2.0

        for o in outs:
            ox = off_x + (o["x"] - min_x) * scale
            oy = off_y + (o["y"] - min_y) * scale
            ow = max(24.0, o["w"] * scale)
            oh = max(24.0, o["h"] * scale)
            self._out_rects[o["name"]] = (ox, oy, ow, oh)
            if not o["enabled"]:
                self._slice_rects[f"{o['name']}:0"] = (ox, oy, ow, oh)
            else:
                sx = ox
                for si, sw in enumerate(o["widths"]):
                    pw = ow * (float(sw) / float(o["w"]))
                    self._slice_rects[f"{o['name']}:{si}"] = (sx, oy, pw, oh)
                    sx += pw

    def _on_resize(self, _widget, width: int, _height: int) -> None:
        if width > 120 and width != self.map_width:
            self.map_width = int(width)
            self._recompute(self.map_width)
            self.queue_draw()

    def _hit_test(self, px: float, py: float) -> str | None:
        for sid, (sx, sy, sw, sh) in self._slice_rects.items():
            if sx <= px <= sx + sw and sy <= py <= sy + sh:
                return sid
        return None

    def _set_cursor(self, name: str | None) -> None:
        try:
            if name:
                self.set_cursor_from_name(name)
            else:
                self.set_cursor(None)
        except Exception:
            pass

    def _on_motion(self, _ctrl, x: float, y: float) -> None:
        hit = self._hit_test(x, y)
        if hit != self._hovered_id:
            self._hovered_id = hit
            self._set_cursor("pointer" if hit else None)
            self.queue_draw()

    def _on_leave(self, _ctrl) -> None:
        if self._hovered_id is not None:
            self._hovered_id = None
            self._set_cursor(None)
            self.queue_draw()

    def _on_press(self, gesture, n_press: int, x: float, y: float) -> None:
        from gi.repository import Gtk

        hit = self._hit_test(x, y)
        if not hit:
            return
        btn = gesture.get_current_button()
        if btn == 3:
            self.on_toggle_enabled(hit.split(":", 1)[0])
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)
            return
        if btn == 1:
            if n_press == 2:
                self.on_primary(hit)
            else:
                self.on_select(hit)
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)

    def _on_draw(self, _widget, cr, width: int, height: int) -> None:
        from core.config import THEME
        from gi.repository import Pango, PangoCairo

        w = int(width) if width > 120 else self.map_width
        if w != self.map_width:
            self.map_width = w
            self._recompute(self.map_width)
        h = max(self.map_h, int(height))
        bx = float(self.inset_x)
        bw = max(80.0, float(w - 2 * self.inset_x))
        bh = float(h)
        canvas_h = float(h - self.footer_h)
        pal = get_semantic_palette()

        _rounded_rect_path(cr, bx + 0.5, 0.5, bw - 1.0, bh - 1.0, 6.0)
        cr.set_source_rgba(*_hex_rgba(pal["structure_bg"], 0.65))
        cr.fill()
        cr.set_source_rgba(*_hex_rgba(pal["structure"], 0.85))
        cr.set_line_width(1.0)
        _stroke_styled_frame(cr, bx + 0.5, 0.5, bw - 1.0, bh - 1.0, 6.0)

        cr.save()
        _rounded_rect_path(cr, bx + 1.0, 1.0, bw - 2.0, bh - 2.0, 5.5)
        cr.clip()

        font_family = str((THEME.get("typography") or {}).get("font_family", "monospace") or "monospace")
        base_pt = float((THEME.get("typography") or {}).get("font_size", 11) or 11)
        title_sz = int(round(base_pt * 0.94 * Pango.SCALE))
        sub_sz = int(round(base_pt * 0.80 * Pango.SCALE))
        coord_sz = int(round(base_pt * 0.72 * Pango.SCALE))

        slices = self.topo.get("slices") or {}
        for o in self.topo.get("outputs") or []:
            oname = o["name"]
            ox, oy, ow, oh = self._out_rects[oname]
            if not o["enabled"]:
                sid = f"{oname}:0"
                is_sel = sid == self.selected_id
                is_hov = sid == self._hovered_id
                _rounded_rect_path(cr, ox + 0.5, oy + 0.5, ow - 1.0, oh - 1.0, 5.0)
                cr.set_source_rgba(16 / 255.0, 19 / 255.0, 27 / 255.0, 0.62)
                cr.fill()
                cr.save()
                cr.set_source_rgba(*_hex_rgba(pal["intent"] if is_sel else (pal["focus"] if is_hov else pal["structure"]), 0.72))
                cr.set_line_width(1.4 if is_sel else 1.0)
                cr.set_dash([5.0, 4.0])
                _rounded_rect_path(cr, ox + 0.5, oy + 0.5, ow - 1.0, oh - 1.0, 5.0)
                cr.stroke()
                cr.restore()
                self._draw_slice_labels(cr, font_family, title_sz, sub_sz, coord_sz, pal, ox, oy, ow, oh, slices[sid], is_sel, False)
                continue

            cr.save()
            _rounded_rect_path(cr, ox + 1.0, oy + 1.0, ow - 2.0, oh - 2.0, 4.5)
            cr.clip()
            sp = o["split"]
            for si in range(sp):
                sid = f"{oname}:{si}"
                sx, sy, sw, sh = self._slice_rects[sid]
                sl = slices[sid]
                is_sel = sid == self.selected_id
                is_hov = sid == self._hovered_id
                if is_sel:
                    cr.set_source_rgba(*_hex_rgba(pal["intent_bg"], 0.86))
                elif is_hov:
                    cr.set_source_rgba(*_hex_rgba(pal["structure_bg"], 0.94))
                else:
                    cr.set_source_rgba(16 / 255.0, 19 / 255.0, 27 / 255.0, 0.88)
                cr.rectangle(sx, sy, sw, sh)
                cr.fill()

                if is_sel:
                    cr.set_source_rgba(*_hex_rgba(pal["intent"], 0.95))
                    cr.rectangle(sx + 0.5, sy + 1.0, sw - 1.0, 2.2)
                    cr.fill()

                if si > 0:
                    cr.save()
                    cr.set_source_rgba(*_hex_rgba(pal["focus"], 0.72))
                    cr.set_line_width(1.2)
                    cr.set_dash([4.0, 3.5])
                    cr.move_to(round(sx) + 0.5, sy + 3.0)
                    cr.line_to(round(sx) + 0.5, sy + sh - 3.0)
                    cr.stroke()
                    cr.restore()

                self._draw_slice_labels(cr, font_family, title_sz, sub_sz, coord_sz, pal, sx, sy, sw, sh, sl, is_sel, is_hov)
            cr.restore()

            has_sel = any(f"{oname}:{si}" == self.selected_id for si in range(sp))
            has_prim = any(slices[f"{oname}:{si}"]["primary"] for si in range(sp))
            brd_col = pal["intent"] if has_sel else (pal["vitality"] if has_prim else pal["structure"])
            cr.set_source_rgba(*_hex_rgba(brd_col, 0.95 if has_sel else 0.88))
            cr.set_line_width(1.5 if has_sel else 1.15)
            cr.new_path()
            _stroke_styled_frame(cr, ox + 0.5, oy + 0.5, ow - 1.0, oh - 1.0, 5.0)

        fy = canvas_h
        fh = bh - canvas_h
        cr.set_source_rgba(12 / 255.0, 15 / 255.0, 22 / 255.0, 0.58)
        cr.rectangle(bx + 1.0, fy, bw - 2.0, fh)
        cr.fill()
        cr.set_source_rgba(*_hex_rgba(pal["structure"], 0.72))
        cr.set_line_width(1.0)
        cr.move_to(bx + 1.0, fy + 0.5)
        cr.line_to(bx + bw - 1.0, fy + 0.5)
        cr.stroke()

        fdesc = Pango.FontDescription()
        fdesc.set_family(font_family)
        fdesc.set_size(sub_sz)

        right_txt = t(
            "cc_w365.map_footer",
            prim=self.topo.get("primary_label") or "-",
            n=self.topo.get("virt_count", 0),
            w=self.topo.get("span_w", 0),
            h=self.topo.get("span_h", 0),
        )
        fl_r = PangoCairo.create_layout(cr)
        fl_r.set_font_description(fdesc)
        fl_r.set_text(right_txt, -1)
        _, rr_ext = fl_r.get_pixel_extents()

        fpad = max(10.0, round(self.font_px * 0.85))
        fl_l = PangoCairo.create_layout(cr)
        fl_l.set_font_description(fdesc)
        fl_l.set_ellipsize(Pango.EllipsizeMode.END)
        fl_l.set_width(int(max(40.0, bw - (fpad * 3.0) - rr_ext.width) * Pango.SCALE))
        fl_l.set_text(t("cc_w365.map_hint"), -1)
        _, rl_ext = fl_l.get_pixel_extents()

        fty = fy + max(2.0, (fh - max(rl_ext.height, rr_ext.height)) / 2.0)
        cr.set_source_rgba(*_hex_rgba(pal["schema"], 0.88))
        cr.move_to(bx + fpad, fty)
        PangoCairo.show_layout(cr, fl_l)
        cr.set_source_rgba(*_hex_rgba(pal["focus_val"], 0.92))
        cr.move_to(bx + bw - fpad - rr_ext.width, fty)
        PangoCairo.show_layout(cr, fl_r)

        cr.restore()

    def _draw_slice_labels(
        self,
        cr,
        font_family: str,
        title_sz: int,
        sub_sz: int,
        coord_sz: int,
        pal: dict[str, str],
        sx: float,
        sy: float,
        sw: float,
        sh: float,
        sl: dict[str, Any],
        is_sel: bool,
        is_hov: bool,
    ) -> None:
        from gi.repository import Pango, PangoCairo

        pad_x = 3.5 if sw < 85 else max(5.0, round(self.font_px * 0.55))
        enabled = bool(sl["enabled"])
        is_prim = bool(sl["primary"])

        if enabled and is_prim and sw >= 54:
            star_dot_r = 2.6
            cr.set_source_rgba(*_hex_rgba(pal["vitality"], 0.98))
            cr.arc(sx + sw - pad_x - star_dot_r, sy + max(9.0, pad_x + 3.0), star_dot_r, 0.0, 6.28318530718)
            cr.fill()
            if sw >= 74:
                p_lay = PangoCairo.create_layout(cr)
                p_desc = Pango.FontDescription()
                p_desc.set_family(font_family)
                p_desc.set_weight(Pango.Weight.BOLD)
                p_desc.set_size(sub_sz)
                p_lay.set_font_description(p_desc)
                p_lay.set_text("★", -1)
                _, pe = p_lay.get_pixel_extents()
                cr.move_to(sx + sw - pad_x - star_dot_r * 2.5 - pe.width - 2.0, sy + pad_x - 2.0)
                PangoCairo.show_layout(cr, p_lay)

        l1_txt = f"▸ {sl['label']}" if is_sel else sl["label"]
        l2_txt = f"{sl['lw']}x{sl['lh']}" if enabled else t("cc_w365.badge_excluded")
        l3_txt = f"({sl['rx']},{sl['ry']})" if sw < 115 else f"({sl['rx']}, {sl['ry']})"

        t_col = pal["inactive"] if not enabled else (pal["intent"] if is_sel else (pal["focus"] if is_hov else pal["focus_val"]))
        s_col = pal["schema"] if enabled else pal["inactive"]
        c_col = pal["vitality"] if is_prim else pal["schema"]

        def _mk_lay(txt: str, sz: int, bold: bool = False):
            lay = PangoCairo.create_layout(cr)
            lay.set_ellipsize(Pango.EllipsizeMode.END)
            lay.set_width(int(max(18.0, sw - pad_x * 2.0) * Pango.SCALE))
            d = Pango.FontDescription()
            d.set_family(font_family)
            if bold:
                d.set_weight(Pango.Weight.BOLD)
            d.set_size(sz)
            lay.set_font_description(d)
            lay.set_text(txt, -1)
            _, ext = lay.get_pixel_extents()
            return lay, ext.height

        l1, h1 = _mk_lay(l1_txt, sub_sz if sw < 92 else title_sz, bold=True)
        l2, h2 = _mk_lay(l2_txt, coord_sz if sw < 92 else sub_sz)
        show_l3 = enabled and sw >= 86 and sh >= 56
        l3, h3 = _mk_lay(l3_txt, coord_sz) if show_l3 else (None, 0)

        total_h = h1 + 2.0 + h2 + ((2.0 + h3) if l3 is not None else 0.0)
        ty = sy + max(4.0, (sh - total_h) / 2.0)
        tx = sx + pad_x

        cr.set_source_rgba(*_hex_rgba(t_col, 1.0))
        cr.move_to(tx, ty)
        PangoCairo.show_layout(cr, l1)

        cr.set_source_rgba(*_hex_rgba(s_col, 0.90))
        cr.move_to(tx, ty + h1 + 2.0)
        PangoCairo.show_layout(cr, l2)

        if l3 is not None:
            cr.set_source_rgba(*_hex_rgba(c_col, 0.88 if is_prim else 0.72))
            cr.move_to(tx, ty + h1 + 2.0 + h2 + 2.0)
            PangoCairo.show_layout(cr, l3)


_TOPOLOGY_MAP_CLS = None


def make_topology_map(*args, **kwargs):
    global _TOPOLOGY_MAP_CLS
    if _TOPOLOGY_MAP_CLS is None:
        import gi

        gi.require_version("Gtk", "4.0")
        from gi.repository import Gtk

        class _W365TopologyMap(_W365TopologyMapMixin, Gtk.DrawingArea):
            pass

        _TOPOLOGY_MAP_CLS = _W365TopologyMap
    return _TOPOLOGY_MAP_CLS(*args, **kwargs)


def build_w365_cards(
    canvas: Canvas,
    cols: int,
    *,
    owner: Any,
    uri_prefix: str,
    key_width: int,
    foot_key_width: int,
    session_title: str,
    session_extra_actions: list[Any] | None = None,
    account_max_cols: int,
    side_emblem: bool = False,
    show_tty_controls: bool = False,
    show_custom_winsize: bool = False,
    show_bg_ai: bool = False,
    collapsible_key: str,
    advanced_devices: bool = False,
    map_height: int,
    font_scale: float,
    on_refresh,
    notify=None,
) -> tuple[list[Any], Any]:
    """Build the shared `(cards, map_widget)` trio for both `plugin_w365` and `cc_windows_w365`."""
    p = uri_prefix
    cfg = load_cfg()
    sess = read_session_info(cfg)
    pids = find_active_pids()
    tty_st = detect_tty_state(cfg)
    connected = bool(pids or tty_st["active_tty"])
    outputs_data = get_niri_outputs()
    topo = resolve_topo(cfg, outputs_data)

    sel_id = str(STATE.get("windows", "selected_slice", "") or "")
    if sel_id not in topo["slices"]:
        sel_id = topo["primary"] if topo["primary"] in topo["slices"] else next(iter(topo["slices"]), "")
        STATE.set("windows", "selected_slice", sel_id)

    if tty_st["active_tty"]:
        st_badge = StateBadge(True, t("cc_w365.state_tty_live", n=tty_st["active_tty"]), on_tone="ok")
    elif connected:
        st_badge = StateBadge(True, t("cc_w365.state_connected"), on_tone="ok")
    elif sess["has_token"]:
        st_badge = StateBadge(True, t("cc_w365.state_ready"), on_tone="ok")
    else:
        st_badge = Badge(t("cc_w365.state_login"), style="warn")

    sess_box = Box(
        session_title,
        icon="\uf17a",
        actions=[st_badge, *(session_extra_actions or ())],
        highlighted=False,
    )
    sess_box.add_row(" ")
    if sess["upn"]:
        host_s = f" · {sess['host']}" if sess["host"] else ""
        acc_val = Txt(canvas.truncate_plain(f"{sess['upn']}{host_s}", account_max_cols), role="focus_val")
    else:
        acc_val = Txt(t("cc_w365.not_signed"), role="schema")
    sess_box.add_kv(t("cc_w365.kv_account"), acc_val, key_width=key_width)

    auth_pills = " ".join(
        SelectPill(t(f"cc_w365.auth_{m}"), f"{p}:auth_persist:{m}", selected=(cfg["auth_persistence"] == m))
        for m in AUTH_PERSISTENCE_MODES
    )
    sess_box.add_kv(t("cc_w365.kv_auth_persist"), auth_pills, key_width=key_width)

    if cfg["layout_mode"] == "map" and topo["virt_count"] > 0:
        desk_txt = t(
            "cc_w365.map_summary",
            n=topo["virt_count"],
            p=topo["phys_count"],
            w=topo["span_w"],
            h=topo["span_h"],
            prim=topo["primary_label"],
        )
        if cfg["tty_enabled"] and tty_st["effective_tty"]:
            desk_txt = f"{desk_txt} · TTY{tty_st['effective_tty']}"
    else:
        desk_txt = t("cc_w365.tiled_summary", size=cfg["window_size"])
    sess_box.add_kv(t("cc_w365.kv_desktop"), Txt(desk_txt, role="focus_val"), key_width=key_width)

    tmode = cfg["teams_mode"]
    if not TEAMS_PLUGIN_SO.is_file():
        t_badge = Badge(t("cc_w365.teams_missing"), style="warn")
    elif tmode == "off":
        t_badge = StateBadge(False, "", t("cc_w365.teams_off"))
    elif tmode == "av":
        t_badge = StateBadge(True, t("cc_w365.teams_av"), on_tone="ok")
    else:
        t_badge = StateBadge(True, t("cc_w365.teams_audio"), on_tone="ok")
    sess_box.add_kv(t("cc_w365.kv_teams"), t_badge, key_width=key_width)

    acts = []
    if connected:
        if tty_st["active_tty"]:
            acts.append(ActionBtn(f"\uf07e {t('cc_w365.btn_switch_tty', n=tty_st['active_tty'])}", f"{p}:switch_tty", tone="apply"))
        acts.append(ActionBtn(f"\uf021 {t('cc_w365.btn_reconnect')}", f"{p}:reconnect", tone="neutral"))
        acts.append(ActionBtn(f"\uf011 {t('cc_w365.btn_disconnect')}", f"{p}:disconnect", tone="danger_soft"))
    else:
        acts.append(ActionBtn(f"\uf04b {t('cc_w365.btn_connect')}", f"{p}:connect", tone="apply"))
    acts.append(ActionBtn(f"\uf086 {t('cc_w365.btn_teams')}", f"{p}:teams", tone="neutral"))
    if sess["has_auth_data"]:
        acts.append(ActionBtn(t("cc_w365.btn_logout"), f"{p}:logout", tone="danger_soft"))
    sess_box.add_kv(t("cc_w365.kv_actions"), " ".join(acts), key_width=key_width)
    sess_box.add_row(" ")
    if side_emblem:
        sess_box.set_side_emblem("\uf17a", label=t("cc_w365.emblem_w365"), role="schema", max_rows=5.8)

    mode_pills = (
        f"{SelectPill(t('cc_w365.mode_map'), f'{p}:mode:map', selected=(cfg['layout_mode'] == 'map'))} "
        f"{SelectPill(t('cc_w365.mode_tiled'), f'{p}:mode:tiled', selected=(cfg['layout_mode'] == 'tiled'))}"
    )
    topo_hdr_acts = []
    if show_tty_controls and cfg["layout_mode"] == "map" and cfg["tty_enabled"]:
        if tty_st["effective_tty"]:
            topo_hdr_acts.append(Badge(f"Ctrl+Alt+F{tty_st['ncui_tty']}\u2194F{tty_st['effective_tty']}", style="neutral"))
        if not tty_st["priv_ok"] and tty_st["helper_available"]:
            topo_hdr_acts.append(ActionBtn(f"\uf023 {t('cc_w365.btn_auth_tty')}", f"{p}:auth_tty", tone="warn"))

    topo_card: Any = None
    map_header: Box | None = None
    foot_box: Box | None = None

    if cfg["layout_mode"] == "map" and outputs_data:
        map_header = Box(t("cc_w365.box_topo"), icon="\uf108", actions=topo_hdr_acts, highlighted=False)
        map_header.add_row(" ")
        map_header.add_kv(t("cc_w365.kv_mode"), mode_pills, key_width=key_width)
        if show_tty_controls:
            tty_mode_pills = (
                f"{SelectPill(t('cc_w365.tty_same_niri'), f'{p}:tty_en:0', selected=not cfg['tty_enabled'])} "
                f"{SelectPill(t('cc_w365.tty_dedicated'), f'{p}:tty_en:1', selected=bool(cfg['tty_enabled']))}"
            )
            map_header.add_kv(t("cc_w365.kv_session_space"), tty_mode_pills, key_width=key_width)
            if cfg["tty_enabled"]:
                ncui_n, eff_n, used, act_n = tty_st["ncui_tty"], tty_st["effective_tty"], tty_st["used_ttys"], tty_st["active_tty"]
                tty_items = [
                    Txt(t("cc_w365.tty_ncui_tag", n=n), role="inactive")
                    if n == ncui_n
                    else (
                        Txt(t("cc_w365.tty_busy_tag", n=n), role="inactive")
                        if n in used and n != act_n
                        else SelectPill(f"TTY{n}", f"{p}:tty_num:{n}", selected=(eff_n == n))
                    )
                    for n in TTY_RANGE
                ]
                map_header.add_kv(t("cc_w365.kv_target_tty"), " ".join(tty_items), key_width=key_width)
        map_header.add_row(" ")
        map_header.open_bottom = True

        foot_box = Box("", highlighted=False)
        foot_box.open_top = True
        foot_box.add_row(" ")

        ordered_sids = [
            f"{o['name']}:{si}"
            for o in topo["outputs"]
            for si in (range(o["split"]) if o["enabled"] else (0,))
        ]
        target_pills = " ".join(
            SelectPill(topo["slices"][sid]["label"], f"{p}:sel:{sid}", selected=(sid == sel_id))
            for sid in ordered_sids
            if sid in topo["slices"]
        )
        foot_box.add_kv(t("cc_w365.kv_target"), target_pills, key_width=foot_key_width)

        sel_sl = topo["slices"].get(sel_id)
        if sel_sl is not None:
            sel_out = sel_sl["output"]
            sel_en = bool(sel_sl["enabled"])
            out_obj = next((o for o in topo["outputs"] if o["name"] == sel_out), None)
            en_pills = (
                f"{SelectPill(t('cc_w365.out_on'), f'{p}:out_en:{sel_out}:1', selected=sel_en)} "
                f"{SelectPill(t('cc_w365.out_off'), f'{p}:out_en:{sel_out}:0', selected=not sel_en)}"
            )
            foot_box.add_kv(t("cc_w365.kv_status"), en_pills, key_width=foot_key_width)
            if sel_en and out_obj and out_obj["w"] >= 2560:
                w2 = slice_widths(out_obj["w"], 2)
                sp_pills = [
                    SelectPill(f"1x {out_obj['w']}", f"{p}:split:{sel_out}:1", selected=(out_obj["split"] == 1)),
                    SelectPill(f"2x {w2[0]}+{w2[1]}", f"{p}:split:{sel_out}:2", selected=(out_obj["split"] == 2)),
                ]
                if out_obj["w"] >= 3840:
                    w3 = slice_widths(out_obj["w"], 3)
                    sp_pills.append(
                        SelectPill(f"3x {w3[0]}+{w3[1]}+{w3[2]}", f"{p}:split:{sel_out}:3", selected=(out_obj["split"] == 3))
                    )
                foot_box.add_kv(t("cc_w365.kv_split"), " ".join(sp_pills), key_width=foot_key_width)
            if sel_en:
                prim_ctrl = (
                    StateBadge(True, t("cc_w365.primary_badge_lbl"), on_tone="ok")
                    if sel_sl["primary"]
                    else ActionBtn(f"★ {t('cc_w365.btn_make_primary')}", f"{p}:primary:{sel_sl['id']}", tone="apply")
                )
                foot_box.add_kv(t("cc_w365.kv_primary"), prim_ctrl, key_width=foot_key_width)
        foot_box.add_row(" ")
    else:
        t_box = Box(t("cc_w365.box_topo"), icon="\uf108", highlighted=False)
        t_box.add_row(" ")
        t_box.add_kv(t("cc_w365.kv_mode"), mode_pills, key_width=key_width)
        if cfg["layout_mode"] == "tiled":
            w_items = [SelectPill(ws, f"{p}:winsize:{ws}", selected=(cfg["window_size"] == ws)) for ws in WINDOW_PRESETS]
            rm = None
            if show_custom_winsize:
                w_items.append(ActionBtn(t("cc_w365.btn_custom_size"), f"{p}:winsize_prompt", tone="neutral"))
                if cfg["window_size"] not in WINDOW_PRESETS:
                    rm = Txt(cfg["window_size"], role="val")
            t_box.add_kv(t("cc_w365.kv_window"), " ".join(w_items), right_markup=rm, key_width=key_width)
            t_box.add_row(f"  {Txt(t('cc_w365.tiled_hint'), role='inactive')}")
        else:
            t_box.add_row(f"  {Txt(t('cc_w365.no_outputs'), role='inactive')}")
        t_box.add_row(" ")
        topo_card = t_box

    stream_box = Box(t("cc_w365.box_stream"), icon="\uf1de", highlighted=False)
    stream_box.add_row(" ")
    stream_box.add_kv(
        t("cc_w365.kv_teams"),
        " ".join(SelectPill(t(f"cc_w365.teams_opt_{m}"), f"{p}:teams_mode:{m}", selected=(cfg["teams_mode"] == m)) for m in TEAMS_MODES),
        key_width=key_width,
    )
    if show_bg_ai:
        bg_caps = detect_bg_capabilities()
        if cfg["teams_mode"] == "av" and bg_caps["can_choose"]:
            eff_bg = effective_bg_profile(cfg, bg_caps)
            bg_items = [
                SelectPill(t("cc_w365.bg_quality"), f"{p}:bg_profile:quality", selected=(eff_bg == "quality")),
                SelectPill(t("cc_w365.bg_fast"), f"{p}:bg_profile:fast", selected=(eff_bg == "fast")),
            ]
            if eff_bg == "quality" and not bg_caps["has_resnet50"]:
                bg_items.append(ActionBtn(f"\uf019 {t('cc_w365.bg_btn_dl_r50')}", f"{p}:bg_dl_resnet50", tone="neutral"))
            stream_box.add_kv(
                t("cc_w365.kv_bg_ai"),
                " ".join(bg_items),
                right_markup=Txt(bg_status_hint(eff_bg, bg_caps), role="schema"),
                key_width=key_width,
            )
    stream_box.add_kv(
        t("cc_w365.kv_codec"),
        " ".join(SelectPill(t(f"cc_w365.codec_{c}"), f"{p}:codec:{c}", selected=(cfg["codec"] == c)) for c in CODEC_MODES),
        key_width=key_width,
    )
    stream_box.add_kv(
        t("cc_w365.kv_scale"),
        " ".join(SelectPill(f"{sc}%", f"{p}:scale:{sc}", selected=(int(cfg["scale"]) == sc)) for sc in SCALE_MODES),
        key_width=key_width,
    )

    def _render_devices(b: Box) -> None:
        b.add_kv(
            t("cc_w365.kv_mic"),
            f"{SelectPill(t('cc_w365.toggle_on'), f'{p}:mic:1', selected=bool(cfg['mic']))} "
            f"{SelectPill(t('cc_w365.toggle_off'), f'{p}:mic:0', selected=not bool(cfg['mic']))}",
            key_width=key_width,
        )
        sh_items = [
            SelectPill(t("cc_w365.share_on"), f"{p}:share:1", selected=bool(cfg["share_downloads"])),
            SelectPill(t("cc_w365.share_off"), f"{p}:share:0", selected=not bool(cfg["share_downloads"])),
        ]
        sh_rm = None
        if advanced_devices:
            sh_items.append(ActionBtn(t("cc_w365.btn_edit"), f"{p}:share_dir_prompt", tone="neutral"))
            if cfg["share_downloads"]:
                cur_share = cfg["share_dir"] or str(Path.home() / "Downloads")
                sh_rm = Txt(canvas.truncate_plain(cur_share, 26), role="schema")
        b.add_kv(t("cc_w365.kv_share"), " ".join(sh_items), right_markup=sh_rm, key_width=key_width)
        if advanced_devices:
            b.add_kv(
                t("cc_w365.kv_sec"),
                " ".join(SelectPill(t(f"cc_w365.sec_{s}"), f"{p}:sec:{s}", selected=(cfg["sec_mode"] == s)) for s in SEC_MODES),
                key_width=key_width,
            )
            tgt_lbl = cfg["target"] or t("cc_w365.target_auto")
            tgt_acts = [
                Txt(canvas.truncate_plain(tgt_lbl, 28), role="focus_val" if cfg["target"] else "schema"),
                ActionBtn(t("cc_w365.btn_edit"), f"{p}:target_prompt", tone="neutral"),
            ]
            if cfg["target"]:
                tgt_acts.append(ActionBtn(t("cc_w365.btn_clear"), f"{p}:target_clear", tone="danger_soft"))
            b.add_kv(t("cc_w365.kv_target_pc"), " ".join(tgt_acts), key_width=key_width)
            b.add_kv(
                t("cc_w365.kv_tenant"),
                f"{Txt(canvas.truncate_plain(cfg['tenant'], 28), role='schema')} {ActionBtn(t('cc_w365.btn_edit'), f'{p}:tenant_prompt', tone='neutral')}",
                key_width=key_width,
            )
            b.add_kv(t("cc_w365.kv_bridge"), ActionBtn(f"\uf0c5 {t('cc_w365.btn_copy_bridge')}", f"{p}:copy_bridge", tone="neutral"), key_width=key_width)
        b.add_row(f"  {Txt(canvas.truncate_plain(t('cc_w365.gpo_note'), max(44, cols - 6)), role='inactive')}")

    stream_box.add_collapsible(
        owner,
        collapsible_key,
        Txt(t("cc_w365.sec_devices"), role="focus"),
        _render_devices,
        label_is_markup=True,
        summary=t("cc_w365.devices_summary"),
    )
    stream_box.add_row(" ")

    map_widget = None
    if map_header is not None and foot_box is not None:
        shared_cols = sync_boxes_width([sess_box, map_header, foot_box, stream_box], canvas, cols)
        map_widget = make_topology_map(
            outputs_data,
            topo,
            sel_id,
            on_select=lambda sid: (STATE.set("windows", "selected_slice", sid), on_refresh()),
            on_primary=lambda sid: (set_primary_slice(sid, notify=notify), on_refresh()),
            on_toggle_enabled=lambda nm: (toggle_output_enabled(nm, notify=notify), on_refresh()),
            map_width=int(round(shared_cols * canvas.char_w)),
            inset_x=max(10, int(round(canvas.char_w * 1.6))),
            padding=max(8, int(round(canvas.char_w * 1.2))),
            fixed_height=map_height,
            font_px=max(9.0, float(canvas.char_w) * font_scale),
        )
        topo_card = AsciiCard(map_header, canvas, embedded_widget=map_widget, footer_box_model=foot_box)
    else:
        sync_boxes_width([sess_box, topo_card, stream_box], canvas, cols)

    return [sess_box, topo_card, stream_box], map_widget


def set_primary_slice(sid: str, notify=None) -> None:
    cfg = load_cfg()
    topo = resolve_topo(cfg, get_niri_outputs())
    sl = topo["slices"].get(sid)
    if not sl or not sl["enabled"]:
        return
    cfg["primary"] = sid
    save_cfg(cfg)
    STATE.set("windows", "selected_slice", sid)
    if notify:
        notify(True, t("cc_w365.fb_prim_set", lbl=sl["label"]))


def toggle_output_enabled(out_name: str, force_val: bool | None = None, notify=None) -> None:
    cfg = load_cfg()
    topo = resolve_topo(cfg, get_niri_outputs())
    oc = dict(cfg["outputs"].get(out_name) or {})
    cur = bool(oc.get("enabled", True))
    new_val = (not cur) if force_val is None else bool(force_val)
    if not new_val and not any(o["enabled"] and o["name"] != out_name for o in topo["outputs"]):
        if notify:
            notify(False, t("cc_w365.fb_last_out"))
        return
    oc["enabled"] = new_val
    cfg["outputs"][out_name] = oc
    save_cfg(cfg)
    STATE.set("windows", "selected_slice", f"{out_name}:0")


def apply_w365_action(act: str, cc_panel=None, notify_cb=None) -> bool:
    """Handle `w365:*` / `cc_w365:*` link actions shared between Control Center and bar popup."""
    def _notify(ok: bool, msg: str) -> None:
        set_feedback("w365", ok, msg)
        if notify_cb:
            notify_cb(ok, msg)

    cfg = load_cfg()
    tty_st = detect_tty_state(cfg)

    if act in ("connect", "reconnect"):
        if cfg["layout_mode"] == "map" and cfg["tty_enabled"] and not tty_st["priv_ok"]:
            if cc_panel is not None:
                request_privilege_modal(cc_panel, "w365_tty")
                return True
            _notify(False, t("cc_w365.fb_tty_auth_needed"))
            return True
        if act == "reconnect":
            for pid in find_active_pids():
                try:
                    os.kill(pid, signal.SIGTERM)
                except OSError:
                    pass
        if spawn_w365(["connect"]):
            if cfg["layout_mode"] == "map" and cfg["tty_enabled"] and tty_st["effective_tty"]:
                mode_lbl = t("cc_w365.mode_tty", n=tty_st["effective_tty"])
            else:
                mode_lbl = t("cc_w365.mode_map") if cfg["layout_mode"] == "map" else t("cc_w365.mode_tiled")
            msg = t("cc_w365.fb_reconnecting") if act == "reconnect" else t("cc_w365.fb_launching", mode=mode_lbl)
            _notify(True, msg)
        else:
            _notify(False, t("cc_w365.fb_no_bin"))
        return True

    if act == "disconnect":
        for pid in find_active_pids():
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass
        if tty_st["active_tty"]:
            opened, rc, out = exec_priv_helper(cc_panel, "nc-w365-tty", "w365_tty", ["stop"], timeout=8.0)
            if opened:
                return True
            if rc != 0 and out:
                _notify(False, out)
                return True
        _notify(False, t("cc_w365.fb_disconnected"))
        return True

    if act == "switch_tty":
        tgt = int(tty_st["active_tty"] or tty_st["effective_tty"] or 0)
        if not tgt:
            return False
        opened, rc, out = exec_priv_helper(cc_panel, "nc-w365-tty", "w365_tty", ["switch-stdin"], stdin_data=json.dumps({"tty": tgt}), timeout=5.0)
        if opened:
            return True
        _notify(rc == 0, t("cc_w365.fb_switched_tty", n=tgt) if rc == 0 else (out or t("cc_w365.fb_tty_auth_needed")))
        return True

    if act == "auth_tty":
        if cc_panel is not None:
            request_privilege_modal(cc_panel, "w365_tty")
            return True
        return False

    if act == "teams":
        if spawn_w365(["teams"]):
            _notify(True, t("cc_w365.fb_teams"))
        else:
            _notify(False, t("cc_w365.fb_no_bin"))
        return True

    if act == "logout":
        _clear_all_auth()
        _notify(False, t("cc_w365.fb_logout"))
        return True

    if act == "copy_bridge":
        cmd = r'powershell -ExecutionPolicy Bypass -File "\\tsclient\bridge\setup-teams-bridge.ps1"'
        if probe.has_bin("wl-copy"):
            probe.copy_clipboard(cmd)
            _notify(True, t("cc_w365.fb_bridge_copied"))
            return True
        return False

    if act.startswith("sel:"):
        STATE.set("windows", "selected_slice", act.split(":", 1)[1])
        return True

    if act.startswith("primary:"):
        set_primary_slice(act.split(":", 1)[1], notify=_notify)
        return True

    if act.startswith("out_en:"):
        _, out_name, flag = act.split(":", 2)
        toggle_output_enabled(out_name, force_val=(flag == "1"), notify=_notify)
        return True

    if act.startswith("split:"):
        _, out_name, raw_sp = act.split(":", 2)
        sp = max(1, min(3, int(raw_sp)))
        oc = dict(cfg["outputs"].get(out_name) or {})
        oc["enabled"] = True
        oc["split"] = sp
        cfg["outputs"][out_name] = oc
        save_cfg(cfg)
        STATE.set("windows", "selected_slice", f"{out_name}:0")
        return True

    if act.startswith("mode:"):
        val = act.split(":", 1)[1]
        if val in ("map", "tiled"):
            cfg["layout_mode"] = val
            save_cfg(cfg)
            return True
        return False

    if act.startswith("tty_en:"):
        cfg["tty_enabled"] = act.split(":", 1)[1] == "1"
        if cfg["tty_enabled"] and (cfg["tty_num"] == tty_st["ncui_tty"] or cfg["tty_num"] == 0):
            cfg["tty_num"] = tty_st["default_free_tty"]
        save_cfg(cfg)
        return True

    if act.startswith("tty_num:"):
        try:
            n = int(act.split(":", 1)[1])
        except ValueError:
            return False
        if n not in TTY_RANGE or n == tty_st["ncui_tty"]:
            _notify(False, t("cc_w365.fb_tty_reserved", n=n))
            return True
        if n in tty_st["used_ttys"] and n != tty_st["active_tty"]:
            _notify(False, t("cc_w365.fb_tty_busy", n=n, user=tty_st["used_ttys"][n]))
            return True
        cfg["tty_num"] = n
        cfg["tty_enabled"] = True
        save_cfg(cfg)
        return True

    if act.startswith("winsize:"):
        val = act.split(":", 1)[1]
        if re.fullmatch(r"\d{3,5}[xX]\d{3,5}", val):
            cfg["window_size"] = val.lower()
            save_cfg(cfg)
            return True
        return False

    if act.startswith("teams_mode:"):
        val = act.split(":", 1)[1]
        if val in TEAMS_MODES:
            cfg["teams_mode"] = val
            save_cfg(cfg)
            return True
        return False

    if act.startswith("bg_profile:"):
        val = act.split(":", 1)[1]
        if val in BG_PROFILES:
            cfg["bg_profile"] = val
            save_cfg(cfg)
            return True
        return False

    if act == "bg_dl_resnet50":
        import threading

        def _worker() -> None:
            ok = download_resnet50_model()
            msg = t("cc_w365.fb_bg_r50_ok") if ok else t("cc_w365.fb_bg_r50_fail")
            def _done() -> bool:
                _notify(ok, msg)
                if cc_panel and cc_panel.shell:
                    cc_panel.shell.refresh_view()
                return False
            try:
                from gi.repository import GLib
                GLib.idle_add(_done)
            except Exception:
                _done()

        threading.Thread(target=_worker, name="w365-dl-r50", daemon=True).start()
        return True

    if act.startswith("codec:"):
        val = act.split(":", 1)[1]
        if val in CODEC_MODES:
            cfg["codec"] = val
            save_cfg(cfg)
            return True
        return False

    if act.startswith("scale:"):
        try:
            val = int(act.split(":", 1)[1])
        except ValueError:
            return False
        if val in SCALE_MODES:
            cfg["scale"] = val
            save_cfg(cfg)
            return True
        return False

    if act.startswith("sec:"):
        val = act.split(":", 1)[1]
        if val in SEC_MODES:
            cfg["sec_mode"] = val
            save_cfg(cfg)
            return True
        return False

    if act.startswith("auth_persist:"):
        val = act.split(":", 1)[1]
        if val in AUTH_PERSISTENCE_MODES:
            cfg["auth_persistence"] = val
            save_cfg(cfg)
            if val in ("boot", "every_connect"):
                _clear_auth_mode("until_expired")
            if val == "every_connect":
                _clear_auth_mode("every_connect")
            return True
        return False

    if act.startswith("mic:"):
        cfg["mic"] = act.split(":", 1)[1] == "1"
        save_cfg(cfg)
        return True

    if act.startswith("share:"):
        cfg["share_downloads"] = act.split(":", 1)[1] == "1"
        save_cfg(cfg)
        return True

    if act == "target_clear":
        cfg["target"] = ""
        save_cfg(cfg)
        return True

    if act == "share_dir_reset":
        cfg["share_dir"] = ""
        save_cfg(cfg)
        return True

    return False


def handle_cc_windows_link(cc_panel, uri: str) -> bool:
    if not isinstance(uri, str) or not uri.startswith("cc_w365:"):
        return False
    act = uri[len("cc_w365:"):]
    cfg = load_cfg()

    if act == "winsize_prompt" and cc_panel:
        cc_panel.request_prompt("cc_w365_winsize", t("cc_w365.prompt_winsize"), cfg["window_size"], title=t("cc_w365.prompt_winsize_title"), required=True)
        return True
    if act == "share_dir_prompt" and cc_panel:
        cur_dir = cfg["share_dir"] or str(Path.home() / "Downloads")
        cc_panel.request_prompt("cc_w365_sharedir", t("cc_w365.prompt_sharedir"), cur_dir, title=t("cc_w365.prompt_sharedir_title"), completion="dir")
        return True
    if act == "target_prompt" and cc_panel:
        cc_panel.request_prompt("cc_w365_target", t("cc_w365.prompt_target"), cfg["target"], title=t("cc_w365.prompt_target_title"))
        return True
    if act == "tenant_prompt" and cc_panel:
        cc_panel.request_prompt("cc_w365_tenant", t("cc_w365.prompt_tenant"), cfg["tenant"], title=t("cc_w365.prompt_tenant_title"), required=True)
        return True

    handled = apply_w365_action(act, cc_panel=cc_panel)
    if handled and cc_panel and cc_panel.shell:
        cc_panel.shell.refresh_view()
    return handled


def handle_cc_windows_prompt(cc_panel, action_id: str, text: str) -> bool:
    if not str(action_id or "").startswith("cc_w365_"):
        return False
    val = str(text or "").strip()
    cfg = load_cfg()
    if action_id == "cc_w365_winsize":
        m = re.fullmatch(r"(\d{3,5})\s*[xX]\s*(\d{3,5})", val)
        if not m:
            set_feedback("w365", False, t("cc_w365.fb_bad_winsize"))
        else:
            w = max(800, min(7680, int(m.group(1))))
            h = max(600, min(4320, int(m.group(2))))
            cfg["window_size"] = f"{w}x{h}"
            save_cfg(cfg)
            set_feedback("w365", True, t("cc_w365.fb_saved"))
    elif action_id == "cc_w365_sharedir":
        cfg["share_dir"] = os.path.expanduser(val) if val else ""
        cfg["share_downloads"] = True
        save_cfg(cfg)
        set_feedback("w365", True, t("cc_w365.fb_saved"))
    elif action_id == "cc_w365_target":
        cfg["target"] = val
        save_cfg(cfg)
        set_feedback("w365", True, t("cc_w365.fb_saved"))
    elif action_id == "cc_w365_tenant":
        if not re.fullmatch(r"[A-Za-z0-9._-]+", val):
            set_feedback("w365", False, t("cc_w365.fb_bad_tenant"))
        else:
            cfg["tenant"] = val
            save_cfg(cfg)
            set_feedback("w365", True, t("cc_w365.fb_saved"))
    else:
        return False
    if cc_panel and cc_panel.shell:
        cc_panel.shell.refresh_view()
    return True
