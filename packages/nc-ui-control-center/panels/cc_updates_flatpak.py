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
    get_tab_query,
)


def _build_flatpak_card(cc_panel, canvas: Canvas) -> Box:
    fp_up = _STATE.get("flatpak_updates", [])
    fp_inst = _STATE.get("flatpak_installed", [])
    fp_f = _STATE.get("fp_filter", "all")
    if fp_f not in ("all", "pending", "installed"):
        fp_f = "all"
    raw_q, q = get_tab_query("flatpak")
    show_all = bool(_STATE.get("show_all_flatpak"))

    b = Box(
        t("cc_updates.flatpak_card_title"),
        icon="\uf1b2",
        actions=build_sync_actions(),
        highlighted=False,
    )
    b.fill_window = True
    b.add_row(" ")

    if not probe.has_bin("flatpak"):
        b.add_row(f"  {Txt(t('cc_updates.flatpak_not_installed'), role='inactive')}")
        b.add_row(" ")
        return b

    b.add_kv(
        t("cc_updates.flatpak_status"),
        Txt(t("cc_updates.flatpak_summary", p0=len(fp_up), p1=len(fp_inst)), role="attention" if fp_up else "vitality"),
        right_markup=ActionBtn(t("cc_updates.upgrade_flatpak"), "cc_upd:upgrade_flatpak", tone="apply") if fp_up else "",
    )
    b.add_kv(
        t("cc_updates.flatpak_unused"),
        Txt(t("cc_updates.flatpak_unused_hint"), role="schema"),
        right_markup=ActionBtn(t("cc_updates.clean_flatpak_unused"), "cc_upd:flatpak_unused", tone="warn"),
    )

    hdr_kv_count = len(b._ops)
    max_fit = compute_table_fit_rows(cc_panel, canvas, header_kv_count=hdr_kv_count, has_section=True)
    b.add_section(t("cc_updates.flatpak_list_sec"))

    base_pool, pills, fp_f = build_merged_filter_pool(
        fp_up,
        fp_inst,
        "app_id",
        fp_f,
        "fp_filter",
        lambda u: {
            "name": u["name"], "app_id": u["app_id"], "branch": u["branch"],
            "ver": u["new_ver"], "size": u["dl_size"], "pending": True,
            "_search": u.get("_search", f"{u['name']} {u['app_id']} {u['branch']}".lower()),
        },
        lambda it, up: {
            "name": it["name"], "app_id": it["app_id"], "branch": it["branch"],
            "ver": up["new_ver"] if up else it["ver"], "size": it["size"], "pending": bool(up),
            "_search": it.get("_search", f"{it['name']} {it['app_id']} {it['branch']}".lower()),
        },
    )
    add_tab_filter_row(b, canvas, "flatpak", raw_q, right_markup=pills)
    pool = [e for e in base_pool if q in e["_search"]] if q else base_pool
    btn_w = max(len(t("cc_updates.update_one")), len(t("cc_updates.remove_btn")))

    def _fp_row(e: dict) -> list:
        aid = e["app_id"]
        act_btn = (
            ActionBtn(t("cc_updates.update_one"), f"cc_upd:fp_up:{aid}", tone="apply", min_chars=btn_w)
            if e["pending"]
            else ActionBtn(t("cc_updates.remove_btn"), f"cc_upd:fp_rm:{aid}", tone="danger_soft", min_chars=btn_w)
        )
        return [
            Txt(e["name"], role="focus"), Txt(aid, role="schema"), Txt(e["branch"], role="schema"),
            Txt(e["ver"], role="vitality" if e["pending"] else "schema"), Txt(e["size"], role="val"), act_btn,
        ]

    add_updates_table(
        b, "flatpak", pool, max_fit, show_all, raw_q, q,
        [t("cc_updates.col_name"), t("cc_updates.col_app_id"), t("cc_updates.col_branch"), t("cc_updates.col_ver"), t("cc_updates.col_size"), t("cc_updates.col_act")],
        ["flex", 28, 12, 16, 10, max(10, btn_w + 4)],
        ["left", "left", "left", "left", "right", "right"],
        _fp_row,
        t("cc_updates.no_pending_flatpak_updates") if fp_f == "pending" else t("cc_updates.no_flatpak_installed"),
        empty_role="vitality" if fp_f == "pending" else "inactive",
    )
    b.add_row(" ")
    return b


def build_cards(cc_panel, canvas: Canvas) -> list:
    ensure_updates_loaded(cc_panel)
    return _feedback_cards() + [_build_flatpak_card(cc_panel, canvas)]
