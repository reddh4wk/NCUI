#!/usr/bin/env python3
"""Zero-dependency Google Calendar OAuth 2.0 (PKCE loopback) & API v3 sync engine."""

import base64
import datetime
import fcntl
import hashlib
import hmac
import html
import http.server
import json
import os
import re
import secrets
import shutil
import sqlite3
import ssl
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from zoneinfo import ZoneInfo

from core import log, probe
from core.config import get_config_dir
from core.i18n import t
from core.paths import atomic_write_text
from core.state import STATE

GCAL_SCOPE_EVENTS = "https://www.googleapis.com/auth/calendar.events"
GCAL_SCOPE_READONLY = "https://www.googleapis.com/auth/calendar.readonly"
GCAL_SCOPES = f"{GCAL_SCOPE_EVENTS} {GCAL_SCOPE_READONLY}"

DEFAULT_GCAL_CLIENT_ID = "1014796950290-3ugbcpe8uuknu4eihq5chvfhftdltnt4.apps.googleusercontent.com"
DEFAULT_GCAL_TOKEN_RELAY = "https://ncui.damiano.sarl/oauth/token"

_KEYRING_SERVICE = "ncui-gcal"
_AUTH_URI_DEFAULT = "https://accounts.google.com/o/oauth2/v2/auth"
_TOKEN_URI_DEFAULT = "https://oauth2.googleapis.com/token"
_REVOKE_URI = "https://oauth2.googleapis.com/revoke"
_API_BASE = "https://www.googleapis.com/calendar/v3"
_USER_AGENT = "NC-UI-Calendar/3.0"
_GCAL_LOCK_FILE = "/tmp/nc_gcal_sync.lock"
_AUTH_TIMEOUT_S = 180.0
_DEFAULT_GCAL_COLOR = "#4285f4"
_HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")

_TOKEN_LOCK = threading.Lock()
_SYNC_LOCK = threading.Lock()
_AUTH_LOCK = threading.Lock()

_TOKENS_MEM: dict | None = None
_TOKENS_LOADED = False
_TOKEN_BACKEND = "none"
_SECRET_TOOL_OK: bool | None = None
_AUTH_CANCEL: threading.Event | None = None
_AUTH_PENDING = False


# ── Paths & Utilities ────────────────────────────────────────────────────────


def gcal_client_path() -> str:
    return os.path.join(get_config_dir(), "gcal_client.json")


def _gcal_tokens_path() -> str:
    return os.path.join(get_config_dir(), "gcal_tokens.json")


def _gcal_calendars_path() -> str:
    return os.path.join(get_config_dir(), "gcal_calendars.json")


def _cal_key(cal_id: str) -> str:
    return "gcal:" + hashlib.sha1(str(cal_id).encode("utf-8")).hexdigest()[:12]


def _safe_hex(col: str, fallback: str = _DEFAULT_GCAL_COLOR) -> str:
    s = str(col or "").strip()
    return s.lower() if _HEX_RE.match(s) else fallback


def _local_tz_and_name() -> tuple[datetime.tzinfo, str]:
    try:
        real = os.path.realpath("/etc/localtime")
        if "/zoneinfo/" in real:
            name = real.split("/zoneinfo/", 1)[1]
            return ZoneInfo(name), name
    except Exception:
        pass
    tz = datetime.datetime.now().astimezone().tzinfo or datetime.timezone.utc
    return tz, "UTC"


def _is_transient(status: int) -> bool:
    return status == 0 or status == 429 or status >= 500


def _err_from_http(he: urllib.error.HTTPError) -> str:
    raw = ""
    try:
        raw = he.read(4096).decode("utf-8", errors="replace")
    except Exception:
        pass
    if raw:
        try:
            j = json.loads(raw)
            if isinstance(j.get("error"), dict):
                msg = j["error"].get("message") or ""
                if msg:
                    return f"HTTP {he.code}: {msg[:100]}"
            elif isinstance(j.get("error"), str):
                desc = j.get("error_description") or ""
                return f"{j['error']}: {desc[:90]}" if desc else j["error"]
        except Exception:
            pass
    return f"HTTP {he.code}"


def _base_uid(uid: str) -> str:
    parts = str(uid or "").split("|")
    return f"{parts[0]}|{parts[1]}" if len(parts) >= 2 else str(uid or "")


def _remote_id_from_uid(uid: str) -> str:
    parts = str(uid or "").split("|")
    if len(parts) < 2:
        return ""
    raw = urllib.parse.unquote(parts[1])
    return "" if raw.startswith("pending-") else raw


def _ssl_ctx() -> ssl.SSLContext:
    return ssl.create_default_context()


def _notify_main(cb, *args) -> None:
    if not cb:
        return
    try:
        from gi.repository import GLib

        def _run():
            cb(*args)
            return False

        GLib.idle_add(_run)
    except Exception:
        cb(*args)


# ── SQLite Offline Mutation Queue Schema ─────────────────────────────────────


def ensure_gcal_schema(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS gcal_pending_ops (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            op TEXT NOT NULL,
            cal_id TEXT NOT NULL,
            cal_key TEXT NOT NULL,
            local_uid TEXT NOT NULL,
            remote_event_id TEXT DEFAULT '',
            payload_json TEXT DEFAULT '{}',
            created_at REAL DEFAULT 0,
            last_err TEXT DEFAULT ''
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_gcal_ops_uid ON gcal_pending_ops(local_uid)")


def get_pending_ops_count(db_path: str) -> int:
    if not os.path.exists(db_path):
        return 0
    try:
        with sqlite3.connect(db_path, timeout=3.0) as conn:
            row = conn.execute(
                "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='gcal_pending_ops'"
            ).fetchone()
            if not row or not row[0]:
                return 0
            return int(conn.execute("SELECT COUNT(*) FROM gcal_pending_ops").fetchone()[0] or 0)
    except Exception:
        return 0


def get_pending_base_uids(db_path: str) -> set[str]:
    if not os.path.exists(db_path):
        return set()
    try:
        with sqlite3.connect(db_path, timeout=3.0) as conn:
            row = conn.execute(
                "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='gcal_pending_ops'"
            ).fetchone()
            if not row or not row[0]:
                return set()
            return {str(r[0]) for r in conn.execute("SELECT DISTINCT local_uid FROM gcal_pending_ops") if r[0]}
    except Exception:
        return set()


# ── Client Credentials JSON (~/.config/ncui/gcal_client.json, 0600) ──────────


def load_client_config() -> dict:
    p = gcal_client_path()
    if os.path.isfile(p):
        try:
            with open(p, "r", encoding="utf-8") as f:
                raw = json.load(f)
            sub = raw.get("installed") if isinstance(raw, dict) and isinstance(raw.get("installed"), dict) else raw
            if isinstance(sub, dict):
                cid = str(sub.get("client_id") or "").strip()
                if cid:
                    return {
                        "client_id": cid,
                        "client_secret": str(sub.get("client_secret") or "").strip(),
                        "auth_uri": str(sub.get("auth_uri") or _AUTH_URI_DEFAULT).strip(),
                        "token_uri": str(sub.get("token_uri") or _TOKEN_URI_DEFAULT).strip(),
                        "project_id": str(sub.get("project_id") or "").strip(),
                        "mode": "custom",
                    }
        except Exception as e:
            log.error(f"gcal load_client_config error: {e}")
    return {
        "client_id": DEFAULT_GCAL_CLIENT_ID,
        "client_secret": "",
        "auth_uri": _AUTH_URI_DEFAULT,
        "token_uri": DEFAULT_GCAL_TOKEN_RELAY,
        "project_id": "nc-ui-calendar",
        "mode": "relay",
    }


def has_custom_client_config() -> bool:
    return load_client_config().get("mode") == "custom"


def has_client_config() -> bool:
    return bool(load_client_config().get("client_id"))


def get_client_id_masked() -> str:
    cfg = load_client_config()
    if not cfg:
        return ""
    cid = cfg["client_id"]
    if len(cid) <= 34:
        return cid
    suffix = ".apps.googleusercontent.com"
    if cid.endswith(suffix):
        core_id = cid[: -len(suffix)]
        if len(core_id) > 22:
            return f"{core_id[:16]}\u2026{core_id[-4:]}.apps\u2026"
    return f"{cid[:18]}\u2026{cid[-10:]}"


def import_client_json(src_path: str) -> tuple[bool, str]:
    src = os.path.expanduser(str(src_path or "").strip())
    if not src or not os.path.isfile(src):
        return False, t("cc_calendar.file_not_found", p0=src or "-")
    try:
        with open(src, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except Exception as e:
        return False, t("cc_calendar.gcal_json_invalid", p0=str(e)[:60])
    if not isinstance(raw, dict):
        return False, t("cc_calendar.gcal_json_invalid", p0="not a JSON object")
    if "web" in raw and "installed" not in raw:
        return False, t("cc_calendar.gcal_json_wrong_type")
    sub = raw.get("installed") if isinstance(raw.get("installed"), dict) else raw
    cid = str(sub.get("client_id") or "").strip() if isinstance(sub, dict) else ""
    if not cid:
        return False, t("cc_calendar.gcal_json_missing_id")
    norm = {
        "installed": {
            "client_id": cid,
            "project_id": str(sub.get("project_id") or "").strip(),
            "auth_uri": str(sub.get("auth_uri") or _AUTH_URI_DEFAULT).strip(),
            "token_uri": str(sub.get("token_uri") or _TOKEN_URI_DEFAULT).strip(),
            "client_secret": str(sub.get("client_secret") or "").strip(),
            "redirect_uris": list(sub.get("redirect_uris") or ["http://localhost"]),
        }
    }
    try:
        atomic_write_text(gcal_client_path(), json.dumps(norm, indent=2), mode=0o600)
        return True, t("cc_calendar.gcal_json_imported")
    except Exception as e:
        return False, t("cc_calendar.gcal_json_invalid", p0=str(e)[:60])


def remove_client_config(db_path: str) -> None:
    if is_gcal_connected() or is_gcal_auth_pending():
        disconnect_gcal(db_path)
    p = gcal_client_path()
    if os.path.exists(p):
        try:
            os.remove(p)
        except OSError:
            pass


# ── Encrypted Token Vault (secret-tool primary, 0600 fallback) ───────────────


def _secret_tool_available() -> bool:
    global _SECRET_TOOL_OK
    if _SECRET_TOOL_OK is not None:
        return _SECRET_TOOL_OK
    if not shutil.which("secret-tool"):
        _SECRET_TOOL_OK = False
        return False
    try:
        res = subprocess.run(
            ["secret-tool", "lookup", "service", _KEYRING_SERVICE, "scope", "probe"],
            capture_output=True,
            text=True,
            timeout=3.0,
        )
        _SECRET_TOOL_OK = res.returncode in (0, 1)
    except Exception:
        _SECRET_TOOL_OK = False
    return _SECRET_TOOL_OK


def _load_tokens_unlocked() -> dict | None:
    global _TOKENS_MEM, _TOKENS_LOADED, _TOKEN_BACKEND
    if _TOKENS_LOADED:
        return dict(_TOKENS_MEM) if _TOKENS_MEM else None
    _TOKENS_LOADED = True
    if _secret_tool_available():
        try:
            res = subprocess.run(
                ["secret-tool", "lookup", "service", _KEYRING_SERVICE, "scope", "oauth_tokens"],
                capture_output=True,
                text=True,
                timeout=4.0,
            )
            if res.returncode == 0 and res.stdout.strip():
                tok = json.loads(res.stdout)
                if isinstance(tok, dict) and (tok.get("refresh_token") or tok.get("access_token")):
                    _TOKENS_MEM = tok
                    _TOKEN_BACKEND = "keyring"
                    return dict(tok)
        except Exception as e:
            log.debug(f"gcal keyring read skipped: {e}")
    fp = _gcal_tokens_path()
    if os.path.isfile(fp):
        try:
            with open(fp, "r", encoding="utf-8") as f:
                tok = json.load(f)
            if isinstance(tok, dict) and (tok.get("refresh_token") or tok.get("access_token")):
                _TOKENS_MEM = tok
                _TOKEN_BACKEND = "file"
                return dict(tok)
        except Exception as e:
            log.debug(f"gcal fallback token read error: {e}")
    _TOKENS_MEM = None
    _TOKEN_BACKEND = "none"
    return None


def _save_tokens_unlocked(tok: dict) -> str:
    global _TOKENS_MEM, _TOKENS_LOADED, _TOKEN_BACKEND
    payload = json.dumps(tok)
    saved_backend = ""
    if _secret_tool_available():
        try:
            res = subprocess.run(
                [
                    "secret-tool",
                    "store",
                    "--label=NC-UI Google Calendar OAuth",
                    "service",
                    _KEYRING_SERVICE,
                    "scope",
                    "oauth_tokens",
                ],
                input=payload,
                capture_output=True,
                text=True,
                timeout=5.0,
            )
            if res.returncode == 0:
                saved_backend = "keyring"
                fp = _gcal_tokens_path()
                if os.path.exists(fp):
                    try:
                        os.remove(fp)
                    except OSError:
                        pass
        except Exception as e:
            log.debug(f"gcal keyring store fallback: {e}")
    if not saved_backend:
        atomic_write_text(_gcal_tokens_path(), payload, mode=0o600)
        saved_backend = "file"
    _TOKENS_MEM = dict(tok)
    _TOKENS_LOADED = True
    _TOKEN_BACKEND = saved_backend
    STATE.set("calendar", "gcal_token_backend", saved_backend)
    return saved_backend


def _clear_tokens_unlocked() -> None:
    global _TOKENS_MEM, _TOKENS_LOADED, _TOKEN_BACKEND
    if shutil.which("secret-tool"):
        try:
            subprocess.run(
                ["secret-tool", "clear", "service", _KEYRING_SERVICE, "scope", "oauth_tokens"],
                capture_output=True,
                timeout=4.0,
            )
        except Exception:
            pass
    fp = _gcal_tokens_path()
    if os.path.exists(fp):
        try:
            os.remove(fp)
        except OSError:
            pass
    _TOKENS_MEM = None
    _TOKENS_LOADED = True
    _TOKEN_BACKEND = "none"
    STATE.set("calendar", "gcal_token_backend", "none")


# ── Status & Calendar Registry ───────────────────────────────────────────────


def is_gcal_connected() -> bool:
    # ponytail: avoid spawning secret-tool on every UI frame; sync STATE flag once loaded
    with _TOKEN_LOCK:
        if _TOKENS_LOADED:
            return bool(_TOKENS_MEM)
        if not bool(STATE.get("calendar", "gcal_connected", False)):
            if not os.path.isfile(_gcal_tokens_path()):
                return False
        tok = _load_tokens_unlocked()
        ok = bool(tok)
        STATE.set("calendar", "gcal_connected", ok)
        return ok


def is_gcal_enabled() -> bool:
    return is_gcal_connected() and bool(STATE.get("calendar", "gcal_enabled", True))


def set_gcal_enabled(val: bool) -> None:
    STATE.set("calendar", "gcal_enabled", bool(val))


def is_gcal_writable() -> bool:
    if not is_gcal_connected():
        return False
    granted = str(STATE.get("calendar", "gcal_granted_scope", "") or "")
    parts = set(granted.split())
    return GCAL_SCOPE_EVENTS in parts or "https://www.googleapis.com/auth/calendar" in parts


def get_token_backend() -> str:
    if _TOKENS_LOADED and _TOKEN_BACKEND != "none":
        return _TOKEN_BACKEND
    return str(STATE.get("calendar", "gcal_token_backend", "none") or "none")


def get_gcal_email() -> str:
    return str(STATE.get("calendar", "gcal_email", "") or "")


def get_gcal_last_sync() -> float:
    return float(STATE.get("calendar", "gcal_last_sync_ts", 0.0) or 0.0)


def get_gcal_last_err() -> str:
    return str(STATE.get("calendar", "gcal_last_err", "") or "")


def is_gcal_auth_pending() -> bool:
    with _AUTH_LOCK:
        return _AUTH_PENDING


def get_gcal_calendars() -> list[dict]:
    p = _gcal_calendars_path()
    if not os.path.isfile(p):
        return []
    try:
        with open(p, "r", encoding="utf-8") as f:
            data = json.load(f)
        return [c for c in data if isinstance(c, dict) and c.get("id")] if isinstance(data, list) else []
    except Exception:
        return []


def save_gcal_calendars(cals: list[dict]) -> None:
    try:
        atomic_write_text(_gcal_calendars_path(), json.dumps(cals, indent=2), mode=0o600)
    except Exception as e:
        log.error(f"save_gcal_calendars error: {e}")


def get_gcal_source_meta() -> dict[str, dict]:
    writable_scope = is_gcal_writable()
    out: dict[str, dict] = {}
    for c in get_gcal_calendars():
        key = str(c.get("key") or _cal_key(c["id"]))
        role = str(c.get("access_role") or "reader")
        out[key] = {
            "id": str(c["id"]),
            "key": key,
            "kind": "google",
            "name": str(c.get("summary") or c["id"]),
            "color": _safe_hex(c.get("color")),
            "primary": bool(c.get("primary", False)),
            "enabled": bool(c.get("enabled", False)),
            "access_role": role,
            "writable": writable_scope and role in ("owner", "writer"),
        }
    return out


def toggle_gcal_calendar(cal_key: str, db_path: str) -> bool:
    cals = get_gcal_calendars()
    now_en = False
    for c in cals:
        if c.get("key") == cal_key:
            now_en = not bool(c.get("enabled", False))
            c["enabled"] = now_en
            c["etag"] = ""
            if not now_en:
                c["count"] = 0
                c["last_err"] = ""
            break
    save_gcal_calendars(cals)
    if not now_en and os.path.exists(db_path):
        try:
            with sqlite3.connect(db_path, timeout=5.0) as conn:
                ensure_gcal_schema(conn)
                pending = {r[0] for r in conn.execute("SELECT local_uid FROM gcal_pending_ops WHERE cal_key = ?", (cal_key,))}
                if pending:
                    rows = conn.execute("SELECT id, uid FROM events WHERE source = ?", (cal_key,)).fetchall()
                    del_ids = [(r[0],) for r in rows if _base_uid(r[1]) not in pending]
                    conn.executemany("DELETE FROM events WHERE id = ?", del_ids)
                else:
                    conn.execute("DELETE FROM events WHERE source = ?", (cal_key,))
                conn.commit()
        except Exception as e:
            log.error(f"toggle_gcal_calendar cleanup error: {e}")
    return now_en


# ── OAuth 2.0 Token Exchange, Refresh, Revoke & Loopback PKCE ────────────────


def _post_form(url: str, data: dict, timeout: float = 15.0) -> tuple[int, dict | None, str]:
    body = urllib.parse.urlencode(data).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
            "User-Agent": _USER_AGENT,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_ssl_ctx()) as resp:
            raw = resp.read(256 * 1024).decode("utf-8", errors="replace")
            return resp.status, (json.loads(raw) if raw.strip() else {}), ""
    except urllib.error.HTTPError as he:
        return he.code, None, _err_from_http(he)
    except Exception as e:
        return 0, None, str(e)[:90]


def _get_valid_access_token(force_refresh: bool = False) -> tuple[str | None, int, str]:
    with _TOKEN_LOCK:
        tok = _load_tokens_unlocked()
        if not tok:
            return None, 401, t("cc_calendar.gcal_not_connected")
        now = time.time()
        access = str(tok.get("access_token") or "")
        expiry = float(tok.get("expiry", 0.0) or 0.0)
        if access and not force_refresh and expiry > now + 60.0:
            return access, 200, ""

        refresh = str(tok.get("refresh_token") or "")
        cfg = load_client_config()
        if not refresh or not cfg:
            return None, 401, t("cc_calendar.gcal_reauth_required")

        form = {
            "client_id": cfg["client_id"],
            "refresh_token": refresh,
            "grant_type": "refresh_token",
        }
        if cfg["client_secret"]:
            form["client_secret"] = cfg["client_secret"]
        code, data, err = _post_form(cfg["token_uri"], form)
        if code == 200 and isinstance(data, dict) and data.get("access_token"):
            tok["access_token"] = str(data["access_token"])
            tok["expiry"] = time.time() + max(60, int(data.get("expires_in", 3600) or 3600))
            if data.get("refresh_token"):
                tok["refresh_token"] = str(data["refresh_token"])
            if data.get("scope"):
                tok["scope"] = str(data["scope"])
                STATE.set("calendar", "gcal_granted_scope", tok["scope"])
            _save_tokens_unlocked(tok)
            return tok["access_token"], 200, ""
        if "invalid_grant" in err.lower():
            return None, 401, t("cc_calendar.gcal_reauth_required")
        return None, code, err or t("cc_calendar.gcal_token_err")


def _api_json(
    method: str,
    path_or_url: str,
    body: dict | None = None,
    extra_headers: dict | None = None,
    timeout: float = 20.0,
) -> tuple[int, dict | None, dict, str]:
    url = path_or_url if path_or_url.startswith("https://") else f"{_API_BASE}{path_or_url}"
    raw_body = json.dumps(body).encode("utf-8") if body is not None else None

    for attempt in range(2):
        token, t_code, t_err = _get_valid_access_token(force_refresh=(attempt == 1))
        if not token:
            return t_code, None, {}, t_err
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "User-Agent": _USER_AGENT,
        }
        if raw_body is not None:
            headers["Content-Type"] = "application/json; charset=utf-8"
        if extra_headers:
            headers.update(extra_headers)
        req = urllib.request.Request(url, data=raw_body, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=_ssl_ctx()) as resp:
                txt = resp.read(8 * 1024 * 1024).decode("utf-8", errors="replace")
                parsed = json.loads(txt) if txt.strip() else {}
                return resp.status, parsed, dict(resp.headers.items()), ""
        except urllib.error.HTTPError as he:
            if he.code == 304:
                return 304, None, dict(he.headers.items()) if he.headers else {}, ""
            if he.code == 401 and attempt == 0:
                continue
            return he.code, None, {}, _err_from_http(he)
        except Exception as e:
            return 0, None, {}, str(e)[:90]
    return 401, None, {}, t("cc_calendar.gcal_reauth_required")


def cancel_gcal_auth() -> None:
    global _AUTH_CANCEL, _AUTH_PENDING
    with _AUTH_LOCK:
        if _AUTH_CANCEL is not None:
            _AUTH_CANCEL.set()
            _AUTH_CANCEL = None
        _AUTH_PENDING = False


def _render_callback_html(ok: bool, title_s: str, body_s: str) -> bytes:
    accent = "#00e676" if ok else "#ff5252"
    glyph = "&#x2713;" if ok else "&#x2717;"
    page = (
        "<!doctype html><html><head><meta charset='utf-8'>"
        f"<title>{html.escape(title_s)}</title>"
        "<style>body{margin:0;height:100vh;display:flex;align-items:center;justify-content:center;"
        "background:#0a0d10;color:#e4eaef;font:15px/1.5 monospace;}"
        f".card{{border:1px solid {accent};padding:28px 34px;max-width:460px;background:#10151b;border-radius:4px;}}"
        f"h1{{margin:0 0 10px;font-size:18px;color:{accent};}}p{{margin:0;color:#9fb0be;}}</style></head>"
        f"<body><div class='card'><h1>{glyph} {html.escape(title_s)}</h1>"
        f"<p>{html.escape(body_s)}</p></div></body></html>"
    )
    return page.encode("utf-8")


_BROWSER_HINTS = ("brave", "firefox", "chromium", "chrome", "zen", "vivaldi", "librewolf", "floorp", "opera", "epiphany")
_OAUTH_TITLE_HINTS = ("google", "oauth", "accedi", "sign in")


def _focus_browser_window_niri() -> None:
    """Bring the browser window into Niri's viewport right after `xdg-open`."""
    if os.environ.get("NC_UI_OFFSCREEN") == "1" or not probe.has_bin("niri"):
        return
    time.sleep(0.25)
    ok_w, out_w = probe.run_cmd(["niri", "msg", "-j", "windows"], timeout=1.0)
    if not ok_w or not out_w:
        return
    try:
        wins = json.loads(out_w)
    except Exception:
        return
    if not isinstance(wins, list):
        return
    def_stem = ""
    if probe.has_bin("xdg-settings"):
        ok_b, out_b = probe.run_cmd(["xdg-settings", "get", "default-web-browser"], timeout=0.6)
        if ok_b and out_b:
            def_stem = out_b.strip().lower().removesuffix(".desktop")

    cands: list[tuple[int, int]] = []
    for w in wins:
        if not isinstance(w, dict) or w.get("id") is None:
            continue
        app = str(w.get("app_id") or "").lower()
        if not app or "antigravity" in app:
            continue
        is_def = bool(def_stem and (app == def_stem or def_stem in app or app in def_stem))
        is_browser = is_def or any(h in app for h in _BROWSER_HINTS)
        if not is_browser:
            continue
        title = str(w.get("title") or "").lower()
        has_auth = any(k in title for k in _OAUTH_TITLE_HINTS)
        score = (2 if has_auth else 0) + (1 if is_def else 0)
        cands.append((score, int(w["id"])))

    if cands:
        _sc, wid = max(cands, key=lambda x: x[0])
        probe.run_cmd(["niri", "msg", "action", "focus-window", "--id", str(wid)], timeout=1.0)


def start_gcal_auth(db_path: str, init_db_fn, on_done=None) -> tuple[bool, str]:
    global _AUTH_CANCEL, _AUTH_PENDING
    cfg = load_client_config()
    if not cfg:
        return False, t("cc_calendar.gcal_missing_json")

    cancel_gcal_auth()
    cancel_ev = threading.Event()
    state_tok = secrets.token_urlsafe(24)
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
    result: dict[str, str] = {}

    ok_title = t("cc_calendar.gcal_cb_ok_title")
    ok_body = t("cc_calendar.gcal_cb_ok_body")
    err_title = t("cc_calendar.gcal_cb_err_title")
    err_state = t("cc_calendar.gcal_err_state")

    class _CallbackHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            return

        def do_GET(self):
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path == "/favicon.ico":
                self.send_response(204)
                self.end_headers()
                return
            qs = urllib.parse.parse_qs(parsed.query)
            err = (qs.get("error") or [""])[0]
            got_state = (qs.get("state") or [""])[0]
            code = (qs.get("code") or [""])[0]

            if err:
                result["error"] = err
                payload = _render_callback_html(False, err_title, err)
            elif not hmac.compare_digest(got_state, state_tok):
                result["error"] = err_state
                payload = _render_callback_html(False, err_title, err_state)
            elif not code:
                result["error"] = "missing_code"
                payload = _render_callback_html(False, err_title, "Missing authorization code.")
            else:
                result["code"] = code
                payload = _render_callback_html(True, ok_title, ok_body)

            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(payload)

    try:
        srv = http.server.HTTPServer(("127.0.0.1", 0), _CallbackHandler)
    except OSError as e:
        return False, f"Loopback bind failed: {e}"
    srv.timeout = 0.8
    port = srv.server_address[1]
    redirect_uri = f"http://127.0.0.1:{port}"

    params = urllib.parse.urlencode(
        {
            "client_id": cfg["client_id"],
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": GCAL_SCOPES,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "state": state_tok,
            "access_type": "offline",
            "prompt": "consent",
        }
    )
    auth_url = f"{cfg['auth_uri']}?{params}"

    with _AUTH_LOCK:
        _AUTH_CANCEL = cancel_ev
        _AUTH_PENDING = True

    probe.spawn_bg(["xdg-open", auth_url])
    threading.Thread(target=_focus_browser_window_niri, daemon=True, name="nc-gcal-focus-browser").start()

    def _worker():
        global _AUTH_CANCEL, _AUTH_PENDING
        ok, msg = False, ""
        try:
            deadline = time.monotonic() + _AUTH_TIMEOUT_S
            while not cancel_ev.is_set() and time.monotonic() < deadline and not result:
                srv.handle_request()
        finally:
            try:
                srv.server_close()
            except Exception:
                pass

        try:
            if cancel_ev.is_set():
                ok, msg = False, t("cc_calendar.gcal_auth_canceled")
            elif not result:
                ok, msg = False, t("cc_calendar.gcal_auth_timeout")
            elif result.get("error"):
                ok, msg = False, t("cc_calendar.gcal_auth_denied", p0=result["error"][:60])
            else:
                form = {
                    "client_id": cfg["client_id"],
                    "code": result["code"],
                    "code_verifier": verifier,
                    "grant_type": "authorization_code",
                    "redirect_uri": redirect_uri,
                }
                if cfg["client_secret"]:
                    form["client_secret"] = cfg["client_secret"]
                code_st, data, err = _post_form(cfg["token_uri"], form)
                if code_st != 200 or not isinstance(data, dict) or not data.get("access_token"):
                    ok, msg = False, t("cc_calendar.gcal_auth_denied", p0=err or f"HTTP {code_st}")
                else:
                    tok = {
                        "access_token": str(data["access_token"]),
                        "refresh_token": str(data.get("refresh_token") or ""),
                        "expiry": time.time() + max(60, int(data.get("expires_in", 3600) or 3600)),
                        "scope": str(data.get("scope") or GCAL_SCOPES),
                        "token_type": str(data.get("token_type") or "Bearer"),
                    }
                    with _TOKEN_LOCK:
                        backend = _save_tokens_unlocked(tok)
                    STATE.set("calendar", "gcal_connected", True)
                    STATE.set("calendar", "gcal_enabled", True)
                    STATE.set("calendar", "gcal_granted_scope", tok["scope"])
                    STATE.set("calendar", "gcal_last_err", "")
                    STATE.set("calendar", "initialized", True)
                    init_db_fn()
                    l_ok, l_err = refresh_calendar_list_blocking()
                    if l_ok:
                        sync_gcal_calendars_blocking(db_path, init_db_fn, force=True)
                        email = get_gcal_email() or "Google"
                        v_lbl = "Keyring" if backend == "keyring" else "0600"
                        ok, msg = True, t("cc_calendar.gcal_connected_msg", p0=email, p1=v_lbl)
                    else:
                        STATE.set("calendar", "gcal_last_err", l_err)
                        ok, msg = False, t("cc_calendar.gcal_list_err", p0=l_err)
        except Exception as e:
            ok, msg = False, str(e)[:90]
        finally:
            with _AUTH_LOCK:
                if _AUTH_CANCEL is cancel_ev:
                    _AUTH_CANCEL = None
                    _AUTH_PENDING = False
            _notify_main(on_done, ok, msg)

    threading.Thread(target=_worker, daemon=True).start()
    return True, t("cc_calendar.gcal_auth_started")


def disconnect_gcal(db_path: str) -> tuple[bool, str]:
    cancel_gcal_auth()
    revoke_tok = ""
    with _TOKEN_LOCK:
        tok = _load_tokens_unlocked()
        if tok:
            revoke_tok = str(tok.get("refresh_token") or tok.get("access_token") or "")
        _clear_tokens_unlocked()

    if revoke_tok:
        try:
            _post_form(_REVOKE_URI, {"token": revoke_tok}, timeout=5.0)
        except Exception:
            pass

    cp = _gcal_calendars_path()
    if os.path.exists(cp):
        try:
            os.remove(cp)
        except OSError:
            pass

    if os.path.exists(db_path):
        try:
            with sqlite3.connect(db_path, timeout=5.0) as conn:
                ensure_gcal_schema(conn)
                conn.execute("DELETE FROM events WHERE source LIKE 'gcal:%'")
                conn.execute("DELETE FROM gcal_pending_ops")
                conn.commit()
        except Exception as e:
            log.error(f"disconnect_gcal db cleanup error: {e}")

    for k, v in (
        ("gcal_connected", False),
        ("gcal_enabled", False),
        ("gcal_email", ""),
        ("gcal_granted_scope", ""),
        ("gcal_last_sync_ts", 0.0),
        ("gcal_last_err", ""),
    ):
        STATE.set("calendar", k, v)
    return True, t("cc_calendar.gcal_disconnected_msg")


# ── Event Conversion (Google API v3 <-> SQLite rows) ─────────────────────────


def _build_gcal_payload(
    date_iso: str,
    title: str,
    start_time: str = "",
    end_time: str = "",
    description: str = "",
    location: str = "",
) -> dict:
    d_start = datetime.date.fromisoformat(str(date_iso).strip())
    st = str(start_time or "").strip()
    et = str(end_time or "").strip()
    payload: dict = {
        "summary": str(title).strip(),
        "description": str(description or "").strip(),
        "location": str(location or "").strip(),
    }
    if st and re.match(r"^\d{1,2}:\d{2}$", st):
        tz, tz_name = _local_tz_and_name()
        sh, sm = (int(x) for x in st.split(":", 1))
        dt_s = datetime.datetime(d_start.year, d_start.month, d_start.day, sh, sm, tzinfo=tz)
        if et and re.match(r"^\d{1,2}:\d{2}$", et):
            eh, em = (int(x) for x in et.split(":", 1))
            dt_e = datetime.datetime(d_start.year, d_start.month, d_start.day, eh, em, tzinfo=tz)
            if dt_e <= dt_s:
                dt_e += datetime.timedelta(days=1)
        else:
            dt_e = dt_s + datetime.timedelta(hours=1)
        payload["start"] = {"dateTime": dt_s.isoformat(), "timeZone": tz_name}
        payload["end"] = {"dateTime": dt_e.isoformat(), "timeZone": tz_name}
    else:
        payload["start"] = {"date": d_start.isoformat()}
        payload["end"] = {"date": (d_start + datetime.timedelta(days=1)).isoformat()}
    return payload


def _rows_from_fields(
    cal_key: str,
    ev_id: str,
    date_iso: str,
    title: str,
    start_time: str = "",
    end_time: str = "",
    description: str = "",
    location: str = "",
) -> list[dict]:
    enc = urllib.parse.quote(str(ev_id), safe="")
    return [
        {
            "uid": f"{cal_key}|{enc}|0",
            "date": str(date_iso).strip(),
            "start_time": str(start_time or "").strip(),
            "end_time": str(end_time or "").strip(),
            "title": str(title).strip(),
            "location": str(location or "").strip(),
            "description": str(description or "").strip(),
            "source": cal_key,
        }
    ]


def _parse_gcal_event(
    item: dict,
    cal_key: str,
    local_tz: datetime.tzinfo,
    w_start: datetime.date | None = None,
    w_end: datetime.date | None = None,
) -> list[dict]:
    if not isinstance(item, dict) or item.get("status") == "cancelled":
        return []
    ev_id = str(item.get("id") or "").strip()
    if not ev_id:
        return []
    enc = urllib.parse.quote(ev_id, safe="")
    title = str(item.get("summary") or t("cc_calendar.untitled_event")).strip()
    location = str(item.get("location") or "").strip()
    desc = str(item.get("description") or "").strip()
    st_obj = item.get("start") or {}
    et_obj = item.get("end") or {}
    out: list[dict] = []

    if st_obj.get("date"):
        try:
            d0 = datetime.date.fromisoformat(str(st_obj["date"])[:10])
            d1_raw = et_obj.get("date")
            d1 = (datetime.date.fromisoformat(str(d1_raw)[:10]) - datetime.timedelta(days=1)) if d1_raw else d0
            if d1 < d0:
                d1 = d0
            span = min(60, (d1 - d0).days + 1)
            for idx in range(span):
                cur = d0 + datetime.timedelta(days=idx)
                if (w_start and cur < w_start) or (w_end and cur > w_end):
                    continue
                out.append(
                    {
                        "uid": f"{cal_key}|{enc}|{idx}",
                        "date": cur.isoformat(),
                        "start_time": "",
                        "end_time": "",
                        "title": title,
                        "location": location,
                        "description": desc,
                        "source": cal_key,
                    }
                )
        except Exception:
            return []
    elif st_obj.get("dateTime"):
        try:
            dt0 = datetime.datetime.fromisoformat(str(st_obj["dateTime"])).astimezone(local_tz)
            dt1 = (
                datetime.datetime.fromisoformat(str(et_obj["dateTime"])).astimezone(local_tz)
                if et_obj.get("dateTime")
                else dt0
            )
            if dt1 < dt0:
                dt1 = dt0
            d0 = dt0.date()
            d1 = dt1.date()
            if d1 > d0 and dt1.hour == 0 and dt1.minute == 0 and dt1.second == 0:
                d1 -= datetime.timedelta(days=1)
                end_hm_last = "23:59"
            else:
                end_hm_last = dt1.strftime("%H:%M") if dt1 > dt0 else ""
            span = min(31, (d1 - d0).days + 1)
            for idx in range(span):
                cur = d0 + datetime.timedelta(days=idx)
                if (w_start and cur < w_start) or (w_end and cur > w_end):
                    continue
                s_hm = dt0.strftime("%H:%M") if idx == 0 else "00:00"
                e_hm = end_hm_last if idx == span - 1 else "23:59"
                out.append(
                    {
                        "uid": f"{cal_key}|{enc}|{idx}",
                        "date": cur.isoformat(),
                        "start_time": s_hm,
                        "end_time": e_hm,
                        "title": title,
                        "location": location,
                        "description": desc,
                        "source": cal_key,
                    }
                )
        except Exception:
            return []
    return out


# ── Calendar List & Remote Sync ──────────────────────────────────────────────


def refresh_calendar_list_blocking() -> tuple[bool, str]:
    if not is_gcal_connected():
        return False, t("cc_calendar.gcal_not_connected")
    existing = {c["id"]: c for c in get_gcal_calendars()}
    is_first = not existing
    items: list[dict] = []
    page_tok = ""
    for _ in range(10):
        qs = {"minAccessRole": "reader", "showDeleted": "false", "maxResults": "250"}
        if page_tok:
            qs["pageToken"] = page_tok
        st, data, _hdrs, err = _api_json("GET", f"/users/me/calendarList?{urllib.parse.urlencode(qs)}")
        if st != 200 or not isinstance(data, dict):
            return False, err or f"HTTP {st}"
        items.extend(data.get("items") or [])
        page_tok = str(data.get("nextPageToken") or "")
        if not page_tok:
            break

    cals: list[dict] = []
    primary_email = ""
    for it in items:
        cid = str(it.get("id") or "").strip()
        if not cid:
            continue
        is_prim = bool(it.get("primary", False))
        if is_prim:
            primary_email = cid
        prev = existing.get(cid, {})
        cals.append(
            {
                "id": cid,
                "key": _cal_key(cid),
                "summary": str(it.get("summaryOverride") or it.get("summary") or cid).strip(),
                "primary": is_prim,
                "access_role": str(it.get("accessRole") or "reader"),
                "color": _safe_hex(it.get("backgroundColor")),
                "enabled": bool(prev["enabled"]) if "enabled" in prev else (is_prim if is_first else False),
                "etag": str(prev.get("etag") or ""),
                "count": int(prev.get("count", 0) or 0),
                "last_sync": float(prev.get("last_sync", 0.0) or 0.0),
                "last_err": str(prev.get("last_err") or ""),
            }
        )
    if cals and not any(c["enabled"] for c in cals) and is_first:
        cals[0]["enabled"] = True
    cals.sort(key=lambda c: (not c["primary"], c["summary"].lower()))
    save_gcal_calendars(cals)
    if primary_email:
        STATE.set("calendar", "gcal_email", primary_email)
    STATE.set("calendar", "gcal_last_err", "")
    return True, ""


def _update_cal_count(db_path: str, cal_key: str) -> None:
    cals = get_gcal_calendars()
    if not cals or not os.path.exists(db_path):
        return
    try:
        with sqlite3.connect(db_path, timeout=3.0) as conn:
            cnt = int(conn.execute("SELECT COUNT(*) FROM events WHERE source = ?", (cal_key,)).fetchone()[0] or 0)
    except Exception:
        return
    for c in cals:
        if c.get("key") == cal_key:
            c["count"] = cnt
            c["etag"] = ""
            save_gcal_calendars(cals)
            return


def _clear_cal_etag(cal_key: str) -> None:
    cals = get_gcal_calendars()
    changed = False
    for c in cals:
        if c.get("key") == cal_key and c.get("etag"):
            c["etag"] = ""
            changed = True
    if changed:
        save_gcal_calendars(cals)


def _insert_rows(conn: sqlite3.Connection, rows: list[dict], ts_now: float) -> int:
    last_id = 0
    for ev in rows:
        cur = conn.execute(
            """
            INSERT OR REPLACE INTO events
            (uid, date_iso, start_time, end_time, title, location, description, source, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                ev["uid"],
                ev["date"],
                ev["start_time"],
                ev["end_time"],
                ev["title"],
                ev["location"],
                ev["description"],
                ev["source"],
                ts_now,
            ),
        )
        if not last_id:
            last_id = int(cur.lastrowid or 0)
    return last_id


# ── Offline-First Bidirectional Mutations (Create / Update / Delete) ─────────


def queue_gcal_create(
    db_path: str,
    init_db_fn,
    cal_id: str,
    date_iso: str,
    title: str,
    start_time: str = "",
    end_time: str = "",
    description: str = "",
    location: str = "",
) -> tuple[bool, str, int]:
    meta = {m["id"]: m for m in get_gcal_source_meta().values()}.get(cal_id)
    if not meta or not meta["writable"]:
        return False, t("cc_calendar.gcal_not_writable"), 0
    init_db_fn()
    cal_key = meta["key"]
    pend_id = f"pending-{uuid.uuid4().hex[:16]}"
    base = f"{cal_key}|{pend_id}"
    payload = _build_gcal_payload(date_iso, title, start_time, end_time, description, location)
    rows = _rows_from_fields(cal_key, pend_id, date_iso, title, start_time, end_time, description, location)
    now = time.time()
    try:
        with sqlite3.connect(db_path, timeout=5.0) as conn:
            ensure_gcal_schema(conn)
            ev_row_id = _insert_rows(conn, rows, now)
            conn.execute(
                """
                INSERT INTO gcal_pending_ops (op, cal_id, cal_key, local_uid, remote_event_id, payload_json, created_at)
                VALUES ('create', ?, ?, ?, '', ?, ?)
                """,
                (cal_id, cal_key, base, json.dumps(payload), now),
            )
            conn.commit()
        _update_cal_count(db_path, cal_key)
        return True, "", ev_row_id
    except Exception as e:
        log.error(f"queue_gcal_create error: {e}")
        return False, str(e)[:80], 0


def queue_gcal_update(
    db_path: str,
    init_db_fn,
    uid: str,
    source: str,
    date_iso: str,
    title: str,
    start_time: str = "",
    end_time: str = "",
    description: str = "",
    location: str = "",
) -> tuple[bool, str]:
    meta = get_gcal_source_meta().get(source)
    if not meta or not meta["writable"]:
        return False, t("cc_calendar.gcal_not_writable")
    init_db_fn()
    base = _base_uid(uid)
    raw_id = urllib.parse.unquote(base.split("|", 1)[1]) if "|" in base else ""
    remote_id = _remote_id_from_uid(uid)
    payload = _build_gcal_payload(date_iso, title, start_time, end_time, description, location)
    rows = _rows_from_fields(source, raw_id, date_iso, title, start_time, end_time, description, location)
    now = time.time()
    try:
        with sqlite3.connect(db_path, timeout=5.0) as conn:
            ensure_gcal_schema(conn)
            conn.execute("DELETE FROM events WHERE source = ? AND (uid = ? OR uid LIKE ?)", (source, base, base + "|%"))
            _insert_rows(conn, rows, now)
            ex = conn.execute(
                "SELECT id, op FROM gcal_pending_ops WHERE local_uid = ? AND op IN ('create', 'update') ORDER BY id DESC LIMIT 1",
                (base,),
            ).fetchone()
            if ex:
                conn.execute(
                    "UPDATE gcal_pending_ops SET payload_json = ?, last_err = '' WHERE id = ?",
                    (json.dumps(payload), ex[0]),
                )
            elif remote_id:
                conn.execute(
                    """
                    INSERT INTO gcal_pending_ops (op, cal_id, cal_key, local_uid, remote_event_id, payload_json, created_at)
                    VALUES ('update', ?, ?, ?, ?, ?, ?)
                    """,
                    (meta["id"], source, base, remote_id, json.dumps(payload), now),
                )
            conn.commit()
        _update_cal_count(db_path, source)
        return True, ""
    except Exception as e:
        log.error(f"queue_gcal_update error: {e}")
        return False, str(e)[:80]


def queue_gcal_delete(db_path: str, uid: str, source: str) -> tuple[bool, str]:
    meta = get_gcal_source_meta().get(source)
    if not meta or not meta["writable"]:
        return False, t("cc_calendar.gcal_not_writable")
    base = _base_uid(uid)
    remote_id = _remote_id_from_uid(uid)
    now = time.time()
    try:
        with sqlite3.connect(db_path, timeout=5.0) as conn:
            ensure_gcal_schema(conn)
            conn.execute("DELETE FROM events WHERE source = ? AND (uid = ? OR uid LIKE ?)", (source, base, base + "|%"))
            ex_create = conn.execute(
                "SELECT id FROM gcal_pending_ops WHERE local_uid = ? AND op = 'create'",
                (base,),
            ).fetchone()
            if ex_create:
                conn.execute("DELETE FROM gcal_pending_ops WHERE local_uid = ?", (base,))
            elif remote_id:
                conn.execute("DELETE FROM gcal_pending_ops WHERE local_uid = ? AND op = 'update'", (base,))
                conn.execute(
                    """
                    INSERT INTO gcal_pending_ops (op, cal_id, cal_key, local_uid, remote_event_id, payload_json, created_at)
                    VALUES ('delete', ?, ?, ?, ?, '{}', ?)
                    """,
                    (meta["id"], source, base, remote_id, now),
                )
            conn.commit()
        _update_cal_count(db_path, source)
        return True, ""
    except Exception as e:
        log.error(f"queue_gcal_delete error: {e}")
        return False, str(e)[:80]


def _flush_pending_unlocked(db_path: str, init_db_fn) -> tuple[int, int, str]:
    if not is_gcal_connected() or not os.path.exists(db_path):
        return 0, get_pending_ops_count(db_path), ""
    init_db_fn()
    with sqlite3.connect(db_path, timeout=5.0) as conn:
        conn.row_factory = sqlite3.Row
        ensure_gcal_schema(conn)
        ops = [dict(r) for r in conn.execute("SELECT * FROM gcal_pending_ops ORDER BY id ASC").fetchall()]
    if not ops:
        return 0, 0, ""

    local_tz, _ = _local_tz_and_name()
    pushed = 0
    last_err = ""
    touched_keys: set[str] = set()

    for op_row in ops:
        op_id = op_row["id"]
        op = op_row["op"]
        cal_id_enc = urllib.parse.quote(str(op_row["cal_id"]), safe="")
        cal_key = str(op_row["cal_key"])
        base = str(op_row["local_uid"])
        rem_id = str(op_row["remote_event_id"] or "")
        payload = json.loads(op_row["payload_json"] or "{}")

        if op == "create":
            st, data, _hdrs, err = _api_json("POST", f"/calendars/{cal_id_enc}/events", body=payload)
            if st in (200, 201) and isinstance(data, dict) and data.get("id"):
                real_rows = _parse_gcal_event(data, cal_key, local_tz)
                with sqlite3.connect(db_path, timeout=5.0) as conn:
                    conn.execute("DELETE FROM events WHERE source = ? AND (uid = ? OR uid LIKE ?)", (cal_key, base, base + "|%"))
                    _insert_rows(conn, real_rows, time.time())
                    conn.execute("DELETE FROM gcal_pending_ops WHERE id = ?", (op_id,))
                    conn.commit()
                pushed += 1
                touched_keys.add(cal_key)
                continue
        elif op == "update" and rem_id:
            ev_enc = urllib.parse.quote(rem_id, safe="")
            st, data, _hdrs, err = _api_json("PATCH", f"/calendars/{cal_id_enc}/events/{ev_enc}", body=payload)
            if st == 200 and isinstance(data, dict):
                real_rows = _parse_gcal_event(data, cal_key, local_tz)
                with sqlite3.connect(db_path, timeout=5.0) as conn:
                    conn.execute("DELETE FROM events WHERE source = ? AND (uid = ? OR uid LIKE ?)", (cal_key, base, base + "|%"))
                    _insert_rows(conn, real_rows, time.time())
                    conn.execute("DELETE FROM gcal_pending_ops WHERE id = ?", (op_id,))
                    conn.commit()
                pushed += 1
                touched_keys.add(cal_key)
                continue
        elif op == "delete" and rem_id:
            ev_enc = urllib.parse.quote(rem_id, safe="")
            st, _data, _hdrs, err = _api_json("DELETE", f"/calendars/{cal_id_enc}/events/{ev_enc}")
            if st in (200, 204, 404, 410):
                with sqlite3.connect(db_path, timeout=5.0) as conn:
                    conn.execute("DELETE FROM gcal_pending_ops WHERE id = ?", (op_id,))
                    conn.commit()
                pushed += 1
                touched_keys.add(cal_key)
                continue
        else:
            with sqlite3.connect(db_path, timeout=5.0) as conn:
                conn.execute("DELETE FROM gcal_pending_ops WHERE id = ?", (op_id,))
                conn.commit()
            continue

        last_err = err or f"HTTP {st}"
        with sqlite3.connect(db_path, timeout=5.0) as conn:
            conn.execute("UPDATE gcal_pending_ops SET last_err = ? WHERE id = ?", (last_err[:120], op_id))
            conn.commit()
        if _is_transient(st) or st == 401:
            break

    for k in touched_keys:
        _clear_cal_etag(k)
    rem = get_pending_ops_count(db_path)
    if last_err:
        STATE.set("calendar", "gcal_last_err", last_err)
    elif rem == 0:
        STATE.set("calendar", "gcal_last_err", "")
    return pushed, rem, last_err


def flush_pending_ops_blocking(db_path: str, init_db_fn) -> tuple[int, int, str]:
    if not _SYNC_LOCK.acquire(blocking=False):
        return 0, get_pending_ops_count(db_path), ""
    lock_fh = None
    try:
        try:
            lock_fh = open(_GCAL_LOCK_FILE, "w")
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return 0, get_pending_ops_count(db_path), ""
        return _flush_pending_unlocked(db_path, init_db_fn)
    finally:
        if lock_fh is not None:
            try:
                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
                lock_fh.close()
            except Exception:
                pass
        _SYNC_LOCK.release()


def sync_gcal_calendars_blocking(
    db_path: str,
    init_db_fn,
    force: bool = False,
    interval_min: int = 15,
) -> bool:
    if not is_gcal_enabled():
        return False
    cals = get_gcal_calendars()
    has_pending = get_pending_ops_count(db_path) > 0
    now = time.time()
    if not force:
        if interval_min <= 0 and not has_pending:
            return False
        last = get_gcal_last_sync()
        eff_interval = min(interval_min * 60, 120) if (has_pending and interval_min > 0) else (interval_min * 60)
        if eff_interval <= 0 or (now - last < eff_interval):
            return False

    if not _SYNC_LOCK.acquire(blocking=False):
        return False
    lock_fh = None
    try:
        try:
            lock_fh = open(_GCAL_LOCK_FILE, "w")
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return False

        init_db_fn()
        pushed, _rem, flush_err = _flush_pending_unlocked(db_path, init_db_fn)
        changed = pushed > 0
        if pushed > 0:
            cals = get_gcal_calendars()

        if not cals:
            l_ok, l_err = refresh_calendar_list_blocking()
            if not l_ok:
                STATE.set("calendar", "gcal_last_err", l_err)
                return changed
            cals = get_gcal_calendars()

        local_tz, _ = _local_tz_and_name()
        today = datetime.date.today()
        w_start = today - datetime.timedelta(days=90)
        w_end = today + datetime.timedelta(days=365)
        t_min = datetime.datetime(w_start.year, w_start.month, w_start.day, tzinfo=datetime.timezone.utc).isoformat().replace("+00:00", "Z")
        t_max = datetime.datetime(w_end.year, w_end.month, w_end.day, 23, 59, 59, tzinfo=datetime.timezone.utc).isoformat().replace("+00:00", "Z")

        any_err = flush_err
        any_ok = False
        for cal in cals:
            if not cal.get("enabled", False):
                continue
            cid_enc = urllib.parse.quote(str(cal["id"]), safe="")
            cal_key = str(cal.get("key") or _cal_key(cal["id"]))
            cal["key"] = cal_key
            all_items: list[dict] = []
            page_tok = ""
            pages = 0
            etag_out = ""
            not_modified = False
            cal_err = ""

            for _ in range(12):
                qs = {
                    "singleEvents": "true",
                    "showDeleted": "false",
                    "maxResults": "2500",
                    "timeMin": t_min,
                    "timeMax": t_max,
                }
                if page_tok:
                    qs["pageToken"] = page_tok
                hdrs_req = {}
                if pages == 0 and not force and cal.get("etag"):
                    hdrs_req["If-None-Match"] = str(cal["etag"])
                st, data, hdrs_resp, err = _api_json(
                    "GET",
                    f"/calendars/{cid_enc}/events?{urllib.parse.urlencode(qs)}",
                    extra_headers=hdrs_req or None,
                )
                if st == 304 and pages == 0:
                    not_modified = True
                    break
                if st != 200 or not isinstance(data, dict):
                    cal_err = err or f"HTTP {st}"
                    break
                pages += 1
                if pages == 1:
                    etag_out = str(hdrs_resp.get("ETag") or hdrs_resp.get("etag") or data.get("etag") or "")
                all_items.extend(data.get("items") or [])
                page_tok = str(data.get("nextPageToken") or "")
                if not page_tok:
                    break

            if cal_err:
                cal["last_err"] = cal_err[:80]
                any_err = any_err or cal_err
                if cal_err == t("cc_calendar.gcal_reauth_required"):
                    break
                continue
            any_ok = True
            ts_now = time.time()
            if not_modified:
                cal["last_sync"] = ts_now
                cal["last_err"] = ""
                continue

            parsed_rows: list[dict] = []
            for it in all_items:
                parsed_rows.extend(_parse_gcal_event(it, cal_key, local_tz, w_start=w_start, w_end=w_end))

            with sqlite3.connect(db_path, timeout=5.0) as conn:
                ensure_gcal_schema(conn)
                pending_ops = conn.execute(
                    "SELECT op, local_uid FROM gcal_pending_ops WHERE cal_key = ?",
                    (cal_key,),
                ).fetchall()
                keep_bases = {str(r[1]) for r in pending_ops if r[0] in ("create", "update")}
                skip_bases = {str(r[1]) for r in pending_ops if r[0] in ("update", "delete")}

                if keep_bases:
                    existing_rows = conn.execute("SELECT id, uid FROM events WHERE source = ?", (cal_key,)).fetchall()
                    del_ids = [(r[0],) for r in existing_rows if _base_uid(r[1]) not in keep_bases]
                    conn.executemany("DELETE FROM events WHERE id = ?", del_ids)
                else:
                    conn.execute("DELETE FROM events WHERE source = ?", (cal_key,))

                filtered = [ev for ev in parsed_rows if _base_uid(ev["uid"]) not in skip_bases]
                _insert_rows(conn, filtered, ts_now)
                total_cnt = int(conn.execute("SELECT COUNT(*) FROM events WHERE source = ?", (cal_key,)).fetchone()[0] or 0)
                conn.commit()

            cal["count"] = total_cnt
            cal["etag"] = etag_out if pages == 1 else ""
            cal["last_sync"] = ts_now
            cal["last_err"] = ""
            changed = True

        save_gcal_calendars(cals)
        if any_ok or pushed > 0:
            STATE.set("calendar", "gcal_last_sync_ts", time.time())
        STATE.set("calendar", "gcal_last_err", any_err[:120] if any_err else "")
        return changed
    finally:
        if lock_fh is not None:
            try:
                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
                lock_fh.close()
            except Exception:
                pass
        _SYNC_LOCK.release()
