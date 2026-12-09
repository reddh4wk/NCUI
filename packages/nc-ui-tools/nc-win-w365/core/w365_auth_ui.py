#!/usr/bin/env python3
"""NC-UI themed GTK4 / gtk4-layer-shell NLA credential prompt for Windows 365."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

# Ensure NC-UI core modules are importable when launched via `/usr/bin/w365`.
for _cand in (
    str(Path(__file__).resolve().parents[1]),
    str(Path(__file__).resolve().parents[3] / "nc-ui-core"),
    "/usr/lib/ncui",
):
    if os.path.isfile(os.path.join(_cand, "core", "config.py")) and _cand not in sys.path:
        sys.path.insert(0, _cand)


def _css_border_spec(box_style: str, color: str) -> tuple[str, int | None]:
    bs = (box_style or "rounded").strip().lower()
    if bs == "heavy":
        return f"2px solid {color}", None
    if bs == "dashed":
        return f"1px dashed {color}", None
    if bs == "double":
        return f"3px double {color}", 0
    if bs == "sharp":
        return f"1px solid {color}", 0
    return f"1px solid {color}", None


def _build_css(theme: dict[str, Any], pal: dict[str, str], win_bg: str, win_rad: int, font_pt: float, box_op: float) -> str:
    colors = theme.get("colors") or {}
    typo = theme.get("typography") or {}
    ascii_cfg = theme.get("ascii") or {}

    font_fam = str(typo.get("font_family") or "monospace").replace('"', "").replace("'", "")
    font_wt = "bold" if str(typo.get("font_weight") or "bold").lower() in ("bold", "700", "600") else "normal"
    box_style = str(ascii_cfg.get("box_style") or "rounded").lower()

    win_border = str(colors.get("window_border") or pal.get("structure") or "#3c4540")
    struct = str(pal.get("structure") or "#3c4540")
    struct_bg = str(pal.get("structure_bg") or "#131715")
    schema = str(pal.get("schema") or "#8f9e96")
    inactive = str(pal.get("inactive") or "#59665f")
    focus = str(pal.get("focus") or "#f5f7f6")
    focus_val = str(pal.get("focus_val") or "#dce3df")
    intent = str(pal.get("intent") or "#00ff73")
    intent_bg = str(pal.get("intent_bg") or "#002611")
    vitality = str(pal.get("vitality") or "#00e5c3")
    vitality_bg = str(pal.get("vitality_bg") or "#002b26")
    fault = str(pal.get("fault") or "#ff1e38")
    fault_bg = str(pal.get("fault_bg") or "#3b050c")
    inp_bg = str(colors.get("input_bg") or "#0b0e15")
    inp_fg = str(colors.get("input_fg") or "#ffffff")
    inp_bdr = str(colors.get("input_border") or struct)
    inp_focus = str(colors.get("input_border_focus") or intent)

    surf_hex = str(colors.get("surface_bg") or "#080a09").lstrip("#")
    if len(surf_hex) == 6:
        sr, sg, sb = int(surf_hex[0:2], 16), int(surf_hex[2:4], 16), int(surf_hex[4:6], 16)
    else:
        sr, sg, sb = 8, 10, 9
    card_bg = f"rgba({sr}, {sg}, {sb}, {max(0.35, min(0.96, float(box_op) + 0.14)):.2f})"

    outer_border, rad_override = _css_border_spec(box_style, win_border)
    inner_border, _ = _css_border_spec(box_style, struct)
    outer_rad = 0 if rad_override == 0 else max(4, min(18, int(win_rad)))
    inner_rad = 0 if rad_override == 0 else max(3, outer_rad - 6)
    ctrl_rad = 0 if rad_override == 0 else 4
    pt = max(9.5, min(14.0, float(font_pt)))
    small_pt = max(8.5, pt - 1.5)

    return f"""
window.nc-w365-win {{
    background-color: transparent;
    color: {focus};
    font-family: "{font_fam}", "JetBrains Mono", "Symbols Nerd Font Mono", monospace;
    font-size: {pt:.1f}pt;
    font-weight: {font_wt};
}}
.nc-w365-shell {{
    background-color: {win_bg};
    border: {outer_border};
    border-radius: {outer_rad}px;
    padding: 16px 18px 15px 18px;
    box-shadow: 0 18px 46px rgba(0, 0, 0, 0.72);
}}
.nc-w365-hdr-title {{
    color: {focus};
    letter-spacing: 0.4px;
    line-height: 1.0;
}}
.nc-w365-hdr-icon {{
    color: {vitality};
    font-family: "Symbols Nerd Font Mono", "Symbols Nerd Font", monospace;
    font-weight: normal;
    font-size: {pt + 3.0:.1f}pt;
    line-height: 1.0;
    margin-right: 9px;
    margin-bottom: 3px;
}}
.nc-w365-glyph {{
    font-family: "Symbols Nerd Font Mono", "Symbols Nerd Font", monospace;
    font-weight: normal;
    font-size: {pt + 1.2:.1f}pt;
    line-height: 1.0;
    margin-bottom: 4px;
}}
.nc-w365-dot {{
    font-weight: normal;
    font-size: {pt - 0.6:.1f}pt;
    line-height: 1.0;
    margin-top: 1px;
}}
.nc-w365-badge-dot {{
    font-weight: normal;
    font-size: {small_pt - 0.5:.1f}pt;
    line-height: 1.0;
    margin-top: 1px;
}}
.nc-w365-pill-txt {{
    line-height: 1.0;
}}
.nc-w365-hdr-rule {{
    background-color: {struct};
    min-height: 1px;
    margin: 0 10px;
}}
.nc-w365-sub {{
    color: {schema};
    font-size: {small_pt:.1f}pt;
    font-weight: normal;
    margin-top: 2px;
    margin-bottom: 10px;
}}
.nc-w365-box {{
    background-color: {card_bg};
    border: {inner_border};
    border-radius: {inner_rad}px;
    padding: 13px 15px;
}}
.nc-w365-k {{
    color: {schema};
    min-width: 112px;
}}
.nc-w365-v {{
    color: {focus_val};
}}
.nc-w365-badge {{
    color: {vitality};
    background-color: {vitality_bg};
    border: 1px solid {vitality};
    border-radius: {ctrl_rad}px;
    padding: 5px 9px 1px 9px;
    font-size: {small_pt:.1f}pt;
}}
.nc-w365-badge-dim {{
    color: {schema};
    background-color: {struct_bg};
    border: 1px solid {struct};
    border-radius: {ctrl_rad}px;
    padding: 5px 9px 1px 9px;
    font-size: {small_pt:.1f}pt;
}}
.nc-w365-err {{
    color: {fault};
    background-color: {fault_bg};
    border: 1px solid {fault};
    border-radius: {ctrl_rad}px;
    padding: 7px 10px;
    font-size: {small_pt:.1f}pt;
    margin-bottom: 10px;
}}
entry.nc-w365-entry {{
    background-color: {inp_bg};
    background-image: none;
    color: {inp_fg};
    caret-color: {inp_focus};
    border: 1px solid {inp_bdr};
    border-radius: {ctrl_rad}px;
    padding: 7px 10px;
    min-height: 22px;
    box-shadow: none;
    outline: none;
}}
entry.nc-w365-entry:focus-within {{
    border-color: {inp_focus};
    box-shadow: 0 0 0 1px {inp_focus};
}}
entry.nc-w365-entry.has-error {{
    border-color: {fault};
    box-shadow: 0 0 0 1px {fault};
}}
entry.nc-w365-entry placeholder {{
    color: {inactive};
}}
button.nc-w365-pill {{
    background-color: {struct_bg};
    background-image: none;
    color: {schema};
    border: 1px solid {struct};
    border-radius: {ctrl_rad}px;
    padding: 8px 11px 3px 11px;
    min-height: 20px;
    box-shadow: none;
    text-shadow: none;
}}
button.nc-w365-pill:hover,
button.nc-w365-pill:focus-visible {{
    color: {focus};
    border-color: {intent};
    background-color: {intent_bg};
}}
button.nc-w365-pill.active {{
    color: {intent};
    border-color: {intent};
    background-color: {intent_bg};
}}
button.nc-w365-pill.primary {{
    color: {intent};
    border-color: {intent};
    background-color: {intent_bg};
    padding: 8px 14px 3px 14px;
}}
button.nc-w365-pill.primary:hover,
button.nc-w365-pill.primary:focus-visible {{
    color: {focus};
    border-color: {vitality};
    background-color: {vitality_bg};
}}
button.nc-w365-pill.close {{
    color: {pal.get("interrupt_rest") or fault};
    background-color: transparent;
    border-color: transparent;
    padding: 2px 6px;
}}
button.nc-w365-pill.close:hover {{
    color: {fault};
    border-color: {fault};
    background-color: {fault_bg};
}}
.nc-w365-hint {{
    color: {inactive};
    font-size: {max(8.0, small_pt - 0.5):.1f}pt;
    font-weight: normal;
}}
"""


def _pick_monitor(display, connector_name: str):
    if not display or not connector_name:
        return None
    try:
        mons = display.get_monitors()
        for i in range(mons.get_n_items()):
            mon = mons.get_item(i)
            if mon is not None and (mon.get_connector() or "") == connector_name:
                return mon
    except Exception:
        pass
    return None


def _policy_label(mode: str, t_fn) -> str:
    key_map = {
        "until_expired": "cc_w365.auth_until_expired",
        "24h": "cc_w365.auth_24h",
        "boot": "cc_w365.auth_boot",
        "every_connect": "cc_w365.auth_every_connect",
    }
    return t_fn(key_map.get(mode, "cc_w365.auth_until_expired"))


def run_nla_prompt(
    account: str = "",
    resource: str = "",
    auth_mode: str = "until_expired",
    keyring_ok: bool = False,
    error_msg: str = "",
    primary_output: str = "",
    preview_png: str = "",
) -> dict[str, Any] | None:
    """Display the NC-UI styled GTK4/layer-shell NLA password dialog.

    Returns `{"account": str, "password": str, "save": bool}` or `None` if cancelled.
    """
    from ui.gtk4_helpers import init_gtk4_layer_shell

    has_layer = init_gtk4_layer_shell()
    import gi

    gi.require_version("Gtk", "4.0")
    gi.require_version("Gdk", "4.0")
    from gi.repository import Gdk, GLib, Gtk

    if has_layer:
        gi.require_version("Gtk4LayerShell", "1.0")
        from gi.repository import Gtk4LayerShell
    else:
        Gtk4LayerShell = None

    from core.config import (
        THEME,
        get_box_opacity,
        get_effective_font_size_pt,
        get_effective_window_bg,
        get_effective_window_radius,
    )
    from core.i18n import t
    from ui.kit import get_semantic_palette

    GLib.set_prgname("w365-auth")
    pal = get_semantic_palette()
    win_bg = get_effective_window_bg()
    win_rad = get_effective_window_radius()
    font_pt = get_effective_font_size_pt()
    box_op = get_box_opacity()

    ascii_cfg = THEME.get("ascii") or {}
    tb = ascii_cfg.get("title_brackets") or ["[ ", " ]"]
    t_l, t_r = (str(tb[0]), str(tb[1])) if len(tb) >= 2 else ("[ ", " ]")
    bb = ascii_cfg.get("button_brackets") or ["[", "]"]
    b_l, b_r = (str(bb[0]), str(bb[1])) if len(bb) >= 2 else ("[", "]")
    dots = ascii_cfg.get("pill_dots") or ["◆", "◇"]
    dot_on, dot_off = (str(dots[0]), str(dots[1])) if len(dots) >= 2 else ("◆", "◇")

    display = Gdk.Display.get_default()
    provider = Gtk.CssProvider()
    provider.load_from_data(_build_css(THEME, pal, win_bg, win_rad, font_pt, box_op).encode("utf-8"))
    if display is not None:
        Gtk.StyleContext.add_provider_for_display(display, provider, Gtk.STYLE_PROVIDER_PRIORITY_USER)

    win = Gtk.Window(title=t("cc_w365.nla_title"))
    win.add_css_class("nc-w365-win")
    win.set_decorated(False)
    win.set_resizable(False)
    win.set_default_size(560, -1)

    if Gtk4LayerShell is not None and not preview_png and Gtk4LayerShell.is_supported():
        Gtk4LayerShell.init_for_window(win)
        Gtk4LayerShell.set_namespace(win, "nc-w365-auth")
        Gtk4LayerShell.set_layer(win, Gtk4LayerShell.Layer.OVERLAY)
        Gtk4LayerShell.set_keyboard_mode(win, Gtk4LayerShell.KeyboardMode.EXCLUSIVE)
        mon = _pick_monitor(display, primary_output)
        if mon is not None:
            Gtk4LayerShell.set_monitor(win, mon)

    shell = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
    shell.add_css_class("nc-w365-shell")
    shell.set_size_request(548, -1)
    win.set_child(shell)

    def _set_pill(btn: Gtk.Button, text: str, glyph: str = "", glyph_cls: str = "nc-w365-dot", pad_txt: bool = True) -> None:
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        box.set_halign(Gtk.Align.CENTER)
        box.set_valign(Gtk.Align.CENTER)
        lb = Gtk.Label(label=f"{b_l} " if pad_txt else b_l)
        lb.add_css_class("nc-w365-pill-txt")
        lb.set_valign(Gtk.Align.CENTER)
        box.append(lb)
        if glyph:
            gl = Gtk.Label(label=glyph)
            gl.add_css_class(glyph_cls)
            gl.set_valign(Gtk.Align.CENTER)
            gl.set_margin_end(7)
            box.append(gl)
        tl = Gtk.Label(label=text)
        tl.add_css_class("nc-w365-pill-txt")
        tl.set_valign(Gtk.Align.CENTER)
        box.append(tl)
        rb = Gtk.Label(label=f" {b_r}" if pad_txt else b_r)
        rb.add_css_class("nc-w365-pill-txt")
        rb.set_valign(Gtk.Align.CENTER)
        box.append(rb)
        btn.set_child(box)

    # Header bar: [   WINDOWS 365 · NLA AUTH ] ───────── [×]
    hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
    hdr.set_valign(Gtk.Align.CENTER)
    lbl_tl = Gtk.Label(label=t_l)
    lbl_tl.add_css_class("nc-w365-hdr-title")
    lbl_tl.set_valign(Gtk.Align.CENTER)
    lbl_ic = Gtk.Label(label="\uf17a")
    lbl_ic.add_css_class("nc-w365-hdr-icon")
    lbl_ic.set_valign(Gtk.Align.CENTER)
    lbl_tt = Gtk.Label(label=f"{t('cc_w365.nla_title')}{t_r}")
    lbl_tt.add_css_class("nc-w365-hdr-title")
    lbl_tt.set_valign(Gtk.Align.CENTER)
    rule = Gtk.Box()
    rule.add_css_class("nc-w365-hdr-rule")
    rule.set_hexpand(True)
    rule.set_valign(Gtk.Align.CENTER)
    btn_x = Gtk.Button()
    btn_x.add_css_class("nc-w365-pill")
    btn_x.add_css_class("close")
    btn_x.set_valign(Gtk.Align.CENTER)
    btn_x.set_focusable(False)
    _set_pill(btn_x, "×", pad_txt=False)
    for w in (lbl_tl, lbl_ic, lbl_tt, rule, btn_x):
        hdr.append(w)
    shell.append(hdr)

    sub = Gtk.Label(label=t("cc_w365.nla_subtitle"), xalign=0.0)
    sub.add_css_class("nc-w365-sub")
    shell.append(sub)

    err_lbl = Gtk.Label(label=f"! {error_msg}" if error_msg else "", xalign=0.0, wrap=True)
    err_lbl.add_css_class("nc-w365-err")
    err_lbl.set_visible(bool(error_msg))
    shell.append(err_lbl)

    # Inner NC-Box metadata + input card
    card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    card.add_css_class("nc-w365-box")
    shell.append(card)

    kv_group = Gtk.SizeGroup.new(Gtk.SizeGroupMode.HORIZONTAL)

    def _kv_row(key_text: str, value_widget: Gtk.Widget) -> Gtk.Box:
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        row.set_valign(Gtk.Align.CENTER)
        kl = Gtk.Label(label=(f"{key_text}:" if key_text else ""), xalign=0.0)
        kl.add_css_class("nc-w365-k")
        kv_group.add_widget(kl)
        row.append(kl)
        row.append(value_widget)
        return row

    acct_entry: Gtk.Entry | None = None
    clean_acct = (account or "").strip()
    if clean_acct:
        acct_lbl = Gtk.Label(label=clean_acct, xalign=0.0, selectable=False)
        acct_lbl.add_css_class("nc-w365-v")
        acct_lbl.set_hexpand(True)
        card.append(_kv_row(t("cc_w365.kv_account"), acct_lbl))
    else:
        acct_entry = Gtk.Entry()
        acct_entry.add_css_class("nc-w365-entry")
        acct_entry.set_placeholder_text(t("cc_w365.nla_account_ph"))
        acct_entry.set_hexpand(True)
        card.append(_kv_row(t("cc_w365.kv_account"), acct_entry))

    if (resource or "").strip():
        res_lbl = Gtk.Label(label=resource.strip(), xalign=0.0)
        res_lbl.add_css_class("nc-w365-v")
        res_lbl.set_hexpand(True)
        card.append(_kv_row(t("cc_w365.nla_kv_resource"), res_lbl))

    can_save = bool(keyring_ok and auth_mode != "every_connect")
    pol_lbl_text = (
        t("cc_w365.nla_policy_keyring", policy=_policy_label(auth_mode, t))
        if can_save
        else (
            _policy_label(auth_mode, t)
            if auth_mode == "every_connect"
            else t("cc_w365.nla_policy_no_keyring")
        )
    )
    pol_badge = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
    pol_badge.add_css_class("nc-w365-badge" if can_save else "nc-w365-badge-dim")
    pol_badge.set_valign(Gtk.Align.CENTER)
    pol_dot = Gtk.Label(label=dot_on if can_save else dot_off)
    pol_dot.add_css_class("nc-w365-badge-dot")
    pol_dot.set_valign(Gtk.Align.CENTER)
    pol_txt = Gtk.Label(label=pol_lbl_text)
    pol_txt.add_css_class("nc-w365-pill-txt")
    pol_txt.set_valign(Gtk.Align.CENTER)
    pol_badge.append(pol_dot)
    pol_badge.append(pol_txt)
    pol_wrap = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
    pol_wrap.append(pol_badge)
    card.append(_kv_row(t("cc_w365.nla_kv_policy"), pol_wrap))

    # Password row + Show/Hide pill
    pw_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    pw_box.set_hexpand(True)
    pw_entry = Gtk.Entry()
    pw_entry.add_css_class("nc-w365-entry")
    pw_entry.set_visibility(False)
    pw_entry.set_invisible_char("•")
    pw_entry.set_input_purpose(Gtk.InputPurpose.PASSWORD)
    pw_entry.set_placeholder_text(t("cc_w365.nla_password_ph"))
    pw_entry.set_hexpand(True)
    if error_msg:
        pw_entry.add_css_class("has-error")

    state: dict[str, Any] = {"result": None, "reveal": False, "save": can_save, "done": False}
    btn_rev = Gtk.Button()
    btn_rev.add_css_class("nc-w365-pill")
    btn_rev.set_valign(Gtk.Align.FILL)
    btn_rev.set_focusable(False)
    _set_pill(btn_rev, t("cc_w365.nla_show"), glyph="\uf06e", glyph_cls="nc-w365-glyph")
    pw_box.append(pw_entry)
    pw_box.append(btn_rev)
    card.append(_kv_row(t("cc_w365.nla_kv_password"), pw_box))

    # Optional Save-in-Keyring pill row
    btn_save_on: Gtk.Button | None = None
    btn_save_off: Gtk.Button | None = None
    if can_save:
        save_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        btn_save_on = Gtk.Button()
        btn_save_off = Gtk.Button()
        for b in (btn_save_on, btn_save_off):
            b.add_css_class("nc-w365-pill")
            b.set_valign(Gtk.Align.CENTER)
        save_row.append(btn_save_on)
        save_row.append(btn_save_off)
        card.append(_kv_row("", save_row))

        def _sync_save_pills() -> None:
            on = bool(state["save"])
            _set_pill(btn_save_on, t("cc_w365.nla_remember_on"), glyph=dot_on if on else dot_off)
            _set_pill(btn_save_off, t("cc_w365.nla_remember_off"), glyph=dot_off if on else dot_on)
            if on:
                btn_save_on.add_css_class("active")
                btn_save_off.remove_css_class("active")
            else:
                btn_save_on.remove_css_class("active")
                btn_save_off.add_css_class("active")

        _sync_save_pills()
        btn_save_on.connect("clicked", lambda *_: (state.__setitem__("save", True), _sync_save_pills(), pw_entry.grab_focus()))
        btn_save_off.connect("clicked", lambda *_: (state.__setitem__("save", False), _sync_save_pills(), pw_entry.grab_focus()))

    # Footer: keyboard hint + Cancel / Connect pills
    foot = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    foot.set_margin_top(12)
    foot.set_valign(Gtk.Align.CENTER)
    hint = Gtk.Label(label=t("cc_w365.nla_hint_keys"), xalign=0.0)
    hint.add_css_class("nc-w365-hint")
    hint.set_margin_end(14)
    hint.set_hexpand(True)
    btn_cancel = Gtk.Button()
    btn_cancel.add_css_class("nc-w365-pill")
    btn_cancel.set_valign(Gtk.Align.CENTER)
    _set_pill(btn_cancel, t("cc_w365.nla_btn_cancel"))
    btn_ok = Gtk.Button()
    btn_ok.add_css_class("nc-w365-pill")
    btn_ok.add_css_class("primary")
    btn_ok.set_valign(Gtk.Align.CENTER)
    _set_pill(btn_ok, t("cc_w365.nla_btn_connect"), glyph=dot_on)
    foot.append(hint)
    foot.append(btn_cancel)
    foot.append(btn_ok)
    shell.append(foot)

    loop = GLib.MainLoop()

    def _quit() -> None:
        if not state["done"]:
            state["done"] = True
            win.close()
            if loop.is_running():
                loop.quit()

    def _toggle_reveal(*_args) -> None:
        state["reveal"] = not state["reveal"]
        pw_entry.set_visibility(state["reveal"])
        if state["reveal"]:
            _set_pill(btn_rev, t("cc_w365.nla_hide"), glyph="\uf070", glyph_cls="nc-w365-glyph")
            btn_rev.add_css_class("active")
        else:
            _set_pill(btn_rev, t("cc_w365.nla_show"), glyph="\uf06e", glyph_cls="nc-w365-glyph")
            btn_rev.remove_css_class("active")
        pw_entry.grab_focus()
        pw_entry.set_position(-1)

    def _submit(*_args) -> None:
        pw = pw_entry.get_text()
        if not pw:
            err_lbl.set_text(f"! {t('cc_w365.nla_err_empty')}")
            err_lbl.set_visible(True)
            pw_entry.add_css_class("has-error")
            pw_entry.grab_focus()
            return
        acct_val = clean_acct or (acct_entry.get_text().strip() if acct_entry is not None else "")
        state["result"] = {"account": acct_val, "password": pw, "save": bool(state["save"] and can_save)}
        _quit()

    def _on_pw_changed(_entry) -> None:
        if pw_entry.has_css_class("has-error") and pw_entry.get_text():
            pw_entry.remove_css_class("has-error")

    def _on_key(_ctrl, keyval: int, _keycode: int, mods) -> bool:
        if keyval == Gdk.KEY_Escape:
            state["result"] = None
            _quit()
            return True
        if keyval in (Gdk.KEY_s, Gdk.KEY_S) and bool(mods & Gdk.ModifierType.ALT_MASK):
            _toggle_reveal()
            return True
        return False

    key_ctrl = Gtk.EventControllerKey()
    key_ctrl.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
    key_ctrl.connect("key-pressed", _on_key)
    win.add_controller(key_ctrl)

    btn_x.connect("clicked", lambda *_: _quit())
    btn_cancel.connect("clicked", lambda *_: _quit())
    btn_ok.connect("clicked", _submit)
    btn_rev.connect("clicked", _toggle_reveal)
    pw_entry.connect("activate", _submit)
    pw_entry.connect("changed", _on_pw_changed)
    if acct_entry is not None:
        acct_entry.connect("activate", lambda *_: pw_entry.grab_focus())
    win.connect("close-request", lambda *_: (_quit(), False)[1])

    win.present()
    GLib.idle_add(lambda: ((acct_entry or pw_entry).grab_focus(), False)[1])

    if preview_png:
        from gi.repository import Gsk

        def _snap() -> bool:
            w = max(1, shell.get_width())
            h = max(1, shell.get_height())
            snap = Gtk.Snapshot.new()
            paint = Gtk.WidgetPaintable.new(shell)
            paint.snapshot(snap, float(w), float(h))
            node = snap.to_node()
            if node is not None:
                import cairo

                pad = 18
                surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, w + pad * 2, h + pad * 2)
                cr = cairo.Context(surf)
                cr.set_source_rgba(0.02, 0.04, 0.03, 1.0)
                cr.paint()
                cr.translate(pad, pad)
                rend = Gsk.CairoRenderer.new()
                rend.realize(None)
                node.draw(cr)
                rend.unrealize()
                surf.write_to_png(preview_png)
            _quit()
            return False

        GLib.timeout_add(220, _snap)

    loop.run()
    return state["result"]
