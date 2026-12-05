#!/usr/bin/env python3
"""Provider-agnostic AI Provider protocol, error classification, history sanitizer, and plugin registry (`nc-ai`).

Providers are discovered dynamically from:
  1. Monorepo packages (`packages/**/share/ai/providers/*.py`, e.g. `nc-ai-gemini`)
  2. System-installed provider packages (`/usr/share/ncui/ai_providers/*.py`)
  3. User drop-in overrides (`~/.local/share/ncui/ai_providers/*.py`)
"""

from __future__ import annotations

import copy
import importlib.util
import json
import mimetypes
import os
import re
import socket
import threading
from pathlib import Path
from typing import Any, Generator

from core.ai_config import AI_PROVIDERS_USER_DIR
from core.paths import find_all_package_files

# ---------------------------------------------------------------------------
# Structured Provider Error Classification
# ---------------------------------------------------------------------------

class ProviderError(RuntimeError):
    def __init__(
        self,
        message: str,
        status_code: int = 0,
        kind: str = "unknown",
        retry_after_s: float = 0.0,
    ) -> None:
        super().__init__(message)
        self.status_code = int(status_code or 0)
        self.kind = str(kind or "unknown")
        self.retry_after_s = max(0.0, min(900.0, float(retry_after_s or 0.0)))


class RateLimitError(ProviderError):
    def __init__(self, message: str, status_code: int = 429, retry_after_s: float = 0.0) -> None:
        super().__init__(message, status_code=status_code, kind="rate_limit", retry_after_s=retry_after_s)


_OVERFLOW_PATTERNS = (
    "exceeds the maximum number of tokens",
    "input token count",
    "maximum context length",
    "context length exceeded",
    "prompt is too long",
    "request payload size exceeds",
    "too many tokens",
    "token limit exceeded",
    "exceeds the context window",
    "content is too large",
)

_OVERFLOW_EXCLUSIONS = (
    "tokens per minute",
    "tokens per day",
    "rate limit",
    "quota",
    "please wait",
    "max_output_tokens",
    "maxoutputtokens",
)

_QUOTA_PATTERNS = (
    "quota exceeded",
    "billing",
    "credit balance",
    "insufficient_quota",
    "account is not active",
    "payment required",
    "free tier",
    "region",
    "location is not supported",
)

_MODEL_GONE_PATTERNS = (
    "is not found for api version",
    "model not found",
    "is no longer available",
    "has been deprecated",
    "does not exist",
    "not supported for generatecontent",
)

_RETRY_AFTER_RE = re.compile(r"retry[- ]?after[:\s]+(\d+(?:\.\d+)?)\s*(ms|s|sec|seconds)?", re.IGNORECASE)
_RETRY_IN_RE = re.compile(r"retry\s+in\s+(\d+(?:\.\d+)?)\s*(ms|s|sec|seconds)?", re.IGNORECASE)
_IMAGE_HYSTERESIS_TRIGGER = 25 * 1024 * 1024
_IMAGE_HYSTERESIS_TARGET = 15 * 1024 * 1024


def parse_retry_after(headers: Any = None, body: str = "") -> float:
    if headers is not None:
        try:
            ra = headers.get("Retry-After") or headers.get("retry-after")
            if ra:
                return max(0.0, min(900.0, float(str(ra).strip())))
        except (ValueError, TypeError):
            pass
    for pat in (_RETRY_AFTER_RE, _RETRY_IN_RE):
        m = pat.search(body or "")
        if m:
            try:
                val = float(m.group(1))
                unit = (m.group(2) or "s").lower()
                if unit == "ms":
                    val /= 1000.0
                return max(0.0, min(900.0, val))
            except ValueError:
                pass
    return 0.0


def is_context_overflow_text(text: str, status_code: int = 0) -> bool:
    if status_code == 413:
        return True
    low = str(text or "").lower()
    if any(ex in low for ex in _OVERFLOW_EXCLUSIONS):
        return False
    return any(p in low for p in _OVERFLOW_PATTERNS)


def _extract_api_error(raw: str) -> str:
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            err = parsed.get("error")
            if isinstance(err, dict) and err.get("message"):
                return str(err["message"])
            if parsed.get("message"):
                return str(parsed["message"])
    except Exception:
        pass
    return raw.strip()[:240]


def classify_http_error(status: int, body: str, headers: Any = None) -> ProviderError:
    """Classify HTTP status + body into deterministic retry/cooldown categories."""
    raw = str(body or "")
    stripped = raw.lstrip()
    if stripped.startswith(("<!DOCTYPE", "<html", "<HTML")):
        return ProviderError(f"HTTP {status}: upstream gateway outage (HTML error page)", status_code=status, kind="overloaded")

    msg = _extract_api_error(raw) or f"HTTP {status}"
    low = f"{msg} {raw}".lower()
    ra = parse_retry_after(headers, raw)

    if is_context_overflow_text(low, status):
        return ProviderError(f"Context overflow (HTTP {status}): {msg}", status_code=status, kind="context_overflow")
    if status == 429:
        return RateLimitError(f"HTTP 429: {msg}", status_code=429, retry_after_s=ra)
    if status == 401:
        return ProviderError(f"HTTP 401 (auth): {msg}", status_code=401, kind="auth")
    if status == 403:
        if any(p in low for p in _QUOTA_PATTERNS) or "resource_exhausted" in low:
            return ProviderError(f"HTTP 403 (quota/billing): {msg}", status_code=403, kind="quota", retry_after_s=ra)
        return ProviderError(f"HTTP 403 (auth): {msg}", status_code=403, kind="auth")
    if status in (408, 504):
        return ProviderError(f"HTTP {status} (timeout): {msg}", status_code=status, kind="timeout", retry_after_s=ra)
    if status in (500, 502, 503, 529):
        return ProviderError(f"HTTP {status} (overloaded): {msg}", status_code=status, kind="overloaded", retry_after_s=ra)
    if 400 <= status < 500:
        return ProviderError(f"HTTP {status}: {msg}", status_code=status, kind="permanent_4xx")
    return ProviderError(f"HTTP {status}: {msg}", status_code=status, kind="unknown")


def classify_network_error(exc: Exception) -> ProviderError:
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return ProviderError(f"Request timed out: {exc}", kind="timeout")
    reason = getattr(exc, "reason", exc)
    if isinstance(reason, (TimeoutError, socket.timeout)):
        return ProviderError(f"Request timed out: {reason}", kind="timeout")
    low = f"{type(reason).__name__} {reason}".lower()
    if isinstance(reason, socket.gaierror) or any(
        tok in low for tok in ("temporary failure in name resolution", "name or service not known", "network is unreachable", "no route to host", "enotfound", "eai_again", "enetunreach", "ehostunreach", "enetdown")
    ):
        return ProviderError(f"Network unreachable: {reason}", kind="network_unreachable")
    return ProviderError(f"Network error: {reason}", kind="overloaded")


# ---------------------------------------------------------------------------
# Shared Idempotent History Sanitizer (Multi-Provider Safe)
# ---------------------------------------------------------------------------

def _estimate_att_media_bytes(att: dict[str, Any]) -> int:
    if att.get("kind") != "file":
        return 0
    fpath = str(att.get("path") or "")
    mime = str(att.get("mime") or mimetypes.guess_type(fpath)[0] or "")
    if not (mime.startswith("image/") or mime == "application/pdf"):
        return 0
    if fpath and os.path.isfile(fpath):
        try:
            return int(os.path.getsize(fpath) * 1.34)
        except OSError:
            return 0
    return 0


def sanitize_chat_history(messages: list[dict[str, Any]], target_model: str = "") -> list[dict[str, Any]]:
    """Pure, idempotent conversation repair pipeline guaranteeing valid provider turn structure."""
    cleaned: list[dict[str, Any]] = []
    for raw in messages or []:
        if not isinstance(raw, dict):
            continue
        if raw.get("agent_hidden"):
            continue
        role = str(raw.get("role") or "")
        if role not in ("user", "assistant", "tool_result"):
            continue
        m = copy.deepcopy(raw)
        if role == "assistant":
            same_model = (not target_model) or (not m.get("model")) or (str(m.get("model")) == target_model)
            if not same_model:
                for tc in m.get("tool_calls") or []:
                    tc.pop("thought_signature", None)
                m.pop("thought_signature", None)
        cleaned.append(m)

    paired: list[dict[str, Any]] = []
    i = 0
    n = len(cleaned)
    while i < n:
        m = cleaned[i]
        role = m["role"]
        if role == "tool_result":
            i += 1
            continue
        if role == "assistant" and (m.get("tool_calls") or []):
            if i + 1 < n and cleaned[i + 1]["role"] == "tool_result":
                tr_msg = cleaned[i + 1]
                raw_trs = tr_msg.get("tool_results") or []
                seen_ids: set[str] = set()
                dedup_trs: list[dict[str, Any]] = []
                for idx, tr in enumerate(raw_trs):
                    tid = str(tr.get("id") or f"idx_{idx}")
                    if tid in seen_ids:
                        continue
                    seen_ids.add(tid)
                    tr_copy = dict(tr)
                    if not str(tr_copy.get("output") or "").strip():
                        tr_copy["output"] = "(empty result)"
                    dedup_trs.append(tr_copy)
                if dedup_trs:
                    paired.append(m)
                    tr_msg["tool_results"] = dedup_trs
                    paired.append(tr_msg)
                    i += 2
                    continue
            if str(m.get("text") or "").strip():
                m["tool_calls"] = []
                paired.append(m)
            i += 1
            continue

        if role == "assistant" and not str(m.get("text") or "").strip() and not (m.get("images") or []) and not (m.get("code_blocks") or []):
            i += 1
            continue
        if role == "user" and not str(m.get("text") or "").strip() and not (m.get("attachments") or []):
            i += 1
            continue
        paired.append(m)
        i += 1

    merged: list[dict[str, Any]] = []
    for m in paired:
        if not merged:
            merged.append(m)
            continue
        prev = merged[-1]
        if prev["role"] == "user" and m["role"] == "user":
            t1, t2 = str(prev.get("text") or "").strip(), str(m.get("text") or "").strip()
            prev["text"] = f"{t1}\n\n{t2}".strip() if (t1 and t2) else (t1 or t2)
            prev["attachments"] = list(prev.get("attachments") or []) + list(m.get("attachments") or [])
            continue
        if prev["role"] == "assistant" and m["role"] == "assistant" and not (prev.get("tool_calls") or []):
            t1, t2 = str(prev.get("text") or "").strip(), str(m.get("text") or "").strip()
            prev["text"] = f"{t1}\n\n{t2}".strip() if (t1 and t2) else (t1 or t2)
            prev["tool_calls"] = list(m.get("tool_calls") or [])
            continue
        merged.append(m)

    while merged and merged[0]["role"] != "user":
        merged.pop(0)

    last_user_idx = max((idx for idx, m in enumerate(merged) if m["role"] == "user"), default=-1)
    media_entries: list[tuple[int, int, int]] = []
    total_media = 0
    for m_idx, m in enumerate(merged):
        if m["role"] != "user" or m_idx == last_user_idx:
            continue
        for a_idx, att in enumerate(m.get("attachments") or []):
            sz = _estimate_att_media_bytes(att)
            if sz > 0:
                media_entries.append((m_idx, a_idx, sz))
                total_media += sz
    if total_media > _IMAGE_HYSTERESIS_TRIGGER:
        for m_idx, a_idx, sz in media_entries:
            if total_media <= _IMAGE_HYSTERESIS_TARGET:
                break
            att = merged[m_idx]["attachments"][a_idx]
            name = str(att.get("name") or "media")
            merged[m_idx]["attachments"][a_idx] = {
                "kind": "text_snippet",
                "name": name,
                "text": f"[Media attachment '{name}' omitted from earlier turn to preserve context budget]",
            }
            total_media -= sz

    return merged


# ---------------------------------------------------------------------------
# Provider Contract
# ---------------------------------------------------------------------------

class ProviderSpec:
    """Extensible interface for NC-UI AI provider packages & drop-in plugins.

    System packages install plugins to `/usr/share/ncui/ai_providers/<id>.py`
    (e.g. `nc-ai-gemini`), and users can drop custom plugins into
    `~/.local/share/ncui/ai_providers/<id>.py`, exporting `PROVIDER = MyProvider()`.
    """

    id: str = "base"
    name: str = "Base"
    short_name: str = "AI"
    env_vars: tuple[str, ...] = ()
    auth_mode: str = "api_key"  # "api_key" | "endpoint" | "none"
    thinking_levels: tuple[str, ...] = ("off", "low", "medium", "high")
    native_tools: tuple[dict[str, Any], ...] = ()
    specialized_slots: tuple[dict[str, Any], ...] = ()
    extra_settings: tuple[dict[str, Any], ...] = ()
    capabilities: dict[str, bool] = {
        "thinking": False,
        "web_search": False,
        "google_search": False,
        "url_context": False,
        "code_execution": False,
        "deep_research": False,
        "image_generation": False,
        "voice_stt": False,
        "files": False,
        "tool_calling": False,
    }

    def has_cap(self, cap: str) -> bool:
        c = self.capabilities or {}
        if c.get(cap):
            return True
        if cap == "web_search":
            return bool(c.get("google_search", False))
        if cap == "google_search":
            return bool(c.get("web_search", False))
        return False

    def get_native_tools(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for item in self.native_tools or ():
            cap = str(item.get("cap") or "").strip()
            if not cap or self.has_cap(cap):
                out.append(dict(item))
        return out

    def get_specialized_slots(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for item in self.specialized_slots or ():
            cap = str(item.get("cap") or "").strip()
            if not cap or self.has_cap(cap):
                out.append(dict(item))
        return out

    def get_thinking_levels(self) -> tuple[str, ...]:
        if not self.has_cap("thinking"):
            return ()
        return tuple(self.thinking_levels or ())

    def fallback_models(self) -> list[dict[str, Any]]:
        return []

    def list_models(self, api_key: str) -> list[dict[str, Any]]:
        raise NotImplementedError

    def pick_recommended_models(self, models: list[dict[str, Any]]) -> dict[str, Any]:
        chat = [m for m in models if not m.get("image")]
        imgs = [m for m in models if m.get("image")]
        pinned = [m["id"] for m in chat[:4]]
        return {
            "default_model": pinned[0] if pinned else "",
            "pinned_models": pinned,
            "image_model": imgs[0]["id"] if imgs else "",
            "voice_model": pinned[0] if pinned else "",
            "deep_research_agent": "",
        }

    def sanitize_history(self, messages: list[dict[str, Any]], target_model: str = "") -> list[dict[str, Any]]:
        return sanitize_chat_history(messages, target_model=target_model)

    def is_model_not_found_error(self, exc: ProviderError) -> bool:
        if exc.status_code == 404:
            return True
        low = str(exc).lower()
        return any(pat in low for pat in _MODEL_GONE_PATTERNS)

    def stream_chat(
        self,
        api_key: str,
        model: str,
        messages: list[dict[str, Any]],
        *,
        system_prompt: str = "",
        thinking_level: str = "medium",
        tools: dict[str, bool] | None = None,
        function_decls: list[dict[str, Any]] | None = None,
        tool_choice: str = "",
        max_output_tokens: int | None = None,
        cancel_ev: threading.Event | None = None,
    ) -> Generator[dict[str, Any], None, None]:
        raise NotImplementedError

    def generate_image(self, api_key: str, model: str, prompt: str) -> list[tuple[str, bytes]]:
        raise ProviderError(f"{self.name} does not support image generation", kind="permanent_4xx")

    def transcribe_audio(self, api_key: str, model: str, audio_bytes: bytes, mime: str = "audio/wav", lang_hint: str = "") -> str:
        raise ProviderError(f"{self.name} does not support voice transcription", kind="permanent_4xx")

    def start_deep_research(self, api_key: str, prompt: str, agent: str) -> dict[str, Any]:
        raise ProviderError(f"{self.name} does not support Deep Research", kind="permanent_4xx")

    def poll_deep_research(self, api_key: str, interaction_id: str) -> dict[str, Any]:
        raise ProviderError(f"{self.name} does not support Deep Research", kind="permanent_4xx")


# ---------------------------------------------------------------------------
# Dynamic Provider Registry (Monorepo + /usr/share/ncui/ai_providers + User)
# ---------------------------------------------------------------------------

_PROVIDERS: dict[str, ProviderSpec] = {}
_PLUGINS_LOADED = False
_REG_LOCK = threading.RLock()


def _iter_provider_dirs() -> list[Path]:
    dirs: list[Path] = []
    seen: set[str] = set()

    def _add(p: Path) -> None:
        if p.is_dir():
            rp = str(p.resolve())
            if rp not in seen:
                seen.add(rp)
                dirs.append(Path(rp))

    # 1. System-installed split packages (`nc-ai-gemini`, etc.) — lowest precedence
    _add(Path("/usr/share/ncui/ai_providers"))
    # 2. Monorepo dev packages (`packages/nc-ui-tools/nc-ai-*/share/ai/providers`) — overrides system in dev
    for hit in find_all_package_files("share", "ai", "providers"):
        _add(Path(hit))
    # 3. User drop-in overrides (`~/.local/share/ncui/ai_providers`) — highest precedence
    _add(AI_PROVIDERS_USER_DIR)
    return dirs


def discover_providers(force: bool = False) -> dict[str, ProviderSpec]:
    global _PLUGINS_LOADED
    with _REG_LOCK:
        if _PLUGINS_LOADED and not force:
            return dict(_PROVIDERS)
        _PROVIDERS.clear()
        _PLUGINS_LOADED = True
        for pdir in _iter_provider_dirs():
            for f in sorted(pdir.glob("*.py")):
                if f.name.startswith("_"):
                    continue
                try:
                    spec = importlib.util.spec_from_file_location(f"nc_ai_prov_{f.stem}", str(f))
                    if not spec or not spec.loader:
                        continue
                    mod = importlib.util.module_from_spec(spec)
                    spec.loader.exec_module(mod)
                    prov = getattr(mod, "PROVIDER", None)
                    if isinstance(prov, ProviderSpec) and prov.id:
                        _PROVIDERS[prov.id] = prov
                except Exception:
                    continue
        return dict(_PROVIDERS)


def get_provider(provider_id: str = "") -> ProviderSpec:
    provs = discover_providers()
    if provider_id and provider_id in provs:
        return provs[provider_id]
    if provs:
        return next(iter(provs.values()))
    raise ProviderError(
        "No AI provider plugin installed. Install `nc-ai-gemini` or add a provider plugin to ~/.local/share/ncui/ai_providers/.",
        kind="auth",
    )


def get_provider_optional(provider_id: str = "") -> ProviderSpec | None:
    provs = discover_providers()
    if provider_id and provider_id in provs:
        return provs[provider_id]
    if provs:
        return next(iter(provs.values()))
    return None
