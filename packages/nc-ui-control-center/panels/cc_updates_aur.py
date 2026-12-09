#!/usr/bin/env python3
from core import probe
from core.i18n import t
from ui.canvas import Canvas
from ui.kit import ActionBtn, Box, Txt
from panels.cc_engine_updates import (
    _STATE,
    _feedback_cards,
    add_tab_filter_row,
    add_updates_table,
    build_merged_filter_pool,
    build_sync_actions,
    compute_table_fit_rows,
    ensure_updates_loaded,
    get_pkg_backend,
    get_tab_query,
)


def _build_aur_card(cc_panel, canvas: Canvas) -> Box:
    backend = get_pkg_backend()
    if backend != "pacman":
        b = Box(t("cc_updates.aur_card_title"), icon="\uf1b3", highlighted=False)
        b.fill_window = True
        b.add_row(" ")
        b.add_row(f"  {Txt(t('cc_updates.aur_arch_only'), role='inactive')}")
        b.add_row(" ")
        return b

    aur = _STATE["aur"]
    foreign = _STATE["foreign"]
    aur_f = _STATE.get("aur_filter", "all")
    if aur_f not in ("all", "pending", "installed"):
        aur_f = "all"
    raw_q, q = get_tab_query("aur")
    show_all = bool(_STATE.get("show_all_aur"))
    aur_tool = probe.get_preferred_pkg_manager(aur_only=True)

    b = Box(
        t("cc_updates.aur_card_title"),
        icon="\uf1b3",
        actions=build_sync_actions(),
        highlighted=False,
    )
    b.fill_window = True
    b.add_row(" ")
    b.add_kv(
        t("cc_updates.aur_paru", p0=aur_tool or t("common.none")),
        Txt(t("cc_updates.aur_summary", p0=len(aur), p1=len(foreign)), role="attention" if aur else "vitality"),
        right_markup=ActionBtn(t("cc_updates.upgrade_aur"), "cc_upd:upgrade_aur", tone="apply") if (aur and aur_tool) else "",
    )
    if not aur_tool:
        b.add_row(f"  {Txt(t('cc_updates.aur_helper_missing'), role='attention')}")

    hdr_kv_count = len(b._ops)
    max_fit = compute_table_fit_rows(cc_panel, canvas, header_kv_count=hdr_kv_count, has_section=True)
    b.add_section(t("cc_updates.aur_list_sec"))

    base_pool, pills, aur_f = build_merged_filter_pool(
        aur,
        foreign,
        "name",
        aur_f,
        "aur_filter",
        lambda p: {
            "name": p["name"], "cur_ver": p["old_ver"], "new_ver": p["new_ver"],
            "size": p.get("dl_size", "-"), "pending": True,
            "_search": p.get("_search", f"{p['name']} aur {p['new_ver']}".lower()),
        },
        lambda f, up: {
            "name": f["name"], "cur_ver": f["ver"], "new_ver": up["new_ver"] if up else "",
            "size": f["size"], "pending": bool(up),
            "_search": f.get("_search", f"{f['name']} {f['ver']} {f.get('desc', '')}".lower()),
        },
    )
    add_tab_filter_row(b, canvas, "aur", raw_q, right_markup=pills)
    pool = [e for e in base_pool if q in e["_search"]] if q else base_pool
    btn_w = max(len(t("cc_updates.update_one")), len(t("cc_updates.remove_btn")))

    def _aur_row(e: dict) -> list:
        nm = e["name"]
        if e["pending"]:
            st_cell = Txt(e["new_ver"], role="vitality")
            act_btn = ActionBtn(t("cc_updates.update_one"), f"cc_upd:pkg_up:{nm}", tone="apply", min_chars=btn_w) if aur_tool else ""
        else:
            st_cell = Txt(t("cc_updates.installed_foreign_badge"), role="schema")
            act_btn = ActionBtn(t("cc_updates.remove_btn"), f"cc_upd:rm_foreign:{nm}", tone="danger_soft", min_chars=btn_w)
        return [Txt(nm, role="focus"), Txt(e["cur_ver"], role="schema"), st_cell, Txt(e["size"], role="val"), act_btn]

    add_updates_table(
        b, "aur", pool, max_fit, show_all, raw_q, q,
        [t("cc_updates.col_pkg"), t("cc_updates.col_cur"), t("cc_updates.col_new"), t("cc_updates.col_size"), t("cc_updates.col_act")],
        ["flex", 16, 18, 10, max(10, btn_w + 4)],
        ["left", "left", "left", "right", "right"],
        _aur_row,
        t("cc_updates.no_pending_aur_updates") if aur_f == "pending" else t("cc_updates.no_foreign_installed"),
        empty_role="vitality" if aur_f == "pending" else "inactive",
    )
    b.add_row(" ")
    return b


def build_cards(cc_panel, canvas: Canvas) -> list:
    ensure_updates_loaded(cc_panel)
    return _feedback_cards() + [_build_aur_card(cc_panel, canvas)]
