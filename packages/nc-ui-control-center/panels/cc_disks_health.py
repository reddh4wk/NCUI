#!/usr/bin/env python3
"""NC-UI Control Center Tab: SMART Health, Live I/O & SSD Maintenance (`cc_disks_health.py`)."""

from core import probe
from core.i18n import t
from core.privileges import build_privilege_modal_card
from ui.canvas import Canvas
from ui.kit import (
    ActionBtn,
    Badge,
    Box,
    SelectPill,
    StateBadge,
    Txt,
)
from ui.markup import format_bytes_short
from ui.widgets import AsciiCard
from panels.cc_disks_cairo import DiskHealthTelemetryWidget, _temp_role
from panels.cc_engine_disks import (
    _collect_disks_data,
    _feedback_cards,
    ensure_disks_probed,
)


def build_cards(cc_panel, canvas: Canvas) -> list:
    """Build Drive Health & Maintenance cards (Cairo dashboard, SMART self-tests, TRIM & Scheduler)."""
    ensure_disks_probed(cc_panel)
    dm = _collect_disks_data()
    disks = dm["physical_disks"]
    cards = _feedback_cards() + build_privilege_modal_card(cc_panel, canvas)

    sel_disk = dm["selected_disk"]
    sel_obj = next((d for d in disks if d["name"] == sel_disk), disks[0] if disks else None)

    hdr_acts = []
    if dm["disks_busy"]:
        hdr_acts.append(Badge(dm["disks_busy"], style="warn"))
    for d in disks[:6]:
        hdr_acts.append(SelectPill(d["name"], f"cc_sys:disk_sel:{d['name']}", selected=(sel_obj is not None and d["name"] == sel_obj["name"])))
    if not dm["priv_disks_ok"] or not dm["helper_synced"]:
        hdr_acts.append(ActionBtn(t("cc_system.btn_authorize"), "priv:request:disks_inspect", tone="apply"))
    hdr_acts.append(ActionBtn(t("cc_system.disks_probe_short"), "cc_sys:disks_probe", tone="neutral"))

    # ── Card 1: Bespoke Cairo Telemetry Dashboard ───────────────────────────
    if sel_obj is not None:
        sm = sel_obj["smart"]
        bd = sm.get("bad_detail") if isinstance(sm.get("bad_detail"), dict) else {}
        h_hdr = Box(
            t("cc_system.disks_hl_title", p0=sel_obj["name"]),
            icon="\uf21e",
            actions=hdr_acts,
            highlighted=False,
            open_bottom=True,
        )
        h_hdr.add_row(" ")

        h_foot = Box("", highlighted=False, open_top=True)
        h_foot.add_row(" ")
        fw = sm.get("firmware") or "-"
        bus_info = sel_obj["media"] if sel_obj["tran"].lower() == sel_obj["media"].lower() else f"{sel_obj['tran']} ({sel_obj['media']})"
        r_btns = []
        if probe.has_bin("smartctl"):
            r_btns.append(ActionBtn("smartctl -a", f"cc_sys:disk_smart_term:{sel_obj['path']}", tone="neutral"))
        h_foot.add_kv(
            t("cc_system.disks_insp_hw"),
            Txt(canvas.truncate_plain(f"{sel_obj['model']} · FW {fw} · {bus_info} · {sel_obj['size_h']}", 44), role="val"),
            right_markup=" ".join(r_btns),
        )

        bad_n = sm.get("bad_sectors")
        u_err = bd.get("media", 0) or bd.get("uncorr", 0)
        err_s = t("cc_system.disks_bad_breakdown", p0=bad_n or 0, p1=bd.get("realloc", 0), p2=bd.get("pending", 0), p3=u_err) if bad_n is not None else t("cc_system.disks_smart_hint")
        unsafe_n = sm.get("unsafe_shutdowns")
        err_right = Txt(t("cc_system.disks_hl_unsafe", p0=unsafe_n), role="attention" if (unsafe_n or 0) > 20 else "schema") if unsafe_n is not None else ""
        h_foot.add_kv(
            t("cc_system.disks_insp_smart"),
            Txt(err_s, role=("fault" if (bad_n or 0) > 0 else ("vitality" if bad_n == 0 else "schema"))),
            right_markup=err_right,
        )
        h_foot.add_row(" ")

        inset_px = max(14.0, float(canvas.char_w) * 2.0)
        tele_w = DiskHealthTelemetryWidget(sel_obj, inset_x=inset_px)
        cards.append(AsciiCard(h_hdr, canvas, embedded_widget=tele_w, footer_box_model=h_foot))
    else:
        e_box = Box(t("cc_system.disks_hl_title", p0="-"), icon="\uf21e", actions=hdr_acts, highlighted=False)
        e_box.add_row(" ")
        e_box.add_row(f"  {Txt(t('cc_system.disks_none'), role='inactive')}")
        e_box.add_row(" ")
        cards.append(e_box)

    # ── Card 2: SMART Self-Tests & History Log ──────────────────────────────
    if sel_obj is not None:
        sm = sel_obj["smart"]
        st_acts = []
        if probe.has_bin("smartctl") and sm.get("supported"):
            st_acts.append(ActionBtn(t("cc_system.disks_hl_test_short"), f"cc_sys:disk_smart_test:{sel_obj['name']}:short", tone="apply"))
            st_acts.append(ActionBtn(t("cc_system.disks_hl_test_long"), f"cc_sys:disk_smart_test:{sel_obj['name']}:long", tone="warn"))
            st_acts.append(ActionBtn(t("cc_system.disks_hl_test_abort"), f"cc_sys:disk_smart_test:{sel_obj['name']}:abort", tone="danger_soft"))

        s_box = Box(
            t("cc_system.disks_hl_selftest_title"),
            icon="\uf0f1",
            actions=st_acts,
            highlighted=False,
        )
        s_box.add_row(" ")

        st_log = sm.get("selftest_log") or []
        if st_log:
            rows = []
            for idx, entry in enumerate(st_log[:5], 1):
                st_str = str(entry.get("status") or "-")
                low = st_str.lower()
                st_role = "vitality" if ("completed without error" in low or "passed" in low) else ("attention" if "progress" in low else ("fault" if "error" in low or "fail" in low else "schema"))
                hrs = entry.get("hours")
                rows.append([
                    Txt(f"#{idx}", role="schema"),
                    Txt(canvas.truncate_plain(str(entry.get("type") or "-"), 20), role="focus"),
                    Txt(canvas.truncate_plain(st_str, 34), role=st_role),
                    Txt(f"{hrs}h" if hrs is not None else "-", role="schema"),
                ])
            s_box.add_table(
                headers=["#", t("cc_system.disks_hl_col_type"), t("cc_system.col_state"), t("cc_system.disks_hl_col_hours")],
                widths=[5, 22, "flex", 10],
                rows=rows,
                aligns=["left", "left", "left", "right"],
            )
        else:
            msg = t("cc_system.disks_hl_no_tests") if sm.get("supported") else t("cc_system.disks_smart_hint")
            s_box.add_row(f"  {Txt(msg, role='inactive')}")
        s_box.add_row(" ")
        cards.append(s_box)

    # ── Card 3: SSD TRIM, I/O Scheduler & Read Benchmark ────────────────────
    ft = dm["fstrim_timer"]
    m_box = Box(
        t("cc_system.disks_hl_maint_title"),
        icon="\uf0e4",
        highlighted=False,
    )
    m_box.add_row(" ")

    trim_st = (
        StateBadge(True, t("cc_system.disks_hl_timer_on"))
        if ft.get("enabled") or ft.get("active")
        else Txt(f"○ {t('cc_system.disks_hl_timer_off')}", role="schema")
    )
    trim_btn = ActionBtn(t("cc_system.disks_hl_trim_all_btn"), "cc_sys:disks_trim_all", tone="warn") if probe.has_bin("fstrim") else ""
    m_box.add_kv(t("cc_system.disks_hl_trim_lbl"), trim_st, right_markup=trim_btn)

    if sel_obj is not None:
        scheds = sel_obj.get("sched_avail") or []
        cur_sch = sel_obj.get("sched_active") or ""
        if scheds:
            sch_pills = " ".join(
                SelectPill(sc, f"cc_sys:disk_sched:{sel_obj['name']}:{sc}", selected=(sc == cur_sch))
                for sc in scheds
            )
        else:
            sch_pills = Txt("-", role="inactive")
        m_box.add_kv(t("cc_system.disks_hl_sched_lbl", p0=sel_obj["name"]), sch_pills)

        bench_v = sel_obj.get("bench_mbs")
        b_txt = Txt(t("cc_system.disks_hl_bench_val", p0=f"{float(bench_v):.1f}"), role="vitality") if bench_v is not None else Txt(t("cc_system.disks_hl_bench_idle"), role="schema")
        b_btn = ActionBtn(t("cc_system.disks_hl_bench_btn"), f"cc_sys:disk_bench:{sel_obj['name']}", tone="neutral")
        m_box.add_kv(t("cc_system.disks_hl_bench_lbl"), b_txt, right_markup=b_btn)

        if probe.has_bin("badblocks"):
            sm = sel_obj["smart"]
            failing = (sm.get("passed") is False) or ((sm.get("bad_sectors") or 0) > 0)
            if failing:
                m_box.add_kv(
                    t("cc_system.disks_hl_badblocks_lbl"),
                    f"{Badge(t('cc_system.disks_hl_badblocks_failing'), style='crit')}  {Txt(t('cc_system.disks_hl_badblocks_fail_hint'), role='attention')}",
                    right_markup=ActionBtn(t("cc_system.disks_hl_open_recovery"), "cc:subtab:recovery", tone="warn"),
                )
            elif sel_obj["is_protected"] or sel_obj["mounted_cnt"] > 0:
                m_box.add_kv(
                    t("cc_system.disks_hl_badblocks_lbl"),
                    Txt(t("cc_system.disks_hl_badblocks_umount"), role="schema"),
                )
            else:
                m_box.add_kv(
                    t("cc_system.disks_hl_badblocks_lbl"),
                    Txt(t("cc_system.disks_hl_badblocks_note"), role="schema"),
                    right_markup=ActionBtn(t("cc_system.disks_hl_badblocks_btn"), f"cc_sys:disk_badblocks:{sel_obj['path']}", tone="warn"),
                )

    m_box.add_row(" ")
    cards.append(m_box)
    return cards
