#!/usr/bin/env python3
"""NC-UI Calendar Engine — Google Calendar OAuth 2.0 + Local SQLite (`panels/cc_engine_calendar.py`)."""

import calendar
import datetime
import hashlib
import json
import os
import re
import sqlite3
import time
import uuid
from core import log, probe
from core.config import get_cache_dir, get_config_dir
from core.i18n import t
from core.paths import find_bin
from core.state import STATE
from ui.kit import feedback_cards, set_feedback, start_inline_input
from panels.cc_engine_gcal import (
    GCAL_SCOPE_EVENTS,
    GCAL_SCOPE_READONLY,
    cancel_gcal_auth,
    disconnect_gcal,
    ensure_gcal_schema,
    flush_pending_ops_blocking,
    gcal_client_path,
    get_client_id_masked,
    get_gcal_calendars,
    get_gcal_email,
    get_gcal_last_err,
    get_gcal_last_sync,
    get_gcal_source_meta,
    get_pending_base_uids,
    get_pending_ops_count,
    get_token_backend,
    has_client_config,
    has_custom_client_config,
    import_client_json,
    is_gcal_auth_pending,
    is_gcal_connected,
    is_gcal_enabled,
    is_gcal_writable,
    queue_gcal_create,
    queue_gcal_delete,
    queue_gcal_update,
    refresh_calendar_list_blocking,
    remove_client_config,
    set_gcal_enabled,
    start_gcal_auth,
    sync_gcal_calendars_blocking,
    toggle_gcal_calendar,
    _base_uid,
)

LOCAL_CAL_COLOR = "#ffb300"


def _db_path() -> str:
    return os.path.join(get_config_dir(), "calendar.db")


def _reminder_state_file() -> str:
    return os.path.join(get_cache_dir(), "calendar_reminded.json")


def _notif_hist_file() -> str:
    return os.path.join(get_cache_dir(), "nc_notifications.json")


def _feedback_cards() -> list:
    return feedback_cards("calendar", "cc_datetime.status_title")


def init_db(db_path: str = None) -> bool:
    target_db = db_path or _db_path()
    try:
        os.makedirs(os.path.dirname(target_db), exist_ok=True)
        with sqlite3.connect(target_db, timeout=5.0) as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    uid TEXT UNIQUE,
                    date_iso TEXT NOT NULL,
                    start_time TEXT DEFAULT '',
                    end_time TEXT DEFAULT '',
                    title TEXT NOT NULL,
                    location TEXT DEFAULT '',
                    description TEXT DEFAULT '',
                    source TEXT DEFAULT 'local',
                    updated_at REAL DEFAULT 0
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_events_date ON events(date_iso)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_events_source ON events(source)")
            ensure_gcal_schema(conn)
            conn.commit()
        return True
    except Exception as e:
        log.error(f"Calendar SQLite init_db error: {e}")
        return False


def is_local_enabled() -> bool:
    v = STATE.get("calendar", "local_enabled", None)
    if v is not None:
        return bool(v)
    if bool(STATE.get("calendar", "initialized", False)) and not is_gcal_connected():
        STATE.set("calendar", "local_enabled", True)
        return True
    return False


def set_local_enabled(val: bool) -> None:
    en = bool(val)
    if en:
        init_db()
    STATE.set("calendar", "local_enabled", en)
    STATE.set("calendar", "initialized", en or is_gcal_connected())


def is_calendar_initialized() -> bool:
    return is_local_enabled() or is_gcal_connected()


def set_calendar_initialized(val: bool = True) -> None:
    if val:
        init_db()
        if not is_gcal_connected():
            STATE.set("calendar", "local_enabled", True)
    STATE.set("calendar", "initialized", bool(val))


def get_sync_interval_min() -> int:
    try:
        v = int(STATE.get("calendar", "sync_interval_mins", STATE.get("calendar", "ical_sync_mins", 15)))
        return v if v in (0, 15, 30, 60) else 15
    except Exception:
        return 15


def set_sync_interval_min(mins: int) -> int:
    v = int(mins) if int(mins) in (0, 15, 30, 60) else 15
    STATE.set("calendar", "sync_interval_mins", v)
    return v


def has_both_sources() -> bool:
    return is_local_enabled() and is_gcal_enabled()


def get_view_filter() -> str:
    loc_on = is_local_enabled()
    g_on = is_gcal_enabled()
    if loc_on and not g_on:
        return "local"
    if g_on and not loc_on:
        return "google"
    raw = str(STATE.get("calendar", "view_filter", "all") or "all").strip().lower()
    return raw if raw in ("all", "google", "local") else "all"


def set_view_filter(flt: str) -> str:
    v = str(flt or "all").strip().lower()
    v = v if v in ("all", "google", "local") else "all"
    STATE.set("calendar", "view_filter", v)
    return v


def cycle_view_filter() -> str:
    if not has_both_sources():
        return get_view_filter()
    order = ("all", "google", "local")
    cur = get_view_filter()
    nxt = order[(order.index(cur) + 1) % len(order)] if cur in order else "all"
    return set_view_filter(nxt)


def get_source_meta_map() -> dict[str, dict]:
    out: dict[str, dict] = {
        "local": {
            "id": "local",
            "key": "local",
            "kind": "local",
            "name": t("cc_calendar.local_label"),
            "color": LOCAL_CAL_COLOR,
            "primary": False,
            "enabled": is_local_enabled(),
            "access_role": "owner",
            "writable": is_local_enabled(),
        }
    }
    out.update(get_gcal_source_meta())
    return out


def get_writable_targets() -> list[dict]:
    targets: list[dict] = []
    if is_gcal_enabled():
        g_meta = [m for m in get_gcal_source_meta().values() if m["enabled"] and m["writable"]]
        g_meta.sort(key=lambda m: (not m["primary"], m["name"].lower()))
        targets.extend(g_meta)
    if is_local_enabled():
        targets.append(
            {
                "id": "local",
                "key": "local",
                "kind": "local",
                "name": t("cc_calendar.local_label"),
                "color": LOCAL_CAL_COLOR,
                "primary": False,
                "enabled": True,
                "access_role": "owner",
                "writable": True,
            }
        )
    return targets


def get_active_write_target() -> dict | None:
    targets = get_writable_targets()
    if not targets:
        return None
    if len(targets) == 1:
        return targets[0]
    saved = str(STATE.get("calendar", "write_target_key", "") or "").strip()
    for tgt in targets:
        if tgt["key"] == saved:
            return tgt
    return targets[0]


def set_active_write_target(key: str) -> bool:
    for tgt in get_writable_targets():
        if tgt["key"] == key:
            STATE.set("calendar", "write_target_key", key)
            return True
    return False


def cycle_active_write_target() -> dict | None:
    targets = get_writable_targets()
    if not targets:
        return None
    cur = get_active_write_target()
    if len(targets) == 1:
        return targets[0]
    keys = [tgt["key"] for tgt in targets]
    idx = (keys.index(cur["key"]) + 1) % len(targets) if (cur and cur["key"] in keys) else 0
    nxt = targets[idx]
    STATE.set("calendar", "write_target_key", nxt["key"])
    return nxt


def is_event_editable(ev: dict) -> bool:
    src = str(ev.get("source") or "local")
    if src == "local":
        return True
    if src.startswith("gcal:"):
        m = get_gcal_source_meta().get(src)
        return bool(m and m["writable"])
    return False


def get_reminder_minutes() -> int:
    try:
        return max(0, min(1440, int(STATE.get("calendar", "reminder_minutes", 15))))
    except Exception:
        return 15


def set_reminder_minutes(mins: int) -> int:
    clamped = max(0, min(1440, int(mins)))
    STATE.set("calendar", "reminder_minutes", clamped)
    return clamped


def _resolve_notify_script() -> str:
    cand = find_bin("nc-notify")
    return cand if (cand and os.path.isfile(cand)) else ""


def dispatch_nc_notification(title: str, body: str) -> None:
    script = _resolve_notify_script()
    if script:
        probe.spawn_bg(["bash", script, "--title", str(title), "--body", str(body)])
        return
    notif_hist = _notif_hist_file()
    legacy_hist = os.path.join(os.path.dirname(get_cache_dir()), "nc_notifications.json")
    read_hist = notif_hist if os.path.exists(notif_hist) else legacy_hist
    try:
        notifs = []
        if os.path.exists(read_hist):
            with open(read_hist, "r", encoding="utf-8") as f:
                loaded = json.load(f)
                if isinstance(loaded, list):
                    notifs = loaded
        notifs.insert(0, {
            "id": int(time.time() * 1000),
            "title": str(title),
            "body": str(body),
            "deleted": False,
        })
        os.makedirs(os.path.dirname(notif_hist), exist_ok=True)
        with open(notif_hist, "w", encoding="utf-8") as f:
            json.dump(notifs[:50], f)
    except Exception as e:
        log.error(f"Fallback notification write error: {e}")


def check_and_trigger_reminders() -> None:
    if not is_calendar_initialized():
        return
    lead_mins = get_reminder_minutes()
    if lead_mins <= 0:
        return

    now_ts = time.time()
    os.makedirs(get_cache_dir(), exist_ok=True)
    rem_state = {"last_check": 0.0, "date": "", "notified": []}
    rem_file = _reminder_state_file()
    if os.path.exists(rem_file):
        try:
            with open(rem_file, "r", encoding="utf-8") as f:
                loaded = json.load(f)
                if isinstance(loaded, dict):
                    rem_state.update(loaded)
        except Exception:
            pass

    if now_ts - float(rem_state.get("last_check", 0.0)) < 20.0:
        return

    now_dt = datetime.datetime.now()
    today_iso = now_dt.date().isoformat()
    if rem_state.get("date") != today_iso:
        rem_state["date"] = today_iso
        rem_state["notified"] = []

    notified_set = set(rem_state.get("notified", []))
    events, _ = fetch_calendar_events(now_dt.year, now_dt.month, force_sync=False, respect_filter=False)
    today_events = [e for e in events if e.get("date") == today_iso and e.get("start_time")]

    for ev in today_events:
        st = str(ev.get("start_time", "")).strip()
        m = re.match(r"^(\d{1,2}):(\d{2})$", st)
        if not m:
            continue
        ev_key = f"{today_iso}|{st}|{ev.get('title', '')}"
        if ev_key in notified_set:
            continue
        ev_dt = now_dt.replace(hour=int(m.group(1)), minute=int(m.group(2)), second=0, microsecond=0)
        diff_sec = (ev_dt - now_dt).total_seconds()
        if 0.0 <= diff_sec <= (lead_mins * 60.0):
            mins_left = max(1, int(round(diff_sec / 60.0)))
            hdr = t("cc_calendar.calendar", p0=st)
            body = t("cc_calendar.in_min", p0=ev['title'], p1=mins_left)
            if ev.get("location"):
                body += f" @ {ev['location']}"
            dispatch_nc_notification(hdr, body)
            notified_set.add(ev_key)

    rem_state["last_check"] = now_ts
    rem_state["notified"] = list(notified_set)
    try:
        with open(rem_file, "w", encoding="utf-8") as f:
            json.dump(rem_state, f)
    except Exception:
        pass


def get_db_stats() -> dict:
    db_p = _db_path()
    stats = {"total": 0, "local": 0, "google": 0, "pending": 0, "size_kb": 0.0, "path": db_p}
    if not os.path.exists(db_p):
        if is_calendar_initialized():
            init_db()
        return stats
    try:
        stats["size_kb"] = os.path.getsize(db_p) / 1024.0
        with sqlite3.connect(db_p, timeout=5.0) as conn:
            stats["local"] = int(conn.execute("SELECT COUNT(*) FROM events WHERE source = 'local'").fetchone()[0] or 0)
            stats["google"] = int(conn.execute("SELECT COUNT(*) FROM events WHERE source LIKE 'gcal:%'").fetchone()[0] or 0)
            stats["total"] = stats["local"] + stats["google"]
        stats["pending"] = get_pending_ops_count(db_p)
    except Exception:
        pass
    return stats


def _hhmm_to_mins(s: str) -> int | None:
    m = re.match(r"^(\d{1,2}):(\d{2})", str(s or "").strip())
    if not m:
        return None
    hh, mm = int(m.group(1)), int(m.group(2))
    return hh * 60 + mm if 0 <= hh <= 23 and 0 <= mm <= 59 else None


def get_calendar_horizon_telemetry(days: int = 7) -> dict:
    now_dt = datetime.datetime.now()
    today = now_dt.date()
    today_iso = today.isoformat()
    now_hm = now_dt.strftime("%H:%M")
    end_30_iso = (today + datetime.timedelta(days=30)).isoformat()

    events = _query_db_range(today_iso, end_30_iso, respect_filter=True)
    by_date: dict[str, list[dict]] = {}
    for ev in events:
        by_date.setdefault(ev["date"], []).append(ev)

    horizon_days = []
    for off in range(days):
        cur_iso = (today + datetime.timedelta(days=off)).isoformat()
        d_evs = by_date.get(cur_iso, [])
        booked = 0
        seg_map: dict[str, int] = {}
        for ev in d_evs:
            st_m = _hhmm_to_mins(ev.get("start_time", ""))
            if st_m is None:
                dur = 60
            else:
                et_m = _hhmm_to_mins(ev.get("end_time", ""))
                dur = (et_m - st_m) if (et_m is not None and et_m > st_m) else 60
            booked += dur
            col = str(ev.get("color") or LOCAL_CAL_COLOR)
            seg_map[col] = seg_map.get(col, 0) + dur
        load_pct = min(100, int(round((booked / 480.0) * 100.0))) if booked > 0 else 0
        horizon_days.append({
            "date_iso": cur_iso,
            "is_today": (off == 0),
            "count": len(d_evs),
            "booked_mins": booked,
            "load_pct": load_pct,
            "segments": list(seg_map.items()),
        })

    m_last = calendar.monthrange(today.year, today.month)[1]
    m_events = _query_db_range(
        f"{today.year:04d}-{today.month:02d}-01",
        f"{today.year:04d}-{today.month:02d}-{m_last:02d}",
        respect_filter=True,
    )
    month_dots: dict[int, list[str]] = {}
    for ev in m_events:
        try:
            d_num = int(str(ev["date"]).split("-")[2])
        except Exception:
            continue
        col = str(ev.get("color") or LOCAL_CAL_COLOR)
        cols = month_dots.setdefault(d_num, [])
        if col not in cols and len(cols) < 3:
            cols.append(col)

    upcoming = [
        ev for ev in events
        if ev["date"] > today_iso or not ev.get("start_time") or (ev.get("end_time") or ev["start_time"]) >= now_hm
    ]
    if not upcoming and events:
        upcoming = list(events)

    return {
        "today_count": len(by_date.get(today_iso, [])),
        "week_count": sum(h["count"] for h in horizon_days),
        "month_count": len(events),
        "next_event": upcoming[0] if upcoming else None,
        "horizon_days": horizon_days,
        "upcoming_list": upcoming[:7],
        "month_dots": month_dots,
    }


def parse_time_input(raw_time: str) -> tuple[str, str]:
    s = str(raw_time or "").strip()
    if not s:
        return "", ""
    m_range = re.match(r"^(\d{1,2}:\d{2})\s*[-–]\s*(\d{1,2}:\d{2})$", s)
    if m_range:
        t1, t2 = m_range.group(1), m_range.group(2)
        return f"{int(t1.split(':')[0]):02d}:{t1.split(':')[1]}", f"{int(t2.split(':')[0]):02d}:{t2.split(':')[1]}"
    m_single = re.match(r"^(\d{1,2}):(\d{2})$", s)
    if m_single:
        return f"{int(m_single.group(1)):02d}:{m_single.group(2)}", ""
    return s[:11], ""


def add_local_event(
    date_iso: str,
    title: str,
    start_time: str = "",
    end_time: str = "",
    description: str = "",
    location: str = "",
    source: str = "local",
    uid: str = None,
) -> int:
    init_db()
    ev_uid = uid or f"nc-{uuid.uuid4().hex}@nc-ui"
    now = time.time()
    try:
        with sqlite3.connect(_db_path(), timeout=5.0) as conn:
            cur = conn.cursor()
            cur.execute(
                """
                INSERT INTO events (uid, date_iso, start_time, end_time, title, location, description, source, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(uid) DO UPDATE SET
                    date_iso=excluded.date_iso,
                    start_time=excluded.start_time,
                    end_time=excluded.end_time,
                    title=excluded.title,
                    location=excluded.location,
                    description=excluded.description,
                    source=excluded.source,
                    updated_at=excluded.updated_at
                """,
                (
                    ev_uid,
                    str(date_iso).strip(),
                    str(start_time or "").strip(),
                    str(end_time or "").strip(),
                    str(title).strip(),
                    str(location or "").strip(),
                    str(description or "").strip(),
                    str(source or "local").strip(),
                    now,
                ),
            )
            conn.commit()
            return int(cur.lastrowid or 0)
    except Exception as e:
        log.error(f"add_local_event error: {e}")
        return 0


def _trigger_gcal_flush_async(on_synced=None) -> None:
    def _done(_res):
        if on_synced:
            on_synced()
        return False

    probe.run_async(lambda: flush_pending_ops_blocking(_db_path(), init_db), on_done=_done)


def save_event(
    date_iso: str,
    title: str,
    start_time: str = "",
    end_time: str = "",
    description: str = "",
    location: str = "",
    target_key: str = "",
    on_synced=None,
) -> tuple[bool, str, int]:
    tgt = None
    if target_key:
        tgt = next((x for x in get_writable_targets() if x["key"] == target_key), None)
    if tgt is None:
        tgt = get_active_write_target()
    if tgt is None:
        return False, t("cc_calendar.no_writable_target"), 0
    if tgt["kind"] == "google":
        ok, err, row_id = queue_gcal_create(
            _db_path(),
            init_db,
            tgt["id"],
            date_iso=date_iso,
            title=title,
            start_time=start_time,
            end_time=end_time,
            description=description,
            location=location,
        )
        if ok:
            _trigger_gcal_flush_async(on_synced=on_synced)
        return ok, err, row_id
    row_id = add_local_event(
        date_iso=date_iso,
        title=title,
        start_time=start_time,
        end_time=end_time,
        description=description,
        location=location,
        source="local",
    )
    return (row_id > 0), "", row_id


def _lookup_event_row(event_id) -> dict | None:
    db_p = _db_path()
    if not os.path.exists(db_p):
        return None
    s_id = str(event_id)
    try:
        with sqlite3.connect(db_p, timeout=5.0) as conn:
            conn.row_factory = sqlite3.Row
            row = (
                conn.execute("SELECT * FROM events WHERE id = ?", (int(s_id),)).fetchone()
                if s_id.isdigit()
                else conn.execute("SELECT * FROM events WHERE uid = ?", (s_id,)).fetchone()
            )
            return dict(row) if row else None
    except Exception:
        return None


def update_event_by_id(
    event_id,
    date_iso: str,
    title: str,
    start_time: str = "",
    end_time: str = "",
    description: str = "",
    location: str = "",
    on_synced=None,
) -> tuple[bool, str]:
    init_db()
    row = _lookup_event_row(event_id)
    if not row:
        return False, t("cc_calendar.ev_not_found")
    src = str(row.get("source") or "local")
    if src.startswith("gcal:"):
        ok, err = queue_gcal_update(
            _db_path(),
            init_db,
            uid=str(row["uid"]),
            source=src,
            date_iso=date_iso,
            title=title,
            start_time=start_time,
            end_time=end_time,
            description=description,
            location=location,
        )
        if ok:
            _trigger_gcal_flush_async(on_synced=on_synced)
        return ok, err
    if src != "local":
        return False, t("cc_calendar.gcal_not_writable")
    try:
        with sqlite3.connect(_db_path(), timeout=5.0) as conn:
            conn.execute(
                """
                UPDATE events
                SET date_iso = ?, start_time = ?, end_time = ?, title = ?, location = ?, description = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    str(date_iso).strip(),
                    str(start_time or "").strip(),
                    str(end_time or "").strip(),
                    str(title).strip(),
                    str(location or "").strip(),
                    str(description or "").strip(),
                    time.time(),
                    int(row["id"]),
                ),
            )
            conn.commit()
        return True, ""
    except Exception as e:
        log.error(f"update_event_by_id error: {e}")
        return False, str(e)[:80]


def delete_event_by_id(event_id, on_synced=None) -> tuple[bool, str]:
    init_db()
    row = _lookup_event_row(event_id)
    if not row:
        return False, t("cc_calendar.ev_not_found")
    src = str(row.get("source") or "local")
    if src.startswith("gcal:"):
        ok, err = queue_gcal_delete(_db_path(), uid=str(row["uid"]), source=src)
        if ok:
            _trigger_gcal_flush_async(on_synced=on_synced)
        return ok, err
    try:
        with sqlite3.connect(_db_path(), timeout=5.0) as conn:
            conn.execute("DELETE FROM events WHERE id = ?", (int(row["id"]),))
            conn.commit()
        return True, ""
    except Exception as e:
        log.error(f"delete_event_by_id error: {e}")
        return False, str(e)[:80]


def clear_local_events() -> None:
    init_db()
    try:
        with sqlite3.connect(_db_path(), timeout=5.0) as conn:
            conn.execute("DELETE FROM events WHERE source = 'local'")
            conn.commit()
    except Exception:
        pass


def _allowed_sources(respect_filter: bool = True) -> list[str]:
    flt = get_view_filter() if respect_filter else "all"
    allowed: list[str] = []
    if is_local_enabled() and flt in ("all", "local"):
        allowed.append("local")
    if is_gcal_enabled() and flt in ("all", "google"):
        for m in get_gcal_source_meta().values():
            if m["enabled"]:
                allowed.append(m["key"])
    return allowed


def _query_db_range(start_iso: str, end_iso: str, respect_filter: bool = True) -> list[dict]:
    db_p = _db_path()
    if not is_calendar_initialized() or not os.path.exists(db_p):
        return []
    allowed = _allowed_sources(respect_filter=respect_filter)
    if not allowed:
        return []
    meta_map = get_source_meta_map()
    pending_bases = get_pending_base_uids(db_p) if any(s.startswith("gcal:") for s in allowed) else set()
    placeholders = ",".join("?" for _ in allowed)
    out = []
    try:
        with sqlite3.connect(db_p, timeout=5.0) as conn:
            conn.row_factory = sqlite3.Row
            sql = (
                f"SELECT * FROM events WHERE date_iso >= ? AND date_iso <= ? AND source IN ({placeholders}) "
                "ORDER BY date_iso ASC, CASE WHEN start_time = '' THEN 0 ELSE 1 END ASC, start_time ASC, id ASC"
            )
            rows = conn.execute(sql, [start_iso, end_iso, *allowed]).fetchall()
            for r in rows:
                src = r["source"] or "local"
                m = meta_map.get(src) or {}
                uid = r["uid"] or ""
                is_g = src.startswith("gcal:")
                out.append(
                    {
                        "id": r["id"],
                        "uid": uid,
                        "date": r["date_iso"],
                        "start_time": r["start_time"] or "",
                        "end_time": r["end_time"] or "",
                        "title": r["title"] or "",
                        "location": r["location"] or "",
                        "description": r["description"] or "",
                        "source": src,
                        "source_kind": "google" if is_g else "local",
                        "source_name": m.get("name") or (t("cc_calendar.local_label") if not is_g else "Google"),
                        "color": m.get("color") or LOCAL_CAL_COLOR,
                        "editable": (src == "local") or bool(m.get("writable", False)),
                        "pending": bool(is_g and (_base_uid(uid) in pending_bases)),
                    }
                )
    except Exception as e:
        log.error(f"_query_db_range error: {e}")
    return out


# ── Pure-Python RFC 5545 Parser (Local .ics File Import/Export) ──

_WIN_TZ_MAP = {
    "UTC": "UTC",
    "W. Europe Standard Time": "Europe/Berlin",
    "Romance Standard Time": "Europe/Paris",
    "Central European Standard Time": "Europe/Warsaw",
    "GMT Standard Time": "Europe/London",
    "Eastern Standard Time": "America/New_York",
    "Central Standard Time": "America/Chicago",
    "Mountain Standard Time": "America/Denver",
    "Pacific Standard Time": "America/Los_Angeles",
}
_ICS_WD = {"MO": 0, "TU": 1, "WE": 2, "TH": 3, "FR": 4, "SA": 5, "SU": 6}


def _local_zoneinfo():
    tz_name = ""
    if os.path.islink("/etc/localtime"):
        target = os.path.realpath("/etc/localtime")
        if "/zoneinfo/" in target:
            tz_name = target.split("/zoneinfo/", 1)[1]
    if tz_name:
        try:
            return zoneinfo.ZoneInfo(tz_name)
        except Exception:
            pass
    return datetime.datetime.now().astimezone().tzinfo or datetime.timezone.utc


def _resolve_zoneinfo(tzid: str, fallback_tz):
    clean = _WIN_TZ_MAP.get(tzid.strip().strip('"'), tzid.strip().strip('"'))
    try:
        return zoneinfo.ZoneInfo(clean)
    except Exception:
        return fallback_tz


def _parse_ics_prop_dt(prop_part: str, raw_val: str, local_tz):
    val = str(raw_val or "").strip()
    m = re.match(r"^(\d{4})(\d{2})(\d{2})(?:T(\d{2})(\d{2})(\d{2})?(Z)?)?", val)
    if not m:
        return None
    d_orig = datetime.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    p_upper = prop_part.upper()
    is_date = ("VALUE=DATE" in p_upper and "VALUE=DATE-TIME" not in p_upper) or (m.group(4) is None)
    if is_date:
        return d_orig, None, None, True
    hh, mm, ss = int(m.group(4)), int(m.group(5)), int(m.group(6) or 0)
    if m.group(7) == "Z":
        src_tz = datetime.timezone.utc
    else:
        m_tz = re.search(r"TZID=([^;:]+)", prop_part, re.I)
        src_tz = _resolve_zoneinfo(m_tz.group(1), local_tz) if m_tz else local_tz
    return d_orig, datetime.time(hh, mm, ss), src_tz, False


def _parse_ics_duration(raw_dur: str) -> datetime.timedelta:
    s = str(raw_dur or "").strip().upper()
    m = re.match(r"^[+-]?P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?$", s)
    if not m:
        return datetime.timedelta(0)
    return datetime.timedelta(
        weeks=int(m.group(1) or 0),
        days=int(m.group(2) or 0),
        hours=int(m.group(3) or 0),
        minutes=int(m.group(4) or 0),
        seconds=int(m.group(5) or 0),
    )


def _expand_rrule_dates(
    rrule_str: str,
    start_d: datetime.date,
    win_start: datetime.date,
    win_end: datetime.date,
    local_tz,
) -> list[datetime.date]:
    parts = {}
    for kv in rrule_str.split(";"):
        if "=" in kv:
            k, v = kv.split("=", 1)
            parts[k.strip().upper()] = v.strip().upper()
    freq = parts.get("FREQ", "")
    if freq not in ("DAILY", "WEEKLY", "MONTHLY", "YEARLY"):
        return [start_d] if win_start <= start_d <= win_end else []

    interval = max(1, int(parts.get("INTERVAL", "1") or 1))
    count_lim = int(parts["COUNT"]) if parts.get("COUNT", "").isdigit() else None
    until_d = win_end
    if "UNTIL" in parts:
        p_u = _parse_ics_prop_dt("", parts["UNTIL"], local_tz)
        if p_u:
            if p_u[1] is not None and p_u[2] is not None:
                until_d = datetime.datetime.combine(p_u[0], p_u[1], tzinfo=p_u[2]).astimezone(local_tz).date()
            else:
                until_d = p_u[0]
    eff_end = min(win_end, until_d)
    if start_d > eff_end:
        return []

    byday = []
    for tok in parts.get("BYDAY", "").split(","):
        tok = tok.strip()
        m_bd = re.match(r"^([+-]?\d+)?([A-Z]{2})$", tok)
        if m_bd and m_bd.group(2) in _ICS_WD:
            byday.append((int(m_bd.group(1)) if m_bd.group(1) else None, _ICS_WD[m_bd.group(2)]))
    bymonthday = [int(x) for x in parts.get("BYMONTHDAY", "").split(",") if re.match(r"^[+-]?\d+$", x.strip())]
    bymonth = [int(x) for x in parts.get("BYMONTH", "").split(",") if x.strip().isdigit() and 1 <= int(x.strip()) <= 12]

    hits = []
    max_total = min(count_lim or 500, 500)

    def _push(cand: datetime.date) -> bool:
        if cand < start_d:
            return True
        if cand > eff_end:
            return False
        hits.append(cand)
        return len(hits) < max_total

    def _month_candidates(y: int, mo: int) -> list[datetime.date]:
        n_days = calendar.monthrange(y, mo)[1]
        cands = []
        if byday:
            for ord_v, wd in byday:
                wds = [datetime.date(y, mo, day) for day in range(1, n_days + 1) if datetime.date(y, mo, day).weekday() == wd]
                if ord_v is None:
                    cands.extend(wds)
                elif ord_v > 0 and ord_v <= len(wds):
                    cands.append(wds[ord_v - 1])
                elif ord_v < 0 and abs(ord_v) <= len(wds):
                    cands.append(wds[ord_v])
        else:
            for md in (bymonthday or [start_d.day]):
                day = md if md > 0 else (n_days + 1 + md)
                if 1 <= day <= n_days:
                    cands.append(datetime.date(y, mo, day))
        return sorted(set(cands))

    if freq == "DAILY":
        k0 = ((win_start - start_d).days // interval) if (count_lim is None and start_d < win_start) else 0
        cur = start_d + datetime.timedelta(days=max(0, k0) * interval)
        for _ in range(10000):
            if cur > eff_end or len(hits) >= max_total:
                break
            ok_m = (not bymonth or cur.month in bymonth)
            ok_d = (not bymonthday or cur.day in bymonthday)
            ok_w = (not byday or any(cur.weekday() == wd for _, wd in byday))
            if ok_m and ok_d and ok_w and not _push(cur):
                break
            cur += datetime.timedelta(days=interval)
    elif freq == "WEEKLY":
        wds = sorted({wd for _, wd in byday}) if byday else [start_d.weekday()]
        w_mon = start_d - datetime.timedelta(days=start_d.weekday())
        w_cutoff = win_start - datetime.timedelta(days=7)
        k0 = ((w_cutoff - w_mon).days // (interval * 7)) if (count_lim is None and w_mon < w_cutoff) else 0
        for step in range(max(0, k0), max(0, k0) + 4000):
            base = w_mon + datetime.timedelta(days=step * interval * 7)
            if base > eff_end or len(hits) >= max_total:
                break
            for wd in wds:
                if not _push(base + datetime.timedelta(days=wd)):
                    break
            else:
                continue
            break
    elif freq == "MONTHLY":
        m_idx = start_d.year * 12 + (start_d.month - 1)
        w_idx = win_start.year * 12 + (win_start.month - 1)
        k0 = ((w_idx - m_idx) // interval) if (count_lim is None and m_idx < w_idx) else 0
        for step in range(max(0, k0), max(0, k0) + 1200):
            cur_m = m_idx + step * interval
            y, mo = cur_m // 12, (cur_m % 12) + 1
            if datetime.date(y, mo, 1) > eff_end or len(hits) >= max_total:
                break
            if bymonth and mo not in bymonth:
                continue
            for cand in _month_candidates(y, mo):
                if not _push(cand):
                    break
            else:
                continue
            break
    elif freq == "YEARLY":
        k0 = ((win_start.year - start_d.year) // interval) if (count_lim is None and start_d.year < win_start.year) else 0
        for step in range(max(0, k0), max(0, k0) + 250):
            y = start_d.year + step * interval
            if datetime.date(y, 1, 1) > eff_end or len(hits) >= max_total:
                break
            stopped = False
            for mo in sorted(set(bymonth or [start_d.month])):
                for cand in _month_candidates(y, mo):
                    if not _push(cand):
                        stopped = True
                        break
                if stopped:
                    break
            if stopped:
                break

    return [d for d in hits if win_start <= d <= win_end]


def _emit_ics_span(
    out: list[dict],
    source_tag: str,
    raw_uid: str,
    title: str,
    loc: str,
    desc: str,
    start_d: datetime.date,
    start_t,
    src_tz,
    is_all_day: bool,
    span_days: int,
    dur: datetime.timedelta,
    local_tz,
    win_start: datetime.date,
    win_end: datetime.date,
) -> None:
    if is_all_day:
        for off in range(max(1, min(60, span_days))):
            d = start_d + datetime.timedelta(days=off)
            if win_start <= d <= win_end:
                d_iso = d.isoformat()
                row_uid = hashlib.sha1(f"{source_tag}|{raw_uid}|{d_iso}|all".encode("utf-8")).hexdigest()[:28]
                out.append({
                    "uid": row_uid,
                    "date": d_iso,
                    "start_time": "",
                    "end_time": "",
                    "title": title,
                    "location": loc,
                    "description": desc,
                    "source": source_tag,
                })
        return

    dt_start = datetime.datetime.combine(start_d, start_t, tzinfo=src_tz).astimezone(local_tz)
    dt_end = dt_start + max(datetime.timedelta(0), dur)
    d_s, d_e = dt_start.date(), dt_end.date()
    total_days = max(0, min(60, (d_e - d_s).days))
    for off in range(total_days + 1):
        cur_d = d_s + datetime.timedelta(days=off)
        st = dt_start.strftime("%H:%M") if off == 0 else "00:00"
        if off == total_days:
            et = dt_end.strftime("%H:%M") if total_days == 0 or dt_end.time() > datetime.time(0, 0) else ""
            if off > 0 and not et:
                continue
        else:
            et = "23:59"
        if win_start <= cur_d <= win_end:
            d_iso = cur_d.isoformat()
            row_uid = hashlib.sha1(f"{source_tag}|{raw_uid}|{d_iso}|{st}".encode("utf-8")).hexdigest()[:28]
            out.append({
                "uid": row_uid,
                "date": d_iso,
                "start_time": st,
                "end_time": et,
                "title": title,
                "location": loc,
                "description": desc,
                "source": source_tag,
            })


def parse_ics_content(
    raw_text: str,
    source_tag: str = "local",
    window_start: datetime.date = None,
    window_end: datetime.date = None,
) -> list[dict]:
    today = datetime.date.today()
    if window_start is None:
        window_start = today - datetime.timedelta(days=3650 if source_tag == "local" else 90)
    if window_end is None:
        window_end = today + datetime.timedelta(days=3650 if source_tag == "local" else 365)

    local_tz = _local_zoneinfo()
    unfolded = []
    for line in str(raw_text or "").splitlines():
        if line.startswith((" ", "\t")) and unfolded:
            unfolded[-1] += line[1:]
        else:
            unfolded.append(line)

    raw_events = []
    in_ev, in_alarm, cur = False, False, {}
    for line in unfolded:
        su = line.strip().upper()
        if su == "BEGIN:VEVENT":
            in_ev, in_alarm, cur = True, False, {"exdates": []}
            continue
        if su == "END:VEVENT":
            if in_ev and cur.get("dtstart"):
                raw_events.append(cur)
            in_ev, in_alarm, cur = False, False, {}
            continue
        if not in_ev:
            continue
        if su == "BEGIN:VALARM":
            in_alarm = True
            continue
        if su == "END:VALARM":
            in_alarm = False
            continue
        if in_alarm or ":" not in line:
            continue

        prop_part, val_part = line.split(":", 1)
        pname = prop_part.split(";", 1)[0].strip().upper()
        if pname == "UID":
            cur["uid"] = val_part.strip()
        elif pname == "SUMMARY":
            cur["title"] = _ics_unescape(val_part).strip()
        elif pname == "DESCRIPTION":
            cur["description"] = _ics_unescape(val_part).strip()
        elif pname == "LOCATION":
            cur["location"] = _ics_unescape(val_part).strip()
        elif pname == "STATUS":
            cur["status"] = val_part.strip().upper()
        elif pname == "RRULE":
            cur["rrule"] = val_part.strip()
        elif pname == "DURATION":
            cur["duration"] = val_part.strip()
        elif pname == "DTSTART":
            parsed = _parse_ics_prop_dt(prop_part, val_part, local_tz)
            if parsed:
                cur["dtstart"] = parsed
        elif pname == "DTEND":
            parsed = _parse_ics_prop_dt(prop_part, val_part, local_tz)
            if parsed:
                cur["dtend"] = parsed
        elif pname == "RECURRENCE-ID":
            parsed = _parse_ics_prop_dt(prop_part, val_part, local_tz)
            if parsed:
                cur["rec_id"] = parsed
        elif pname == "EXDATE":
            for tok in val_part.split(","):
                parsed = _parse_ics_prop_dt(prop_part, tok, local_tz)
                if parsed:
                    cur["exdates"].append(parsed)

    def _occ_key(dt_tuple) -> str:
        d0, t0, tz0, is_ad = dt_tuple
        if is_ad or t0 is None:
            return f"D:{d0.isoformat()}"
        return f"T:{int(datetime.datetime.combine(d0, t0, tzinfo=tz0).timestamp())}"

    overrides_by_uid = {}
    masters = []
    for ev in raw_events:
        if "rec_id" in ev:
            uid_s = ev.get("uid") or ""
            overrides_by_uid.setdefault(uid_s, set()).add(_occ_key(ev["rec_id"]))
            overrides_by_uid[uid_s].add(f"D:{ev['rec_id'][0].isoformat()}")
            if ev.get("status") != "CANCELLED":
                masters.append(ev)
        elif ev.get("status") != "CANCELLED":
            masters.append(ev)

    out = []
    for ev in masters:
        title = ev.get("title") or ""
        if not title:
            continue
        start_d, start_t, src_tz, is_ad = ev["dtstart"]
        raw_uid = ev.get("uid") or f"{start_d.isoformat()}|{title}"
        loc = ev.get("location", "")
        desc = ev.get("description", "")

        span_days, dur = 1, datetime.timedelta(0)
        if "dtend" in ev:
            ed, et, etz, e_ad = ev["dtend"]
            if is_ad:
                span_days = max(1, (ed - start_d).days)
            elif not e_ad and et is not None:
                dt_s = datetime.datetime.combine(start_d, start_t, tzinfo=src_tz)
                dt_e = datetime.datetime.combine(ed, et, tzinfo=etz)
                dur = max(datetime.timedelta(0), dt_e - dt_s)
        elif "duration" in ev:
            td = _parse_ics_duration(ev["duration"])
            if is_ad:
                span_days = max(1, td.days or 1)
            else:
                dur = max(datetime.timedelta(0), td)

        if "rrule" in ev and "rec_id" not in ev:
            ex_keys = set(overrides_by_uid.get(raw_uid, set()))
            for ex in ev.get("exdates", []):
                ex_keys.add(_occ_key(ex))
                if not ex[3] and ex[1] is not None:
                    ex_local = datetime.datetime.combine(ex[0], ex[1], tzinfo=ex[2]).astimezone(local_tz).date()
                    ex_keys.add(f"L:{ex_local.isoformat()}")
            occ_dates = _expand_rrule_dates(ev["rrule"], start_d, window_start, window_end, local_tz)
            for occ_d in occ_dates:
                k_d = f"D:{occ_d.isoformat()}"
                k_t = _occ_key((occ_d, start_t, src_tz, is_ad))
                if k_d in ex_keys or k_t in ex_keys:
                    continue
                if not is_ad and start_t is not None:
                    loc_d = datetime.datetime.combine(occ_d, start_t, tzinfo=src_tz).astimezone(local_tz).date()
                    if f"L:{loc_d.isoformat()}" in ex_keys:
                        continue
                _emit_ics_span(out, source_tag, raw_uid, title, loc, desc, occ_d, start_t, src_tz, is_ad, span_days, dur, local_tz, window_start, window_end)
        else:
            _emit_ics_span(out, source_tag, raw_uid, title, loc, desc, start_d, start_t, src_tz, is_ad, span_days, dur, local_tz, window_start, window_end)

    return out


def fetch_calendar_range(
    start_iso: str,
    end_iso: str,
    force_sync: bool = False,
    on_complete=None,
    respect_filter: bool = True,
) -> tuple[list, bool]:
    g_active = is_gcal_enabled()
    events = _query_db_range(start_iso, end_iso, respect_filter=respect_filter)
    if g_active:
        interval_min = get_sync_interval_min()
        last_sync = get_gcal_last_sync()
        has_pending = get_pending_ops_count(_db_path()) > 0
        eff_interval = min(interval_min * 60, 120) if (has_pending and interval_min > 0) else (interval_min * 60)
        due = force_sync or (eff_interval > 0 and (time.time() - last_sync >= eff_interval))
        if due:
            def _done(changed):
                if on_complete and (changed or force_sync):
                    on_complete()
                return False

            probe.run_async(
                lambda: sync_gcal_calendars_blocking(_db_path(), init_db, force=force_sync, interval_min=interval_min),
                on_done=_done,
            )
    return events, g_active


def fetch_calendar_events(
    year: int,
    month: int,
    force_sync: bool = False,
    on_complete=None,
    respect_filter: bool = True,
) -> tuple[list, bool]:
    last_day = calendar.monthrange(year, month)[1]
    return fetch_calendar_range(
        f"{year:04d}-{month:02d}-01",
        f"{year:04d}-{month:02d}-{last_day:02d}",
        force_sync=force_sync,
        on_complete=on_complete,
        respect_filter=respect_filter,
    )


def export_db_file(dest_path: str) -> tuple[bool, str]:
    init_db()
    target = os.path.expanduser(str(dest_path or "").strip())
    if not target:
        return False, t("cc_calendar.invalid_dest_path")
    try:
        os.makedirs(os.path.dirname(os.path.abspath(target)), exist_ok=True)
        with sqlite3.connect(_db_path(), timeout=5.0) as src_conn:
            with sqlite3.connect(target, timeout=5.0) as dst_conn:
                src_conn.backup(dst_conn)
        return True, t("cc_calendar.db_exported", p0=target)
    except Exception as e:
        return False, t("cc_calendar.db_export_err", p0=e)


def import_db_file(src_path: str) -> tuple[bool, str]:
    init_db()
    source = os.path.expanduser(str(src_path or "").strip())
    if not source or not os.path.exists(source):
        return False, t("cc_calendar.file_not_found", p0=source)
    try:
        count = 0
        with sqlite3.connect(source, timeout=5.0) as src_conn:
            src_conn.row_factory = sqlite3.Row
            cur = src_conn.cursor()
            cur.execute("SELECT * FROM events")
            rows = cur.fetchall()
        for r in rows:
            keys = r.keys()
            raw_src = str(r["source"] if "source" in keys else "local")
            if raw_src.startswith("gcal:"):
                continue
            add_local_event(
                date_iso=r["date_iso"],
                title=r["title"],
                start_time=r["start_time"] if "start_time" in keys else "",
                end_time=r["end_time"] if "end_time" in keys else "",
                description=r["description"] if "description" in keys else "",
                location=r["location"] if "location" in keys else "",
                source="local",
                uid=r["uid"] if ("uid" in keys and r["uid"]) else None,
            )
            count += 1
        set_local_enabled(True)
        return True, t("cc_calendar.ev_imported", p0=count, p1=os.path.basename(source))
    except Exception as e:
        return False, t("cc_calendar.db_import_err", p0=e)


def _ics_escape(text: str) -> str:
    return (
        str(text or "")
        .replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\r\n", "\\n")
        .replace("\n", "\\n")
    )


def _ics_unescape(text: str) -> str:
    return (
        str(text or "")
        .replace("\\n", "\n")
        .replace("\\N", "\n")
        .replace("\\,", ",")
        .replace("\\;", ";")
        .replace("\\\\", "\\")
    )


def export_ics_file(dest_path: str) -> tuple[bool, str]:
    init_db()
    target = os.path.expanduser(str(dest_path or "").strip())
    if not target:
        return False, t("cc_calendar.invalid_dest_path")
    try:
        os.makedirs(os.path.dirname(os.path.abspath(target)), exist_ok=True)
        with sqlite3.connect(_db_path(), timeout=5.0) as conn:
            conn.row_factory = sqlite3.Row
            cur = conn.cursor()
            cur.execute("SELECT * FROM events ORDER BY date_iso ASC, start_time ASC")
            rows = cur.fetchall()

        now_utc = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        lines = [
            "BEGIN:VCALENDAR",
            "VERSION:2.0",
            "PRODID:-//NC-UI//Niri Wayland Calendar//EN",
            "CALSCALE:GREGORIAN",
        ]
        for r in rows:
            uid = r["uid"] or f"nc-{r['id']}@nc-ui"
            d_clean = str(r["date_iso"]).replace("-", "")
            st = str(r["start_time"] or "").strip()
            et = str(r["end_time"] or "").strip()
            lines.append("BEGIN:VEVENT")
            lines.append(f"UID:{uid}")
            lines.append(f"DTSTAMP:{now_utc}")
            if st and re.match(r"^\d{2}:\d{2}$", st):
                st_clean = st.replace(":", "") + "00"
                lines.append(f"DTSTART:{d_clean}T{st_clean}")
                if et and re.match(r"^\d{2}:\d{2}$", et):
                    et_clean = et.replace(":", "") + "00"
                    lines.append(f"DTEND:{d_clean}T{et_clean}")
            else:
                lines.append(f"DTSTART;VALUE=DATE:{d_clean}")
            lines.append(f"SUMMARY:{_ics_escape(r['title'])}")
            if r["location"]:
                lines.append(f"LOCATION:{_ics_escape(r['location'])}")
            if r["description"]:
                lines.append(f"DESCRIPTION:{_ics_escape(r['description'])}")
            lines.append("END:VEVENT")
        lines.append("END:VCALENDAR")

        with open(target, "w", encoding="utf-8", newline="\r\n") as f:
            f.write("\r\n".join(lines) + "\r\n")
        return True, t("cc_calendar.ics_exported", p0=len(rows), p1=target)
    except Exception as e:
        return False, t("cc_calendar.ics_export_err", p0=e)


def import_ics_file(src_path: str) -> tuple[bool, str]:
    init_db()
    source = os.path.expanduser(str(src_path or "").strip())
    if not source or not os.path.exists(source):
        return False, t("cc_calendar.file_not_found", p0=source)
    try:
        with open(source, "r", encoding="utf-8", errors="replace") as f:
            raw_text = f.read()
        parsed = parse_ics_content(raw_text, source_tag="local")
        now = time.time()
        with sqlite3.connect(_db_path(), timeout=5.0) as conn:
            conn.executemany(
                """
                INSERT INTO events (uid, date_iso, start_time, end_time, title, location, description, source, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'local', ?)
                ON CONFLICT(uid) DO UPDATE SET
                    date_iso=excluded.date_iso,
                    start_time=excluded.start_time,
                    end_time=excluded.end_time,
                    title=excluded.title,
                    location=excluded.location,
                    description=excluded.description,
                    source='local',
                    updated_at=excluded.updated_at
                """,
                [
                    (
                        ev["uid"], ev["date"], ev["start_time"], ev["end_time"],
                        ev["title"], ev["location"], ev["description"], now,
                    )
                    for ev in parsed
                ],
            )
            conn.commit()
        set_local_enabled(True)
        return True, t("cc_calendar.ev_imported", p0=len(parsed), p1=os.path.basename(source))
    except Exception as e:
        return False, t("cc_calendar.ics_import_err", p0=e)


def _set_cal_fb(ok: bool, msg: str) -> None:
    set_feedback("calendar", ok, msg)


def _refresh_panel(cc_panel) -> bool:
    if cc_panel and cc_panel.shell:
        cc_panel.shell.refresh_view()
    return False


def handle_cc_calendar_link(cc_panel, uri: str) -> bool:
    if not isinstance(uri, str) or not uri.startswith("cc_cal:"):
        return False
    act = uri[len("cc_cal:"):]

    if act == "add_event":
        if not cc_panel:
            return False
        tgt = get_active_write_target()
        if not tgt:
            _set_cal_fb(False, t("cc_calendar.no_writable_target"))
            _refresh_panel(cc_panel)
            return True
        today_iso = datetime.date.today().isoformat()
        STATE.set("calendar", "_cc_pending_ev", {"date": today_iso, "target_key": tgt["key"], "target_name": tgt["name"]})
        tgt_tag = f" · {tgt['name'][:18]}" if len(get_writable_targets()) > 1 else ""
        cc_panel.request_prompt(
            "cc_cal_add_date",
            t("cc_calendar.add_date_placeholder"),
            today_iso,
            title=f"+ {t('cc_calendar.new_event_title')}{tgt_tag}",
            required=True,
        )
        return True

    if act == "toggle_local":
        now_en = not is_local_enabled()
        set_local_enabled(now_en)
        _set_cal_fb(True, t("cc_calendar.fb_local_on" if now_en else "cc_calendar.fb_local_off"))
        _refresh_panel(cc_panel)
        return True

    if act == "toggle_gcal_active":
        if not is_gcal_connected():
            return handle_cc_calendar_link(cc_panel, "cc_cal:gcal_connect")
        now_en = not is_gcal_enabled()
        set_gcal_enabled(now_en)
        _set_cal_fb(True, t("cc_calendar.fb_gcal_on" if now_en else "cc_calendar.fb_gcal_off"))
        _refresh_panel(cc_panel)
        return True

    if act.startswith("filter:"):
        flt = act.split(":", 1)[1]
        if flt not in ("all", "google", "local"):
            return False
        set_view_filter(flt)
        _refresh_panel(cc_panel)
        return True

    if act.startswith("target:"):
        key = act.split(":", 1)[1]
        if not set_active_write_target(key):
            return False
        tgt = get_active_write_target()
        _set_cal_fb(True, t("cc_calendar.fb_target_set", p0=tgt["name"] if tgt else key))
        _refresh_panel(cc_panel)
        return True

    if act == "gcal_import_json":
        if not cc_panel:
            return False
        cc_panel.request_prompt(
            "cc_cal_gcal_json",
            t("cc_calendar.gcal_json_placeholder"),
            "~/Downloads/",
            title=t("cc_calendar.gcal_import_title"),
            required=True,
            completion=("path_ext", [".json"]),
        )
        return True

    if act == "gcal_remove_json":
        remove_client_config(_db_path())
        _set_cal_fb(True, t("cc_calendar.gcal_json_removed"))
        _refresh_panel(cc_panel)
        return True

    if act == "gcal_connect":
        def _on_auth_done(ok: bool, msg: str):
            _set_cal_fb(ok, msg)
            _refresh_panel(cc_panel)

        ok, msg = start_gcal_auth(_db_path(), init_db, on_done=_on_auth_done)
        _set_cal_fb(ok, msg)
        _refresh_panel(cc_panel)
        return True

    if act == "gcal_cancel_auth":
        cancel_gcal_auth()
        _set_cal_fb(True, t("cc_calendar.gcal_auth_canceled"))
        _refresh_panel(cc_panel)
        return True

    if act == "gcal_disconnect":
        def _do_disc():
            return disconnect_gcal(_db_path())

        def _done_disc(res):
            ok, msg = res
            _set_cal_fb(ok, msg)
            return _refresh_panel(cc_panel)

        probe.run_async(_do_disc, on_done=_done_disc)
        return True

    if act == "gcal_refresh_list":
        def _do_list():
            return refresh_calendar_list_blocking()

        def _done_list(res):
            ok, err = res
            _set_cal_fb(ok, t("cc_calendar.gcal_list_ok") if ok else t("cc_calendar.gcal_list_err", p0=err))
            return _refresh_panel(cc_panel)

        probe.run_async(_do_list, on_done=_done_list)
        return True

    if act.startswith("gcal_cal_toggle:"):
        ckey = act.split(":", 1)[1]
        if not ckey or not any(c.get("key") == ckey for c in get_gcal_calendars()):
            return False
        now_en = toggle_gcal_calendar(ckey, _db_path())
        _set_cal_fb(True, t("cc_calendar.fb_gcal_cal_toggled"))
        if now_en and is_gcal_enabled():
            probe.run_async(
                lambda: sync_gcal_calendars_blocking(_db_path(), init_db, force=True),
                on_done=lambda _: _refresh_panel(cc_panel),
            )
        _refresh_panel(cc_panel)
        return True

    if act.startswith("gcal_sync_interval:"):
        try:
            mins = int(act.split(":", 1)[1])
        except (ValueError, TypeError):
            return False
        if mins not in (0, 15, 30, 60):
            return False
        set_sync_interval_min(mins)
        _set_cal_fb(True, t("cc_calendar.fb_sync_interval", p0=mins))
        _refresh_panel(cc_panel)
        return True

    if act == "sync_now":
        def _do_sync():
            sync_gcal_calendars_blocking(_db_path(), init_db, force=True)
            err = get_gcal_last_err()
            rem = get_pending_ops_count(_db_path())
            if err:
                _set_cal_fb(False, t("cc_calendar.gcal_sync_err", p0=err))
            elif rem > 0:
                _set_cal_fb(True, t("cc_calendar.gcal_sync_pending", p0=rem))
            else:
                _set_cal_fb(True, t("cc_calendar.gcal_sync_done"))

        probe.run_async(_do_sync, on_done=lambda _: _refresh_panel(cc_panel))
        return True

    if act.startswith("rem_set:"):
        try:
            mins = int(act.split(":", 1)[1])
        except (ValueError, TypeError):
            return False
        if not (0 <= mins <= 1440):
            return False
        set_reminder_minutes(mins)
        _set_cal_fb(True, t("cc_calendar.fb_rem_set", p0=mins))
        _refresh_panel(cc_panel)
        return True

    if act == "rem_inline":
        if not cc_panel or not cc_panel.shell:
            return False
        cur = str(get_reminder_minutes())
        start_inline_input(
            entry_id="cc_cal_rem_inline",
            shell=cc_panel.shell,
            trigger_uri=uri,
            initial_text=cur,
            max_len=5,
            validator=lambda s: s.strip().isdigit() and 0 <= int(s.strip()) <= 10080,
            on_commit=lambda s: (set_reminder_minutes(int(s.strip())), _set_cal_fb(True, t("cc_calendar.fb_rem_set", p0=int(s.strip())))),
        )
        return True

    if act == "rem_test":
        mins = get_reminder_minutes()
        hdr = t("cc_calendar.calendar_reminder")
        body = t("cc_calendar.nc_ui_reminder_test_min_lead_time", p0=mins)
        dispatch_nc_notification(hdr, body)
        _set_cal_fb(True, t("cc_calendar.fb_rem_test"))
        _refresh_panel(cc_panel)
        return True

    if act == "clear_local":
        clear_local_events()
        _set_cal_fb(True, t("cc_calendar.fb_local_cleared"))
        _refresh_panel(cc_panel)
        return True

    if act == "export_ics":
        if not cc_panel:
            return False
        cc_panel.request_prompt(
            "cc_cal_exp_ics",
            t("cc_calendar.destination_ics_path"),
            "~/nc-calendar-export.ics",
            title=t("cc_calendar.export_ics"),
            required=True,
            completion=("path_ext", [".ics"]),
        )
        return True

    if act == "export_db":
        if not cc_panel:
            return False
        cc_panel.request_prompt(
            "cc_cal_exp_db",
            t("cc_calendar.destination_db_path"),
            "~/nc-calendar-backup.db",
            title=t("cc_calendar.export_db"),
            required=True,
            completion=("path_ext", [".db", ".sqlite", ".sqlite3"]),
        )
        return True

    if act == "import_ics":
        if not cc_panel:
            return False
        cc_panel.request_prompt(
            "cc_cal_imp_ics",
            t("cc_calendar.source_ics_file_path"),
            "~/nc-calendar-export.ics",
            title=t("cc_calendar.import_ics"),
            required=True,
            completion=("path_ext", [".ics"]),
        )
        return True

    if act == "import_db":
        if not cc_panel:
            return False
        cc_panel.request_prompt(
            "cc_cal_imp_db",
            t("cc_calendar.source_db_file_path"),
            "~/nc-calendar-backup.db",
            title=t("cc_calendar.import_db"),
            required=True,
            completion=("path_ext", [".db", ".sqlite", ".sqlite3"]),
        )
        return True

    return False


def handle_cc_calendar_prompt(cc_panel, action_id: str, text: str) -> bool:
    if not isinstance(action_id, str) or not action_id.startswith("cc_cal_"):
        return False
    val = str(text or "").strip()
    if action_id == "cc_cal_add_date":
        if not cc_panel:
            return False
        try:
            d_iso = datetime.date.fromisoformat(val).isoformat()
        except ValueError:
            _set_cal_fb(False, t("cc_calendar.invalid_date_fmt"))
            return True
        pev = dict(STATE.get("calendar", "_cc_pending_ev", {}) or {})
        pev["date"] = d_iso
        STATE.set("calendar", "_cc_pending_ev", pev)
        cc_panel.request_prompt(
            "cc_cal_add_title",
            t("calendar.title_2"),
            "",
            title=f"+ {d_iso}",
            required=True,
        )
    elif action_id == "cc_cal_add_title":
        if not cc_panel:
            return False
        pev = dict(STATE.get("calendar", "_cc_pending_ev", {}) or {})
        pev["title"] = val
        STATE.set("calendar", "_cc_pending_ev", pev)
        cc_panel.request_prompt(
            "cc_cal_add_time",
            t("calendar.time_e_g_14_30_or_14_30_15_30_ente"),
            "",
            title=t("calendar.time", p0=pev.get("date", "")),
            required=False,
        )
    elif action_id == "cc_cal_add_time":
        if not cc_panel:
            return False
        st_s, et_s = parse_time_input(val)
        pev = dict(STATE.get("calendar", "_cc_pending_ev", {}) or {})
        pev["start_time"] = st_s
        pev["end_time"] = et_s
        STATE.set("calendar", "_cc_pending_ev", pev)
        cc_panel.request_prompt(
            "cc_cal_add_desc",
            t("calendar.description_optional_enter_to_save"),
            "",
            title=t("calendar.description", p0=pev.get("title", "")[:20]),
            required=False,
        )
    elif action_id == "cc_cal_add_desc":
        pev = dict(STATE.get("calendar", "_cc_pending_ev", {}) or {})
        STATE.set("calendar", "_cc_pending_ev", {})
        if pev.get("title"):
            ok, err, _rid = save_event(
                date_iso=pev.get("date", datetime.date.today().isoformat()),
                title=pev["title"],
                start_time=pev.get("start_time", ""),
                end_time=pev.get("end_time", ""),
                description=val,
                target_key=pev.get("target_key", ""),
                on_synced=lambda: _refresh_panel(cc_panel),
            )
            _set_cal_fb(ok, t("cc_calendar.ev_saved_fb", p0=pev["title"][:28], p1=pev.get("target_name", "")) if ok else (err or t("cc_calendar.ev_not_found")))
    elif action_id == "cc_cal_gcal_json":
        ok, msg = import_client_json(val)
        _set_cal_fb(ok, msg)
    elif action_id == "cc_cal_exp_ics":
        ok, msg = export_ics_file(val)
        _set_cal_fb(ok, msg)
    elif action_id == "cc_cal_exp_db":
        ok, msg = export_db_file(val)
        _set_cal_fb(ok, msg)
    elif action_id == "cc_cal_imp_ics":
        ok, msg = import_ics_file(val)
        _set_cal_fb(ok, msg)
    elif action_id == "cc_cal_imp_db":
        ok, msg = import_db_file(val)
        _set_cal_fb(ok, msg)
    else:
        return False
    return True


