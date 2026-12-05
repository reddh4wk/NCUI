#!/usr/bin/env python3
"""Google Gemini Provider Plugin for NC-UI AI Assistant (`nc-ai-gemini`).

Installed to `/usr/share/ncui/ai_providers/gemini.py` (or discovered from monorepo
`packages/nc-ui-tools/nc-ai-gemini/share/ai/providers/gemini.py`).

Features:
- Live paginated `/v1beta/models` catalog discovery with dynamic generation/tier ranking & auto-pinning
- Gemini Survival Kit: schema sanitizer ($defs/cycles/nullable/items), functionCall buffering until
  finishReason (MAX_TOKENS guard), `skip_thought_signature_validator` sentinel (Gemini 3+), call-ID dedup,
  thinkingBudget clamping, 600s SSE timeout, split-JSON accumulation, CONTINUATION resume,
  MALFORMED_FUNCTION_CALL retry, Files API resumable upload, Voice STT, Image Gen & Deep Research.
"""

from __future__ import annotations

import base64
import copy
import http.client
import json
import mimetypes
import os
import re
import secrets
import socket
import ssl
import threading
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Generator

from core.ai_providers import (
    ProviderError,
    ProviderSpec,
    classify_http_error,
    classify_network_error,
    sanitize_chat_history,
)

_GEMINI_BASE = "https://generativelanguage.googleapis.com"
_SSL_CTX = ssl.create_default_context()
_INLINE_FILE_LIMIT = 12 * 1024 * 1024  # 12 MiB inline, larger via Files API
_GEMINI_SSE_TIMEOUT_S = 600.0          # 10 min header/stream timeout for deep Gemini Pro thinking
_SKIP_SIG_SENTINEL = "skip_thought_signature_validator"

_SCHEMA_DROP_KEYS = frozenset({
    "$schema", "$id", "$comment", "$defs", "definitions",
    "additionalProperties", "default", "const", "examples", "title", "format",
})

# Minimal offline bootstrap list ONLY used before the very first API sync (never overrides live API)
_GEMINI_FALLBACK_MODELS: list[dict[str, Any]] = [
    {"id": "gemini-2.5-flash", "short": "2.5 Flash", "label": "Gemini 2.5 Flash", "tier": "flash", "gen": [2, 5], "preview": False, "thinking": True, "vision": True, "image": False, "input_limit": 1_048_576, "output_limit": 65_536},
    {"id": "gemini-2.5-pro", "short": "2.5 Pro", "label": "Gemini 2.5 Pro", "tier": "pro", "gen": [2, 5], "preview": False, "thinking": True, "vision": True, "image": False, "input_limit": 1_048_576, "output_limit": 65_536},
    {"id": "gemini-2.5-flash-lite", "short": "2.5 Lite", "label": "Gemini 2.5 Flash-Lite", "tier": "lite", "gen": [2, 5], "preview": False, "thinking": True, "vision": True, "image": False, "input_limit": 1_048_576, "output_limit": 65_536},
    {"id": "gemini-2.5-flash-image", "short": "2.5 Image", "label": "Gemini 2.5 Flash Image", "tier": "image", "gen": [2, 5], "preview": False, "thinking": False, "vision": True, "image": True, "input_limit": 65_536, "output_limit": 8_192},
]

_SKIP_MODEL_SUBSTRINGS = (
    "embedding", "aqa", "bisociative", "learnlm", "gemini-1.0", "gemini-1.5",
    "veo-", "lyria-", "robotics", "computer-use", "-tts", "-live", "native-audio",
    "bison", "gecko", "tunedmodels/", "-customtools", "antigravity-",
)
_DATED_SNAPSHOT_RE = re.compile(r"-(?:00\d|exp-\d{4}|preview-\d{2}-\d{4})$", re.IGNORECASE)
_GEN_RE = re.compile(r"(?:gemini|imagen)-(\d+)(?:\.(\d+))?", re.IGNORECASE)


def normalize_gemini_schema(
    schema: Any,
    defs: dict[str, Any] | None = None,
    seen_refs: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """Normalize a JSON Schema for Gemini `functionDeclarations` (inline $defs, break cycles, nullable, items)."""
    if not isinstance(schema, dict):
        return {"type": "STRING"}
    root_defs = dict(defs or {})
    for dk in ("$defs", "definitions"):
        if isinstance(schema.get(dk), dict):
            root_defs.update(schema[dk])

    ref = schema.get("$ref")
    if isinstance(ref, str) and ref.startswith("#/"):
        if ref in seen_refs:
            return {"type": "OBJECT"}
        parts = ref[2:].split("/")
        target: Any = None
        if len(parts) == 2 and parts[0] in ("$defs", "definitions"):
            target = root_defs.get(parts[1])
        if isinstance(target, dict):
            return normalize_gemini_schema(target, root_defs, seen_refs | {ref})
        return {"type": "OBJECT"}

    for comb in ("anyOf", "oneOf"):
        variants = schema.get(comb)
        if isinstance(variants, list) and variants:
            non_null = [v for v in variants if not (isinstance(v, dict) and str(v.get("type", "")).lower() == "null")]
            has_null = len(non_null) < len(variants)
            if non_null:
                out = normalize_gemini_schema(non_null[0], root_defs, seen_refs)
                if has_null:
                    out["nullable"] = True
                if schema.get("description") and not out.get("description"):
                    out["description"] = str(schema["description"])
                return out

    out: dict[str, Any] = {}
    nullable = bool(schema.get("nullable", False))
    raw_type = schema.get("type")
    if isinstance(raw_type, list):
        non_null_t = [str(x).lower() for x in raw_type if str(x).lower() != "null"]
        if len(non_null_t) < len(raw_type):
            nullable = True
        raw_type = non_null_t[0] if non_null_t else "string"

    if isinstance(raw_type, str) and raw_type.strip():
        out["type"] = raw_type.strip().upper()
    elif "properties" in schema:
        out["type"] = "OBJECT"
    elif "items" in schema:
        out["type"] = "ARRAY"
    else:
        out["type"] = "STRING"

    if nullable:
        out["nullable"] = True
    if schema.get("description"):
        out["description"] = str(schema["description"])
    if isinstance(schema.get("enum"), list) and schema["enum"]:
        out["enum"] = [str(x) for x in schema["enum"]]

    if out["type"] == "OBJECT":
        props_in = schema.get("properties")
        props_out: dict[str, Any] = {}
        if isinstance(props_in, dict):
            for k, v in props_in.items():
                props_out[str(k)] = normalize_gemini_schema(v, root_defs, seen_refs)
        out["properties"] = props_out
        req_in = schema.get("required")
        if isinstance(req_in, list):
            req_clean = [str(r) for r in req_in if str(r) in props_out]
            if req_clean:
                out["required"] = req_clean
    elif out["type"] == "ARRAY":
        items_in = schema.get("items")
        if isinstance(items_in, list) and items_in:
            out["items"] = normalize_gemini_schema(items_in[0], root_defs, seen_refs)
        elif isinstance(items_in, dict):
            out["items"] = normalize_gemini_schema(items_in, root_defs, seen_refs)
        else:
            out["items"] = {"type": "STRING"}

    for k, v in schema.items():
        if k in _SCHEMA_DROP_KEYS or k in ("type", "nullable", "description", "enum", "properties", "required", "items", "$ref", "anyOf", "oneOf"):
            continue
        if isinstance(v, (int, float)) and k in ("minimum", "maximum", "minItems", "maxItems"):
            out[k] = v
    return out


def _gemini_gen_tuple(model_id: str) -> tuple[int, int]:
    m = _GEN_RE.search(str(model_id or "").lower())
    if not m:
        return (0, 0)
    return (int(m.group(1)), int(m.group(2) or 0))


def _is_gemini_v3_plus(model_id: str) -> bool:
    return _gemini_gen_tuple(model_id)[0] >= 3


def _classify_gemini_tier(model_id: str) -> str:
    low = model_id.lower()
    if "deep-research" in low:
        return "research"
    if "transcribe" in low:
        return "voice"
    if "image" in low or low.startswith("imagen") or "nano-banana" in low:
        return "image"
    if "lite" in low:
        return "lite"
    if "flash" in low:
        return "flash"
    if "pro" in low or "ultra" in low:
        return "pro"
    if low.startswith("gemma"):
        return "gemma"
    return "other"


def _short_gemini_label(model_id: str) -> str:
    s = re.sub(r"^models/", "", model_id)
    s = re.sub(r"^gemini-", "", s)
    s = re.sub(r"-preview(-\d{2}-\d{4})?$", "", s)
    s = re.sub(r"-exp(-\d{4})?$", "", s)
    if s.endswith("-latest"):
        s = s[:-7] + "-latest"
    parts = [p for p in s.split("-") if p]
    out = []
    for p in parts[:3]:
        out.append(p if p[0].isdigit() else p.capitalize())
    return " ".join(out) or model_id


def _http_json(
    method: str,
    url: str,
    api_key: str,
    body: dict[str, Any] | None = None,
    timeout: float = 45.0,
) -> dict[str, Any]:
    headers = {
        "x-goog-api-key": api_key,
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_SSL_CTX) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as exc:
        err_body = ""
        try:
            err_body = exc.read().decode("utf-8", errors="replace")
        except Exception:
            pass
        raise classify_http_error(exc.code, err_body, headers=exc.headers) from exc
    except (urllib.error.URLError, TimeoutError, socket.timeout, OSError) as exc:
        raise classify_network_error(exc) from exc


class GeminiProvider(ProviderSpec):
    id = "gemini"
    name = "Google Gemini"
    short_name = "Gemini"
    env_vars = ("GEMINI_API_KEY", "GOOGLE_API_KEY")
    auth_mode = "api_key"
    thinking_levels = ("off", "low", "medium", "high")
    capabilities = {
        "thinking": True,
        "web_search": True,
        "google_search": True,
        "url_context": True,
        "code_execution": True,
        "deep_research": True,
        "image_generation": True,
        "voice_stt": True,
        "files": True,
        "tool_calling": True,
    }
    native_tools = (
        {
            "id": "google_search",
            "label_key": "cc_ai.tool_search",
            "menu_label_key": "cc_ai.chat_menu_search",
            "icon": "\uf002",
            "cap": "google_search",
            "kind": "toggle",
            "default": False,
        },
        {
            "id": "url_context",
            "label_key": "cc_ai.tool_url",
            "menu_label_key": "cc_ai.chat_menu_url",
            "icon": "\uf0c1",
            "cap": "url_context",
            "kind": "toggle",
            "default": True,
        },
        {
            "id": "code_execution",
            "label_key": "cc_ai.tool_code",
            "menu_label_key": "cc_ai.chat_menu_code",
            "icon": "\uf121",
            "cap": "code_execution",
            "kind": "toggle",
            "default": False,
        },
        {
            "id": "image",
            "label_key": "cc_ai.chat_menu_image",
            "menu_label_key": "cc_ai.chat_menu_image",
            "icon": "\uf03e",
            "cap": "image_generation",
            "kind": "mode",
            "default": False,
        },
        {
            "id": "deep_research",
            "label_key": "cc_ai.chat_menu_research",
            "menu_label_key": "cc_ai.chat_menu_research",
            "icon": "\uf5d2",
            "cap": "deep_research",
            "kind": "mode",
            "default": False,
        },
    )
    specialized_slots = (
        {
            "key": "image_model",
            "label_key": "cc_ai.kv_image_model",
            "cap": "image_generation",
            "placeholder": "gemini-2.5-flash-image",
        },
        {
            "key": "voice_model",
            "label_key": "cc_ai.kv_voice_model",
            "cap": "voice_stt",
            "placeholder": "gemini-2.5-flash",
        },
        {
            "key": "deep_research_agent",
            "label_key": "cc_ai.kv_dr_agent",
            "cap": "deep_research",
            "placeholder": "deep-research-pro-preview-12-2025",
        },
    )

    def fallback_models(self) -> list[dict[str, Any]]:
        return [dict(m) for m in _GEMINI_FALLBACK_MODELS]

    def normalize_raw_models(self, raw_models: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Filter, deduplicate, and rank raw `/v1beta/models` payloads newest-first."""
        raw_ids: set[str] = set()
        candidates: list[tuple[str, dict[str, Any]]] = []
        for m in raw_models:
            if not isinstance(m, dict):
                continue
            methods = set(m.get("supportedGenerationMethods") or [])
            if "generateContent" not in methods and "predict" not in methods:
                continue
            raw_name = str(m.get("name") or "")
            mid = raw_name[len("models/"):] if raw_name.startswith("models/") else raw_name
            low = mid.lower()
            if not mid or mid in raw_ids:
                continue
            if any(skip in low for skip in _SKIP_MODEL_SUBSTRINGS):
                continue
            raw_ids.add(mid)
            candidates.append((mid, m))

        # Drop dated snapshots (`-001`, `-preview-05-20`, `-exp-0827`) if a clean canonical alias exists
        out: list[dict[str, Any]] = []
        for mid, m in candidates:
            low = mid.lower()
            if _DATED_SNAPSHOT_RE.search(low):
                canonical = _DATED_SNAPSHOT_RE.sub("", mid)
                if canonical in raw_ids or f"{canonical}-preview" in raw_ids:
                    continue
            gen = _gemini_gen_tuple(mid)
            tier = _classify_gemini_tier(mid)
            is_img = (tier == "image")
            is_preview = ("preview" in low) or ("exp" in low)
            is_latest = low.endswith("-latest")
            supports_think = (
                bool(m.get("thinking"))
                or (gen >= (2, 5))
                or ("thinking" in low)
                or (is_latest and tier in ("pro", "flash", "lite"))
            ) and tier not in ("image", "gemma", "voice", "research")
            out.append({
                "id": mid,
                "short": _short_gemini_label(mid),
                "label": str(m.get("displayName") or mid),
                "tier": tier,
                "gen": [gen[0], gen[1]],
                "preview": is_preview,
                "latest_alias": is_latest,
                "thinking": supports_think,
                "vision": tier not in ("gemma", "voice", "research"),
                "image": is_img,
                "input_limit": int(m.get("inputTokenLimit") or 1_048_576),
                "output_limit": int(m.get("outputTokenLimit") or 65_536),
            })

        if not out:
            return self.fallback_models()

        tier_order = {"other": 0, "pro": 1, "flash": 2, "lite": 3, "gemma": 4, "voice": 5, "research": 6, "image": 7}
        out.sort(
            key=lambda x: (
                1 if x["tier"] in ("image", "voice", "research") else 0,
                1 if x["tier"] == "gemma" else 0,
                -(x["gen"][0] * 100 + x["gen"][1]),
                1 if x["preview"] else 0,
                1 if x["latest_alias"] else 0,
                tier_order.get(x["tier"], 3),
                x["id"],
            )
        )
        return out

    def list_models(self, api_key: str) -> list[dict[str, Any]]:
        """Fetch ALL pages from Gemini `/v1beta/models` (following nextPageToken) and rank dynamically."""
        all_raw: list[dict[str, Any]] = []
        page_token = ""
        for _ in range(10):
            qs = "pageSize=100"
            if page_token:
                qs += "&pageToken=" + urllib.parse.quote(page_token, safe="")
            url = f"{_GEMINI_BASE}/v1beta/models?{qs}"
            data = _http_json("GET", url, api_key, timeout=20.0)
            batch = data.get("models") or []
            if isinstance(batch, list):
                all_raw.extend(batch)
            page_token = str(data.get("nextPageToken") or "").strip()
            if not page_token:
                break
        return self.normalize_raw_models(all_raw)

    def pick_recommended_models(self, models: list[dict[str, Any]]) -> dict[str, Any]:
        """Generation-first auto-curation: surfaces the newest major generation lineup (e.g. Gemini 4) without hardcoded versions."""
        chat_models = [
            m for m in models
            if m.get("tier") not in ("image", "gemma", "voice", "research")
            and "omni" not in m["id"].lower()
            and not m.get("latest_alias")
        ]
        img_models = [m for m in models if m.get("image")]
        voice_models = [m for m in models if m.get("tier") == "voice"]
        dr_models = [m for m in models if m.get("tier") == "research"]

        def _gen_score(m: dict[str, Any]) -> int:
            g = m.get("gen") or [0, 0]
            return int(g[0]) * 100 + int(g[1])

        def _gen_major(m: dict[str, Any]) -> int:
            g = m.get("gen") or [0, 0]
            return int(g[0])

        # Ordering inside a codename generation (matches Gemini Web: everyday -> deep analysis -> coding -> extras)
        _family_hint = {"hydrogen": 0, "neon": 1, "carbon": 2, "argon": 3, "flash": 0, "pro": 1, "lite": 2}

        def _within_gen_key(m: dict[str, Any]) -> tuple[Any, ...]:
            low = m["id"].lower()
            hint = 9
            for tok, rank in _family_hint.items():
                if tok in low:
                    hint = rank
                    break
            return (
                1 if m.get("preview") else 0,
                -_gen_score(m),
                -int(m.get("output_limit") or 0),
                hint,
                m["id"],
            )

        pinned: list[str] = []
        top_major = max((_gen_major(m) for m in chat_models), default=0)
        top_gen = [m for m in chat_models if _gen_major(m) == top_major]
        top_stable = [m for m in top_gen if not m.get("preview")]
        top_pool = top_stable if len(top_stable) >= 3 else top_gen
        top_pool.sort(key=_within_gen_key)

        for m in top_pool[:4]:
            if m["id"] not in pinned:
                pinned.append(m["id"])

        # If newest major generation has <3 models (e.g. early single-model preview), backfill from previous stable gen
        if len(pinned) < 3:
            prev_stable = [m for m in chat_models if _gen_major(m) < top_major and not m.get("preview")]
            for tier in ("flash", "pro", "lite"):
                cands = [m for m in prev_stable if m.get("tier") == tier and m["id"] not in pinned]
                cands.sort(key=lambda m: (-_gen_score(m), m["id"]))
                if cands and len(pinned) < 4:
                    pinned.append(cands[0]["id"])

        if not pinned and chat_models:
            pinned = [m["id"] for m in chat_models[:4]]

        default_model = pinned[0] if pinned else "gemini-2.5-flash"
        img_models.sort(key=lambda m: (0 if "gemini" in m["id"].lower() else 1, -_gen_score(m), 1 if m.get("preview") else 0, m["id"]))
        image_model = img_models[0]["id"] if img_models else "gemini-2.5-flash-image"
        voice_models.sort(key=lambda m: (-_gen_score(m), m["id"]))
        voice_model = voice_models[0]["id"] if voice_models else default_model
        dr_models.sort(key=lambda m: (0 if "max" in m["id"].lower() else 1, m["id"]))
        dr_agent = dr_models[0]["id"] if dr_models else "deep-research-pro-preview-12-2025"

        return {
            "default_model": default_model,
            "pinned_models": pinned[:4],
            "image_model": image_model,
            "voice_model": voice_model,
            "deep_research_agent": dr_agent,
        }

    def upload_file(self, api_key: str, path: str, mime: str = "") -> dict[str, str]:
        p = Path(path)
        raw = p.read_bytes()
        mtype = mime or mimetypes.guess_type(str(p))[0] or "application/octet-stream"
        init_url = f"{_GEMINI_BASE}/upload/v1beta/files"
        init_body = json.dumps({"file": {"display_name": p.name}}).encode("utf-8")
        init_req = urllib.request.Request(
            init_url,
            data=init_body,
            headers={
                "x-goog-api-key": api_key,
                "X-Goog-Upload-Protocol": "resumable",
                "X-Goog-Upload-Command": "start",
                "X-Goog-Upload-Header-Content-Length": str(len(raw)),
                "X-Goog-Upload-Header-Content-Type": mtype,
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(init_req, timeout=30.0, context=_SSL_CTX) as resp:
                upload_url = resp.headers.get("X-Goog-Upload-URL") or resp.headers.get("x-goog-upload-url")
        except urllib.error.HTTPError as exc:
            raise classify_http_error(exc.code, "", headers=exc.headers) from exc
        if not upload_url:
            raise ProviderError("Missing resumable upload URL from Gemini Files API", kind="overloaded")

        put_req = urllib.request.Request(
            upload_url,
            data=raw,
            headers={
                "Content-Length": str(len(raw)),
                "X-Goog-Upload-Offset": "0",
                "X-Goog-Upload-Command": "upload, finalize",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(put_req, timeout=120.0, context=_SSL_CTX) as resp:
                info = json.loads(resp.read().decode("utf-8", errors="replace"))
        except urllib.error.HTTPError as exc:
            raise classify_http_error(exc.code, "", headers=exc.headers) from exc

        fobj = info.get("file") if isinstance(info, dict) else {}
        uri = str((fobj or {}).get("uri") or "")
        if not uri:
            raise ProviderError("Gemini Files API returned empty URI", kind="overloaded")
        return {"uri": uri, "mime": str((fobj or {}).get("mimeType") or mtype), "name": p.name}

    def _build_thinking_config(
        self,
        model: str,
        level: str,
        max_output_tokens: int | None = None,
    ) -> dict[str, Any] | None:
        lvl = str(level or "medium").lower()
        low_m = str(model or "").lower()
        if "image" in low_m or "imagen" in low_m or "1.5" in low_m or "gemma" in low_m:
            return None
        is_v3_plus = _is_gemini_v3_plus(low_m)
        if lvl == "off":
            if is_v3_plus:
                return {"thinkingLevel": "MINIMAL", "includeThoughts": False}
            if "pro" in low_m:
                return {"thinkingBudget": 128, "includeThoughts": False}
            return {"thinkingBudget": 0, "includeThoughts": False}
        if is_v3_plus:
            lvl_map = {"low": "LOW", "medium": "MEDIUM", "high": "HIGH"}
            return {"thinkingLevel": lvl_map.get(lvl, "MEDIUM"), "includeThoughts": True}
        budget_map = {"low": 1024, "medium": 8192, "high": 24576}
        budget = budget_map.get(lvl, 8192)
        min_b = 512 if "lite" in low_m else 128
        if max_output_tokens is not None and max_output_tokens > 0:
            budget = max(min_b, min(budget, max(min_b, int(max_output_tokens) - 512)))
        return {"thinkingBudget": budget, "includeThoughts": True}

    def _encode_messages(self, api_key: str, messages: list[dict[str, Any]], model: str = "") -> list[dict[str, Any]]:
        safe_msgs = sanitize_chat_history(messages, target_model=model)
        is_v3_plus = _is_gemini_v3_plus(model)
        contents: list[dict[str, Any]] = []

        for m in safe_msgs:
            role = str(m.get("role") or "user")
            if role == "tool_result":
                parts_fr = []
                for tr in m.get("tool_results") or []:
                    fr_obj: dict[str, Any] = {
                        "name": str(tr.get("name") or "run_in_tmux"),
                        "response": {
                            "exit_code": int(tr.get("exit_code", 0)),
                            "lane": str(tr.get("lane") or ""),
                            "target": str(tr.get("target") or "local"),
                            "output": str(tr.get("output") or "(empty result)"),
                            "denied": bool(tr.get("denied", False)),
                        },
                    }
                    if is_v3_plus and tr.get("id"):
                        fr_obj["id"] = str(tr["id"])
                    parts_fr.append({"functionResponse": fr_obj})
                if m.get("tail_note"):
                    parts_fr.append({"text": str(m["tail_note"])})
                if parts_fr:
                    contents.append({"role": "user", "parts": parts_fr})
                continue

            g_role = "model" if role == "assistant" else "user"
            parts: list[dict[str, Any]] = []

            for att in m.get("attachments") or []:
                kind = att.get("kind", "file")
                if kind == "text_snippet":
                    lbl = str(att.get("name") or "Attachment")
                    parts.append({"text": f"--- Attached: {lbl} ---\n{att.get('text', '')}\n--- End {lbl} ---"})
                elif kind == "file":
                    fpath = str(att.get("path") or "")
                    if not fpath or not os.path.isfile(fpath):
                        continue
                    sz = os.path.getsize(fpath)
                    mime = str(att.get("mime") or mimetypes.guess_type(fpath)[0] or "application/octet-stream")
                    if mime.startswith("text/") or mime in ("application/json", "application/xml", "application/x-sh") or Path(fpath).suffix.lower() in (".toml", ".yaml", ".yml", ".kdl", ".conf", ".log", ".md", ".py", ".sh", ".rs", ".c", ".h"):
                        txt_body = Path(fpath).read_text(encoding="utf-8", errors="replace")[:250_000]
                        parts.append({"text": f"--- File: {Path(fpath).name} ---\n{txt_body}\n--- End File ---"})
                    elif sz <= _INLINE_FILE_LIMIT:
                        b64 = base64.b64encode(Path(fpath).read_bytes()).decode("ascii")
                        parts.append({"inlineData": {"mimeType": mime, "data": b64}})
                    else:
                        up = self.upload_file(api_key, fpath, mime)
                        parts.append({"fileData": {"mimeType": up["mime"], "fileUri": up["uri"]}})

            txt = str(m.get("text") or "")
            if txt:
                txt_part: dict[str, Any] = {"text": txt}
                if g_role == "model" and m.get("thought_signature"):
                    txt_part["thoughtSignature"] = str(m["thought_signature"])
                parts.append(txt_part)

            tcalls = m.get("tool_calls") or []
            has_any_sig = any(bool(tc.get("thought_signature")) for tc in tcalls)
            for idx, tc in enumerate(tcalls):
                fc_obj: dict[str, Any] = {
                    "name": str(tc.get("name") or "run_in_tmux"),
                    "args": dict(tc.get("args") or {}),
                }
                if is_v3_plus and tc.get("id"):
                    fc_obj["id"] = str(tc["id"])
                fc_part: dict[str, Any] = {"functionCall": fc_obj}
                if tc.get("thought_signature"):
                    fc_part["thoughtSignature"] = str(tc["thought_signature"])
                elif is_v3_plus and not has_any_sig and idx == 0:
                    fc_part["thoughtSignature"] = _SKIP_SIG_SENTINEL
                parts.append(fc_part)

            if parts:
                contents.append({"role": g_role, "parts": parts})
        return contents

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
        tflags = tools or {}
        payload: dict[str, Any] = {
            "contents": self._encode_messages(api_key, messages, model=model),
        }
        if system_prompt.strip():
            payload["systemInstruction"] = {"parts": [{"text": system_prompt.strip()}]}

        gen_cfg: dict[str, Any] = {}
        if max_output_tokens is not None and max_output_tokens > 0:
            gen_cfg["maxOutputTokens"] = int(max_output_tokens)
        tc = self._build_thinking_config(model, thinking_level, max_output_tokens=max_output_tokens)
        if tc is not None:
            gen_cfg["thinkingConfig"] = tc
        if "image" in model.lower():
            gen_cfg["responseModalities"] = ["TEXT", "IMAGE"]
        if gen_cfg:
            payload["generationConfig"] = gen_cfg

        api_tools: list[dict[str, Any]] = []
        if function_decls:
            clean_decls = []
            for fd in function_decls:
                fdc = copy.deepcopy(fd)
                if "parameters" in fdc:
                    fdc["parameters"] = normalize_gemini_schema(fdc["parameters"])
                clean_decls.append(fdc)
            api_tools.append({"functionDeclarations": clean_decls})
        if tflags.get("google_search"):
            api_tools.append({"google_search": {}})
        if tflags.get("url_context"):
            api_tools.append({"url_context": {}})
        if tflags.get("code_execution") and not function_decls:
            api_tools.append({"code_execution": {}})
        if api_tools:
            payload["tools"] = api_tools
        if tool_choice == "none" and function_decls:
            payload["toolConfig"] = {"functionCallingConfig": {"mode": "NONE"}}

        safe_m = urllib.parse.quote(model, safe="")
        url = f"{_GEMINI_BASE}/v1beta/models/{safe_m}:streamGenerateContent?alt=sse"
        yield from self._execute_sse(url, api_key, payload, cancel_ev=cancel_ev, allow_retry_strip=True)

    def _parse_sse_stream(
        self,
        raw_lines,
        *,
        cancel_ev: threading.Event | None = None,
        seen_sources: set[str] | None = None,
        seen_call_ids: set[str] | None = None,
    ) -> Generator[dict[str, Any], None, dict[str, Any]]:
        if seen_sources is None:
            seen_sources = set()
        if seen_call_ids is None:
            seen_call_ids = set()

        incomplete_json = ""
        buffered_tool_calls: list[dict[str, Any]] = []
        finish_reason = ""
        continuation_token = ""
        last_signature = ""
        last_usage: dict[str, int] = {}

        for raw_line in raw_lines:
            if cancel_ev is not None and cancel_ev.is_set():
                yield {"type": "cancelled"}
                return {"finish_reason": "CANCELLED", "continuation_token": "", "usage": last_usage}

            line = raw_line.decode("utf-8", errors="replace") if isinstance(raw_line, (bytes, bytearray)) else str(raw_line)
            line = line.strip()
            if not line:
                continue
            if line.startswith("data:"):
                chunk_str = line[5:].strip()
                if not chunk_str or chunk_str == "[DONE]":
                    continue
                incomplete_json = (incomplete_json + chunk_str) if incomplete_json else chunk_str
            elif incomplete_json:
                incomplete_json += line
            else:
                continue

            try:
                chunk = json.loads(incomplete_json)
                incomplete_json = ""
            except json.JSONDecodeError:
                if len(incomplete_json) > 4 * 1024 * 1024:
                    incomplete_json = ""
                continue

            if not isinstance(chunk, dict):
                continue

            um = chunk.get("usageMetadata")
            if isinstance(um, dict):
                in_tok = int(um.get("promptTokenCount") or 0) + int(um.get("toolUsePromptTokenCount") or 0)
                cand_tok = int(um.get("candidatesTokenCount") or 0)
                th_tok = int(um.get("thoughtsTokenCount") or 0)
                cached_tok = int(um.get("cachedContentTokenCount") or 0)
                last_usage = {
                    "in_tokens": in_tok,
                    "out_tokens": cand_tok + th_tok,
                    "thought_tokens": th_tok,
                    "cached_tokens": cached_tok,
                }
                yield {"type": "usage", **last_usage}

            if chunk.get("continuationToken"):
                continuation_token = str(chunk["continuationToken"])

            for cand in chunk.get("candidates") or []:
                if not isinstance(cand, dict):
                    continue
                if cand.get("finishReason"):
                    finish_reason = str(cand["finishReason"]).upper()
                if cand.get("continuationToken"):
                    continuation_token = str(cand["continuationToken"])

                content = cand.get("content") or {}
                for part in content.get("parts") or []:
                    if not isinstance(part, dict):
                        continue
                    part_sig = str(part.get("thoughtSignature") or "")
                    if part_sig:
                        last_signature = part_sig

                    if part.get("thought") is True and part.get("text"):
                        yield {"type": "thought", "text": str(part["text"]), "thought_signature": part_sig}
                    elif "text" in part and part.get("text"):
                        yield {"type": "text", "text": str(part["text"]), "thought_signature": part_sig}
                    elif "executableCode" in part:
                        ec = part["executableCode"] or {}
                        yield {
                            "type": "code",
                            "lang": str(ec.get("language") or "python").lower(),
                            "code": str(ec.get("code") or ""),
                        }
                    elif "codeExecutionResult" in part:
                        cr = part["codeExecutionResult"] or {}
                        yield {
                            "type": "code_result",
                            "outcome": str(cr.get("outcome") or "OK"),
                            "output": str(cr.get("output") or ""),
                        }
                    elif "inlineData" in part:
                        idata = part["inlineData"] or {}
                        if idata.get("data"):
                            yield {
                                "type": "image",
                                "mime": str(idata.get("mimeType") or "image/png"),
                                "b64": str(idata["data"]),
                            }
                    elif "functionCall" in part:
                        fc = part["functionCall"] or {}
                        raw_id = str(fc.get("id") or "").strip()
                        if not raw_id or raw_id in seen_call_ids:
                            raw_id = f"tool_{secrets.token_hex(4)}"
                        seen_call_ids.add(raw_id)
                        buffered_tool_calls.append({
                            "type": "tool_call",
                            "id": raw_id,
                            "name": str(fc.get("name") or ""),
                            "args": dict(fc.get("args") or {}) if isinstance(fc.get("args"), dict) else {},
                            "thought_signature": part_sig or last_signature,
                        })

                gm = cand.get("groundingMetadata") or {}
                new_srcs = []
                for gc in gm.get("groundingChunks") or []:
                    web = (gc or {}).get("web") or {}
                    uri = str(web.get("uri") or "").strip()
                    title = str(web.get("title") or uri).strip()
                    if uri and uri not in seen_sources:
                        seen_sources.add(uri)
                        new_srcs.append({"title": title, "uri": uri})
                if new_srcs:
                    yield {"type": "grounding", "sources": new_srcs}

        if finish_reason in ("MALFORMED_FUNCTION_CALL", "MALFORMED_RESPONSE", "UNEXPECTED_TOOL_CALL"):
            raise ProviderError(f"Gemini returned recoverable stop: {finish_reason}", kind="malformed_output")

        if buffered_tool_calls:
            if finish_reason == "MAX_TOKENS":
                raise ProviderError("Model output hit MAX_TOKENS while emitting a tool call (discarded safely)", kind="malformed_output")
            for tc_ev in buffered_tool_calls:
                yield tc_ev

        return {"finish_reason": finish_reason or "STOP", "continuation_token": continuation_token, "usage": last_usage}

    def _execute_sse(
        self,
        url: str,
        api_key: str,
        payload: dict[str, Any],
        *,
        cancel_ev: threading.Event | None = None,
        allow_retry_strip: bool = True,
        continuation_depth: int = 0,
    ) -> Generator[dict[str, Any], None, None]:
        if cancel_ev is not None and cancel_ev.is_set():
            yield {"type": "cancelled"}
            return

        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {
            "x-goog-api-key": api_key,
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
        }
        parsed = urllib.parse.urlsplit(url)
        is_https = (parsed.scheme or "https").lower() == "https"
        host = parsed.hostname or "generativelanguage.googleapis.com"
        port = parsed.port or (443 if is_https else 80)
        path = (parsed.path or "/") + (f"?{parsed.query}" if parsed.query else "")

        conn: http.client.HTTPConnection = (
            http.client.HTTPSConnection(host, port, timeout=_GEMINI_SSE_TIMEOUT_S, context=_SSL_CTX)
            if is_https
            else http.client.HTTPConnection(host, port, timeout=_GEMINI_SSE_TIMEOUT_S)
        )
        done_ev = threading.Event()
        aborted_by_cancel = False

        def _abort_conn() -> None:
            nonlocal aborted_by_cancel
            aborted_by_cancel = True
            sock = getattr(conn, "sock", None)
            if sock is not None:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                try:
                    sock.close()
                except OSError:
                    pass
            try:
                conn.close()
            except Exception:
                pass

        if cancel_ev is not None:
            def _watch_cancel() -> None:
                while not done_ev.is_set():
                    if cancel_ev.wait(0.08):
                        if not done_ev.is_set():
                            _abort_conn()
                        return

            threading.Thread(target=_watch_cancel, daemon=True).start()

        retry_strip_payload: dict[str, Any] | None = None
        meta: dict[str, Any] | None = None
        try:
            conn.request("POST", path, body=data, headers=headers)
            sock = getattr(conn, "sock", None)
            if sock is not None:
                try:
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
                except OSError:
                    pass
            resp = conn.getresponse()
            if resp.status >= 400:
                err_body = ""
                try:
                    err_body = resp.read().decode("utf-8", errors="replace")
                except Exception:
                    pass
                perr = classify_http_error(resp.status, err_body, headers=resp.headers)
                if resp.status == 400 and allow_retry_strip and perr.kind == "permanent_4xx":
                    stripped = copy.deepcopy(payload)
                    low_err = str(perr).lower()
                    changed = False
                    if "thinking" in low_err and "generationConfig" in stripped and "thinkingConfig" in stripped["generationConfig"]:
                        del stripped["generationConfig"]["thinkingConfig"]
                        if not stripped["generationConfig"]:
                            del stripped["generationConfig"]
                        changed = True
                    elif "tool" in low_err and "tools" in stripped and len(stripped["tools"]) > 1:
                        fns = [t_obj for t_obj in stripped["tools"] if "functionDeclarations" in t_obj]
                        stripped["tools"] = fns if fns else stripped["tools"][:1]
                        changed = True
                    if changed:
                        retry_strip_payload = stripped
                if retry_strip_payload is None:
                    raise perr
            else:
                seen_sources: set[str] = set()
                seen_call_ids: set[str] = set()
                meta = yield from self._parse_sse_stream(
                    resp,
                    cancel_ev=cancel_ev,
                    seen_sources=seen_sources,
                    seen_call_ids=seen_call_ids,
                )
        except (http.client.HTTPException, urllib.error.URLError, TimeoutError, socket.timeout, OSError) as exc:
            if aborted_by_cancel or (cancel_ev is not None and cancel_ev.is_set()):
                yield {"type": "cancelled"}
                return
            raise classify_network_error(exc) from exc
        finally:
            done_ev.set()
            try:
                conn.close()
            except Exception:
                pass

        if retry_strip_payload is not None:
            yield from self._execute_sse(url, api_key, retry_strip_payload, cancel_ev=cancel_ev, allow_retry_strip=False)
            return

        if aborted_by_cancel or (cancel_ev is not None and cancel_ev.is_set()):
            yield {"type": "cancelled"}
            return

        fr = str((meta or {}).get("finish_reason") or "STOP")
        ctok = str((meta or {}).get("continuation_token") or "")
        if fr == "CONTINUATION" and ctok and continuation_depth < 3 and not (cancel_ev and cancel_ev.is_set()):
            cont_payload = copy.deepcopy(payload)
            cont_payload["continuationToken"] = ctok
            yield from self._execute_sse(
                url,
                api_key,
                cont_payload,
                cancel_ev=cancel_ev,
                allow_retry_strip=False,
                continuation_depth=continuation_depth + 1,
            )
            return

        yield {"type": "done", "finish_reason": fr}

    def generate_image(self, api_key: str, model: str, prompt: str) -> list[tuple[str, bytes]]:
        low = model.lower()
        safe_m = urllib.parse.quote(model, safe="")
        if low.startswith("imagen"):
            url = f"{_GEMINI_BASE}/v1beta/models/{safe_m}:predict"
            data = _http_json(
                "POST",
                url,
                api_key,
                {"instances": [{"prompt": prompt}], "parameters": {"sampleCount": 1}},
                timeout=90.0,
            )
            out: list[tuple[str, bytes]] = []
            for pred in data.get("predictions") or []:
                b64 = pred.get("bytesBase64Encoded")
                if b64:
                    out.append((str(pred.get("mimeType") or "image/png"), base64.b64decode(b64)))
            return out

        url = f"{_GEMINI_BASE}/v1beta/models/{safe_m}:generateContent"
        body = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"responseModalities": ["TEXT", "IMAGE"]},
        }
        data = _http_json("POST", url, api_key, body, timeout=90.0)
        out = []
        for cand in data.get("candidates") or []:
            for part in (cand.get("content") or {}).get("parts") or []:
                idata = part.get("inlineData") if isinstance(part, dict) else None
                if isinstance(idata, dict) and idata.get("data"):
                    out.append((str(idata.get("mimeType") or "image/png"), base64.b64decode(idata["data"])))
        return out

    def transcribe_audio(
        self,
        api_key: str,
        model: str,
        audio_bytes: bytes,
        mime: str = "audio/wav",
        lang_hint: str = "",
    ) -> str:
        safe_m = urllib.parse.quote(model or "gemini-2.5-flash", safe="")
        url = f"{_GEMINI_BASE}/v1beta/models/{safe_m}:generateContent"
        hint = f" Expected primary language: {lang_hint}." if lang_hint else ""
        body = {
            "contents": [{
                "role": "user",
                "parts": [
                    {
                        "text": (
                            "Transcribe the user's speech verbatim in the language spoken."
                            f"{hint} Return ONLY the plain transcribed text with proper punctuation, "
                            "no quotes, no timestamps, no commentary."
                        )
                    },
                    {"inlineData": {"mimeType": mime, "data": base64.b64encode(audio_bytes).decode("ascii")}},
                ],
            }],
            "generationConfig": {"temperature": 0.0},
        }
        data = _http_json("POST", url, api_key, body, timeout=45.0)
        texts: list[str] = []
        for cand in data.get("candidates") or []:
            for part in (cand.get("content") or {}).get("parts") or []:
                if isinstance(part, dict) and part.get("text") and not part.get("thought"):
                    texts.append(str(part["text"]))
        return " ".join(texts).strip()

    def start_deep_research(self, api_key: str, prompt: str, agent: str) -> dict[str, Any]:
        url = f"{_GEMINI_BASE}/v1beta/interactions"
        body = {
            "input": prompt,
            "agent": agent or "deep-research-pro-preview-12-2025",
            "background": True,
        }
        data = _http_json("POST", url, api_key, body, timeout=45.0)
        iid = str(data.get("id") or "")
        if not iid and isinstance(data.get("name"), str):
            iid = data["name"].rsplit("/", 1)[-1]
        if not iid:
            raise ProviderError("Interactions API did not return an interaction id", kind="overloaded")
        return {"id": iid, "status": str(data.get("status") or "in_progress")}

    def poll_deep_research(self, api_key: str, interaction_id: str) -> dict[str, Any]:
        safe_id = urllib.parse.quote(str(interaction_id), safe="")
        url = f"{_GEMINI_BASE}/v1beta/interactions/{safe_id}"
        data = _http_json("GET", url, api_key, timeout=30.0)
        status = str(data.get("status") or "in_progress").lower()
        text_parts: list[str] = []
        thoughts: list[str] = []
        sources: list[dict[str, str]] = []
        seen_u: set[str] = set()

        def _scan_items(items: Any) -> None:
            if not isinstance(items, list):
                return
            for it in items:
                if not isinstance(it, dict):
                    continue
                if it.get("type") == "thought" or it.get("thought") is True:
                    t_val = it.get("text") or it.get("summary")
                    if t_val:
                        thoughts.append(str(t_val))
                elif it.get("text"):
                    text_parts.append(str(it["text"]))
                for sub_k in ("content", "parts", "outputs", "steps"):
                    if isinstance(it.get(sub_k), list):
                        _scan_items(it[sub_k])
                for ann in it.get("annotations") or []:
                    if isinstance(ann, dict) and ann.get("url"):
                        u = str(ann["url"])
                        if u not in seen_u:
                            seen_u.add(u)
                            sources.append({"title": str(ann.get("title") or u), "uri": u})

        for key in ("outputs", "steps"):
            if isinstance(data.get(key), list):
                _scan_items(data[key])
        err = data.get("error")
        err_msg = str(err.get("message") if isinstance(err, dict) else (err or ""))
        return {
            "status": status,
            "text": "\n\n".join(text_parts).strip(),
            "thoughts": "\n".join(thoughts).strip(),
            "sources": sources,
            "error": err_msg,
        }


PROVIDER = GeminiProvider()
