#!/usr/bin/env python3
"""Persistent background daemon (`nc-ai-worker`) for streaming, multi-tmux tool loop, Deep Research & voice STT.

Phase 1 hardening:
- Wired `ProviderCooldown` + dual-budget jittered retry (API transient vs network unreachable vs timeout)
- Startup & cancel orphan `functionCall` settlement (synthesizes interrupted tool results)
- Empty & thinking-only turn auto-recovery (up to 2 hidden nudges)
- Non-destructive in-band auto-compaction (`agent_hidden=True`) + middle-out tool pruning fallback
"""

from __future__ import annotations

import base64
import concurrent.futures
import copy
import json
import os
import random
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from core.ai_config import (
    AI_WORKER_SOCK,
    compose_system_prompt,
    create_session,
    delete_memory_file,
    delete_session,
    discover_ssh_hosts,
    ensure_runtime_dir,
    get_available_models,
    get_effective_model_prefs,
    get_provider_cfg,
    list_memory_files,
    list_sessions,
    list_skills,
    load_ai_cfg,
    load_session,
    mark_api_key_429,
    read_live_context_md,
    read_memory_file,
    resolve_api_keys_for_request,
    save_memory_file,
    save_session,
    sync_provider_models,
    write_runtime_status,
)
from core.ai_providers import ProviderError, RateLimitError, get_provider, get_provider_optional
from core.ai_security import (
    LoopGuard,
    clear_saved_permissions,
    evaluate_command_policy,
    list_recent_audit,
    list_saved_permissions,
    record_audit_event,
    remove_saved_permission,
    save_permission_prefix,
    scrub_secrets,
    verify_audit_chain,
)
from core.ai_store import get_usage_summary_db, record_usage_db, search_messages_fts
from core.ai_tmux import get_tmux_broker, validate_command
from core.paths import find_bin, safe_home_cwd

_COMPACT_TOKEN_CAP = 225_000
_COMPACT_WINDOW_RATIO = 0.80
_MIDDLE_OUT_PCTS = (0, 10, 20, 50, 100)

_COMPACTION_PROMPT = (
    "Create a compact, high-signal continuation checkpoint of this conversation so we can continue seamlessly "
    "without losing any technical detail. Use these exact markdown headings:\n"
    "## Objective\n## Constraints & Decisions\n## Completed Work\n## Active / Pending State\n"
    "## Relevant Files, Hosts & Commands\n## Next Step\n## Important Context\n"
    "Be terse, factual, and preserve exact file paths, hostnames, error codes, and command outputs."
)


class ProviderCooldown:
    """Wired per-key cooldown state machine preventing hot-looping rate-limited or broken keys."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._state: dict[str, dict[str, float]] = {}

    def record_failure(self, key_id: str, kind: str, retry_after_s: float = 0.0) -> float:
        now = time.monotonic()
        with self._lock:
            st = self._state.setdefault(key_id, {"strikes": 0.0, "until": 0.0})
            st["strikes"] += 1.0
            strikes = int(st["strikes"])
            if kind == "quota":
                dur = max(retry_after_s, min(3600.0, 300.0 * (2 ** min(strikes - 1, 3))))
            elif kind == "auth":
                dur = 300.0
            else:  # rate_limit / overloaded
                dur = max(retry_after_s, min(900.0, 30.0 * (2 ** min(strikes - 1, 5))))
            st["until"] = max(st["until"], now + dur)
            return dur

    def record_success(self, key_id: str) -> None:
        with self._lock:
            self._state.pop(key_id, None)

    def remaining(self, key_id: str) -> float:
        now = time.monotonic()
        with self._lock:
            st = self._state.get(key_id)
            if not st:
                return 0.0
            rem = st["until"] - now
            return rem if rem > 0.0 else 0.0


def _estimate_messages_tokens(messages: list[dict[str, Any]]) -> int:
    chars = 0
    for m in messages:
        if m.get("agent_hidden"):
            continue
        chars += len(str(m.get("text") or ""))
        for att in m.get("attachments") or []:
            chars += len(str(att.get("text") or ""))
        for tr in m.get("tool_results") or []:
            chars += len(str(tr.get("output") or "")) * 2  # denser 2 chars/tok for shell logs
        for tc in m.get("tool_calls") or []:
            chars += len(json.dumps(tc.get("args") or {}))
    return chars // 4


def _prune_middle_tool_results(messages: list[dict[str, Any]], pct: int) -> list[dict[str, Any]]:
    """Drop tool result outputs from the middle outward at `pct`% (preserving early goal & latest state)."""
    if pct <= 0:
        return copy.deepcopy(messages)
    out = copy.deepcopy(messages)
    tr_indices = [i for i, m in enumerate(out) if m.get("role") == "tool_result" and not m.get("agent_hidden")]
    if not tr_indices:
        return out
    n_drop = max(1, (len(tr_indices) * pct + 99) // 100)
    mid = len(tr_indices) // 2
    # Order indices by distance from the middle outward
    ordered = sorted(tr_indices, key=lambda idx: (abs(tr_indices.index(idx) - mid), idx))
    drop_set = set(ordered[:n_drop])
    for idx in drop_set:
        for tr in out[idx].get("tool_results") or []:
            tr["output"] = "[tool output omitted during compaction]"
    return out


def settle_orphaned_tool_calls(session: dict[str, Any], reason: str = "Tool call was interrupted before completing.") -> bool:
    """Ensure no trailing assistant message has unanswered tool_calls (crash/cancel recovery)."""
    msgs = session.get("messages") or []
    if not msgs:
        return False
    # Look at the last non-error message
    for idx in range(len(msgs) - 1, -1, -1):
        m = msgs[idx]
        if m.get("role") == "error":
            continue
        if m.get("role") == "assistant" and (m.get("tool_calls") or []):
            # Check if a tool_result already exists after it
            has_tr = any(x.get("role") == "tool_result" for x in msgs[idx + 1 :])
            if not has_tr:
                synth = [
                    {
                        "id": str(tc.get("id") or f"int_{i}"),
                        "name": str(tc.get("name") or "run_in_tmux"),
                        "target": str((tc.get("args") or {}).get("target") or "local"),
                        "command": str((tc.get("args") or {}).get("command") or ""),
                        "lane": "",
                        "exit_code": 130,
                        "denied": True,
                        "output": reason,
                    }
                    for i, tc in enumerate(m.get("tool_calls") or [])
                ]
                msgs.append({
                    "id": f"m_{secrets.token_hex(4)}",
                    "role": "tool_result",
                    "ts": int(time.time()),
                    "tool_results": synth,
                })
                return True
        break
    return False


def _notify_desktop(title: str, body: str) -> None:
    nc_notify = find_bin("nc-notify")
    if nc_notify:
        cmd = [nc_notify, "-a", "NC-AI", title, body]
    elif shutil.which("notify-send"):
        cmd = ["notify-send", "-a", "NC-AI", title, body]
    else:
        return
    try:
        subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=safe_home_cwd(), start_new_session=True)
    except Exception:
        pass


def _refresh_bar_pill() -> None:
    nc_ctl = find_bin("nc-ctl")
    if nc_ctl:
        try:
            subprocess.Popen(
                [nc_ctl, "bar", "reload"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                cwd=safe_home_cwd(),
                start_new_session=True,
            )
        except Exception:
            pass


_TOOL_NAME_ALIASES = {
    "bash": "run_in_tmux",
    "shell": "run_in_tmux",
    "terminal": "run_in_tmux",
    "execute_command": "run_in_tmux",
    "run_command": "run_in_tmux",
    "recall": "chat_recall",
    "search_chats": "chat_recall",
    "skill": "load_skill",
    "get_skill": "load_skill",
    "memory": "memory_manage",
}


def repair_tool_call(name: str, raw_args: Any) -> tuple[str, dict[str, Any]]:
    """Auto-repair malformed model tool names & JSON-typed args before dispatch."""
    clean_name = _TOOL_NAME_ALIASES.get(str(name or "").strip().lower(), str(name or "").strip())
    args: dict[str, Any] = {}
    if isinstance(raw_args, str):
        try:
            parsed = json.loads(raw_args)
            if isinstance(parsed, dict):
                args = parsed
        except Exception:
            args = {}
    elif isinstance(raw_args, dict):
        args = dict(raw_args)

    repaired: dict[str, Any] = {}
    for k, v in args.items():
        if v is None:
            continue
        if isinstance(v, str):
            s = v.strip()
            if k in ("limit",) and re.fullmatch(r"\d+", s):
                v = int(s)
            elif k in ("append",) and s.lower() in ("true", "false"):
                v = (s.lower() == "true")
            elif (s.startswith("{") and s.endswith("}")) or (s.startswith("[") and s.endswith("]")):
                try:
                    v = json.loads(s)
                except Exception:
                    pass
        repaired[k] = v

    if clean_name == "run_in_tmux" and "command" not in repaired and "cmd" in repaired:
        repaired["command"] = repaired.pop("cmd")
    return clean_name, repaired


def _clean_auto_title(raw: str) -> str:
    """Sanitize LLM-generated topic title into a crisp single-line label (<= 52 chars)."""
    s = str(raw or "").strip()
    if not s:
        return ""
    # Take first non-empty line, strip markdown/quotes/prefixes
    for ln in s.splitlines():
        cand = ln.strip()
        if cand:
            s = cand
            break
    s = s.strip(" \t\"'`#*•-–—")
    s = re.sub(r"^(?:title|titolo)\s*:\s*", "", s, flags=re.IGNORECASE)
    s = s.strip(" \t\"'`#*•-–—:.")
    s = re.sub(r"\s+", " ", s).strip()
    if len(s) > 52:
        s = s[:51].rsplit(" ", 1)[0].strip() or s[:52]
    return s


def _collect_safe_python_brief() -> str:
    """Zero-shell read-only host brief from /proc and os.uname (used when local shell perm is OFF)."""
    lines = []
    try:
        u = os.uname()
        lines.append(f"Host: {u.nodename} | Kernel: {u.release} ({u.machine})")
    except Exception:
        pass
    try:
        up = float(Path("/proc/uptime").read_text().split()[0])
        hrs, rem = divmod(int(up), 3600)
        mins = rem // 60
        lines.append(f"Uptime: {hrs}h {mins}m")
    except Exception:
        pass
    try:
        la = Path("/proc/loadavg").read_text().split()[:3]
        lines.append(f"Load avg: {' '.join(la)}")
    except Exception:
        pass
    try:
        mem = {}
        for ln in Path("/proc/meminfo").read_text().splitlines():
            if ":" in ln:
                k, v = ln.split(":", 1)
                mem[k.strip()] = int(v.strip().split()[0])
        tot = mem.get("MemTotal", 0) // 1024
        avail = mem.get("MemAvailable", 0) // 1024
        lines.append(f"RAM: {tot - avail} / {tot} MiB used")
    except Exception:
        pass
    try:
        st = os.statvfs("/")
        tot_g = (st.f_blocks * st.f_frsize) / (1024 ** 3)
        free_g = (st.f_bavail * st.f_frsize) / (1024 ** 3)
        lines.append(f"Root FS (/): {tot_g - free_g:.1f} / {tot_g:.1f} GiB used")
    except Exception:
        pass
    return "\n".join(lines) or "Host brief unavailable"


class AiWorkerDaemon:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._subscribers: list[socket.socket] = []
        self._stop_ev = threading.Event()
        self._turn_cancel: threading.Event | None = None
        self._streaming = False
        self._streaming_msg: dict[str, Any] | None = None
        self._pending_confirms: dict[str, dict[str, Any]] = {}
        self._confirm_events: dict[str, threading.Event] = {}
        self._confirm_decisions: dict[str, dict[str, Any]] = {}
        self._queued_msgs: list[dict[str, Any]] = []
        self._queue_editing_id: str = ""
        self._queue_resume_after_edit: bool = False
        self._send_now_req: dict[str, Any] | None = None
        self._research_jobs: dict[str, dict[str, Any]] = {}
        self._session_usage = {"in_tokens": 0, "out_tokens": 0, "thought_tokens": 0, "cached_tokens": 0}
        self._last_prompt_tokens = 0
        self._last_error = ""
        self._cooldown = ProviderCooldown()

        cfg = load_ai_cfg()
        ephem = bool(cfg.get("ui", {}).get("ephemeral_default", False))
        existing = list_sessions(limit=1)
        if existing and not ephem:
            loaded = load_session(existing[0]["id"])
            self._session = loaded if loaded else create_session(ephemeral=ephem)
        else:
            self._session = create_session(ephemeral=ephem)
        if settle_orphaned_tool_calls(self._session):
            save_session(self._session)
        self._sync_status_file()
        self._sync_inflight = False
        self._titling_sessions: set[str] = set()
        if bool(cfg.get("provider", {}).get("auto_sync_models", True)):
            self._trigger_bg_model_sync(force=False)

    def _maybe_auto_title_session(self, prov, cfg: dict[str, Any], model: str) -> None:
        """Asynchronously generate/refine a concise topic title (Gemini Web style) without delaying chat replies."""
        with self._lock:
            if self._session.get("ephemeral"):
                return
            sid = str(self._session.get("id") or "")
            if not sid or sid in self._titling_sessions:
                return
            vis = [
                m for m in (self._session.get("messages") or [])
                if not m.get("ui_hidden") and m.get("role") in ("user", "assistant") and str(m.get("text") or "").strip()
            ]
            u_msgs = [m for m in vis if m.get("role") == "user"]
            a_msgs = [m for m in vis if m.get("role") == "assistant"]
            if not u_msgs or not a_msgs:
                return
            titled_stage = int(self._session.get("_auto_title_stage") or 0)
            # Stage 1: after 1st complete exchange. Stage 2: re-title once on 2nd exchange if 1st user msg was brief/generic
            if titled_stage >= 2:
                return
            if titled_stage == 1 and (len(u_msgs) < 2 or len(str(u_msgs[0].get("text") or "").strip()) >= 28):
                return
            next_stage = 2 if len(u_msgs) >= 2 else 1
            excerpt_lines = [
                f"{m['role'].upper()}: {str(m.get('text') or '').strip()[:450]}"
                for m in vis[:4]
            ]
            self._titling_sessions.add(sid)

        def _bg_title() -> None:
            try:
                prompt_msg = [{
                    "role": "user",
                    "text": (
                        "Generate a concise, descriptive 3-6 word title summarizing the main topic of this conversation, "
                        "strictly matching the user's language (Italian if the user wrote in Italian, English if English). "
                        "Output ONLY the plain title with no quotes, markdown, or trailing punctuation.\n\n"
                        + "\n".join(excerpt_lines)
                    ),
                }]

                def _call(api_key: str) -> str:
                    buf: list[str] = []
                    for ev in prov.stream_chat(
                        api_key,
                        model,
                        prompt_msg,
                        system_prompt="You are a concise conversation title generator.",
                        thinking_level="off",
                        tools={},
                        function_decls=None,
                        max_output_tokens=40,
                    ):
                        if ev.get("type") == "text":
                            buf.append(str(ev["text"]))
                    return "".join(buf)

                raw_title = self._call_with_failover(prov.id, _call, max_api_retries=1, max_timeout_retries=1, max_net_retries=1)
                clean = _clean_auto_title(raw_title)
                if not clean:
                    return
                with self._lock:
                    if self._session.get("id") == sid:
                        self._session["title"] = clean
                        self._session["_auto_title_stage"] = next_stage
                        save_session(self._session)
                    else:
                        other = load_session(sid)
                        if other:
                            other["title"] = clean
                            other["_auto_title_stage"] = next_stage
                            save_session(other)
                self._broadcast({"event": "session_titled", "session_id": sid, "title": clean})
            except Exception:
                pass
            finally:
                with self._lock:
                    self._titling_sessions.discard(sid)

        threading.Thread(target=_bg_title, daemon=True).start()

    def _trigger_bg_model_sync(self, *, force: bool = False) -> None:
        with self._lock:
            if self._sync_inflight:
                return
            self._sync_inflight = True

        def _bg() -> None:
            try:
                res = sync_provider_models(force=force)
                if res.get("ok") and res.get("synced"):
                    self._broadcast({
                        "event": "models_updated",
                        "provider": res.get("provider", ""),
                        "count": int(res.get("count") or 0),
                    })
            except Exception:
                pass
            finally:
                with self._lock:
                    self._sync_inflight = False

        threading.Thread(target=_bg, daemon=True).start()

    def _sync_status_file(self) -> None:
        broker = get_tmux_broker()
        lanes = broker.list_lanes()
        busy_lanes = sum(1 for ln in lanes if ln.get("busy"))
        active_res = sum(1 for j in self._research_jobs.values() if j.get("status") in ("processing", "in_progress", "starting"))
        write_runtime_status({
            "worker_pid": os.getpid(),
            "streaming": self._streaming,
            "pending_confirm": len(self._pending_confirms),
            "research_active": active_res,
            "lanes_total": len(lanes),
            "lanes_busy": busy_lanes,
            "session_id": self._session.get("id", ""),
        })

    def _broadcast(self, event: dict[str, Any]) -> None:
        payload = (json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8")
        dead: list[socket.socket] = []
        with self._lock:
            subs = list(self._subscribers)
        for s in subs:
            try:
                s.sendall(payload)
            except OSError:
                dead.append(s)
        if dead:
            with self._lock:
                for d in dead:
                    if d in self._subscribers:
                        self._subscribers.remove(d)
                    try:
                        d.close()
                    except OSError:
                        pass

    def _build_state_snapshot(self) -> dict[str, Any]:
        broker = get_tmux_broker()
        lanes = broker.list_lanes()
        with self._lock:
            return {
                "ok": True,
                "worker_pid": os.getpid(),
                "session": self._session,
                "streaming": self._streaming,
                "streaming_msg": self._streaming_msg,
                "queued_messages": list(self._queued_msgs),
                "queue_editing_id": self._queue_editing_id,
                "pending_confirms": list(self._pending_confirms.values()),
                "research_jobs": list(self._research_jobs.values()),
                "lanes": lanes,
                "usage": dict(self._session_usage),
                "last_error": self._last_error,
            }

    def _pop_resumed_queue_locked(self) -> dict[str, Any] | None:
        """Pop head of queued messages when edit-hold clears after agent finished working."""
        if not self._queue_editing_id and self._queue_resume_after_edit and not self._streaming and self._queued_msgs:
            self._queue_resume_after_edit = False
            popped = self._queued_msgs.pop(0)
            return {
                "cmd": "send",
                "text": popped.get("text", ""),
                "attachments": list(popped.get("attachments") or []),
                "provider_id": popped.get("provider_id") or "",
                "model": popped.get("model") or "",
                "thinking_level": popped.get("thinking_level") or "",
                "tools": popped.get("tools") or {},
                "mode": popped.get("mode") or "chat",
            }
        return None

    def _sleep_cancelable(self, seconds: float, cancel_ev: threading.Event | None) -> bool:
        end = time.monotonic() + max(0.0, seconds)
        while time.monotonic() < end:
            if (cancel_ev and cancel_ev.is_set()) or self._stop_ev.is_set():
                return False
            time.sleep(min(0.15, end - time.monotonic()))
        return True

    def _call_with_failover(
        self,
        provider_id: str,
        fn,
        *,
        cancel_ev: threading.Event | None = None,
        max_api_retries: int = 3,
        max_timeout_retries: int = 2,
        max_net_retries: int = 4,
    ):
        """Dual-budget jittered retry + wired ProviderCooldown + multi-key 429/quota failover."""
        cfg = load_ai_cfg()
        p_cfg = get_provider_cfg(cfg, provider_id)
        allow_fo = bool(p_cfg.get("auto_failover_429", True))
        prov_opt = get_provider_optional(provider_id)
        auth_mode = str(getattr(prov_opt, "auth_mode", "api_key") or "api_key") if prov_opt else "api_key"
        if auth_mode != "api_key":
            opts = p_cfg.get("options") or {}
            ep_or_tok = str(opts.get("base_url") or getattr(prov_opt, "default_base_url", "") or "").strip()
            if auth_mode == "endpoint" and not ep_or_tok:
                raise ProviderError(
                    "No endpoint configured for provider. Set it in Control Center -> Tools & Utilities -> AI Assistant.",
                    kind="auth",
                )
            keys = [{"id": f"prov:{provider_id}", "label": prov_opt.short_name if prov_opt else provider_id, "key": ep_or_tok}]
        else:
            keys = resolve_api_keys_for_request(provider_id, allow_failover=allow_fo)
            if not keys:
                raise ProviderError(
                    "No API key configured. Add an API key in Control Center -> Tools & Utilities -> AI Assistant.",
                    kind="auth",
                )

        # Sort hot keys first (cooldown == 0), cooled-down keys last
        keys.sort(key=lambda k: (1 if self._cooldown.remaining(k["id"]) > 0 else 0))

        api_attempts = 0
        timeout_attempts = 0
        net_attempts = 0
        key_idx = 0
        last_exc: Exception | None = None

        while True:
            if (cancel_ev and cancel_ev.is_set()) or self._stop_ev.is_set():
                raise ProviderError("Cancelled by user", kind="cancelled")

            krec = keys[key_idx % len(keys)]
            try:
                res = fn(krec["key"])
                self._cooldown.record_success(krec["id"])
                return res
            except ProviderError as exc:
                last_exc = exc
                kind = exc.kind

                # Deterministic non-retryable errors: fail fast (context_overflow handled by compaction layer)
                if kind in ("context_overflow", "permanent_4xx", "cancelled"):
                    raise

                # Auth / Quota / Rate-limit: mark cooldown and rotate immediately if another key exists
                if kind in ("rate_limit", "quota", "auth"):
                    if kind == "rate_limit":
                        mark_api_key_429(krec["id"])
                    self._cooldown.record_failure(krec["id"], kind, retry_after_s=exc.retry_after_s)
                    if allow_fo and len(keys) > 1 and (key_idx + 1) < len(keys):
                        key_idx += 1
                        continue
                    if kind in ("auth", "quota"):
                        raise

                # Separate retry budgets (never let offline DNS drops spend API retry budget)
                if kind == "network_unreachable":
                    net_attempts += 1
                    if net_attempts > max_net_retries:
                        raise
                    delay = min(20.0, 2.0 * (2 ** (net_attempts - 1))) * (0.8 + random.random() * 0.4)
                elif kind == "timeout":
                    timeout_attempts += 1
                    if timeout_attempts > max_timeout_retries:
                        raise
                    delay = min(8.0, 2.0 * timeout_attempts) * (0.8 + random.random() * 0.4)
                elif kind in ("rate_limit", "overloaded", "malformed_output", "unknown"):
                    api_attempts += 1
                    if api_attempts > max_api_retries:
                        raise
                    base_d = exc.retry_after_s if exc.retry_after_s > 0 else min(10.0, 1.5 * (2 ** (api_attempts - 1)))
                    delay = min(60.0, base_d) * (0.8 + random.random() * 0.4)
                else:
                    raise

                if not self._sleep_cancelable(delay, cancel_ev):
                    raise ProviderError("Cancelled by user", kind="cancelled") from exc

        raise last_exc or ProviderError("All API retries exhausted")

    def _model_context_limit(self, cfg: dict[str, Any], model: str) -> int:
        for m in get_available_models(cfg):
            if m.get("id") == model and m.get("input_limit"):
                return int(m["input_limit"])
        return 1_048_576

    def _compact_session(
        self,
        prov,
        cfg: dict[str, Any],
        model: str,
        sys_prompt: str,
        cancel_ev: threading.Event | None = None,
    ) -> bool:
        """Non-destructive in-band compaction: hides old messages from agent (`agent_hidden=True`) while keeping UI history."""
        with self._lock:
            active_msgs = [m for m in self._session.get("messages") or [] if not m.get("agent_hidden") and m.get("role") != "error"]
        if len(active_msgs) < 4:
            return False

        # Keep latest user turn to re-issue after checkpoint if the session ends on a user prompt
        tail_user = copy.deepcopy(active_msgs[-1]) if active_msgs[-1].get("role") == "user" else None
        summary_text = ""

        for pct in _MIDDLE_OUT_PCTS:
            pruned = _prune_middle_tool_results(active_msgs, pct)
            pruned.append({
                "id": f"cmp_req_{secrets.token_hex(3)}",
                "role": "user",
                "text": _COMPACTION_PROMPT,
            })
            try:
                chunks: list[str] = []

                def _run_sum(api_key: str) -> str:
                    buf: list[str] = []
                    for ev in prov.stream_chat(
                        api_key,
                        model,
                        pruned,
                        system_prompt=sys_prompt,
                        thinking_level="low",
                        tools={},
                        function_decls=None,
                        cancel_ev=cancel_ev,
                    ):
                        if ev.get("type") == "text":
                            buf.append(str(ev["text"]))
                        elif ev.get("type") == "usage":
                            try:
                                record_usage_db(
                                    self._session.get("id", ""),
                                    model,
                                    int(ev.get("in_tokens") or 0),
                                    int(ev.get("out_tokens") or 0),
                                    int(ev.get("thought_tokens") or 0),
                                    int(ev.get("cached_tokens") or 0),
                                    is_compaction=True,
                                )
                            except Exception:
                                pass
                    return "".join(buf).strip()

                summary_text = self._call_with_failover(prov.id, _run_sum, cancel_ev=cancel_ev, max_api_retries=2)
                if summary_text and "##" in summary_text:
                    break
                if summary_text:
                    break
            except ProviderError as exc:
                if exc.kind == "context_overflow":
                    continue
                return False

        if not summary_text:
            # Deterministic non-LLM emergency checkpoint fallback
            snippets = [
                f"- {m.get('role')}: {str(m.get('text') or '')[:160]}"
                for m in active_msgs[-6:]
                if str(m.get("text") or "").strip()
            ]
            summary_text = "## Objective\nContinuation checkpoint (auto-fallback).\n\n## Active / Pending State\n" + "\n".join(snippets)

        with self._lock:
            for m in self._session.get("messages") or []:
                if not m.get("agent_hidden"):
                    m["agent_hidden"] = True
            ts = int(time.time())
            self._session["messages"].append({
                "id": f"m_cmp_{secrets.token_hex(4)}",
                "role": "user",
                "ts": ts,
                "is_compaction": True,
                "ui_hidden": True,
                "text": f"<conversation-checkpoint>\n{summary_text}\n</conversation-checkpoint>",
            })
            self._session["messages"].append({
                "id": f"m_cmpa_{secrets.token_hex(4)}",
                "role": "assistant",
                "ts": ts,
                "model": model,
                "is_compaction": True,
                "ui_hidden": True,
                "text": "Checkpoint loaded. Continuing with preserved context.",
            })
            if tail_user is not None:
                tail_user["id"] = f"m_re_{secrets.token_hex(4)}"
                tail_user["ui_hidden"] = True
                self._session["messages"].append(tail_user)
            self._last_prompt_tokens = len(summary_text) // 4
            save_session(self._session)
        self._broadcast({"event": "compacted", "summary_chars": len(summary_text)})
        return True

    def _build_function_decls(self, cfg: dict[str, Any]) -> list[dict[str, Any]]:
        """Build deterministically ordered Gemini tool declarations (safe context tools + tmux broker)."""
        decls: list[dict[str, Any]] = [
            {
                "name": "chat_recall",
                "description": (
                    "Search past NC-AI chat sessions using SQLite FTS5 (`query`) or inspect a specific "
                    "past session (`session_id`). Read-only, instant, excludes current session."
                ),
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "query": {"type": "STRING", "description": "Keywords to full-text search across past chats."},
                        "session_id": {"type": "STRING", "description": "Specific session ID to fetch summary messages from."},
                        "limit": {"type": "INTEGER", "description": "Max hits to return (1-15, default 6)."},
                    },
                },
            },
            {
                "name": "load_skill",
                "description": "Load the full Markdown instructions of a system skill listed in Available System Skills.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "name": {"type": "STRING", "description": "Exact skill id (e.g. nightcity_system, nasus_ops)."},
                    },
                    "required": ["name"],
                },
            },
            {
                "name": "memory_manage",
                "description": (
                    "Manage lightweight persistent Markdown notes in `~/.config/ncui/ai/memory/<category>.md` "
                    "(e.g. nightcity, nasus, preferences). Actions: list, read, save, delete."
                ),
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "action": {"type": "STRING", "enum": ["list", "read", "save", "delete"]},
                        "category": {"type": "STRING", "description": "Lowercase category slug [a-z0-9_-]."},
                        "note": {"type": "STRING", "description": "Note content to save/append."},
                        "append": {"type": "BOOLEAN", "description": "Append bullet (true, default) or overwrite (false)."},
                    },
                    "required": ["action"],
                },
            },
        ]

        perms = cfg.get("permissions", {})
        targets: list[str] = []
        if perms.get("local", "off") != "off":
            targets.append("local")
        for h in sorted(discover_ssh_hosts(cfg), key=lambda x: str(x.get("alias") or "")):
            if h["perm"] != "off":
                targets.append(f"ssh:{h['alias']}")
        if targets:
            decls.append({
                "name": "run_in_tmux",
                "description": (
                    "Execute a shell command strictly inside an isolated, user-observable tmux lane "
                    "(`tmux -S ncui-ai`). Use target='local' for the local host or target='ssh:<alias>' "
                    "for an authorized remote SSH host. Multiple calls run concurrently in separate visible lanes."
                ),
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "target": {
                            "type": "STRING",
                            "description": f"Execution target. Allowed: {', '.join(targets)}",
                        },
                        "command": {
                            "type": "STRING",
                            "description": "Single-line shell command to run inside the observable tmux lane.",
                        },
                        "reason": {
                            "type": "STRING",
                            "description": "Short human-readable explanation of what this command checks or does.",
                        },
                    },
                    "required": ["target", "command"],
                },
            })
        decls.sort(key=lambda d: str(d.get("name") or ""))
        return decls

    def _resolve_target_perm(self, cfg: dict[str, Any], target: str) -> str:
        perms = cfg.get("permissions", {})
        if target == "local":
            return str(perms.get("local", "off"))
        if target.startswith("ssh:"):
            alias = target[4:]
            for h in discover_ssh_hosts(cfg):
                if h["alias"] == alias:
                    return str(h.get("perm", "off"))
        return "off"

    def _execute_safe_builtin_tool(self, name: str, call_id: str, args: dict[str, Any], cfg: dict[str, Any]) -> dict[str, Any]:
        """Execute zero-shell built-in context tools (`load_skill`, `chat_recall`, `memory_manage`)."""
        if name == "load_skill":
            sk_name = str(args.get("name") or "").strip()
            skills = list_skills(cfg)
            hit = next((s for s in skills if s["id"] == sk_name or s["title"].lower() == sk_name.lower()), None)
            if not hit:
                avail = ", ".join(sorted(s["id"] for s in skills))
                return {"id": call_id, "name": name, "target": "builtin", "lane": "skill", "exit_code": 1, "denied": False, "output": f"Skill '{sk_name}' not found. Available: {avail}"}
            return {"id": call_id, "name": name, "target": "builtin", "lane": f"skill:{hit['id']}", "exit_code": 0, "denied": False, "output": f"# Skill: {hit['title']}\n\n{hit['content']}"}

        if name == "chat_recall":
            sid = str(args.get("session_id") or "").strip()
            q = str(args.get("query") or "").strip()
            lim = max(1, min(15, int(args.get("limit") or 6)))
            if sid:
                sess = load_session(sid)
                if not sess:
                    return {"id": call_id, "name": name, "target": "builtin", "lane": "recall", "exit_code": 1, "denied": False, "output": f"Session '{sid}' not found."}
                vis = [m for m in sess.get("messages") or [] if not m.get("ui_hidden") and m.get("role") in ("user", "assistant")]
                picked = vis if len(vis) <= 6 else (vis[:3] + [{"role": "ellipsis", "text": f"... ({len(vis) - 6} middle messages omitted) ..."}] + vis[-3:])
                lines = [f"Session `{sess['id']}` — {sess.get('title', '')}"]
                for m in picked:
                    lines.append(f"- [{m.get('role')}]: {scrub_secrets(str(m.get('text') or ''))[:400]}")
                return {"id": call_id, "name": name, "target": "builtin", "lane": "recall", "exit_code": 0, "denied": False, "output": "\n".join(lines)}
            cur_sid = str(self._session.get("id") or "")
            hits = search_messages_fts(q, limit=lim, exclude_session_id=cur_sid)
            if not hits:
                return {"id": call_id, "name": name, "target": "builtin", "lane": "recall", "exit_code": 0, "denied": False, "output": f"No past chat matches for '{q}'."}
            lines = [f"- `{h['session_id']}` ({h['title']}) [{h['role']}]: {scrub_secrets(h['snippet'])}" for h in hits]
            return {"id": call_id, "name": name, "target": "builtin", "lane": "recall", "exit_code": 0, "denied": False, "output": "\n".join(lines)}

        if name == "memory_manage":
            act = str(args.get("action") or "list").strip().lower()
            cat = str(args.get("category") or "").strip().lower()
            if act == "list":
                cats = list_memory_files()
                out = "Memory categories: " + (", ".join(cats) if cats else "(none yet)")
                return {"id": call_id, "name": name, "target": "builtin", "lane": "memory", "exit_code": 0, "denied": False, "output": out}
            if act == "read":
                body = read_memory_file(cat)
                if body is None:
                    return {"id": call_id, "name": name, "target": "builtin", "lane": "memory", "exit_code": 1, "denied": False, "output": f"Memory category '{cat}' not found or invalid."}
                return {"id": call_id, "name": name, "target": "builtin", "lane": "memory", "exit_code": 0, "denied": False, "output": scrub_secrets(body) or "(empty)"}
            if act == "save":
                note = scrub_secrets(str(args.get("note") or ""))
                app = bool(args.get("append", True))
                ok_m, info = save_memory_file(cat, note, append=app)
                record_audit_event("memory", "memory_save", f"{cat}: {note[:80]}", "ok" if ok_m else "err")
                return {"id": call_id, "name": name, "target": "builtin", "lane": "memory", "exit_code": 0 if ok_m else 1, "denied": False, "output": f"Saved memory '{cat}'." if ok_m else info}
            if act == "delete":
                ok_d = delete_memory_file(cat)
                record_audit_event("memory", "memory_delete", cat, "ok" if ok_d else "miss")
                return {"id": call_id, "name": name, "target": "builtin", "lane": "memory", "exit_code": 0 if ok_d else 1, "denied": False, "output": f"Deleted memory '{cat}'." if ok_d else f"Memory '{cat}' not found."}
            return {"id": call_id, "name": name, "target": "builtin", "lane": "memory", "exit_code": 1, "denied": False, "output": f"Unknown memory action '{act}'."}

        return {"id": call_id, "name": name, "target": "builtin", "lane": "", "exit_code": 1, "denied": True, "output": f"Unknown tool '{name}'."}

    def _execute_single_tool_call(
        self,
        tc: dict[str, Any],
        cfg: dict[str, Any],
        cancel_ev: threading.Event,
        loop_guard: LoopGuard | None = None,
    ) -> dict[str, Any]:
        call_id = str(tc.get("id") or secrets.token_hex(4))
        tname, args = repair_tool_call(str(tc.get("name") or "run_in_tmux"), tc.get("args"))
        if tname in ("load_skill", "chat_recall", "memory_manage"):
            return self._execute_safe_builtin_tool(tname, call_id, args, cfg)
        if tname != "run_in_tmux":
            return {"id": call_id, "name": tname, "target": "local", "lane": "", "exit_code": 126, "denied": True, "output": f"Unsupported tool '{tname}'."}
        target = str(args.get("target") or "local").strip()
        cmd = str(args.get("command") or "").strip()
        reason = str(args.get("reason") or "").strip()

        # 1. Wired LoopGuard pre-execution check (identical repeats + ping-pong cycles)
        loop_warn = ""
        if loop_guard is not None:
            lv, lnote = loop_guard.check_before("run_in_tmux", target, cmd)
            if lv == "block":
                record_audit_event(target, "run_in_tmux", cmd, "loop_blocked")
                return {
                    "id": call_id,
                    "name": "run_in_tmux",
                    "target": target,
                    "command": cmd,
                    "lane": "",
                    "exit_code": 126,
                    "denied": True,
                    "output": lnote,
                }
            if lv == "warn":
                loop_warn = f"\n[System: {lnote}]"

        # 2. Algebraic policy evaluation (override base + fallback saved prefixes, fail-closed opaque)
        perm = self._resolve_target_perm(cfg, target)
        saved_pats = [r["pattern"] for r in list_saved_permissions(target)]
        pol = evaluate_command_policy(base_perm=perm, saved_allows=saved_pats, command=cmd)

        if pol["decision"] == "deny":
            record_audit_event(target, "run_in_tmux", cmd, f"denied:{pol['reason'][:40]}")
            return {
                "id": call_id,
                "name": "run_in_tmux",
                "target": target,
                "command": cmd,
                "lane": "",
                "exit_code": 126,
                "denied": True,
                "output": f"{pol['reason']} Do not retry this command.",
            }

        run_readonly_sandbox = bool(pol["readonly_sandbox"])

        if pol["decision"] == "ask":
            ev = threading.Event()
            req_obj = {
                "id": call_id,
                "target": target,
                "command": cmd,
                "reason": reason,
                "dangerous": bool(pol["risk_tags"]),
                "risk_tags": list(pol["risk_tags"]),
                "save_prefix": pol["save_prefix"],
                "perm": perm,
            }
            with self._lock:
                self._pending_confirms[call_id] = req_obj
                self._confirm_events[call_id] = ev
                self._confirm_decisions.pop(call_id, None)
            self._sync_status_file()
            self._broadcast({"event": "tool_confirm", "request": req_obj})

            while not ev.is_set():
                if cancel_ev.is_set() or self._stop_ev.is_set():
                    with self._lock:
                        self._pending_confirms.pop(call_id, None)
                        self._confirm_events.pop(call_id, None)
                    self._sync_status_file()
                    record_audit_event(target, "run_in_tmux", cmd, "cancelled")
                    return {
                        "id": call_id,
                        "name": "run_in_tmux",
                        "target": target,
                        "command": cmd,
                        "lane": "",
                        "exit_code": 130,
                        "denied": True,
                        "output": "Cancelled by user.",
                    }
                ev.wait(timeout=0.2)

            with self._lock:
                dec = self._confirm_decisions.pop(call_id, {"decision": "deny"})
                self._pending_confirms.pop(call_id, None)
                self._confirm_events.pop(call_id, None)
            self._sync_status_file()

            dec_kind = str(dec.get("decision") or "deny")
            if dec_kind == "allow_always" and pol["save_prefix"]:
                save_permission_prefix(target, str(pol["save_prefix"]))
            elif dec_kind != "run":
                guide = str(dec.get("feedback") or "").strip()
                record_audit_event(target, "run_in_tmux", cmd, "user_guided" if guide else "user_denied")
                if guide:
                    return {
                        "id": call_id,
                        "name": "run_in_tmux",
                        "target": target,
                        "command": cmd,
                        "lane": "",
                        "exit_code": 126,
                        "denied": True,
                        "guided": True,
                        "output": f"User declined this command with guidance: {guide}",
                    }
                return {
                    "id": call_id,
                    "name": "run_in_tmux",
                    "target": target,
                    "command": cmd,
                    "lane": "",
                    "exit_code": 126,
                    "denied": True,
                    "abort_turn": True,
                    "output": "Denied by user. Stop and wait for new user instructions.",
                }
            if dec.get("edited_command"):
                cmd = str(dec["edited_command"]).strip()
                ok_v2, v_err2, _ = validate_command(cmd)
                if not ok_v2:
                    record_audit_event(target, "run_in_tmux", cmd, "edited_blocked")
                    return {
                        "id": call_id,
                        "name": "run_in_tmux",
                        "target": target,
                        "command": cmd,
                        "lane": "",
                        "exit_code": 126,
                        "denied": True,
                        "output": v_err2,
                    }

        broker = get_tmux_broker()
        self._broadcast({"event": "lane_starting", "target": target, "command": cmd})
        self._sync_status_file()
        timeout_s = float(cfg.get("permissions", {}).get("command_timeout_s", 120))
        idle_s = float(cfg.get("permissions", {}).get("idle_timeout_s", 45))

        def _on_bg_done(bg_res: dict[str, Any]) -> None:
            record_audit_event(target, "run_in_tmux_bg", cmd, f"exit={bg_res.get('exit_code')}:{bg_res.get('lane', '')}")
            self._sync_status_file()
            self._broadcast({"event": "lane_update", "lanes": broker.list_lanes()})
            self._broadcast({"event": "bg_lane_done", "result": bg_res})
            _notify_desktop(
                f"NC-AI Tmux Done ({bg_res.get('lane', '')})",
                f"exit={bg_res.get('exit_code')} · {cmd[:80]}",
            )

        res = broker.run_command(
            target,
            cmd,
            readonly=run_readonly_sandbox,
            timeout_s=timeout_s,
            idle_timeout_s=idle_s,
            auto_bg=True,
            on_bg_done=_on_bg_done,
            cancel_ev=cancel_ev,
            cfg=cfg,
        )
        self._sync_status_file()
        self._broadcast({"event": "lane_update", "lanes": broker.list_lanes()})

        out_str = scrub_secrets(str(res.get("output") or "(empty result)")) + loop_warn
        rc = int(res.get("exit_code", 1))
        record_audit_event(target, "run_in_tmux", cmd, f"exit={rc}:{res.get('lane', '')}")

        # 3. Wired outcome-aware LoopGuard check
        if loop_guard is not None:
            ov, onote = loop_guard.record_outcome("run_in_tmux", target, cmd, out_str)
            if ov == "block":
                out_str += f"\n[System: {onote}]"

        return {
            "id": call_id,
            "name": "run_in_tmux",
            "target": target,
            "command": cmd,
            "lane": res.get("lane", ""),
            "exit_code": rc,
            "denied": False,
            "output": out_str,
        }

    def _build_turn_context_tail(self, step: int, max_loops: int) -> str:
        """Chronological tail block keeping `systemInstruction` byte-stable for Gemini prompt cache hits."""
        lines = [f"local_time: {time.strftime('%Y-%m-%d %H:%M')}"]
        lanes = get_tmux_broker().list_lanes()
        if lanes:
            lanes_s = ", ".join(
                f"{ln['id']}({ln.get('target', 'local')},{'bg' if ln.get('backgrounded') else ('busy' if ln.get('busy') else 'idle')})"
                for ln in lanes
            )
            lines.append(f"active_tmux_lanes: {lanes_s}")
        if (step + 1) * 2 >= max_loops:
            lines.append(f"<turn-budget>{step + 1}/{max_loops} steps used — synthesize answer soon</turn-budget>")
        live_ctx = read_live_context_md()
        if live_ctx:
            lines.append(f"<live-context-md>\n{scrub_secrets(live_ctx)}\n</live-context-md>")
        return "<turn-context>\n" + "\n".join(lines) + "\n</turn-context>"

    def _inject_turn_context(self, history: list[dict[str, Any]], step: int, max_loops: int) -> list[dict[str, Any]]:
        """Append volatile turn context onto the tail of an outbound history copy (never mutating saved history)."""
        if not history:
            return history
        ctx_block = self._build_turn_context_tail(step, max_loops)
        out = [dict(m) for m in history]
        if out[-1].get("role") == "user":
            base = str(out[-1].get("text") or "").strip()
            out[-1]["text"] = f"{base}\n\n{ctx_block}" if base else ctx_block
        elif out[-1].get("role") == "tool_result":
            prev_note = str(out[-1].get("tail_note") or "").strip()
            out[-1]["tail_note"] = f"{prev_note}\n\n{ctx_block}" if prev_note else ctx_block
        return out

    def _handle_slash_command(self, req: dict[str, Any]) -> tuple[bool, dict[str, Any], str]:
        """Process composer slash commands. Returns `(handled_immediately, possibly_modified_req, goal_desc)`."""
        raw = str(req.get("text") or "").strip()
        if not raw.startswith("/"):
            return False, req, ""
        parts = raw.split(None, 1)
        slash = parts[0].lower()
        rest = parts[1].strip() if len(parts) > 1 else ""

        if slash == "/compact":
            cfg = load_ai_cfg()
            pid_c = str(req.get("provider_id") or cfg["provider"]["active"])
            prov = get_provider(pid_c)
            prefs = get_effective_model_prefs(cfg, prov.id)
            model = str(req.get("model") or prefs["default_model"])
            ok_c = self._compact_session(prov, cfg, model, compose_system_prompt(cfg))
            msg = {
                "id": f"m_{secrets.token_hex(4)}",
                "role": "assistant",
                "ts": int(time.time()),
                "model": model,
                "text": "Conversation compacted into a continuation checkpoint." if ok_c else "Nothing to compact yet (need at least 4 messages).",
            }
            with self._lock:
                self._session["messages"].append(msg)
                save_session(self._session)
            self._broadcast({"event": "message_done", "message": msg})
            self._broadcast({"event": "turn_done", "usage": dict(self._session_usage)})
            return True, req, ""

        if slash in ("/clear", "/incognito"):
            ep = True if slash == "/incognito" else bool(load_ai_cfg()["ui"].get("ephemeral_default", False))
            with self._lock:
                self._session = create_session(ephemeral=ep)
                self._session_usage = {"in_tokens": 0, "out_tokens": 0, "thought_tokens": 0, "cached_tokens": 0}
                self._last_prompt_tokens = 0
                self._last_error = ""
            self._sync_status_file()
            self._broadcast({"event": "session_changed", "session": self._session, "usage": dict(self._session_usage)})
            return True, req, ""

        if slash == "/tmux":
            self._broadcast({"event": "ui_action", "action": "toggle_tmux"})
            return True, req, ""

        if slash == "/goal":
            if not rest:
                return False, req, ""
            mod_req = dict(req)
            mod_req["text"] = rest
            return False, mod_req, rest

        # Skill slash shortcut: `/<skill_id> [prompt]`
        sid = slash[1:]
        cfg = load_ai_cfg()
        sk = next((s for s in list_skills(cfg) if s["id"].lower() == sid), None)
        if sk:
            mod_req = dict(req)
            body = f"<loaded-skill id=\"{sk['id']}\">\n{sk['content']}\n</loaded-skill>\n\n"
            mod_req["text"] = body + (rest or f"Apply skill `{sk['id']}` and summarize how you can help.")
            return False, mod_req, ""

        return False, req, ""

    def _run_chat_turn(self, req: dict[str, Any]) -> None:
        handled, req, goal_desc = self._handle_slash_command(req)
        if handled:
            return
        cfg = load_ai_cfg()
        prov_id = str(req.get("provider_id") or cfg.get("provider", {}).get("active") or "gemini")
        prov = get_provider(prov_id)
        p_cfg = get_provider_cfg(cfg, prov.id)
        prefs = get_effective_model_prefs(cfg, prov.id)
        model = str(req.get("model") or prefs["default_model"])
        thinking_level = str(req.get("thinking_level") or p_cfg.get("thinking_level") or "medium")
        if not prov.get_thinking_levels():
            thinking_level = "off"
        tools = dict(req.get("tools") or {})
        mode = str(req.get("mode") or "chat")
        text = str(req.get("text") or "").strip()
        attachments = list(req.get("attachments") or [])

        cancel_ev = threading.Event()
        with self._lock:
            self._turn_cancel = cancel_ev
            self._streaming = True
            self._last_error = ""
            settle_orphaned_tool_calls(self._session)
            user_msg = {
                "id": f"m_{secrets.token_hex(4)}",
                "role": "user",
                "ts": int(time.time()),
                "text": text,
                "attachments": attachments,
                "mode": mode,
            }
            self._session["messages"].append(user_msg)
            if self._session.get("title") in ("", "New Chat") and text:
                self._session["title"] = text.splitlines()[0][:52]
            save_session(self._session)
        self._sync_status_file()
        self._broadcast({"event": "message_added", "message": user_msg, "session_title": self._session["title"]})

        if mode == "image":
            self._run_image_mode(prov, cfg, text)
            return
        if mode == "deep_research":
            self._run_deep_research_mode(prov, cfg, text)
            return

        guided = bool(tools.get("guided_learning"))
        sys_prompt = compose_system_prompt(cfg, guided_learning=guided, progressive_skills=True)
        fn_decls = self._build_function_decls(cfg)
        ctx_limit = self._model_context_limit(cfg, model)
        compact_threshold = min(int(ctx_limit * _COMPACT_WINDOW_RATIO), _COMPACT_TOKEN_CAP)
        max_loops = 8
        empty_recoveries = 0
        compaction_attempts = 0
        goal_verified = False
        loop_guard = LoopGuard(global_cap=max_loops * 3)

        try:
            for step in range(max_loops):
                if cancel_ev.is_set():
                    break

                # Proactive context compaction check
                with self._lock:
                    est_toks = max(self._last_prompt_tokens, _estimate_messages_tokens(self._session["messages"]))
                if est_toks > compact_threshold and compaction_attempts < 2:
                    compaction_attempts += 1
                    self._compact_session(prov, cfg, model, sys_prompt, cancel_ev=cancel_ev)

                # On final step with tools enabled, force tool_choice="none" keeping tool defs for cache hits
                step_tool_choice = "none" if (step == max_loops - 1 and fn_decls) else ""

                t0 = time.monotonic()
                cur_msg: dict[str, Any] = {
                    "id": f"m_{secrets.token_hex(4)}",
                    "role": "assistant",
                    "ts": int(time.time()),
                    "model": model,
                    "thinking_level": thinking_level,
                    "thought": "",
                    "thought_s": 0.0,
                    "text": "",
                    "code_blocks": [],
                    "images": [],
                    "sources": [],
                    "tool_calls": [],
                }
                with self._lock:
                    self._streaming_msg = cur_msg
                self._broadcast({"event": "stream_start", "message": cur_msg})

                thought_t0: float | None = None
                finish_reason = "STOP"

                def _stream_once(api_key: str):
                    nonlocal thought_t0, finish_reason
                    # Reset partial fields on retry so we never concatenate duplicated streams
                    cur_msg["thought"] = ""
                    cur_msg["text"] = ""
                    cur_msg["code_blocks"] = []
                    cur_msg["sources"] = []
                    cur_msg["tool_calls"] = []
                    thought_t0 = None
                    with self._lock:
                        history = prov.sanitize_history(self._session["messages"], target_model=model)
                    history = self._inject_turn_context(history, step, max_loops)
                    for ev in prov.stream_chat(
                        api_key,
                        model,
                        history,
                        system_prompt=sys_prompt,
                        thinking_level=thinking_level,
                        tools=tools,
                        function_decls=fn_decls,
                        tool_choice=step_tool_choice,
                        cancel_ev=cancel_ev,
                    ):
                        etype = ev.get("type")
                        if etype == "thought":
                            if thought_t0 is None:
                                thought_t0 = time.monotonic()
                            cur_msg["thought"] += ev["text"]
                            cur_msg["thought_s"] = round(time.monotonic() - thought_t0, 1)
                            if ev.get("thought_signature"):
                                cur_msg["thought_signature"] = ev["thought_signature"]
                            self._broadcast({"event": "delta_thought", "id": cur_msg["id"], "text": ev["text"], "thought_s": cur_msg["thought_s"]})
                        elif etype == "text":
                            cur_msg["text"] += ev["text"]
                            if ev.get("thought_signature"):
                                cur_msg["thought_signature"] = ev["thought_signature"]
                            self._broadcast({"event": "delta_text", "id": cur_msg["id"], "text": ev["text"]})
                        elif etype == "code":
                            cur_msg["code_blocks"].append({"kind": "code", "lang": ev["lang"], "text": ev["code"]})
                            self._broadcast({"event": "delta_code", "id": cur_msg["id"], "block": cur_msg["code_blocks"][-1]})
                        elif etype == "code_result":
                            cur_msg["code_blocks"].append({"kind": "result", "outcome": ev["outcome"], "text": ev["output"]})
                            self._broadcast({"event": "delta_code", "id": cur_msg["id"], "block": cur_msg["code_blocks"][-1]})
                        elif etype == "image":
                            saved = self._save_generated_image(cfg, ev["mime"], base64.b64decode(ev["b64"]))
                            if saved:
                                cur_msg["images"].append(saved)
                                self._broadcast({"event": "delta_image", "id": cur_msg["id"], "path": saved})
                        elif etype == "grounding":
                            cur_msg["sources"].extend(ev.get("sources") or [])
                            self._broadcast({"event": "delta_sources", "id": cur_msg["id"], "sources": cur_msg["sources"]})
                        elif etype == "tool_call":
                            cur_msg["tool_calls"].append(ev)
                        elif etype == "usage":
                            u_in = int(ev.get("in_tokens") or 0)
                            u_out = int(ev.get("out_tokens") or 0)
                            u_th = int(ev.get("thought_tokens") or 0)
                            u_ca = int(ev.get("cached_tokens") or 0)
                            with self._lock:
                                self._last_prompt_tokens = u_in or self._last_prompt_tokens
                                self._session_usage["in_tokens"] += u_in
                                self._session_usage["out_tokens"] += u_out
                                self._session_usage["thought_tokens"] += u_th
                                self._session_usage["cached_tokens"] += u_ca
                                sid_now = str(self._session.get("id") or "")
                            try:
                                record_usage_db(sid_now, model, u_in, u_out, u_th, u_ca)
                            except Exception:
                                pass
                            self._broadcast({"event": "usage", "usage": dict(self._session_usage)})
                        elif etype == "done":
                            finish_reason = str(ev.get("finish_reason") or "STOP")

                try:
                    self._call_with_failover(prov_id, _stream_once, cancel_ev=cancel_ev)
                except ProviderError as exc:
                    # Reactive overflow recovery: compact once and re-run this step
                    if exc.kind == "context_overflow" and compaction_attempts < 2:
                        compaction_attempts += 1
                        if self._compact_session(prov, cfg, model, sys_prompt, cancel_ev=cancel_ev):
                            self._call_with_failover(prov_id, _stream_once, cancel_ev=cancel_ev)
                        else:
                            raise
                    else:
                        raise

                if thought_t0 is not None and not cur_msg["thought_s"]:
                    cur_msg["thought_s"] = round(time.monotonic() - t0, 1)

                # Empty or thinking-only turn recovery (up to 2 nudges, never on MAX_TOKENS or cancel)
                has_payload = bool(
                    cur_msg["text"].strip()
                    or cur_msg["tool_calls"]
                    or cur_msg["images"]
                    or cur_msg["code_blocks"]
                )
                if not has_payload and not cancel_ev.is_set() and finish_reason != "MAX_TOKENS" and empty_recoveries < 2:
                    empty_recoveries += 1
                    nudge_txt = (
                        "You produced internal reasoning without a visible reply. Please provide your answer now."
                        if cur_msg["thought"].strip()
                        else "Your previous response was empty. Please answer concisely."
                    )
                    with self._lock:
                        self._streaming_msg = None
                        self._session["messages"].append({
                            "id": f"m_nudge_{secrets.token_hex(3)}",
                            "role": "user",
                            "ts": int(time.time()),
                            "ui_hidden": True,
                            "text": nudge_txt,
                        })
                    continue

                if not has_payload and cancel_ev.is_set():
                    with self._lock:
                        self._streaming_msg = None
                    break

                if not has_payload and not cancel_ev.is_set():
                    cur_msg["text"] = "(No visible response generated by model.)"

                with self._lock:
                    self._session["messages"].append(cur_msg)
                    self._streaming_msg = None
                    save_session(self._session)
                self._broadcast({"event": "message_done", "message": cur_msg})

                tool_calls = cur_msg.get("tool_calls") or []
                if not tool_calls:
                    if cancel_ev.is_set():
                        break
                    # /goal one-shot self-verification nudge before ending turn
                    if goal_desc and not goal_verified and step < max_loops - 1:
                        goal_verified = True
                        with self._lock:
                            self._session["messages"].append({
                                "id": f"m_goal_{secrets.token_hex(3)}",
                                "role": "user",
                                "ts": int(time.time()),
                                "ui_hidden": True,
                                "text": (
                                    f"Goal verification check: verify every requirement of `{goal_desc}`. "
                                    "If anything remains unverified or incomplete, complete it now; otherwise confirm concisely."
                                ),
                            })
                        continue
                    self._maybe_auto_title_session(prov, cfg, model)
                    # Drain next queued message (FIFO, Antigravity style: sends after agent finishes working)
                    # Hold the entire queue if any item is being edited so message order stays intact.
                    nxt_item: dict[str, Any] | None = None
                    q_snap: list[dict[str, Any]] = []
                    cur_ed = ""
                    with self._lock:
                        if self._queued_msgs and step < max_loops - 1:
                            if self._queue_editing_id:
                                self._queue_resume_after_edit = True
                            else:
                                nxt_item = self._queued_msgs.pop(0)
                                q_snap = list(self._queued_msgs)
                                cur_ed = self._queue_editing_id
                    if nxt_item is not None:
                        self._broadcast({"event": "queue_updated", "queued_messages": q_snap, "editing_id": cur_ed})
                        st_msg = {
                            "id": f"m_q_{secrets.token_hex(3)}",
                            "role": "user",
                            "ts": int(time.time()),
                            "text": str(nxt_item.get("text") or ""),
                            "attachments": list(nxt_item.get("attachments") or []),
                            "mode": str(nxt_item.get("mode") or "chat"),
                        }
                        if nxt_item.get("model"):
                            model = str(nxt_item["model"])
                        if nxt_item.get("thinking_level"):
                            thinking_level = str(nxt_item["thinking_level"])
                        if isinstance(nxt_item.get("tools"), dict):
                            tools = dict(nxt_item["tools"])
                        with self._lock:
                            self._session["messages"].append(st_msg)
                            save_session(self._session)
                        self._broadcast({"event": "message_added", "message": st_msg})
                        continue
                    break
                if cancel_ev.is_set():
                    with self._lock:
                        settle_orphaned_tool_calls(self._session)
                        save_session(self._session)
                    break

                # Execute all tool calls in parallel isolated tmux lanes
                max_workers = max(1, min(len(tool_calls), int(cfg["permissions"]["max_parallel_lanes"])))
                results: list[dict[str, Any]] = []
                with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
                    futs = [pool.submit(self._execute_single_tool_call, tc, cfg, cancel_ev, loop_guard) for tc in tool_calls]
                    for fut in futs:
                        results.append(fut.result())

                tr_msg: dict[str, Any] = {
                    "id": f"m_{secrets.token_hex(4)}",
                    "role": "tool_result",
                    "ts": int(time.time()),
                    "tool_results": results,
                }
                with self._lock:
                    self._session["messages"].append(tr_msg)
                    save_session(self._session)
                self._broadcast({"event": "message_added", "message": tr_msg})
                # Decline (no guidance) cleanly stops the turn instead of letting the model loop
                if any(r.get("abort_turn") for r in results):
                    break

        except Exception as exc:
            if isinstance(exc, ProviderError) and exc.kind == "cancelled":
                with self._lock:
                    self._streaming_msg = None
                    settle_orphaned_tool_calls(self._session)
                    save_session(self._session)
            else:
                err_s = scrub_secrets(str(exc))
                if isinstance(exc, ProviderError) and prov.is_model_not_found_error(exc):
                    self._trigger_bg_model_sync(force=True)
                    err_s += " (Model catalog refresh triggered automatically — pick a refreshed model from the selector.)"
                with self._lock:
                    self._last_error = err_s
                    self._streaming_msg = None
                    settle_orphaned_tool_calls(self._session)
                    err_msg = {
                        "id": f"m_{secrets.token_hex(4)}",
                        "role": "error",
                        "ts": int(time.time()),
                        "text": err_s,
                    }
                    self._session["messages"].append(err_msg)
                    save_session(self._session)
                self._broadcast({"event": "error", "message": err_msg, "error": err_s})
        finally:
            next_now_req: dict[str, Any] | None = None
            with self._lock:
                self._streaming = False
                self._streaming_msg = None
                self._turn_cancel = None
                if self._send_now_req is not None:
                    next_now_req = self._send_now_req
                    self._send_now_req = None
            self._sync_status_file()
            self._broadcast({"event": "turn_done", "usage": dict(self._session_usage)})
            if next_now_req is not None:
                threading.Thread(target=self._run_chat_turn, args=(next_now_req,), daemon=True).start()

    def _save_generated_image(self, cfg: dict[str, Any], mime: str, raw: bytes) -> str:
        ext = ".png" if "png" in mime else (".jpg" if "jpeg" in mime or "jpg" in mime else ".webp")
        out_dir = Path(os.path.expanduser(str(cfg.get("tools", {}).get("save_images_dir") or "~/Pictures/nc-ai")))
        out_dir.mkdir(parents=True, exist_ok=True)
        fname = f"nc_ai_{time.strftime('%Y%m%d_%H%M%S')}_{secrets.token_hex(2)}{ext}"
        p = out_dir / fname
        p.write_bytes(raw)
        return str(p)

    def _run_image_mode(self, prov, cfg: dict[str, Any], prompt: str) -> None:
        prefs = get_effective_model_prefs(cfg, prov.id)
        img_model = str(prefs.get("image_model") or "")
        try:
            items = self._call_with_failover(prov.id, lambda k: prov.generate_image(k, img_model, prompt))
            paths = [self._save_generated_image(cfg, m, b) for m, b in items]
            msg = {
                "id": f"m_{secrets.token_hex(4)}",
                "role": "assistant",
                "ts": int(time.time()),
                "model": img_model,
                "text": f"Generated {len(paths)} image(s)." if paths else "No image returned by model.",
                "images": paths,
                "sources": [],
                "code_blocks": [],
            }
            with self._lock:
                self._session["messages"].append(msg)
                save_session(self._session)
            self._broadcast({"event": "message_done", "message": msg})
        except Exception as exc:
            err_msg = {"id": f"m_{secrets.token_hex(4)}", "role": "error", "ts": int(time.time()), "text": str(exc)}
            with self._lock:
                self._last_error = str(exc)
                self._session["messages"].append(err_msg)
                save_session(self._session)
            self._broadcast({"event": "error", "message": err_msg, "error": str(exc)})
        finally:
            with self._lock:
                self._streaming = False
                self._streaming_msg = None
                self._turn_cancel = None
            self._sync_status_file()
            self._broadcast({"event": "turn_done", "usage": dict(self._session_usage)})

    def _run_deep_research_mode(self, prov, cfg: dict[str, Any], prompt: str) -> None:
        prefs = get_effective_model_prefs(cfg, prov.id)
        agent_id = str(prefs.get("deep_research_agent") or "")
        try:
            started = self._call_with_failover(prov.id, lambda k: prov.start_deep_research(k, prompt, agent_id))
            iid = started["id"]
            msg_id = f"m_{secrets.token_hex(4)}"
            sess_id = self._session["id"]
            job = {
                "id": iid,
                "msg_id": msg_id,
                "session_id": sess_id,
                "prompt": prompt[:140],
                "agent": agent_id,
                "status": "in_progress",
                "started_ts": int(time.time()),
            }
            msg = {
                "id": msg_id,
                "role": "assistant",
                "ts": int(time.time()),
                "model": agent_id,
                "research_id": iid,
                "research_status": "in_progress",
                "thought": "",
                "text": f"Deep Research started in background (id: `{iid}`). You may close this window — NC-Bar will notify you when ready.",
                "sources": [],
                "images": [],
                "code_blocks": [],
            }
            with self._lock:
                self._research_jobs[iid] = job
                self._session["messages"].append(msg)
                save_session(self._session)
                self._streaming = False
                self._turn_cancel = None
            self._sync_status_file()
            self._broadcast({"event": "message_done", "message": msg})
            self._broadcast({"event": "research_update", "job": job})
            self._broadcast({"event": "turn_done", "usage": dict(self._session_usage)})
            threading.Thread(target=self._poll_research_bg, args=(prov, iid, sess_id, msg_id, prompt), daemon=True).start()
        except Exception as exc:
            err_msg = {"id": f"m_{secrets.token_hex(4)}", "role": "error", "ts": int(time.time()), "text": str(exc)}
            with self._lock:
                self._last_error = str(exc)
                self._streaming = False
                self._turn_cancel = None
                self._session["messages"].append(err_msg)
                save_session(self._session)
            self._sync_status_file()
            self._broadcast({"event": "error", "message": err_msg, "error": str(exc)})
            self._broadcast({"event": "turn_done", "usage": dict(self._session_usage)})

    def _poll_research_bg(self, prov, iid: str, sess_id: str, msg_id: str, prompt: str) -> None:
        deadline = time.monotonic() + 1800.0
        while not self._stop_ev.is_set() and time.monotonic() < deadline:
            time.sleep(8.0)
            try:
                res = self._call_with_failover(prov.id, lambda k: prov.poll_deep_research(k, iid))
            except Exception as exc:
                res = {"status": "failed", "error": str(exc), "text": "", "thoughts": "", "sources": []}
            st = str(res.get("status") or "in_progress").lower()
            with self._lock:
                if iid in self._research_jobs:
                    self._research_jobs[iid]["status"] = st
            if st in ("completed", "succeeded", "done"):
                report = res.get("text") or "(Empty Deep Research report)"
                cfg = load_ai_cfg()
                save_dir = Path(os.path.expanduser(str(cfg.get("tools", {}).get("save_research_dir") or "~/Documents/nc-ai-research")))
                save_dir.mkdir(parents=True, exist_ok=True)
                slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", prompt[:36]).strip("_") or "report"
                out_md = save_dir / f"{time.strftime('%Y%m%d_%H%M%S')}_{slug}.md"
                try:
                    out_md.write_text(f"# Deep Research: {prompt}\n\n{report}\n", encoding="utf-8")
                    saved_path = str(out_md)
                except OSError:
                    saved_path = ""
                self._update_research_message(sess_id, msg_id, "completed", report, res.get("thoughts", ""), res.get("sources") or [], saved_path)
                self._sync_status_file()
                _notify_desktop("NC-AI Deep Research Ready", prompt[:90])
                _refresh_bar_pill()
                return
            if st in ("failed", "cancelled", "error"):
                err_txt = f"Deep Research failed: {res.get('error') or st}"
                self._update_research_message(sess_id, msg_id, "failed", err_txt, res.get("thoughts", ""), [], "")
                self._sync_status_file()
                _notify_desktop("NC-AI Deep Research Failed", err_txt[:90])
                _refresh_bar_pill()
                return
            if res.get("thoughts"):
                self._update_research_message(sess_id, msg_id, st, "", res["thoughts"], res.get("sources") or [], "")

    def _update_research_message(
        self,
        sess_id: str,
        msg_id: str,
        status: str,
        text: str,
        thoughts: str,
        sources: list[dict[str, str]],
        saved_path: str,
    ) -> None:
        with self._lock:
            target_sess = self._session if self._session.get("id") == sess_id else load_session(sess_id)
            if not target_sess:
                return
            updated_msg = None
            for m in target_sess.get("messages", []):
                if m.get("id") == msg_id:
                    m["research_status"] = status
                    if text:
                        m["text"] = text
                    if thoughts:
                        m["thought"] = thoughts
                    if sources:
                        m["sources"] = sources
                    if saved_path:
                        m["saved_report_path"] = saved_path
                    updated_msg = dict(m)
                    break
            save_session(target_sess)
            job = dict(self._research_jobs.get(msg_id, {}))
        if updated_msg:
            self._broadcast({"event": "message_updated", "message": updated_msg, "job": job})

    def _handle_request(self, conn: socket.socket, req: dict[str, Any]) -> bool:
        """Process one JSON request. Returns True if connection stays open (subscribe)."""
        cmd = str(req.get("cmd") or "").strip()

        if cmd == "subscribe":
            with self._lock:
                self._subscribers.append(conn)
            snap = self._build_state_snapshot()
            snap["event"] = "snapshot"
            conn.sendall((json.dumps(snap, ensure_ascii=False) + "\n").encode("utf-8"))
            return True

        resp: dict[str, Any] = {"ok": True}
        try:
            if cmd == "ping":
                resp = {"ok": True, "pid": os.getpid()}
            elif cmd == "state":
                resp = self._build_state_snapshot()
            elif cmd == "list_sessions":
                resp = {"ok": True, "sessions": list_sessions(limit=40), "active_id": self._session.get("id", "")}
            elif cmd == "new_session":
                ephem = bool(req.get("ephemeral", False))
                with self._lock:
                    self._session = create_session(ephemeral=ephem)
                    self._session_usage = {"in_tokens": 0, "out_tokens": 0, "thought_tokens": 0, "cached_tokens": 0}
                    self._last_prompt_tokens = 0
                    self._last_error = ""
                self._sync_status_file()
                snap = self._build_state_snapshot()
                self._broadcast({"event": "session_changed", "session": self._session, "usage": dict(self._session_usage)})
                resp = snap
            elif cmd == "load_session":
                sid = str(req.get("session_id") or "")
                loaded = load_session(sid)
                if not loaded:
                    resp = {"ok": False, "error": f"Session '{sid}' not found"}
                else:
                    with self._lock:
                        self._session = loaded
                        if settle_orphaned_tool_calls(self._session):
                            save_session(self._session)
                        self._session_usage = {"in_tokens": 0, "out_tokens": 0, "thought_tokens": 0, "cached_tokens": 0}
                        self._last_prompt_tokens = 0
                        self._last_error = ""
                    self._sync_status_file()
                    self._broadcast({"event": "session_changed", "session": self._session, "usage": dict(self._session_usage)})
                    resp = self._build_state_snapshot()
            elif cmd == "delete_session":
                sid = str(req.get("session_id") or "")
                ok_d = delete_session(sid)
                with self._lock:
                    if self._session.get("id") == sid:
                        self._session = create_session(ephemeral=bool(load_ai_cfg()["ui"].get("ephemeral_default", False)))
                        self._broadcast({"event": "session_changed", "session": self._session, "usage": dict(self._session_usage)})
                resp = {"ok": ok_d, "sessions": list_sessions(limit=40)}
            elif cmd == "compact":
                cfg = load_ai_cfg()
                prov = get_provider(str(req.get("provider_id") or cfg["provider"]["active"]))
                prefs = get_effective_model_prefs(cfg, prov.id)
                model = str(req.get("model") or prefs["default_model"])
                ok_c = self._compact_session(prov, cfg, model, compose_system_prompt(cfg))
                resp = {"ok": ok_c}
            elif cmd == "ensure_models_fresh":
                cfg = load_ai_cfg()
                if bool(cfg.get("provider", {}).get("auto_sync_models", True)):
                    self._trigger_bg_model_sync(force=False)
                resp = {"ok": True}
            elif cmd == "sync_models":
                res_s = sync_provider_models(str(req.get("provider_id") or ""), force=True)
                if res_s.get("ok") and res_s.get("synced"):
                    self._broadcast({"event": "models_updated", "provider": res_s.get("provider", ""), "count": int(res_s.get("count") or 0)})
                resp = res_s
            elif cmd == "send":
                with self._lock:
                    if self._streaming:
                        resp = {"ok": False, "error": "Already generating a response"}
                    else:
                        threading.Thread(target=self._run_chat_turn, args=(req,), daemon=True).start()
                        resp = {"ok": True}
            elif cmd in ("steer", "queue_add"):
                st_txt = str(req.get("text") or "").strip()
                atts = list(req.get("attachments") or [])
                if not st_txt and not atts:
                    resp = {"ok": False, "error": "Empty queued message"}
                else:
                    with self._lock:
                        if not self._streaming:
                            send_req = dict(req)
                            send_req["cmd"] = "send"
                            threading.Thread(target=self._run_chat_turn, args=(send_req,), daemon=True).start()
                            resp = {"ok": True, "queued": False}
                        else:
                            qitem = {
                                "id": f"q_{secrets.token_hex(3)}",
                                "text": st_txt,
                                "attachments": atts,
                                "provider_id": str(req.get("provider_id") or ""),
                                "model": str(req.get("model") or ""),
                                "thinking_level": str(req.get("thinking_level") or ""),
                                "tools": dict(req.get("tools") or {}) if isinstance(req.get("tools"), dict) else None,
                                "mode": str(req.get("mode") or "chat"),
                                "ts": int(time.time()),
                            }
                            self._queued_msgs.append(qitem)
                            q_snap = list(self._queued_msgs)
                            cur_ed = self._queue_editing_id
                            self._broadcast({"event": "queue_updated", "queued_messages": q_snap, "editing_id": cur_ed})
                            resp = {"ok": True, "queued": True, "item": qitem, "count": len(q_snap)}
            elif cmd == "queue_hold":
                qid = str(req.get("id") or "").strip()
                resume_req: dict[str, Any] | None = None
                with self._lock:
                    if qid and any(it.get("id") == qid for it in self._queued_msgs):
                        self._queue_editing_id = qid
                    else:
                        self._queue_editing_id = ""
                        resume_req = self._pop_resumed_queue_locked()
                    q_snap = list(self._queued_msgs)
                    cur_ed = self._queue_editing_id
                self._broadcast({"event": "queue_updated", "queued_messages": q_snap, "editing_id": cur_ed})
                if resume_req is not None:
                    threading.Thread(target=self._run_chat_turn, args=(resume_req,), daemon=True).start()
                resp = {"ok": True, "editing_id": cur_ed, "queued_messages": q_snap}
            elif cmd == "queue_edit":
                qid = str(req.get("id") or "")
                new_txt = str(req.get("text") or "").strip()
                resume_req = None
                with self._lock:
                    found = False
                    for idx, it in enumerate(self._queued_msgs):
                        if it.get("id") == qid:
                            if new_txt or it.get("attachments"):
                                it["text"] = new_txt
                            else:
                                self._queued_msgs.pop(idx)
                            found = True
                            break
                    if self._queue_editing_id == qid:
                        self._queue_editing_id = ""
                    resume_req = self._pop_resumed_queue_locked()
                    q_snap = list(self._queued_msgs)
                    cur_ed = self._queue_editing_id
                if found or resume_req is not None:
                    self._broadcast({"event": "queue_updated", "queued_messages": q_snap, "editing_id": cur_ed})
                if resume_req is not None:
                    threading.Thread(target=self._run_chat_turn, args=(resume_req,), daemon=True).start()
                resp = {"ok": found, "queued_messages": q_snap, "editing_id": cur_ed}
            elif cmd == "queue_move":
                qid = str(req.get("id") or "")
                try:
                    delta = int(req.get("delta", 0))
                except (ValueError, TypeError):
                    delta = 0
                moved = False
                with self._lock:
                    for idx, it in enumerate(self._queued_msgs):
                        if it.get("id") == qid:
                            dst = idx + (-1 if delta < 0 else (1 if delta > 0 else 0))
                            if 0 <= dst < len(self._queued_msgs) and dst != idx:
                                self._queued_msgs[idx], self._queued_msgs[dst] = self._queued_msgs[dst], self._queued_msgs[idx]
                                moved = True
                            break
                    q_snap = list(self._queued_msgs)
                    cur_ed = self._queue_editing_id
                if moved:
                    self._broadcast({"event": "queue_updated", "queued_messages": q_snap, "editing_id": cur_ed})
                resp = {"ok": moved, "queued_messages": q_snap}
            elif cmd == "queue_remove":
                qid = str(req.get("id") or "")
                resume_req = None
                with self._lock:
                    before = len(self._queued_msgs)
                    self._queued_msgs = [it for it in self._queued_msgs if it.get("id") != qid]
                    found = len(self._queued_msgs) != before
                    if self._queue_editing_id == qid:
                        self._queue_editing_id = ""
                    resume_req = self._pop_resumed_queue_locked()
                    q_snap = list(self._queued_msgs)
                    cur_ed = self._queue_editing_id
                if found:
                    self._broadcast({"event": "queue_updated", "queued_messages": q_snap, "editing_id": cur_ed})
                if resume_req is not None:
                    threading.Thread(target=self._run_chat_turn, args=(resume_req,), daemon=True).start()
                resp = {"ok": found, "queued_messages": q_snap}
            elif cmd == "queue_send_now":
                qid = str(req.get("id") or "")
                popped: dict[str, Any] | None = None
                with self._lock:
                    for idx, it in enumerate(self._queued_msgs):
                        if it.get("id") == qid:
                            popped = self._queued_msgs.pop(idx)
                            break
                    if self._queue_editing_id == qid:
                        self._queue_editing_id = ""
                    self._queue_resume_after_edit = False
                    q_snap = list(self._queued_msgs)
                    cur_ed = self._queue_editing_id
                    if popped is not None:
                        next_req = {
                            "cmd": "send",
                            "text": popped.get("text", ""),
                            "attachments": list(popped.get("attachments") or []),
                            "provider_id": popped.get("provider_id") or "",
                            "model": popped.get("model") or "",
                            "thinking_level": popped.get("thinking_level") or "",
                            "tools": popped.get("tools") or {},
                            "mode": popped.get("mode") or "chat",
                        }
                        if self._streaming:
                            self._send_now_req = next_req
                            if self._turn_cancel is not None:
                                self._turn_cancel.set()
                            for ev in list(self._confirm_events.values()):
                                ev.set()
                        else:
                            threading.Thread(target=self._run_chat_turn, args=(next_req,), daemon=True).start()
                if popped is not None:
                    self._broadcast({"event": "queue_updated", "queued_messages": q_snap, "editing_id": cur_ed})
                    if self._streaming:
                        get_tmux_broker().interrupt_all()
                resp = {"ok": popped is not None, "queued_messages": q_snap}
            elif cmd == "stop":
                with self._lock:
                    self._send_now_req = None
                    self._queue_resume_after_edit = False
                    if self._turn_cancel is not None:
                        self._turn_cancel.set()
                    for ev in list(self._confirm_events.values()):
                        ev.set()
                get_tmux_broker().interrupt_all()
                resp = {"ok": True}
            elif cmd == "confirm_tool":
                cid = str(req.get("call_id") or "")
                dec = str(req.get("decision") or "deny")
                edited = str(req.get("edited_command") or "")
                feedback = str(req.get("feedback") or "")
                with self._lock:
                    ev = self._confirm_events.get(cid)
                    if ev is not None:
                        self._confirm_decisions[cid] = {"decision": dec, "edited_command": edited, "feedback": feedback}
                        ev.set()
                        resp = {"ok": True}
                    else:
                        resp = {"ok": False, "error": "Pending tool call not found"}
            elif cmd == "audit_status":
                ok_c, cnt, broken = verify_audit_chain()
                resp = {"ok": True, "valid": ok_c, "count": cnt, "broken_seq": broken, "recent": list_recent_audit(15)}
            elif cmd == "saved_perms_list":
                resp = {"ok": True, "rules": list_saved_permissions()}
            elif cmd == "saved_perms_remove":
                resp = {"ok": remove_saved_permission(int(req.get("id") or 0))}
            elif cmd == "saved_perms_clear":
                resp = {"ok": True, "cleared": clear_saved_permissions()}
            elif cmd == "usage_summary":
                resp = {"ok": True, "summary": get_usage_summary_db(int(req.get("days") or 30))}
            elif cmd == "transcribe_voice":
                wav_path = str(req.get("wav_path") or "")
                lang_hint = str(req.get("lang_hint") or "")
                if not wav_path or not os.path.isfile(wav_path):
                    resp = {"ok": False, "error": "Missing audio recording"}
                else:
                    cfg = load_ai_cfg()
                    prov = get_provider(str(req.get("provider_id") or cfg["provider"]["active"]))
                    prefs = get_effective_model_prefs(cfg, prov.id)
                    vmodel = str(prefs.get("voice_model") or prefs.get("default_model") or "")
                    raw_wav = Path(wav_path).read_bytes()
                    txt = self._call_with_failover(
                        prov.id,
                        lambda k: prov.transcribe_audio(k, vmodel, raw_wav, mime="audio/wav", lang_hint=lang_hint),
                    )
                    resp = {"ok": True, "text": txt}
            elif cmd == "system_brief":
                cfg = load_ai_cfg()
                if cfg["permissions"].get("local", "off") != "off":
                    res = get_tmux_broker().run_command(
                        "local",
                        "uname -srm; uptime; free -h; df -h /; systemctl --failed --no-pager --plain",
                        readonly=True,
                        timeout_s=12.0,
                        cfg=cfg,
                    )
                    brief_txt = res.get("output") or _collect_safe_python_brief()
                else:
                    brief_txt = _collect_safe_python_brief()
                resp = {"ok": True, "text": brief_txt}
            elif cmd == "tmux_list":
                resp = {"ok": True, "lanes": get_tmux_broker().list_lanes()}
            elif cmd == "tmux_interrupt_all":
                n = get_tmux_broker().interrupt_all()
                resp = {"ok": True, "count": n, "lanes": get_tmux_broker().list_lanes()}
            elif cmd == "tmux_kill_lane":
                lid = str(req.get("lane_id") or "")
                ok_k = get_tmux_broker().kill_lane(lid)
                self._sync_status_file()
                lanes = get_tmux_broker().list_lanes()
                self._broadcast({"event": "lane_update", "lanes": lanes})
                resp = {"ok": ok_k, "lanes": lanes}
            elif cmd == "tmux_kill_all":
                n = get_tmux_broker().kill_all_lanes()
                self._sync_status_file()
                self._broadcast({"event": "lane_update", "lanes": []})
                resp = {"ok": True, "count": n, "lanes": []}
            elif cmd == "shutdown":
                self._stop_ev.set()
                resp = {"ok": True}
            else:
                resp = {"ok": False, "error": f"Unknown command: {cmd}"}
        except Exception as exc:
            resp = {"ok": False, "error": str(exc)}

        try:
            conn.sendall((json.dumps(resp, ensure_ascii=False) + "\n").encode("utf-8"))
        except OSError:
            pass
        return False

    def _client_thread(self, conn: socket.socket) -> None:
        keep_open = False
        try:
            conn.settimeout(15.0)
            buf = b""
            while b"\n" not in buf and len(buf) < 2 * 1024 * 1024:
                chunk = conn.recv(65536)
                if not chunk:
                    break
                buf += chunk
            line = buf.split(b"\n", 1)[0].decode("utf-8", errors="replace").strip()
            if not line:
                return
            req = json.loads(line)
            if isinstance(req, dict):
                keep_open = self._handle_request(conn, req)
                if keep_open:
                    conn.settimeout(None)
                    while not self._stop_ev.is_set():
                        data = conn.recv(1024)
                        if not data:
                            break
        except Exception:
            pass
        finally:
            if keep_open:
                with self._lock:
                    if conn in self._subscribers:
                        self._subscribers.remove(conn)
            try:
                conn.close()
            except OSError:
                pass

    def serve_forever(self) -> None:
        ensure_runtime_dir()
        if AI_WORKER_SOCK.exists():
            try:
                AI_WORKER_SOCK.unlink()
            except OSError:
                pass
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(str(AI_WORKER_SOCK))
        os.chmod(AI_WORKER_SOCK, 0o600)
        srv.listen(32)
        srv.settimeout(0.5)

        def _sig_handler(*_a):
            self._stop_ev.set()

        signal.signal(signal.SIGTERM, _sig_handler)
        signal.signal(signal.SIGINT, _sig_handler)

        try:
            while not self._stop_ev.is_set():
                try:
                    conn, _ = srv.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break
                threading.Thread(target=self._client_thread, args=(conn,), daemon=True).start()
        finally:
            try:
                srv.close()
            except OSError:
                pass
            try:
                AI_WORKER_SOCK.unlink(missing_ok=True)
            except OSError:
                pass


# ---------------------------------------------------------------------------
# Client Helpers (used by Chat UI, Control Center, and CLI)
# ---------------------------------------------------------------------------

def worker_request(payload: dict[str, Any], timeout: float = 10.0, auto_start: bool = True) -> dict[str, Any]:
    if auto_start:
        ensure_worker_running()
    if not AI_WORKER_SOCK.exists():
        return {"ok": False, "error": "Worker socket unavailable"}
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(timeout)
            s.connect(str(AI_WORKER_SOCK))
            s.sendall((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))
            buf = b""
            while b"\n" not in buf:
                chunk = s.recv(65536)
                if not chunk:
                    break
                buf += chunk
            raw = buf.split(b"\n", 1)[0].decode("utf-8", errors="replace").strip()
            return json.loads(raw) if raw else {"ok": False, "error": "Empty worker response"}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def is_worker_alive() -> bool:
    if not AI_WORKER_SOCK.exists():
        return False
    res = worker_request({"cmd": "ping"}, timeout=0.6, auto_start=False)
    return bool(res.get("ok"))


def ensure_worker_running() -> bool:
    if is_worker_alive():
        return True
    nc_ai_bin = find_bin("nc-ai")
    if nc_ai_bin:
        cmd = [sys.executable, nc_ai_bin, "worker"]
    else:
        cmd = [sys.executable, "-m", "core.ai_worker"]
    try:
        subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            cwd=safe_home_cwd(),
            start_new_session=True,
        )
    except Exception:
        return False
    for _ in range(30):
        time.sleep(0.06)
        if is_worker_alive():
            return True
    return False


if __name__ == "__main__":
    AiWorkerDaemon().serve_forever()
