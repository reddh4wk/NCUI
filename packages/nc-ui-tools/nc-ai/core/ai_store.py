#!/usr/bin/env python3
"""Unified SQLite WAL + FTS5 session store & usage ledger for `nc-ai` (stdlib-only)."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from core.ai_config import AI_CHATS_DIR, DATA_DIR

AI_DB_PATH = DATA_DIR / "nc_ai.db"
_STORE_LOCK = threading.RLock()
_MIGRATED_DBS: set[str] = set()
_FTS5_AVAILABLE: bool | None = None


def _open_store_db(db_path: Path | None = None) -> sqlite3.Connection:
    global _FTS5_AVAILABLE
    p = db_path or AI_DB_PATH
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p), timeout=30.0, isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA busy_timeout=30000;")
    conn.execute("PRAGMA foreign_keys=ON;")
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS sessions (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                created_ts INTEGER NOT NULL,
                updated_ts INTEGER NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS messages (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                id TEXT NOT NULL,
                session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
                role TEXT NOT NULL,
                ts INTEGER NOT NULL,
                text TEXT NOT NULL,
                agent_hidden INTEGER NOT NULL DEFAULT 0,
                ui_hidden INTEGER NOT NULL DEFAULT 0,
                payload_json TEXT NOT NULL,
                UNIQUE(session_id, id)
            )
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_messages_session_seq ON messages(session_id, seq)")
        if _FTS5_AVAILABLE is not False:
            try:
                conn.execute(
                    """
                    CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
                        session_id UNINDEXED,
                        msg_id UNINDEXED,
                        role UNINDEXED,
                        text,
                        tokenize='unicode61'
                    )
                    """
                )
                _FTS5_AVAILABLE = True
            except sqlite3.OperationalError:
                _FTS5_AVAILABLE = False
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS usage_ledger (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts REAL NOT NULL,
                session_id TEXT NOT NULL,
                model TEXT NOT NULL,
                in_tokens INTEGER NOT NULL DEFAULT 0,
                out_tokens INTEGER NOT NULL DEFAULT 0,
                thought_tokens INTEGER NOT NULL DEFAULT 0,
                cached_tokens INTEGER NOT NULL DEFAULT 0,
                is_compaction INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_usage_ts ON usage_ledger(ts)")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS model_catalog (
                provider_id TEXT PRIMARY KEY,
                models_json TEXT NOT NULL,
                synced_ts REAL NOT NULL
            )
            """
        )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        conn.close()
        raise
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass
    return conn


def _msg_searchable_text(msg: dict[str, Any]) -> str:
    parts: list[str] = []
    txt = str(msg.get("text") or "").strip()
    if txt:
        parts.append(txt)
    for tr in msg.get("tool_results") or []:
        cmd = str(tr.get("command") or "").strip()
        out = str(tr.get("output") or "").strip()
        if cmd:
            parts.append(cmd)
        if out:
            parts.append(out[:2000])
    return "\n".join(parts)


def import_legacy_jsonl_once(chats_dir: Path | None = None, db_path: Path | None = None) -> int:
    """One-time non-destructive import of legacy `chats/*.jsonl` sessions into SQLite."""
    p_key = str((db_path or AI_DB_PATH).resolve())
    cdir = chats_dir or AI_CHATS_DIR
    with _STORE_LOCK:
        if p_key in _MIGRATED_DBS:
            return 0
        _MIGRATED_DBS.add(p_key)
    if not cdir.is_dir():
        return 0

    imported = 0
    for f in sorted(cdir.glob("*.jsonl")):
        try:
            meta: dict[str, Any] = {
                "id": f.stem,
                "title": f.stem,
                "created_ts": int(f.stat().st_mtime),
                "updated_ts": int(f.stat().st_mtime),
                "ephemeral": False,
                "messages": [],
            }
            for ln in f.read_text(encoding="utf-8", errors="ignore").splitlines():
                if not ln.strip():
                    continue
                obj = json.loads(ln)
                if obj.get("_type") == "meta":
                    meta.update({k: v for k, v in obj.items() if k != "_type"})
                elif obj.get("_type") == "msg":
                    meta["messages"].append({k: v for k, v in obj.items() if k != "_type"})
            # Import only if not already present in SQLite
            if load_session_db(str(meta["id"]), db_path=db_path, auto_import=False) is None:
                save_session_db(meta, db_path=db_path, preserve_ts=True)
                imported += 1
        except Exception:
            continue
    return imported


def save_session_db(sess: dict[str, Any], *, db_path: Path | None = None, preserve_ts: bool = False) -> None:
    if sess.get("ephemeral"):
        return
    sid = str(sess.get("id") or "").strip()
    if not sid:
        return
    now = int(time.time())
    upd_ts = int(sess.get("updated_ts") or now) if preserve_ts else now
    sess["updated_ts"] = upd_ts
    title = str(sess.get("title") or "New Chat")
    created_ts = int(sess.get("created_ts") or upd_ts)
    msgs = list(sess.get("messages") or [])

    with _STORE_LOCK:
        conn = _open_store_db(db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                """
                INSERT INTO sessions(id, title, created_ts, updated_ts)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET title=excluded.title, updated_ts=excluded.updated_ts
                """,
                (sid, title, created_ts, upd_ts),
            )
            conn.execute("DELETE FROM messages WHERE session_id = ?", (sid,))
            if _FTS5_AVAILABLE:
                conn.execute("DELETE FROM messages_fts WHERE session_id = ?", (sid,))
            for idx, m in enumerate(msgs):
                mid = str(m.get("id") or f"m_{idx}")
                role = str(m.get("role") or "user")
                mts = int(m.get("ts") or now)
                ah = 1 if m.get("agent_hidden") else 0
                uh = 1 if m.get("ui_hidden") else 0
                search_txt = _msg_searchable_text(m)
                payload = json.dumps(m, ensure_ascii=False)
                conn.execute(
                    """
                    INSERT INTO messages(id, session_id, role, ts, text, agent_hidden, ui_hidden, payload_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (mid, sid, role, mts, search_txt, ah, uh, payload),
                )
                if _FTS5_AVAILABLE and search_txt and not uh and role != "error":
                    conn.execute(
                        "INSERT INTO messages_fts(session_id, msg_id, role, text) VALUES (?, ?, ?, ?)",
                        (sid, mid, role, search_txt),
                    )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()


def load_session_db(session_id: str, *, db_path: Path | None = None, auto_import: bool = True) -> dict[str, Any] | None:
    if auto_import:
        import_legacy_jsonl_once(db_path=db_path)
    sid = str(session_id or "").strip()
    if not sid:
        return None
    with _STORE_LOCK:
        conn = _open_store_db(db_path)
        try:
            srow = conn.execute(
                "SELECT id, title, created_ts, updated_ts FROM sessions WHERE id = ?",
                (sid,),
            ).fetchone()
            if not srow:
                return None
            mrows = conn.execute(
                "SELECT payload_json FROM messages WHERE session_id = ? ORDER BY seq ASC",
                (sid,),
            ).fetchall()
        finally:
            conn.close()
    messages: list[dict[str, Any]] = []
    for (pj,) in mrows:
        try:
            obj = json.loads(pj)
            if isinstance(obj, dict):
                messages.append(obj)
        except Exception:
            continue
    return {
        "id": str(srow[0]),
        "title": str(srow[1]),
        "created_ts": int(srow[2]),
        "updated_ts": int(srow[3]),
        "ephemeral": False,
        "messages": messages,
    }


def list_sessions_db(limit: int = 30, *, db_path: Path | None = None) -> list[dict[str, Any]]:
    import_legacy_jsonl_once(db_path=db_path)
    with _STORE_LOCK:
        conn = _open_store_db(db_path)
        try:
            rows = conn.execute(
                "SELECT id, title, created_ts, updated_ts FROM sessions ORDER BY updated_ts DESC LIMIT ?",
                (max(1, int(limit)),),
            ).fetchall()
        finally:
            conn.close()
    return [
        {"id": str(r[0]), "title": str(r[1]), "created_ts": int(r[2]), "updated_ts": int(r[3])}
        for r in rows
    ]


def delete_session_db(session_id: str, *, db_path: Path | None = None) -> bool:
    sid = str(session_id or "").strip()
    if not sid:
        return False
    with _STORE_LOCK:
        conn = _open_store_db(db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            if _FTS5_AVAILABLE:
                conn.execute("DELETE FROM messages_fts WHERE session_id = ?", (sid,))
            cur = conn.execute("DELETE FROM sessions WHERE id = ?", (sid,))
            conn.execute("COMMIT")
            return cur.rowcount > 0
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()


def _sanitize_fts_query(query: str) -> str:
    tokens = re.findall(r"[A-Za-z0-9_.-]{2,}", str(query or ""))
    if not tokens:
        return ""
    return " AND ".join(f'"{tok.replace(chr(34), "")}"' for tok in tokens[:8])


def search_messages_fts(
    query: str,
    *,
    limit: int = 10,
    exclude_session_id: str = "",
    db_path: Path | None = None,
) -> list[dict[str, Any]]:
    """Fast FTS5 full-text search across past chat sessions (with LIKE fallback)."""
    import_legacy_jsonl_once(db_path=db_path)
    q_raw = str(query or "").strip()
    if not q_raw:
        return []
    lim = max(1, min(30, int(limit)))
    with _STORE_LOCK:
        conn = _open_store_db(db_path)
        try:
            if _FTS5_AVAILABLE:
                fts_q = _sanitize_fts_query(q_raw)
                if not fts_q:
                    return []
                rows = conn.execute(
                    """
                    SELECT f.session_id, s.title, f.role,
                           snippet(messages_fts, 3, '»', '«', '…', 24) AS snip,
                           s.updated_ts
                    FROM messages_fts f
                    JOIN sessions s ON s.id = f.session_id
                    WHERE messages_fts MATCH ? AND f.session_id != ?
                    ORDER BY bm25(messages_fts), s.updated_ts DESC
                    LIMIT ?
                    """,
                    (fts_q, str(exclude_session_id or ""), lim),
                ).fetchall()
            else:
                like_q = f"%{q_raw}%"
                rows = conn.execute(
                    """
                    SELECT m.session_id, s.title, m.role, substr(m.text, 1, 220), s.updated_ts
                    FROM messages m
                    JOIN sessions s ON s.id = m.session_id
                    WHERE m.ui_hidden = 0 AND m.role != 'error' AND m.session_id != ? AND m.text LIKE ?
                    ORDER BY s.updated_ts DESC
                    LIMIT ?
                    """,
                    (str(exclude_session_id or ""), like_q, lim),
                ).fetchall()
        finally:
            conn.close()
    return [
        {
            "session_id": str(r[0]),
            "title": str(r[1]),
            "role": str(r[2]),
            "snippet": str(r[3]),
            "updated_ts": int(r[4]),
        }
        for r in rows
    ]


def record_usage_db(
    session_id: str,
    model: str,
    in_tokens: int,
    out_tokens: int,
    thought_tokens: int = 0,
    cached_tokens: int = 0,
    *,
    is_compaction: bool = False,
    db_path: Path | None = None,
) -> None:
    if in_tokens <= 0 and out_tokens <= 0 and thought_tokens <= 0:
        return
    with _STORE_LOCK:
        conn = _open_store_db(db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                """
                INSERT INTO usage_ledger(ts, session_id, model, in_tokens, out_tokens, thought_tokens, cached_tokens, is_compaction)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    time.time(),
                    str(session_id or ""),
                    str(model or ""),
                    int(in_tokens),
                    int(out_tokens),
                    int(thought_tokens),
                    int(cached_tokens),
                    1 if is_compaction else 0,
                ),
            )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()


def get_usage_summary_db(days: int = 30, *, db_path: Path | None = None) -> dict[str, Any]:
    since = time.time() - max(1, int(days)) * 86400.0
    with _STORE_LOCK:
        conn = _open_store_db(db_path)
        try:
            row = conn.execute(
                """
                SELECT COUNT(*),
                       COALESCE(SUM(in_tokens), 0),
                       COALESCE(SUM(out_tokens), 0),
                       COALESCE(SUM(thought_tokens), 0),
                       COALESCE(SUM(cached_tokens), 0)
                FROM usage_ledger
                WHERE ts >= ?
                """,
                (since,),
            ).fetchone()
        finally:
            conn.close()
    reqs, in_t, out_t, th_t, cache_t = [int(x or 0) for x in (row or (0, 0, 0, 0, 0))]
    hit_pct = round((cache_t * 100.0 / in_t), 1) if in_t > 0 else 0.0
    return {
        "days": int(days),
        "requests": reqs,
        "in_tokens": in_t,
        "out_tokens": out_t,
        "thought_tokens": th_t,
        "cached_tokens": cache_t,
        "cache_hit_pct": hit_pct,
    }


def save_provider_models_db(
    provider_id: str,
    models: list[dict[str, Any]],
    *,
    synced_ts: float | None = None,
    db_path: Path | None = None,
) -> float:
    pid = str(provider_id or "").strip()
    if not pid:
        return 0.0
    ts = float(synced_ts if synced_ts is not None else time.time())
    payload = json.dumps([m for m in models if isinstance(m, dict) and m.get("id")], ensure_ascii=False)
    with _STORE_LOCK:
        conn = _open_store_db(db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                """
                INSERT INTO model_catalog(provider_id, models_json, synced_ts)
                VALUES (?, ?, ?)
                ON CONFLICT(provider_id) DO UPDATE SET models_json=excluded.models_json, synced_ts=excluded.synced_ts
                """,
                (pid, payload, ts),
            )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()
    return ts


def load_provider_models_db(provider_id: str, *, db_path: Path | None = None) -> tuple[list[dict[str, Any]], float]:
    pid = str(provider_id or "").strip()
    if not pid:
        return [], 0.0
    with _STORE_LOCK:
        conn = _open_store_db(db_path)
        try:
            row = conn.execute(
                "SELECT models_json, synced_ts FROM model_catalog WHERE provider_id = ?",
                (pid,),
            ).fetchone()
        finally:
            conn.close()
    if not row:
        return [], 0.0
    try:
        parsed = json.loads(str(row[0] or "[]"))
        models = [m for m in parsed if isinstance(m, dict) and m.get("id")] if isinstance(parsed, list) else []
    except Exception:
        models = []
    return models, float(row[1] or 0.0)
