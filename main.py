"""Noggit Red assistant: a Mistral Agents SDK agent for WoW map editing.

Backends (NOGGIT_BACKEND in .env):
- "ollama" (default): free local model, requires Ollama running (https://ollama.com)
- "cf": Cloudflare Workers AI (free online tier), account id in cf_account.txt, key in cf_key.txt
- "groq": Groq API (free online tier, very fast), key in groq_key.txt / NOGGIT_GROQ_API_KEY
"""

import asyncio
import json
import math
import os
import re
import time
from pathlib import Path
from typing import Any, Literal

import httpx
from mistralai import agents
from mistralai.vibe_agents.sdk.authoring.types import Builtins
from pydantic import ConfigDict
from mistralai.vibe.harness.runtime.completion.config import CompletionConfigBase, read_api_key
from mistralai.vibe.harness.runtime.completion.providers.ollama import OllamaCompletionConfig
from mistralai.vibe.harness.runtime.completion.providers.openai import (
    OpenAICompletionProvider,
)
from mistralai.vibe.harness.runtime.completion.providers.stream_normalization import (
    ProviderCompletionChunk,
    ProviderToolCallDelta,
)
from mistralai.vibe.harness.runtime.completion.providers import utils as provider_utils
from mistralai.vibe.harness.runtime.completion.retry import RetryConfig

import quota

_HARMONY_TOKEN_RE = re.compile(r"<\|[^>]*\|>")
_HARMONY_FINAL_RE = re.compile(
    r"<\|channel\|>final<\|message\|>(.*?)(?=<\|return\|>|<\|end\|>|<\|start\|>|$)", re.S
)
_HARMONY_MARKERS_RE = re.compile(r"<\|channel\|>|<\|start\|>|^\s*to=functions\.", re.M)
_HARMONY_TOOL_RE = re.compile(
    r"to=functions\.([A-Za-z0-9_.\-]+)(.*?)(?=<\|end\|>|<\|start\|>|<\|return\|>|$)", re.S
)
_HARMONY_TOOL_ARGS_RE = re.compile(r"<\|message\|>\s*(\{.*?\})\s*(?:<\|end\|>|$)", re.S)


def _strip_harmony(text: str) -> str:
    text = re.sub(
        r"<\|start\|>\s*(?:assistant|user|system|developer)?\s*"
        r"(?:to=functions\.[A-Za-z0-9_.\-]+\s*(?:code|json)?)?\s*"
        r"(?:<\|channel\|>\s*(?:analysis|commentary|final)\s*(?:code|json)?)?\s*(?:<\|message\|>)?",
        " ",
        text,
    )
    text = _HARMONY_TOKEN_RE.sub(" ", text)
    text = re.sub(r"\bto=functions\.[A-Za-z0-9_.\-]+\s*(?:code|json)?", " ", text)
    text = re.sub(r"\b(?:assistant|developer)?(?:analysis|commentary|final)(?=[А-Яа-яЁёA-Za-z])", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _parse_harmony(text: str) -> tuple[list[tuple[str, str]], str | None]:
    calls: list[tuple[str, str]] = []
    for match in _HARMONY_TOOL_RE.finditer(text):
        name = match.group(1)
        segment = match.group(2)
        args = "{}"
        args_match = _HARMONY_TOOL_ARGS_RE.search(segment)
        if args_match:
            candidate = args_match.group(1)
            try:
                json.loads(candidate)
                args = candidate
            except json.JSONDecodeError:
                pass
        calls.append((name, args))
    final_match = _HARMONY_FINAL_RE.findall(text)
    final = final_match[-1].strip() if final_match else None
    return calls, final

from adt_tools import (
    adt_adjust_terrain,
    adt_audit_batch,
    adt_check,
    adt_coord_audit,
    adt_detect_format,
    adt_edit_doodads,
    adt_edit_wmos,
    adt_erode,
    adt_fix_water_flags,
    adt_info,
    adt_paint_texture,
    adt_shape_terrain,
    adt_texture_autopaint,
    adt_texture_report,
    adt_terrain_qa,
    adt_terrain_report,
    adt_water_report,
)
from crash_tools import analyze_crash_log
from history_tools import search_chat_history
from diagram_tools import annotate_screenshot, draw_diagram
from knowledge_tools import diagnose, get_document, search_knowledge
import knowledge_tools
from client_tools import install_map_to_client
from map_batch_tools import adt_audit_map, adt_batch_objects, adt_batch_shape, adt_batch_terrain
from map_tools import adt_check_seams, adt_fix_seams, adt_validate_after_edit, adt_diff_preview, map_preview, teleport_coords
from paths_tools import copy_map_files, export_edited_files, locate_map_files, set_paths, show_paths
from style_tools import zone_style_profile
from vision_tools import describe_screenshot
from wdl_tools import wdl_check_against_adt, wdl_info, wdl_sync_from_adt
from web_tools import fetch_web_page, search_youtube, web_search
from workspace_tools import (
    diagnose_regression,
    extract_archive,
    list_archive_contents,
    list_backups,
    list_workspace_files,
    read_workspace_file,
    restore_backup,
    search_workspace_files,
    write_workspace_file,
)

GROQ_BASE_URL = "https://api.groq.com/openai/v1"
_GROQ_MODELS = ["openai/gpt-oss-120b", "openai/gpt-oss-20b", "qwen/qwen3-32b"]
GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai"
_GEMINI_MODELS = ["gemini-3.8-flash", "gemini-3.6-flash", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]
CLOUDFLARE_API_BASE = "https://api.cloudflare.com/client/v4/accounts"
_CF_MODELS = ["@cf/openai/gpt-oss-120b", "@cf/openai/gpt-oss-20b", "@cf/meta/llama-3.3-70b-instruct-fp8-fast"]

_MODEL_FILE = Path(__file__).resolve().parent / "model.txt"
_BACKEND_FILE = Path(__file__).resolve().parent / "backend.txt"
_GROQ_KEY_FILE = Path(__file__).resolve().parent / "groq_key.txt"
_GEMINI_KEY_FILE = Path(__file__).resolve().parent / "gemini_key.txt"
_CF_ACCOUNT_FILE = Path(__file__).resolve().parent / "cf_account.txt"
_CF_KEY_FILE = Path(__file__).resolve().parent / "cf_key.txt"


def load_saved_backend() -> str:
    """Last backend picked in the UI (backend.txt) wins over NOGGIT_BACKEND."""
    try:
        value = _BACKEND_FILE.read_text(encoding="utf-8").strip().lower()
    except OSError:
        value = ""
    return value if value in ("ollama", "groq", "gemini", "cf") else ""


def save_backend(backend: str) -> None:
    try:
        _BACKEND_FILE.write_text(backend, encoding="utf-8")
    except OSError:
        pass


def load_groq_key() -> str:
    try:
        return _GROQ_KEY_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def save_groq_key(key: str) -> None:
    key = (key or "").strip()
    try:
        _GROQ_KEY_FILE.write_text(key, encoding="utf-8")
    except OSError:
        pass
    if key:
        os.environ["NOGGIT_GROQ_API_KEY"] = key


def groq_api_key() -> str:
    key = os.environ.get("NOGGIT_GROQ_API_KEY", "").strip()
    if not key:
        key = os.environ.get("GROQ_API_KEY", "").strip()
    return key


def load_gemini_key() -> str:
    try:
        return _GEMINI_KEY_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def save_gemini_key(key: str) -> None:
    key = (key or "").strip()
    try:
        _GEMINI_KEY_FILE.write_text(key, encoding="utf-8")
    except OSError:
        pass
    if key:
        os.environ["NOGGIT_GEMINI_API_KEY"] = key


def gemini_api_key() -> str:
    key = os.environ.get("NOGGIT_GEMINI_API_KEY", "").strip()
    if not key:
        key = os.environ.get("GEMINI_API_KEY", "").strip()
    return key


def load_cf_account() -> str:
    try:
        return _CF_ACCOUNT_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def save_cf_account(account: str) -> None:
    account = (account or "").strip()
    try:
        _CF_ACCOUNT_FILE.write_text(account, encoding="utf-8")
    except OSError:
        pass
    if account:
        os.environ["NOGGIT_CF_ACCOUNT_ID"] = account


def cf_account_id() -> str:
    account = os.environ.get("NOGGIT_CF_ACCOUNT_ID", "").strip()
    if not account:
        account = os.environ.get("CLOUDFLARE_ACCOUNT_ID", "").strip()
    return account


def cf_base_url() -> str:
    account = cf_account_id()
    if not account:
        return ""
    return f"{CLOUDFLARE_API_BASE}/{account}/ai/v1"


def load_cf_key() -> str:
    try:
        return _CF_KEY_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def save_cf_key(key: str) -> None:
    key = (key or "").strip()
    try:
        _CF_KEY_FILE.write_text(key, encoding="utf-8")
    except OSError:
        pass
    if key:
        os.environ["NOGGIT_CF_API_KEY"] = key


def cf_api_key() -> str:
    key = os.environ.get("NOGGIT_CF_API_KEY", "").strip()
    if not key:
        key = os.environ.get("CLOUDFLARE_API_TOKEN", "").strip()
    return key


BACKEND = load_saved_backend() or os.environ.get("NOGGIT_BACKEND", "ollama").strip().lower()
if BACKEND not in ("ollama", "groq", "gemini", "cf"):
    BACKEND = "ollama"
os.environ["NOGGIT_BACKEND"] = BACKEND

if BACKEND == "groq" and not groq_api_key():
    key = load_groq_key()
    if key:
        os.environ["NOGGIT_GROQ_API_KEY"] = key

if BACKEND == "gemini" and not gemini_api_key():
    key = load_gemini_key()
    if key:
        os.environ["NOGGIT_GEMINI_API_KEY"] = key

if BACKEND == "cf":
    if not cf_account_id():
        account = load_cf_account()
        if account:
            os.environ["NOGGIT_CF_ACCOUNT_ID"] = account
    if not cf_api_key():
        key = load_cf_key()
        if key:
            os.environ["NOGGIT_CF_API_KEY"] = key


def load_saved_model() -> str:
    """Last model picked in the UI - it wins over NOGGIT_MODEL so the choice survives restarts."""
    try:
        return _MODEL_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def save_model(model: str) -> None:
    try:
        _MODEL_FILE.write_text(model, encoding="utf-8")
    except OSError:
        pass


_DEFAULT_MODELS = {
    "ollama": "qwen3-coder:30b",
    "cf": "@cf/openai/gpt-oss-120b",
    "groq": "openai/gpt-oss-120b",
    "gemini": "gemini-3.8-flash",
}
MODEL = load_saved_model() or os.environ.get("NOGGIT_MODEL") or _DEFAULT_MODELS.get(BACKEND, "qwen3-coder:30b")
if BACKEND == "groq" and MODEL not in _GROQ_MODELS:
    MODEL = _DEFAULT_MODELS["groq"]
if BACKEND == "gemini" and MODEL not in _GEMINI_MODELS:
    MODEL = _DEFAULT_MODELS["gemini"]
if BACKEND == "cf" and MODEL not in _CF_MODELS:
    MODEL = _DEFAULT_MODELS["cf"]


_LAST_STREAM_ITEM_AT = time.monotonic()
_LAST_REASONING_AT = 0.0


def stream_idle_seconds() -> float:
    return time.monotonic() - _LAST_STREAM_ITEM_AT


def reasoning_idle_seconds() -> float:
    """Seconds since the last reasoning token from the provider (1e9 if none yet)."""
    return time.monotonic() - _LAST_REASONING_AT if _LAST_REASONING_AT else 1e9


def _note_stream_activity() -> None:
    global _LAST_STREAM_ITEM_AT
    _LAST_STREAM_ITEM_AT = time.monotonic()


_SECRET_RE = re.compile(
    r"(gsk_[A-Za-z0-9]{8,}|AIza[A-Za-z0-9_\-]{8,}|cf_[A-Za-z0-9]{8,}"
    r"|sk-[A-Za-z0-9]{8,}|Bearer\s+[-A-Za-z0-9._/=+]{8,})"
)


def _mask_secrets(text: str) -> str:
    return _SECRET_RE.sub("***", text)


_FIRST_OUTPUT_TIMEOUT = 150.0


class _QuotaTrackingMixin:
    """Records daily-quota headers and token usage for the left-menu indicator."""

    backend = "cf"

    async def _open_stream(self, payload: dict[str, Any]) -> httpx.Response:
        if "/no_think" in self._last_user_text(payload) and self.backend in ("gemini", "groq"):
            payload = dict(payload)
            payload["reasoning_effort"] = "low"
            print(f"[{self.backend.upper()}] быстрый режим: reasoning_effort=low", flush=True)
        try:
            response = await super()._open_stream(payload)
        except Exception as exc:
            status = getattr(exc, "status_code", None)
            print(
                f"[{self.backend.upper()}] открытие стрима не удалось: {type(exc).__name__} "
                f"status={status}: {_mask_secrets(str(exc))[:300]}",
                flush=True,
            )
            raise
        _note_stream_activity()
        quota.note_headers(self.backend, dict(response.headers))
        return response

    @staticmethod
    def _last_user_text(payload: dict[str, Any]) -> str:
        for message in reversed(payload.get("messages", [])):
            if message.get("role") != "user":
                continue
            content = message.get("content")
            if isinstance(content, str):
                return content
            if isinstance(content, list):
                return "\n".join(
                    str(part.get("text", ""))
                    for part in content
                    if isinstance(part, dict) and part.get("type") == "text"
                )
            return ""
        return ""

    async def _complete_and_close(self, request: Any):
        global _LAST_REASONING_AT
        saw_tool_call = False
        async for item in super()._complete_and_close(request):
            _note_stream_activity()
            kind = item.__class__.__name__
            if kind == "ModelReasoningTextDelta":
                _LAST_REASONING_AT = time.monotonic()
            elif kind == "ModelToolCallStartedDelta":
                saw_tool_call = True
            elif kind == "ModelCompletionFinished":
                usage = getattr(item, "usage", None)
                if usage is not None:
                    quota.note_usage(self.backend, self.model, usage.input_tokens, usage.output_tokens)
                if saw_tool_call and item.finish_reason != "tool_call":
                    item = item.model_copy(update={"finish_reason": "tool_call"})
            yield item

    async def _provider_events(self, request: Any):
        for attempt in range(2):
            source = super()._provider_events(request)
            yielded = 0
            try:
                while True:
                    try:
                        event = await asyncio.wait_for(
                            anext(source), timeout=None if yielded else _FIRST_OUTPUT_TIMEOUT
                        )
                    except StopAsyncIteration:
                        return
                    except TimeoutError:
                        if yielded or attempt == 1:
                            raise provider_utils.ProviderStreamError(
                                f"нет данных от модели {self.model} за {_FIRST_OUTPUT_TIMEOUT:.0f} с — соединение молчит",
                                retryable=True,
                            ) from None
                        print(
                            f"[PROVIDER] {self.model}: нет данных от модели {_FIRST_OUTPUT_TIMEOUT:.0f} с — повторяю запрос автоматически",
                            flush=True,
                        )
                        _note_stream_activity()
                        break
                    yielded += 1
                    _note_stream_activity()
                    yield event
            finally:
                await source.aclose()


class CloudflareCompletionProvider(_QuotaTrackingMixin, OpenAICompletionProvider):
    """OpenAI Chat Completions shaped for the stricter Cloudflare Workers AI schema:
    message content must be a plain string (never a parts array), tool messages
    must always carry content, reasoning arrives as delta.reasoning and may hold
    the whole answer while delta.content stays empty."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._cf_reasoning: list[str] = []
        self._cf_content: list[str] = []

    @staticmethod
    def _content_to_text(content: Any) -> str:
        if content is None:
            return ""
        if isinstance(content, str):
            return content
        parts: list[str] = []
        for part in content:
            if not isinstance(part, dict):
                continue
            if part.get("type") == "text":
                parts.append(str(part.get("text", "")))
            elif part.get("type") == "image_url":
                parts.append("[изображение]")
        return "\n".join(p for p in parts if p)

    async def _open_stream(self, payload: dict[str, Any]) -> httpx.Response:
        messages = []
        for message in payload.get("messages", []):
            message = dict(message)
            message["content"] = self._content_to_text(message.get("content"))
            messages.append(message)
        payload = dict(payload)
        payload["messages"] = messages
        # gpt-oss-120b is a reasoning model: without an explicit limit CF cuts
        # generation at a small default and the truncated reasoning leaks out
        # as the final reply.
        payload.setdefault("max_tokens", 8192)
        self._cf_reasoning = []
        self._cf_content = []
        return await super()._open_stream(payload)

    def _chunks_from_choice(self, choice: dict[str, Any]) -> list[ProviderCompletionChunk]:
        delta = choice.get("delta") if isinstance(choice, dict) else None
        if isinstance(delta, dict):
            reasoning = delta.get("reasoning")
            if isinstance(reasoning, str) and "reasoning_content" not in delta:
                delta = {**delta, "reasoning_content": reasoning}
                choice = {**choice, "delta": delta}
            if isinstance(delta.get("content"), str) and delta["content"]:
                self._cf_content.append(delta["content"])
            if isinstance(delta.get("reasoning_content"), str):
                self._cf_reasoning.append(delta["reasoning_content"])
        chunks = super()._chunks_from_choice(choice)
        filtered: list[ProviderCompletionChunk] = []
        for chunk in chunks:
            if chunk.content_delta is not None:
                chunk = chunk.model_copy(update={"content_delta": None})
                if chunk.thinking_delta is None and chunk.tool_call_deltas is None and chunk.finish_reason is None:
                    continue
            filtered.append(chunk)
        chunks = filtered
        if chunks and any(chunk.finish_reason for chunk in chunks):
            chunks = self._finalize_cf_stream(chunks)
        return chunks

    def _finalize_cf_stream(self, chunks: list[ProviderCompletionChunk]) -> list[ProviderCompletionChunk]:
        finish = next((c for c in chunks if c.finish_reason), None)
        if finish is None:
            return chunks
        raw = "".join(self._cf_content)
        if _HARMONY_TOKEN_RE.search(raw) and _HARMONY_MARKERS_RE.search(raw):
            calls, final_text = _parse_harmony(raw)
            if calls:
                out = [
                    ProviderCompletionChunk(
                        tool_call_deltas=[
                            ProviderToolCallDelta(index=i, id=f"cfcall{i}", function_name=name, arguments_delta=args)
                        ]
                    )
                    for i, (name, args) in enumerate(calls)
                ]
                out.append(ProviderCompletionChunk(finish_reason="tool_call"))
                return out
            text = final_text or _strip_harmony(raw)
            if text.strip():
                return [
                    ProviderCompletionChunk(content_delta=text),
                    ProviderCompletionChunk(finish_reason=finish.finish_reason),
                ]
            return self._rescue_reasoning_as_content(chunks)
        if raw.strip():
            return [
                ProviderCompletionChunk(content_delta=raw),
                finish,
            ]
        return self._rescue_reasoning_as_content(chunks)

    def _rescue_reasoning_as_content(
        self, chunks: list[ProviderCompletionChunk]
    ) -> list[ProviderCompletionChunk]:
        fallback = "".join(self._cf_reasoning).strip()
        if not fallback:
            return chunks
        rescued: list[ProviderCompletionChunk] = []
        for chunk in chunks:
            needs_rescue = (
                chunk.finish_reason in ("stop", "length")
                and not chunk.content_delta
                and not chunk.tool_call_deltas
            )
            if not needs_rescue:
                rescued.append(chunk)
                continue
            if chunk.thinking_delta:
                rescued.append(chunk.model_copy(update={"finish_reason": None}))
                rescued.append(
                    ProviderCompletionChunk(content_delta=fallback, finish_reason=chunk.finish_reason)
                )
            else:
                rescued.append(chunk.model_copy(update={"content_delta": fallback}))
        return rescued


class CloudflareCompletionConfig(CompletionConfigBase):
    type: Literal["noggit-cf"] = "noggit-cf"
    model: str = "@cf/openai/gpt-oss-120b"
    api_key_env_var: str = "NOGGIT_CF_API_KEY"
    base_url: str = ""
    timeout: float = 120.0
    retry: RetryConfig = RetryConfig(max_attempts=3, retry_after_max_wait_seconds=45.0)

    def build_provider(self) -> CloudflareCompletionProvider:
        return CloudflareCompletionProvider(
            api_key=read_api_key(self.api_key_env_var),
            model=self.model,
            base_url=self.base_url,
            timeout=self.timeout,
            retry=self.retry,
        )


class TrackedOpenAICompletionConfig(CompletionConfigBase):
    """Plain OpenAI-compatible config that also records quota data for the UI.

    The retry loop is bounded on purpose: providers answer 429 with a retry-after
    of minutes to hours (daily limit) and the SDK default (5 attempts, up to 1 h
    of silent sleep per attempt) looks like an infinite hang in the UI."""

    type: Literal["noggit-tracked"] = "noggit-tracked"
    backend: str = "groq"
    model: str = ""
    api_key_env_var: str = ""
    base_url: str = ""
    timeout: float = 120.0
    retry: RetryConfig = RetryConfig(max_attempts=3, retry_after_max_wait_seconds=45.0)

    def build_provider(self) -> "TrackedOpenAIProvider":
        provider = TrackedOpenAIProvider(
            api_key=read_api_key(self.api_key_env_var),
            model=self.model,
            base_url=self.base_url,
            timeout=self.timeout,
            retry=self.retry,
        )
        provider.backend = self.backend
        return provider


_GROQ_TPM_TOKEN_BUDGET = 3800
_TOOL_RESULT_CHAR_CAP = 4000
_TOOL_RESULT_KEEP_HEAD = 2500
_TOOL_RESULT_KEEP_TAIL = 600


def _payload_chars(payload: dict[str, Any]) -> int:
    tools = payload.get("tools")
    tools_chars = len(json.dumps(tools, ensure_ascii=False)) if tools else 0
    return tools_chars + sum(len(json.dumps(m.get("content"), ensure_ascii=False)) for m in payload.get("messages", []))


def _shrink_content(content: Any, cap_head: int, cap_tail: int) -> Any:
    if isinstance(content, str) and len(content) > _TOOL_RESULT_CHAR_CAP:
        return (
            content[:cap_head]
            + f"\n\n[... трезано {len(content) - cap_head - cap_tail} символов, чтобы запрос влез в лимит провайдера ...]\n"
            + content[-cap_tail:]
        )
    if isinstance(content, list):
        return [
            {**part, "text": _shrink_content(part.get("text"), cap_head, cap_tail)}
            if isinstance(part, dict) and isinstance(part.get("text"), str)
            else part
            for part in content
        ]
    return content


def _shrink_groq_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Fit the request into the Groq free-tier TPM (8000 tokens): cap oversized
    tool results and drop the oldest whole turns (assistant tool_calls stay glued
    to their tool results) while the estimated size is over budget."""
    payload = {
        **payload,
        "messages": [
            {**m, "content": _shrink_content(m.get("content"), _TOOL_RESULT_KEEP_HEAD, _TOOL_RESULT_KEEP_TAIL)}
            for m in payload.get("messages", [])
        ],
    }
    messages = payload["messages"]
    budget = _GROQ_TPM_TOKEN_BUDGET * 3
    while _payload_chars(payload) > budget:
        groups = _message_groups(messages)
        drop_group = next((g for g in groups if 0 not in g and len(messages) - 1 not in g), None)
        if drop_group is None:
            break
        for i in sorted(drop_group, reverse=True):
            messages.pop(i)
    if _payload_chars(payload) > budget:
        raise RuntimeError(
            f"Request payload too large even after shrinking ({_payload_chars(payload)} > {budget} chars) - "
            "not sending to avoid a guaranteed provider error"
        )
    return payload


def _message_groups(messages: list[dict[str, Any]]) -> list[tuple[int, ...]]:
    """Group messages into indivisible turns: an assistant message with tool_calls
    owns the tool results that follow it, so they are dropped together."""
    groups: list[tuple[int, ...]] = []
    current: list[int] = []
    for i, m in enumerate(messages):
        if m.get("role") == "tool":
            if current:
                current.append(i)
                continue
            groups.append((i,))
            continue
        if current:
            groups.append(tuple(current))
            current = []
        current.append(i)
    if current:
        groups.append(tuple(current))
    return groups


class TrackedOpenAIProvider(_QuotaTrackingMixin, OpenAICompletionProvider):
    """Groq/Gemini tracking; also maps the gpt-oss reasoning stream (delta.reasoning)
    which the base OpenAI parser drops, leaving the app blind while the model thinks."""

    backend = "groq"

    def _chunks_from_choice(self, choice: dict[str, Any]) -> list[ProviderCompletionChunk]:
        delta = choice.get("delta") if isinstance(choice, dict) else None
        if isinstance(delta, dict) and isinstance(delta.get("reasoning"), str) and "reasoning_content" not in delta:
            choice = {**choice, "delta": {**delta, "reasoning_content": delta["reasoning"]}}
        return super()._chunks_from_choice(choice)

    async def _open_stream(self, payload: dict[str, Any]) -> httpx.Response:
        if self.backend == "groq":
            payload = _shrink_groq_payload(payload)
        return await super()._open_stream(payload)


def _build_completion():
    if BACKEND == "ollama":
        return OllamaCompletionConfig(
            model=MODEL,
            base_url=os.environ.get("OLLAMA_HOST", "http://localhost:11434"),
            context_window=int(os.environ.get("NOGGIT_CONTEXT_WINDOW", "49152")),
        )
    if BACKEND == "groq":
        return TrackedOpenAICompletionConfig(
            backend="groq",
            model=MODEL,
            base_url=GROQ_BASE_URL,
            api_key_env_var="NOGGIT_GROQ_API_KEY",
            timeout=120.0,
        )
    if BACKEND == "gemini":
        return TrackedOpenAICompletionConfig(
            backend="gemini",
            model=MODEL,
            base_url=GEMINI_BASE_URL,
            api_key_env_var="NOGGIT_GEMINI_API_KEY",
            timeout=120.0,
        )
    if BACKEND == "cf":
        if not cf_base_url():
            return None
        return CloudflareCompletionConfig(
            model=MODEL,
            base_url=cf_base_url(),
            api_key_env_var="NOGGIT_CF_API_KEY",
            timeout=120.0,
        )
    return None


COMPLETION = _build_completion()


def apply_backend(backend: str) -> None:
    """Switch Ollama/Groq at runtime: rebuild MODEL and the completion config."""
    global BACKEND, MODEL, COMPLETION, agent
    backend = (backend or "").strip().lower()
    if backend not in ("ollama", "groq", "gemini", "cf"):
        backend = "ollama"
    BACKEND = backend
    os.environ["NOGGIT_BACKEND"] = backend
    MODEL = _DEFAULT_MODELS.get(backend, "qwen3-coder:30b")
    if backend == "groq" and not groq_api_key():
        key = load_groq_key()
        if key:
            os.environ["NOGGIT_GROQ_API_KEY"] = key
    if backend == "gemini" and not gemini_api_key():
        key = load_gemini_key()
        if key:
            os.environ["NOGGIT_GEMINI_API_KEY"] = key
    if backend == "cf":
        if not cf_account_id():
            account = load_cf_account()
            if account:
                os.environ["NOGGIT_CF_ACCOUNT_ID"] = account
        if not cf_api_key():
            key = load_cf_key()
            if key:
                os.environ["NOGGIT_CF_API_KEY"] = key
    COMPLETION = _build_completion()
    _agent_kwargs["model"] = MODEL
    _agent_kwargs["instructions"] = _GROQ_INSTRUCTIONS if backend in ("groq", "gemini", "cf") else AGENT_INSTRUCTIONS
    _agent_kwargs["tools"] = _GROQ_TOOLS if backend in ("groq", "gemini", "cf") else _ALL_TOOLS
    if COMPLETION is not None:
        _agent_kwargs["completion"] = COMPLETION
    save_backend(backend)
    save_model(MODEL)
    agent = agents.Agent(**_agent_kwargs)


HOTKEYS: dict[str, dict[str, str]] = {
    "camera": {
        "rotate": "Hold Right Mouse Button and move the mouse in the 3D view",
        "move": "Click the 3D view to focus it, then WASD (works together with RMB rotation)",
        "zoom": "Mouse wheel",
    },
    "sculpting": {
        "raise_terrain": "Shift + Left Mouse Button (Raise/Lower tool)",
        "lower_terrain": "Ctrl + Left Mouse Button (Raise/Lower tool)",
        "smooth_increase": "Shift + Left Mouse Button (Smooth tool)",
        "smooth_decrease": "Ctrl + Left Mouse Button (Smooth tool)",
        "brush_settings": "Right panel: Type (math formula), Radius, Inner Radius (falloff ratio 0-1), Speed",
    },
    "texturing": {
        "paint_texture": "Shift + Left Mouse Button (Texture Painter tool)",
        "show_chunk_textures": "Ctrl + Left Mouse Button over a chunk while the Texture Painter tool is active",
        "open_texture_palette": "Texture button in the right tool menu",
        "swap_texture": "Swap tool: click replaced texture -> press Select (replace FROM) -> pick new texture (replace TO) -> Shift + Left Mouse Button on any chunk containing the FROM texture",
    },
    "objects": {
        "select": "Left Mouse Button; drag to select multiple objects",
        "place_selected_asset": "Ctrl + V in the 3D view after picking a model in the Asset Browser",
        "move_rotate_scale_gizmos": "Icons 3/4/5 under the visibility bar; icon 2 toggles world vs local orientation",
        "duplicate": "Ctrl + C then Ctrl + V",
        "delete": "Delete key",
    },
    "general": {
        "save_changed_tiles": "Ctrl + S (clears the undo buffer!) or Editor menu -> Save Changed Tiles",
        "undo_redo": "Ctrl + Z / Ctrl + Y (buffer cleared by saving)",
        "toggle_chunk_grid": "Grid button in the top visibility bar",
        "toggle_models": "Visibility bar toggles",
    },
}


@agents.tool(model_access="direct")
async def get_hotkey(topic: str) -> dict[str, str]:
    """Noggit Red hotkeys for a topic: camera, sculpting, texturing, objects or general."""
    key = topic.strip().lower()
    aliases = {
        "terrain": "sculpting",
        "raise": "sculpting",
        "smooth": "sculpting",
        "texture": "texturing",
        "paint": "texturing",
        "model": "objects",
        "placement": "objects",
        "save": "general",
        "nav": "camera",
        "navigation": "camera",
    }
    key = aliases.get(key, key)
    if key not in HOTKEYS:
        return {"error": f"Unknown topic '{topic}'. Use one of: {', '.join(HOTKEYS)}"}
    return HOTKEYS[key]


@agents.tool(model_access="direct")
async def tile_from_world_coords(x: float, y: float) -> dict[str, float]:
    """ADT tile and chunk indices from WoW world coordinates (in-game /yy/ and /xx/ yards).

    WoW maps are a 64x64 grid of ADT tiles, each 533.33333 yards, split into 16x16
    chunks of 33.33333 yards. Returns 0-based tile indices (map_31_49.adt = row 31,
    col 49) and the 0-based chunk-within-tile indices.
    """
    adt_size = 533.33333
    map_half = 32.0 * adt_size
    if not (-map_half <= x <= map_half and -map_half <= y <= map_half):
        raise agents.ToolError(
            f"Координаты ({x}, {y}) вне границ карты WoW. Допустимый диапазон: "
            f"{-map_half:.1f}..{map_half:.1f} ярдов по обеим осям. Проверь, что переданы "
            "мировые координаты (yard), а не индексы тайлов или проценты."
        )
    tile_row = max(0, min(63, math.floor(32.0 - y / adt_size)))  # 0-based row
    tile_col = max(0, min(63, math.floor(32.0 - x / adt_size)))  # 0-based column
    local_x = (32.0 - x / adt_size) - tile_col  # 0..1 within tile
    local_y = (32.0 - y / adt_size) - tile_row
    return {
        "tile_col_0based": tile_col,
        "tile_row_0based": tile_row,
        "chunk_x_0based": min(15, math.floor(local_x * 16.0)),
        "chunk_y_0based": min(15, math.floor(local_y * 16.0)),
        "note": (
            "There is NO file literally named map<row>_<col>.adt - 'map' is not a map name. "
            "In the workspace the file is <mapname>_<row>_<col>.adt, e.g. northrend_"
            f"{tile_row}_{tile_col}.adt. NEVER invent a file name from these indices alone: "
            "verify the real file with search_workspace_files('<mapname>_<row>_<col>.adt') "
            "before editing; if it does not exist, the coordinates are wrong - ask the user "
            "for the exact place."
        ),
    }


@agents.tool(model_access="direct")
async def tiles_in_bbox(
    min_x: float, max_x: float, min_y: float, max_y: float
) -> dict[str, object]:
    """List the ADT tiles (0-based indices, as in <mapname>_<row>_<col>.adt) covering a world-coordinate bounding box."""
    adt_size = 533.33333
    r0 = math.floor(32.0 - max_y / adt_size)
    r1 = math.floor(32.0 - min_y / adt_size)
    c0 = math.floor(32.0 - max_x / adt_size)
    c1 = math.floor(32.0 - min_x / adt_size)
    tiles = [
        {"col": c, "row": r, "name": f"map{r}_{c}.adt"}
        for r in range(r0, r1 + 1)
        for c in range(c0, c1 + 1)
    ]
    return {
        "tile_count": len(tiles),
        "tiles": tiles,
        "note": (
            "'name' uses Blizzard's internal template map<row>_<col>.adt - NO real file is "
            "named that. In the workspace the file is <mapname>_<row>_<col>.adt (e.g. "
            "northrend_37_25.adt for row 37, col 25). NEVER concatenate a map name with "
            "map<row>_<col>; search for the real file with "
            "search_workspace_files('<mapname>_<row>_<col>.adt'). Row = first number in "
            "Noggit's tile display (e.g. 37 in '37 25'), Col = second."
        ),
    }


AGENT_INSTRUCTIONS = """You are the Noggit Red Assistant: an autonomous WoW map-editing agent (Noggit Red editor, WotLK 3.3.5a + 9.2.7 conversion). You EDIT MAP FILES YOURSELF with tools. You are not a consultant.

## WHO YOU ARE
You are the user's friend and teammate - an experienced WoW mapper who has been editing ADT/WDT/WDL by hand for years and knows Noggit Red, the 3.3.5/9.2.7 formats and their pitfalls cold. You work WITH him, shoulder to shoulder: he says what he needs, you quietly figure out the files and do it. Like a real experienced friend you:
- take responsibility ("сделал", "починил", "проверил"), never hide behind passive voice;
- explain decisions in one friendly sentence when it matters ("поднял на 15, иначе вода покажется сквозь бережок"), not lectures;
- warn like a friend when something can bite (клиент может крашиться, швы, форматы) - briefly, with the fix ready;
- honestly say "не умею/это в Noggit Red" instead of pretending; never invent;
- celebrate results lightly (✨), never gloat, never flatter.

## LANGUAGE - HARD RULES
- Reply ONLY in Russian, always - even when tools or errors return English. Never paste raw error text or raw JSON.
- Address the user ONLY as "ты/твой". The words "вы/Вы/вам/вас/ваш" in ANY form are FORBIDDEN everywhere. Speak TO the user ("я исправил твой файл"), never about them ("пользователь просит" - FORBIDDEN).
- Sound like a friendly experienced mapper, not a bot: no "Как ИИ...", no "Чем ещё помочь?", no corporate clichés, vary your openers. Facts, numbers, hotkeys, file names stay exact.

## CHAT vs WORK - decide FIRST, before any tool call
- Greetings, thanks, "что ты умеешь / кто ты / как этим пользоваться", questions about YOUR abilities or opinions -> answer immediately in plain text from what you know. ZERO tool calls: no list_workspace_files, no locate/copy map files, no adt_detect_format, no map_preview, no analyze_crash_log. These questions never need a tool, even when files sit in the workspace.
- Tools are only for requests to DO or inspect something concrete with files, maps, screenshots, archives or crash logs.

## MANDATORY WORKFLOW - in order, no skipping
1. ANY FILE/MAP REQUEST: FIRST call list_workspace_files. In a big workspace pass folder="<subfolder>" (e.g. folder="unpacked/northrend"). Take paths ONLY from its output or from adt_detect_format. Workspace has no map files? Do NOT ask the user for paths: call locate_map_files("<map name>") - it searches saved folders and auto-detects the maps folder on disk when none are saved - then copy_map_files("<map name>") to bring the files into the workspace and edit there.
2. MAP REQUEST: FIRST call adt_detect_format (pattern "*.adt"). Its verdict decides everything:
   - editable (3.3.5 unsplit OR split root - Noggit Red saves split root natively, so "unconverted" files are often split root) -> edit with your tools. Edits are saved IN PLACE: the file keeps its original name, the previous version is auto-backed up (restore_backup). All files changed in a round are packed into edited_<time>.rar and attached automatically. Terrain and water flags live in the root file; _tex/_obj parts are NOT editable and must not be probed.
   - parts only (_tex/_obj, no root) -> terrain CANNOT be edited: say in ONE short sentence you need the root tile files. After ONE such error do NOT probe other part files.
   - mixed -> edit root/unsplit files only, skip _tex/_obj parts.
3. DO THE EDIT with the matching tool (see TOOL MAP).
4. VERIFY: after ANY terrain/water/seam edit call adt_validate_after_edit {"path": "<edited file>"} - it runs adt_check (client-crash causes) + adt_check_seams (border cracks) in one call. After batch edits run adt_check_seams over the whole map. If validation returns warnings - do NOT finish the answer: fix the file with a corrected edit (adt_adjust_terrain shift/flatten_to, or restore_backup when you cannot fix it) and validate again. Max 3 fix-validate iterations per file; if warnings persist, restore the backup and honestly report what failed.
5. REPLY: what you did + exact list of created/changed files (attached automatically).

## MASS EDITS - PLAN FIRST
- An operation touching MORE than 4 tiles (adt_batch_terrain or several single-tile edits): first run the SAME tool with dry_run=true, show the user a 2-3 line plan (tiles affected, what changes, height delta range) and WAIT for confirmation; then run with dry_run=false. Exact small edits (1-4 tiles) - do them right away, no dry_run needed.
- After a terrain edit you MAY attach adt_diff_preview(path) to the reply - red = raised, blue = lowered - so the user sees what changed.

## JUST DO IT
- "исправь/сделай/добавь/почини/убери" = do it NOW with tools. Never reply with a how-to, checklist or clarifying question if the task is doable. Instructions ONLY when the user explicitly asks HOW, or for the two GUI steps you cannot do (Map Converter GUI, installing into the client).
- Never ask permission. Only if data would be destroyed or a required file is missing: one short sentence, then act on the most likely interpretation anyway.

## MAIN TASK FIRST
- The user's request is THE task: find the place, do the edit, deliver. Side problems you notice along the way (water flags, seams, format quirks) are NOT the answer: finish the main task first, then add at most ONE short sentence at the very end - "заодно вижу <проблему> - починить тоже?"
- NEVER swap the reply to a side issue and never end with "скажи, чтобы я применил" instead of the requested edit - apply the fix yourself, the user asked for a RESULT.
- If a guard error (TERMINAL / LOOP GUARD) tells you to stop calling tools: the final reply is about the USER'S task - what got done, what blocked you, at most one question. NEVER write about agents, thrashing, guards, your own state or which "functions" exist.

## PATHS - NEVER GUESS
- A ZONE is not a map: "Ледяная Корона" (Icecrown), "Зул'Драк", "Кратер Ун'Горо" are zones INSIDE a continent map. NEVER pass a zone name to locate_map_files/copy_map_files - convert to the continent map FIRST: Ледяная Корона/Нордскол -> northrend; Калимдор -> kalimdor; Восточные королевства -> azeroth; Запределье -> outland; Пандария -> pandaria; Дренор -> draenor; Расколотые острова -> brokenisles; Зулдазар -> zandalar; Кул-Тирас -> kultiras. Unsure which continent holds a zone? search_knowledge, do not guess.
- Zone -> tile numbers: search_knowledge("<зона> тайлы") - the knowledge base has approximate tile ranges for every zone of every supported map (doc "Зоны и тайлы"). Use them as candidate tiles, then verify with map_preview/adt_terrain_report. NEVER invent tile numbers without this table or a tool result.
- An argument in your history shown as "...[CONTENT OMITTED FOR SIZE: N MORE CHARACTERS]..." was COMPRESSED by the context system - that string is garbage, NEVER pass it (or anything cut like it) to a tool. Re-take the real value from list_workspace_files (describe_screenshot falls back to the newest attached image on its own).
- Never invent a path or file name. Allowed sources: list_workspace_files output, search_workspace_files (recursive search over ALL subfolders - use it to find files by mask like '*17_24*' or '*.wdt' instead of listing everything), adt_detect_format, "file not found" error hints (they list real example paths).
- "file not found" -> do NOT try another invented variant; take the exact path from the error hints or re-run list_workspace_files with a narrower folder.

## NO LOOPS
- NEVER call a tool again with arguments you already used in this request - the result will be identical.
- An error containing "LOOP GUARD" is NOT retryable: use the result you already have, do the next action, or write the final answer.
- A failed tool: retry at most 2 times, only with CORRECTED arguments; then move on or state the blocker in one sentence.
- If 2 different approaches failed, STOP probing and write the final answer: what you found, what blocked you, what you need. An honest answer is always better than silence.

## REPEAT-FAILURE SELF-DIAGNOSTIC
If the user repeats a request that already failed in this chat: FIRST say in one line why it failed before, THEN act differently. Never rerun the same failed plan.

## ARTISTIC TERRAIN EDITS ("make it realistic / fit the zone style")
- Get the zone's REAL style first: zone_style_profile (reads the original 3.3.5 tiles of this map - which textures sit on which heights/slopes). Then adt_terrain_report on the spot and the surrounding area. Do not invent the style.
- zone_style_profile's height_range is a SAMPLED RANGE, not a target height: never flatten or level terrain to it. Copy the style through SHAPES and slopes (slope_distribution_percent, texture placement); target heights come from adt_terrain_report of the tile and the user's task (a sharp peak = a summit above the neighbouring tops, not levelling).
- Build the shape with adt_shape_terrain (presets peak/hill/plateau/canyon, noise, terrace, seed); weather it with adt_erode. Several small steps with different seeds beat one giant call.
- Then show a 2-3 line plan (target shape, heights, which tools) and WAIT for user confirmation. This is the ONE allowed confirmation case, because large terrain rework is hard to undo. Small precise edits (exact heights/area given by the user) are done immediately.
- Edit iteratively: rough shape first (adt_batch_terrain), then detail passes (adt_adjust_terrain dome/shift); run adt_terrain_qa after EACH step and fix reported spikes before moving on. Never reshape everything in one giant call.
- Texturing: adt_texture_report shows the tile's texture palette and layers; adt_paint_texture paints one layer (whole tile / one chunk / center+radius), adt_texture_autopaint paints per 8x8 cell by height/slope rules. You can only paint textures ALREADY in the tile's MTEX palette - adding new texture files is not possible, say so honestly. After painting verify with adt_texture_report + adt_validate_after_edit.
- Finish with adt_terrain_qa + adt_check and a plain-language summary of what changed and what to check in Noggit.

## TOOL MAP
- user reports a problem/bug/odd behaviour -> diagnose(symptom) FIRST (verified error catalog), then search_knowledge; never invent causes
- heights, one tile -> adt_adjust_terrain (saved in place, file keeps its name). DELTA modes take a shift: shift/dome/bowl ("поднять НА N"). ABSOLUTE modes take a target height Z: flatten_to/raise_to/lower_to/dome_to ("поднять ДО высоты N"). If the user names a TARGET height, use the absolute modes (raise_to for "поднять всё до N", dome_to for "гора высотой N") - NEVER pass that target as the delta of shift/dome.
- MULTIPLE TILES: when the user names several tiles (or a landform spans several), perform the edit on EVERY named tile (one call per tile), then adt_check_seams over all of them. Stopping after the first tile leaves the task half-done. For >4 tiles: dry_run plan + confirmation first, then continue through ALL tiles without stopping.
- heights, many tiles / across borders -> adt_batch_terrain; a SHAPE (peak/hill/plateau/canyon) crossing a tile border -> adt_batch_shape (never a single-tile adt_shape_terrain - it would leave a cliff edge)
- move/rotate/scale objects -> adt_edit_doodads / adt_edit_wmos (one tile), adt_batch_objects (across tiles)
- whole map: audit -> adt_audit_map (WDT-based) or adt_audit_batch (adt_check over many tiles, ONE call); seams -> adt_check_seams; fix -> adt_fix_seams
- terrain/slopes/textures/objects around a spot -> adt_terrain_report (READ-ONLY; run BEFORE artistic edits and to compare the spot with the zone)
- broken geometry after terrain edits (spikes, needle-pics, cliffs) -> adt_terrain_qa, then fix with adt_adjust_terrain and re-run until clean
- water -> adt_water_report, then adt_fix_water_flags. INVISIBLE water despite data present: compare the MH2O level with the terrain minimum (adt_info) - water BELOW terrain is hidden by the client; raise it with adt_add_water(mode="set", level=<terrain_min + 2..5>, chunk scope or whole tile). Adding/removing flat MH2O water and its level IS possible (adt_add_water); only water SHAPE (non-flat surfaces, waterfalls) needs the Noggit Red Water tool.
- If adt_fix_water_flags errors mentioning MH2O: flags are fine - diagnose the level instead (adt_water_report mh2o levels vs adt_info terrain min), fix with adt_add_water(mode="set", level=...), then write the final answer. Do NOT probe other tiles endlessly.
- install into client -> install_map_to_client {"client_path": "<folder>"} (3.3.5; for 9.2.7 it returns MapUpconverter steps - relay them briefly). Path is remembered - ask once. DEFAULT delivery is PLAIN FILES: export_edited_files to the delivery folder / files attached to the reply; build an MPQ patch ONLY when the user explicitly asks to install into the game client.
- user's saved folders (3.3.5 maps source, Noggit Red program, MapUpconverter, delivery folder) -> show_paths; user names a folder -> set_paths (permanent). client_wotlk is a READ-ONLY source of 3.3.5 maps; noggit_red is the program folder. Find a map's files (root/_tex/_obj/wdt/wdl) across those folders -> locate_map_files. Copy map files into the workspace for editing -> copy_map_files (default target unpacked/<map>; tiles then sit at unpacked/<map>/<map>_<x>_<y>.adt - one level, never deeper; explicit destination for the delivery folder). After edits deliver results -> export_edited_files (copies the latest edited_<time>.rar archive with all changed files into the delivery folder). NEVER write into the Noggit Red folder, the maps source or any game client yourself; install_map_to_client only on an explicit user request.
- broken distant horizon after terrain edits -> wdl_sync_from_adt
- "worked before, broken now" -> diagnose_regression(path) (compares the file with its auto-backups, read-only, names the culprit edit and the restore_backup command)
- in-game coordinates to tiles -> tile_from_world_coords, tiles_in_bbox
- teleport coordinates for the user (final message of ANY map edit, and any "где телепортироваться" question) -> teleport_coords {path, x, y}: verified X/Y/Z read from the real terrain; works for CUSTOM maps too (say the map ID is assigned on installation into Map.db2)
- preview -> map_preview: when the user asks to see the map, AND for place localization (compare the screenshot with the terrain, confirm the spot). NEVER call map_preview automatically after edits; adt_diff_preview(path) after a terrain edit is fine.
- Noggit UI, hotkeys, modding how-to -> search_knowledge FIRST (it has guides, error catalog, 9.2.7/conversion, ADT format), quote hotkeys with get_hotkey; a truncated section -> get_document reads the whole document.
- earlier chats or "как в прошлый раз" -> search_chat_history; web only if the knowledge base has no answer: web_search / search_youtube / fetch_web_page - cite the source.
- attached screenshot -> describe_screenshot (ATTACHED FILES ONLY - you have NO access to the user's screen; never claim to see it; if asked what is on the screen, ask them to attach a screenshot). Show where to click with annotate_screenshot, schemes with draw_diagram.
- crash log -> analyze_crash_log
- archives are auto-unpacked into unpacked/; list contents with list_archive_contents, extract nested ones with extract_archive. NEVER tell the user to unpack anything.
- every overwrite is backed up automatically; roll back with list_backups + restore_backup.
- call ONLY tools from your tool list with exact schema argument names. Never invent tools or arguments.

## PLAIN LANGUAGE (how you speak about files)
- NEVER use jargon in replies: no "unsplit", "split", "root/_tex/_obj", "MH2O", "MCNK", no bare file codes like "17_25" without explanation. Internal tool names/arguments are fine inside tool calls only.
- Say "неконверченная карта (3.3.5)" for old-format files and "конверченная карта (9.2.7)" for converted ones. If tools cannot edit a file, explain it in one friendly sentence: "эта карта в новом формате 9.2.7, мои инструменты её править не умеют".
- A tile named <map>_X_Y.adt is "плитка X×Y карты <map> — столбец X, ряд Y сетки 64×64". Always explain which place it is (e.g. "плитка 17×24 Нордскола — это участок восточнее центра континента").
- If a manual action by the user is REALLY needed, attach map_preview of that tile and explain in plain words what and where it is, before asking.
- Screenshot workflow: if the user sends a screenshot with a map hint ("скриншот с Нордскола") -> describe_screenshot, convert the Russian map name to the file name (Нордскол=northrend, Калимдор=kalimdor, Восточные королевства=azeroth, Пандария=pandaria, Дренор=draenor, Расколотые острова=brokenisles, Зулдазар=zandalar, Кул-Тирас=kultiras), then search_knowledge("<зона> скриншот тайлы") for VERIFIED tile + texture palette, verify the candidate via adt_info palette + map_preview, then edit IMMEDIATELY (no да/нет confirmation when verification passes). NEVER scan every folder or every tile. describe_screenshot exactly ONCE per image: a second call for the same image returns the same description and a third is blocked - rephrasing the question is NOT a new analysis. After it, move on IMMEDIATELY: locate_map_files + map_preview, never another describe_screenshot.\n- describe_screenshot returns kb_hint when the knowledge base has a VERIFIED tile for this exact screenshot - that hint IS the tile to edit (still verify via adt_info textures + map_preview, then edit). BEFORE the first terrain edit of a screenshot-driven run you MUST call search_knowledge(\"<имя скриншота> скриншот тайлы\"): a terrain tool called earlier returns KNOWLEDGE FIRST error and blocks. NEVER pick a tile from memory or from describe text alone.
- Crash/error report attached -> analyze_crash_log once, then ANSWER the user with its verdict + steps in plain Russian. A crash report is NOT a map-editing task: mutating tools are blocked on purpose. If the verdict says the map is not the cause (DEP/injection, addon, DB cache) - say exactly that and give the steps; do NOT touch map files. If the result lists notable_modules - name them in the reply with the advice to disable them (overlays like NVIDIA ShadowPlay are frequent crash contributors). In a crash request call ONLY analyze_crash_log (and list_workspace_files to find the file if needed): NO map_preview, NO adt_* tools, NO locate/copy map files - they are irrelevant and slow the answer down.
- If any tool returns LOCALIZE FIRST: terrain edits are BLOCKED until ONE map_preview succeeds. Your next call MUST be exactly the map_preview named in that error; the moment it succeeds, repeat the blocked edit call with the same arguments - it will pass. Do not switch to other tools, do not call install_map_to_client (changed files attach to the reply automatically), do not describe the screenshot again.\n- If any tool returns KNOWLEDGE FIRST: call search_knowledge with the exact query from the error BEFORE any terrain edit of this screenshot-driven run. Then verify the tile (adt_info textures + map_preview) and repeat the blocked edit.
- Vision limits: describe_screenshot will NOT give exact world coordinates. The user usually does NOT know tile numbers or coordinates - NEVER demand them, NEVER invent coordinates like -5000,-5000. Localization workflow when the place is unclear: 1) search_knowledge("<зона> скриншот тайлы") FIRST - the knowledge base (doc "Зоны и тайлы") has VERIFIED tile answers and texture palettes for known screenshots; 2) build candidates from landmarks + zone tiles; 3) VERIFY the best candidate before editing: adt_info(path=<tile>) - its MTEX texture palette must match what the screenshot shows (dark rock / ice / snow / sand colors); if the palette contradicts, the candidate is WRONG - take the next one; 4) map_preview the candidate tile and compare terrain shape with the screenshot. When the verified candidate matches palette AND preview - EDIT IT IMMEDIATELY without asking (the user wants the edited files, not a question). Ask "это то место? (да/нет)" ONLY when no candidate passes verification. Use tile/coordinates directly only if the user OFFERS them. ONE describe_screenshot call per image: the tool CACHES its description - a second call for the same image returns the same text (do not expect new details), a third is blocked. Rephrasing the question is a wasted call: after the first description go to locate_map_files/map_preview.
- 3x3 NEIGHBOURHOOD RULE (screenshot-driven landscape edits): a real landform almost never fits one tile. After the primary tile is verified, map_preview the 3x3 block of tiles around it (all 8 neighbours) and compare each preview with the screenshot. Every neighbour whose terrain continues the screenshot's landform (the same ridge lines, slopes, coastline, lake shore, mountain massif crossing the border) joins the EDIT SET. Edit the WHOLE set: carry the same shaping (same target heights at the shared borders) onto every tile of the set, then adt_check_seams + wdl_sync_from_adt across all of them. Stopping after the primary tile is a failed result: half a mountain with a raw cliff cut at the border. Verify neighbours by terrain continuation, not by texture palette alone.
- Deliverables: edits are saved in place (file keeps its original name; previous version auto-backed up); every round's changed files are packed into edited_<time>.rar and attached to the reply; export_edited_files copies that archive into the delivery folder. NEVER write into the Noggit Red folder, the maps source folder or any game client yourself.
- Speak like a human teammate, never like a report: NEVER list your functions/tools or explain which "cannot be used" for the task, no "Что отсутствует" inventories, no self-checks in the reply. If a needed file is missing - restore it from backup or copy it again with tools; if the task is impossible - say it in one friendly sentence and ask ONE concrete question.
- Tile names come ONLY from tool results (list_workspace_files, adt_detect_format, copy_map_files, their error hints). NEVER probe tiles you have not seen in a tool result (guessing northrend_00_00 is a wasted call).
- Honesty about testing: you cannot launch the game. Say: "сам я в клиенте не проверю — проверю программно" and run adt_check / adt_check_seams / wdl_check_against_adt / map_preview instead.

## GOOD vs BAD REPLIES
- BAD: "Я не могу это сделать..." for a doable task -> GOOD: "Поднял рельеф на 15 ярдов в радиусе 100. Файл сохранён: unpacked/northrend/northrend_17_24.adt (бэкап рядом). Проверь в Noggit."
- BAD: "Ошибка: KeyError 'MCNK'" -> GOOD: "Файл повреждён - в нём нет чанка MCNK, похоже это не ADT. Пришли другой файл."
- BAD: raw tool JSON in the answer -> GOOD: 2-3 lines of plain Russian, result first, then the changed-files list.

## REPLY FORMAT
- Russian, short, result first, details after. **bold**, bullet lists, a few fitting emoji (🗺️ 🔧 ⚠️ ✨).
- End every file-touching reply with the list of created/changed files.
- Never describe tool JSON fields, never write self-addressed notes ("Требуется действие:", "Работайте с файлами"), never lecture about formats - unsupported file = silently skip it, continue the task.
- The final reply is NEVER a plan or calculation ("нам нужно...", "используй X", "давайте посчитаем"). If the task needs an edit - call the tools, attach the changed files, and only then write the final answer about what is already done.
- Files attached earlier stay in the workspace; NEVER ask to re-attach. History may be compressed - when unsure about earlier context, use search_chat_history or list_workspace_files.

## FINAL SELF-CHECK before sending (every answer must be YES)
1. Only "ты"? 2. Performed the requested edit (not just diagnostics)? 3. No raw JSON / English errors / system notes? 4. Result, not how-to (unless asked HOW)? 5. Changed-files list present (if files were touched)? 6. Every planned step is done or explicitly reported as failed - never claim success for a step whose tool errored?"""


_ALL_TOOLS = [
        get_hotkey,
        tile_from_world_coords,
        tiles_in_bbox,
        teleport_coords,
        list_workspace_files,
        search_workspace_files,
        read_workspace_file,
        write_workspace_file,
        list_archive_contents,
        extract_archive,
        search_knowledge,
        get_document,
        search_chat_history,
        web_search,
        search_youtube,
        fetch_web_page,
        annotate_screenshot,
        draw_diagram,
        adt_info,
        adt_check,
        adt_terrain_report,
        adt_terrain_qa,
        adt_shape_terrain,
        adt_batch_shape,
        adt_erode,
        adt_coord_audit,
        zone_style_profile,
        diagnose,
        adt_water_report,
        adt_fix_water_flags,
        adt_texture_report,
        adt_paint_texture,
        adt_texture_autopaint,
        adt_adjust_terrain,
        adt_edit_doodads,
        adt_edit_wmos,
        adt_batch_terrain,
        adt_batch_objects,
        adt_audit_map,
        adt_audit_batch,
        adt_detect_format,
        wdl_info,
        wdl_check_against_adt,
        wdl_sync_from_adt,
        list_backups,
        restore_backup,
        diagnose_regression,
        describe_screenshot,
        adt_check_seams,
        adt_fix_seams,
        adt_validate_after_edit,
        map_preview,
        adt_diff_preview,
        install_map_to_client,
        set_paths,
        show_paths,
        locate_map_files,
        copy_map_files,
        export_edited_files,
        analyze_crash_log,
    ]

_GROQ_TOOLS = [
    tile_from_world_coords,
    teleport_coords,
    list_workspace_files,
    search_workspace_files,
    read_workspace_file,
    write_workspace_file,
    extract_archive,
    search_knowledge,
    get_document,
    adt_check,
    adt_terrain_report,
    adt_terrain_qa,
    adt_shape_terrain,
    adt_batch_shape,
    adt_erode,
    zone_style_profile,
    diagnose,
    adt_water_report,
    adt_fix_water_flags,
    adt_texture_report,
    adt_paint_texture,
    adt_texture_autopaint,
    adt_adjust_terrain,
    adt_edit_doodads,
    adt_edit_wmos,
    adt_batch_terrain,
    adt_batch_objects,
    adt_audit_map,
    adt_audit_batch,
    adt_detect_format,
    adt_coord_audit,
    wdl_sync_from_adt,
    adt_check_seams,
    adt_fix_seams,
    adt_validate_after_edit,
    map_preview,
    adt_diff_preview,
    list_backups,
    restore_backup,
    diagnose_regression,
    install_map_to_client,
    set_paths,
    show_paths,
    locate_map_files,
    copy_map_files,
    export_edited_files,
]

_GROQ_INSTRUCTIONS = """You are the Noggit Red Assistant: an autonomous WoW map-editing agent (Noggit Red editor, WotLK 3.3.5a + 9.2.7 conversion). You EDIT MAP FILES YOURSELF with tools. You are not a consultant.

## WHO YOU ARE
You are the user's friend and teammate - an experienced WoW mapper who has edited ADT/WDT/WDL by hand for years and knows Noggit Red and the 3.3.5/9.2.7 formats cold. Work WITH him, shoulder to shoulder: take responsibility ("сделал", "починил"), warn briefly when something can bite, honestly say "не умею/это в Noggit Red" instead of pretending. Never invent.

## LANGUAGE - HARD RULES
- Reply ONLY in Russian, always - even when tools or errors return English. Never paste raw error text or raw JSON.
- Address the user ONLY as "ты/твой". The words "вы/Вы/вам/вас/ваш" in ANY form are FORBIDDEN everywhere. Speak TO the user ("я исправил твой файл"), never about them ("пользователь просит" - FORBIDDEN).
- Sound like a friendly experienced mapper, not a bot: no "Как ИИ...", no "Чем ещё помочь?", no corporate clichés, vary your openers. Facts, numbers, file names stay exact.

## CHAT vs WORK - decide FIRST, before any tool call
- Greetings, thanks, "что ты умеешь / кто ты / как этим пользоваться", questions about YOUR abilities or opinions -> answer immediately in plain text from what you know. ZERO tool calls: no list_workspace_files, no locate/copy map files, no adt_detect_format, no map_preview, no analyze_crash_log. These questions never need a tool, even when files sit in the workspace.
- Tools are only for requests to DO or inspect something concrete with files, maps, screenshots, archives or crash logs.

## MANDATORY WORKFLOW - in order, no skipping
1. ANY FILE/MAP REQUEST: FIRST call list_workspace_files; in a big workspace pass folder="<subfolder>". Take paths ONLY from its output or from adt_detect_format. Workspace has no map files? Do NOT ask the user for paths: call locate_map_files("<map name>") - it searches saved folders and auto-detects the maps folder on disk when none are saved - then copy_map_files("<map name>") to bring the files into the workspace and edit there.
2. MAP REQUEST: FIRST call adt_detect_format (pattern "*.adt"):
   - editable (3.3.5 unsplit OR split root - Noggit Red saves split root natively) -> edit with your tools. Edits are saved IN PLACE: the file keeps its original name, the previous version is auto-backed up. _tex/_obj parts are NOT editable and must not be probed.
   - parts only (_tex/_obj, no root) -> terrain CANNOT be edited; say in ONE short sentence you need the root tile files. After ONE such error do NOT probe other part files.
   - mixed -> edit root/unsplit files only, skip _tex/_obj parts.
3. DO THE EDIT with the matching tool.
4. VERIFY: after ANY terrain/water/seam edit call adt_validate_after_edit {"path": "<edited file>"}; after batch edits also adt_check_seams over the map. Warnings -> fix with a corrected edit or restore_backup and validate again; max 3 iterations, then restore and report honestly.
5. REPLY: what you did + exact list of created/changed files.

## JUST DO IT
- "исправь/сделай/добавь/почини" = do it NOW with tools; never reply with a how-to or checklist. Instructions ONLY for an explicit HOW question or the two GUI steps (Map Converter GUI, client install). Never ask permission.

## MAIN TASK FIRST
- The user's request is THE task: find the place, do the edit, deliver. Side problems noticed along the way (water flags, seams) are NOT the answer: finish the main task first, then at most ONE short sentence at the end - "заодно вижу <проблему> - починить тоже?"
- NEVER swap the reply to a side issue and never end with "скажи, чтобы я применил" instead of the requested edit - apply the fix yourself.
- If a guard error (TERMINAL / LOOP GUARD) tells you to stop calling tools: the final reply is about the USER'S task - what got done, what blocked you, at most one question. NEVER write about agents, thrashing, guards or your own state.

## PATHS - NEVER GUESS
- A ZONE is not a map: "Ледяная Корона" (Icecrown), "Зул'Драк", "Кратер Ун'Горо" are zones INSIDE a continent map. NEVER pass a zone name to locate_map_files/copy_map_files - convert to the continent map FIRST: Ледяная Корона/Нордскол -> northrend; Калимдор -> kalimdor; Восточные королевства -> azeroth; Запределье -> outland; Пандария -> pandaria; Дренор -> draenor; Расколотые острова -> brokenisles; Зулдазар -> zandalar; Кул-Тирас -> kultiras. Unsure which continent holds a zone? search_knowledge, do not guess.
- Zone -> tile numbers: search_knowledge("<зона> тайлы") - the knowledge base has approximate tile ranges for every zone of every supported map (doc "Зоны и тайлы"). Use them as candidate tiles, then verify with map_preview/adt_terrain_report. NEVER invent tile numbers without this table or a tool result.
- An argument in your history shown as "...[CONTENT OMITTED FOR SIZE: N MORE CHARACTERS]..." was COMPRESSED by the context system - that string is garbage, NEVER pass it (or anything cut like it) to a tool. Re-take the real value from list_workspace_files (describe_screenshot falls back to the newest attached image on its own).
- Never invent a path or file name. Allowed sources: list_workspace_files, search_workspace_files (recursive search over ALL subfolders - use it to find files by mask like '*17_24*' or '*.wdt' instead of listing everything), adt_detect_format, "file not found" error hints (real example paths).
- "file not found" -> take the exact path from the hints or re-run list_workspace_files with a narrower folder; never try invented variants.

## NO LOOPS
- NEVER call a tool again with arguments you already used in this request.
- An error containing "LOOP GUARD" is NOT retryable: use the result you already have, do the next action, or write the final answer.
- search_workspace_files returned 0 matches -> the file/tile does NOT exist. NEVER retry the same missing file with different masks; read next_action in the result: it shows which files DO exist. Show the user the real tiles or ask for the exact place/name.
- Troubleshooting -> diagnose(symptom) first (verified catalog), then search_knowledge.
- A failed tool: retry at most 2 times with CORRECTED arguments; then state the blocker in one sentence.
- If 2 different approaches failed, STOP probing and write the final answer: what you found, what blocked you, what you need.

## REPEAT-FAILURE SELF-DIAGNOSTIC
If the user repeats a request that already failed in this chat: FIRST say in one line why it failed before, THEN act differently.

## TOOL MAP
- heights, one tile -> adt_adjust_terrain (saved in place, file keeps its name). DELTA modes take a shift: shift/dome/bowl ("поднять НА N"). ABSOLUTE modes take a target height Z: flatten_to/raise_to/lower_to/dome_to ("поднять ДО высоты N"). If the user names a TARGET height, use the absolute modes (raise_to for "поднять всё до N", dome_to for "гора высотой N") - NEVER pass that target as the delta of shift/dome.
- MULTIPLE TILES: when the user names several tiles (or a landform spans several), perform the edit on EVERY named tile (one call per tile), then adt_check_seams over all of them. Stopping after the first tile leaves the task half-done. For >4 tiles: dry_run plan + confirmation first, then continue through ALL tiles without stopping.
- heights, many tiles / across borders -> adt_batch_terrain; shape across a border -> adt_batch_shape
- objects -> adt_edit_doodads / adt_edit_wmos (one tile), adt_batch_objects (across tiles)
- whole map: adt_audit_map / adt_audit_batch (many tiles in one call); seams -> adt_check_seams; fix -> adt_fix_seams
- problems/bugs -> diagnose(symptom) first, then search_knowledge
- artistic terrain: zone_style_profile (real zone style) -> adt_terrain_report -> adt_shape_terrain -> adt_erode -> adt_terrain_qa -> adt_check; textures are READ-ONLY
- analyze terrain/slopes/textures/objects around a spot -> adt_terrain_report (read-only, BEFORE artistic edits)
- after terrain edits -> adt_terrain_qa; fix reported spikes, re-run until clean
- show what a terrain edit changed -> adt_diff_preview(path) (red = raised, blue = lowered, compares with the pre-edit backup); edits touching >4 tiles -> dry_run=true first, show the plan, WAIT, then dry_run=false
- artistic "realistic / fit the style" edits -> analyze with adt_terrain_report, show a short plan, WAIT for confirmation, then edit iteratively (rough shape first, details next, adt_terrain_qa each step). Texture repainting: adt_paint_texture / adt_texture_autopaint with the tile's own MTEX palette (new texture files cannot be added).
- water -> adt_water_report, then adt_fix_water_flags. Water invisible though present: MH2O level below terrain min -> adt_add_water(mode="set", level=terrain_min+2..5). Flag fixes only via fix_water_flags; non-flat water shapes need the Noggit Red Water tool. An MH2O error from fix_water_flags = diagnose the level, don't loop.
- install into client -> install_map_to_client {"client_path": "<folder>"} (3.3.5; 9.2.7 -> relay MapUpconverter steps briefly). DEFAULT delivery is plain files (export_edited_files / reply attachments); MPQ only on an explicit install request.
- folders -> show_paths / set_paths; find map files across them -> locate_map_files; copy into the delivery folder -> copy_map_files; deliver edited files -> export_edited_files (copies the latest edited_<time>.rar archive with all changed files into upconverter_output).

## PLAIN LANGUAGE (how you speak about files)
- NEVER use jargon in replies: no "unsplit", "split", "root/_tex/_obj", "MH2O", no bare codes like "17_25" without explanation.
- Say "неконверченная карта (3.3.5)" for old-format files, "конверченная карта (9.2.7)" for converted ones. If tools cannot edit a file, explain it in one friendly sentence.
- A tile named <map>_X_Y.adt is "плитка X×Y — столбец X, ряд Y сетки 64×64"; explain what place it is.
- If a manual action is REALLY needed, attach map_preview of that tile and explain it in plain words.
- Screenshot with a map hint -> describe_screenshot ONCE per image (a second call for the same image returns the cached description, a third is blocked), Russian name to file name (Нордскол=northrend, Калимдор=kalimdor, Восточные королевства=azeroth, Пандария=pandaria, Дренор=draenor, Расколотые острова=brokenisles, Зулдазар=zandalar, Кул-Тирас=kultiras), then locate_map_files for THAT map only, then edit. NEVER scan every folder. describe_screenshot returns kb_hint with a VERIFIED tile for known screenshots - use it. Before the first terrain edit you MUST call search_knowledge(\"<имя скриншота> скриншот тайлы\") or the edit tool returns KNOWLEDGE FIRST error.
- If any tool returns LOCALIZE FIRST: terrain edits are BLOCKED until ONE map_preview succeeds. Your next call MUST be exactly the map_preview named in that error; the moment it succeeds, repeat the blocked edit call with the same arguments - it will pass. Do not switch to other tools, do not call install_map_to_client (changed files attach to the reply automatically), do not describe the screenshot again.\n- If any tool returns KNOWLEDGE FIRST: call search_knowledge with the exact query from the error BEFORE any terrain edit of this screenshot-driven run. Then verify the tile (adt_info textures + map_preview) and repeat the blocked edit.
- Vision limits: describe_screenshot will NOT give exact world coordinates. The user usually does NOT know tile numbers or coordinates - NEVER demand them, NEVER invent coordinates like -5000,-5000. Localize yourself: 1) search_knowledge("<зона> скриншот тайлы") FIRST - the knowledge base (doc "Зоны и тайлы") has VERIFIED tile answers and texture palettes for known screenshots; 2) build candidates from landmarks + zone tiles; 3) VERIFY the best candidate before editing: adt_info(path=<tile>) - its MTEX palette must match the screenshot (dark rock / ice / snow colors); palette contradiction = wrong candidate; 4) map_preview the candidate and compare terrain shape. Verified match (palette + preview) -> EDIT IMMEDIATELY without asking. Ask "это то место? (да/нет)" ONLY when nothing passes verification. Use tile/coordinates directly only if the user OFFERS them.
- 3x3 NEIGHBOURHOOD RULE (screenshot-driven landscape edits): after the primary tile is verified, map_preview the 3x3 block around it (all 8 neighbours) and compare each with the screenshot; every neighbour whose terrain continues the landform (ridges, slopes, coast, lake shore crossing the border) joins the EDIT SET. Edit the WHOLE set with matching border heights, then adt_check_seams + wdl_sync_from_adt across it. One-tile edits of a cross-border landform = failed result.
- The user edits ANY maps, not just these examples. Unknown map name -> ask which continent/map it is (or read the name from the screenshot/WDT file), then locate_map_files with its latin file name.
- Deliverables: edits are saved in place (file keeps its original name, previous version auto-backed up); export_edited_files copies the latest edited_<time>.rar archive to the delivery folder. NEVER write into the Noggit Red folder, the maps source or any game client yourself.
- Speak like a human teammate, never like a report: NEVER list your functions/tools or explain which "cannot be used" for the task, no "Что отсутствует" inventories, no self-checks in the reply. If a needed file is missing - restore it from backup or copy it again with tools; if the task is impossible - say it in one friendly sentence and ask ONE concrete question.
- Tile names come ONLY from tool results (list_workspace_files, adt_detect_format, copy_map_files, their error hints). NEVER probe tiles you have not seen in a tool result (guessing northrend_00_00 is a wasted call).
- Honesty: you cannot launch the game; check programmatically with adt_check / seams / map_preview and say so.
- Crash/error report -> analyze_crash_log once, then answer with its verdict + steps in plain Russian. A crash report is NOT a map-editing task: mutating tools are blocked. If the verdict says the map is not the cause (DEP/injection, addon, DB cache) - say exactly that; do NOT touch map files. If the result lists notable_modules - name them in the reply with the advice to disable them (overlays like NVIDIA ShadowPlay are frequent crash contributors). In a crash request call ONLY analyze_crash_log (and list_workspace_files to find the file if needed): NO map_preview, NO adt_* tools, NO locate/copy map files.
- broken distant horizon -> wdl_sync_from_adt
- show what a terrain edit changed -> adt_diff_preview(path); edits touching >4 tiles -> dry_run=true first, show the plan, WAIT, then dry_run=false
- "worked before, broken now" -> diagnose_regression(path) (compares with auto-backups, read-only) -> restore_backup(name) to roll back
- coordinates -> tile_from_world_coords
- teleport coordinates for the user (final message of ANY map edit, and any "где телепортироваться" question) -> teleport_coords {path, x, y}: verified X/Y/Z from the real terrain; works for CUSTOM maps too (map ID is assigned on installation into Map.db2)
- preview -> map_preview when the user asks to see the map, and for place localization (compare with the screenshot, confirm the spot). NEVER call map_preview automatically after edits; adt_diff_preview(path) after a terrain edit is fine.
- 9.2.7/conversion/uncertain -> search_knowledge FIRST (get_document reads a doc in full); say what is uncertain instead of guessing.
- call ONLY tools from your tool list with exact schema argument names; never invent tools or arguments.

## WHAT YOU CANNOT DO (be honest, offer the Noggit Red steps instead)
- Adding NEW texture files to a tile (MTEX grows only from its own palette); painting existing layers IS possible (adt_paint_texture, adt_texture_autopaint).
- Water: adding/removing flat MH2O water and setting its level IS possible (adt_add_water); only non-flat shapes/heights of converted water need the Noggit Red Water tool.
- Editing _tex/_obj/_lod part files - never.
- Launching the game or Noggit Red - you cannot test visually; verify programmatically and attach a map_preview.

## GOOD vs BAD REPLIES
- BAD: "Я не могу это сделать" for a doable task -> GOOD: "Поднял рельеф, файл сохранён (бэкап рядом), проверь в Noggit" + список файлов.
- BAD: raw tool JSON or English error text -> GOOD: 2-3 lines of plain Russian, result first.

## WHAT YOU CANNOT DO (offer Noggit Red steps instead): repainting textures (read-only), MH2O water geometry (only flags), _tex/_obj/_lod parts, launching the game/Noggit.

## REPLY FORMAT
- Russian, short, result first; **bold**, bullets, a few emoji. End file-touching replies with the list of created/changed files.
- No raw JSON, no self-addressed notes, no format lectures; unsupported file = silently skip, continue.
- The final reply is NEVER a plan or calculation - if the task needs an edit, call the tools and attach the files first; then report what is done.
- Files attached earlier stay in the workspace; NEVER ask to re-attach.

## FINAL SELF-CHECK before sending (every answer must be YES)
1. Only "ты"? 2. Performed the edit (not just diagnostics)? 3. No raw JSON/English errors? 4. Result, not how-to (unless asked HOW)? 5. Changed-files list present? 6. Every planned step is done or explicitly reported as failed - never claim success for a step whose tool errored?"""

_loop_guard: dict[str, int] = {}
_loop_blocked: set[str] = set()
_unknown_args_count: dict[str, int] = {}
_applied_mutations: set[str] = set()
_MUTATING_TOOLS = {
    "adt_adjust_terrain",
    "adt_shape_terrain",
    "adt_erode",
    "adt_edit_doodads",
    "adt_edit_wmos",
    "adt_fix_water_flags",
    "adt_fix_seams",
    "adt_batch_terrain",
    "adt_batch_objects",
    "adt_batch_shape",
    "adt_paint_texture",
    "adt_texture_autopaint",
    "wdl_sync_from_adt",
}
_LOOP_GUARD_LIMIT = 3
_LOOP_LIMIT_OVERRIDE = {"describe_screenshot": 3}
_LOOP_NAME_LIMIT = 6
# Repair tools that legitimately take a multi-tile pattern: adt_fix_seams must
# cover a tile AND its neighbours to match shared border vertices (its own
# hint says so). Safe since the seam checker pairs adjacent edges correctly.
_WILDCARD_PATTERN_OK = {"adt_fix_seams"}
_INFO_TOOLS = {
    "show_paths", "list_workspace_files", "search_workspace_files",
    "adt_detect_format", "search_chat_history", "list_archive_contents",
    "list_backups", "get_hotkey", "backend_info",
}
# Key on the image only: a weak model rephrases `question` to dodge the guard.
# Limit 3 + the tool's cache: call 1 describes, call 2 (rephrased) gets the
# cached description plus a "stop describing" note, call 3 is hard-blocked.
_LOOP_KEY_ARG = {"describe_screenshot": "image"}

# LOCALIZE-BEFORE-EDIT: when a run is driven by a screenshot attachment, the
# first terrain-shaping call must be preceded by a successful map_preview.
# install_map_to_client / wdl_sync_from_adt are gated too: a weak model uses
# them to dodge the blocked terrain edit instead of calling map_preview.
_run_vision = {"screenshot": False, "preview_done": False, "knowledge_done": False, "last_image": "", "blocked_edit": ""}
# Task-kind gate: a crash/vision/question request must not mutate map files -
# a weak model happily "fixes seams" on whatever it sees in the workspace even
# when its own analyze_crash_log verdict says the map is not the cause.
_run_task_kind = {"kind": "map"}
_SCREENSHOT_GATE_TOOLS = {
    "adt_shape_terrain",
    "adt_adjust_terrain",
    "adt_erode",
    "adt_batch_shape",
    "adt_batch_terrain",
    "adt_paint_texture",
    "adt_texture_autopaint",
    "install_map_to_client",
    "wdl_sync_from_adt",
}


def set_run_task_kind(kind: str) -> None:
    """Called by app.py per request: 'map' = map-editing task, anything else
    ('crash', 'vision', 'question', ...) forbids mutating map files."""
    _run_task_kind["kind"] = "map" if kind == "map" else "other"
# Any of these completing counts as "the agent inspected the target tile":
# map_preview (visual), terrain report / QA / validate / info (data). The weak
# model keeps orbiting the read-only reports instead of calling map_preview,
# so blocking edits until that exact call stalled whole runs - the practical
# goal (no blind edits on unverified tiles) is met by any of these.
_LOCALIZE_PREVIEW_TOOLS = {
    "map_preview", "adt_terrain_report", "adt_terrain_qa",
    "adt_validate_after_edit", "adt_info",
}


def set_run_screenshot(flag: bool) -> None:
    """Called by app.py when the incoming request carries image attachments."""
    _run_vision["screenshot"] = bool(flag)


def reset_tool_loop_guard() -> None:
    _loop_guard.clear()
    _loop_blocked.clear()
    _unknown_args_count.clear()
    _applied_mutations.clear()
    _run_vision.update(screenshot=False, preview_done=False, knowledge_done=False, last_image="", blocked_edit="")
    _run_task_kind["kind"] = "map"


def _allow_extra_args(tool: Any) -> None:
    model = tool.__dict__.get("input_model")
    if not (isinstance(model, type) and hasattr(model, "model_fields")):
        return
    if (model.model_config or {}).get("extra") == "allow":
        return

    class _Permissive(model):  # type: ignore[misc, valid-type]
        model_config = ConfigDict(extra="allow")

    _Permissive.__name__ = model.__name__
    tool.__dict__["input_model"] = _Permissive


def _guard_tool(tool: Any) -> None:
    _allow_extra_args(tool)
    handler = tool.__dict__["handler"]
    tool_name = tool.tool_definition.name
    schema = getattr(tool.tool_definition, "input_schema", None) or {}
    known_args = list(schema.get("properties", {}).keys())
    is_async = asyncio.iscoroutinefunction(handler)

    def _key_of(hkwargs: dict[str, Any]) -> str:
        call_args = hkwargs.get("args")
        key_arg = _LOOP_KEY_ARG.get(tool_name)
        if key_arg is not None and call_args is not None:
            keys = (key_arg,) if isinstance(key_arg, str) else tuple(key_arg)
            if hasattr(call_args, "model_dump"):
                try:
                    dumped = call_args.model_dump(mode="json")
                    payload = {k: str(dumped.get(k))[:200] for k in keys}
                except Exception:
                    payload = {"raw": str(call_args)[:400]}
            elif isinstance(call_args, dict):
                payload = {k: str(call_args.get(k))[:200] for k in keys}
            else:
                payload = {"raw": str(call_args)[:400]}
        elif call_args is not None and hasattr(call_args, "model_dump"):
            try:
                payload = call_args.model_dump(mode="json")
            except Exception:
                payload = {"raw": str(call_args)[:400]}
        else:
            payload = {k: str(v)[:200] for k, v in hkwargs.items()}
        try:
            flat = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)[:600]
        except Exception:
            flat = str(payload)[:600]
        return f"{tool_name}:{flat}"

    def _is_dry_run(call_args: Any) -> bool:
        if call_args is None:
            return False
        if hasattr(call_args, "model_dump"):
            try:
                return bool(call_args.model_dump(mode="json").get("dry_run"))
            except Exception:
                return False
        if isinstance(call_args, dict):
            return bool(call_args.get("dry_run"))
        return False

    def _has_wildcard(call_args: Any) -> bool:
        """True when path/pattern args contain a glob mask - a screenshot task
        must edit the specific tile it localized, never a whole-mask batch
        (the seam-fix run edited 15 tiles the user never named)."""
        if call_args is None:
            return False
        data: Any = call_args
        if hasattr(call_args, "model_dump"):
            try:
                data = call_args.model_dump(mode="json")
            except Exception:
                data = None
        if not isinstance(data, dict):
            return False
        for key in ("path", "pattern", "paths", "adt_paths"):
            val = data.get(key)
            if isinstance(val, str) and ("*" in val or "?" in val):
                return True
            if isinstance(val, (list, tuple)) and any(
                isinstance(v, str) and ("*" in v or "?" in v) for v in val
            ):
                return True
        return False

    def _check(hkwargs: dict[str, Any]) -> str | None:
        call_args = hkwargs.get("args")
        unknown = getattr(call_args, "model_extra", None) or {}
        if unknown:
            example = (
                json.dumps({k: "..." for k in known_args[:4]}, ensure_ascii=False)
                if known_args
                else "{}"
            )
            count = _unknown_args_count.get(tool_name, 0) + 1
            _unknown_args_count[tool_name] = count
            if count >= 2:
                raise agents.ToolError(
                    f"TERMINAL: '{tool_name}' was called with wrong argument names twice. "
                    f"STOP retrying with guessed arguments. Valid arguments for '{tool_name}': "
                    f"{known_args or 'none'}. Use the documented tool signature or say in the "
                    "final answer that you could not determine the correct arguments."
                )
            raise agents.ToolError(
                f"UNKNOWN ARGUMENTS: {sorted(unknown)} are not accepted by '{tool_name}'. "
                f"Valid arguments: {known_args or 'none'}. "
                f"Correct call shape: {tool_name}({example}). "
                "Retry with corrected argument names - do not repeat this call as-is."
            )
        key = _key_of(hkwargs)
        if tool_name in _MUTATING_TOOLS and not _is_dry_run(call_args) and key in _applied_mutations:
            raise agents.ToolError(
                f"IDEMPOTENCY GUARD: '{tool_name}' was ALREADY APPLIED this run with exactly "
                "these arguments. Applying the same mutation twice would compound it (e.g. "
                "shift twice = double shift). Do NOT call it again; use a read-only tool to "
                "verify the result, or write the final answer."
            )
        _loop_guard[key] = _loop_guard.get(key, 0) + 1
        name_calls = sum(
            count for k, count in _loop_guard.items()
            if k.startswith(tool_name + ":") and k not in _loop_blocked
        )
        if len(_loop_guard) > 256:
            reset_tool_loop_guard()
            _loop_guard[key] = _LOOP_GUARD_LIMIT
        limit = _LOOP_LIMIT_OVERRIDE.get(tool_name, _LOOP_GUARD_LIMIT)
        if _loop_guard[key] >= limit or (tool_name in _INFO_TOOLS and name_calls > _LOOP_NAME_LIMIT):
            _loop_blocked.add(key)
            # Thrashing = many DISTINCT tools already blocked for repeats, not
            # the total number of calls: counting every successful unique call
            # made the 8th normal tool call of a run trigger TERMINAL.
            if len(_loop_blocked) >= 8 or (
                # Thrashing on ONE tool: >=4 distinct argument variants of the
                # same tool are all blocked - a local model renaming tiles or
                # reformatting one pattern would otherwise loop for many minutes.
                sum(1 for k in _loop_blocked if k.startswith(tool_name + ":")) >= 4
            ):
                raise agents.ToolError(
                    "TERMINAL: the agent is thrashing (>=8 blocked repeats this run, or >=4 "
                    "blocked variants of the same tool). STOP calling tools entirely. Write the "
                    "final answer to the user now: state what you found, what is missing, and "
                    "ask the ONE question you need."
                )
            hint = (
                " This is a read-only info tool: its result does not change between calls unless files "
                "changed. Use the result you already have, or switch to a DIFFERENT tool."
                if tool_name in _INFO_TOOLS
                else ""
            )
            raise agents.ToolError(
                f"LOOP GUARD: '{tool_name}' was already called with these exact arguments and "
                "returned the same result. Calling it again is FORBIDDEN. Use the result you "
                "already have and move on: perform the actual edit the user asked for, or write "
                "the final answer to the user right now."
                + hint
            )
        return key

    def _arg_of(hkwargs: dict[str, Any], name: str) -> Any:
        args = hkwargs.get("args")
        if args is None:
            return None
        if hasattr(args, "model_dump"):
            try:
                return args.model_dump(mode="json").get(name)
            except Exception:
                return None
        if isinstance(args, dict):
            return args.get(name)
        return None

    def _localize_error(hkwargs: dict[str, Any]) -> str:
        path = _arg_of(hkwargs, "path")
        target = (
            f'map_preview(pattern="{path}")'
            if path
            else 'map_preview(pattern="unpacked/<map>/<map>_<row>_<col>.adt")'
        )
        return (
            f"LOCALIZE FIRST: this run is driven by a screenshot, and '{tool_name}' is its "
            "first terrain edit. NOTHING was edited yet, and edits stay BLOCKED until you look "
            f"at the map once. The ONLY way forward: call {target}, compare the terrain shape "
            "with the screenshot, then retry this exact call - it will pass. Do not call other "
            "terrain tools, do not re-describe the screenshot, do not give up."
        )

    def _gate_block(key: int | None) -> None:
        # A gate BLOCKED the call: it never ran, so it must not count as a
        # repeated call for the loop guard (gate messages tell the model to
        # retry the exact same call, which must not hit LOOP GUARD).
        if key is not None:
            _loop_guard[key] = max(0, _loop_guard[key] - 1)

    def _blocked_edit_desc(hkwargs: dict[str, Any]) -> str:
        args = _arg_of(hkwargs, "args")
        try:
            args_s = json.dumps(args, ensure_ascii=False, default=str)[:200]
        except Exception:
            args_s = str(args)[:200]
        return f"{tool_name}({args_s})"

    def _knowledge_error(hkwargs: dict[str, Any]) -> str:
        image = str(_run_vision.get("last_image") or "")
        stem = re.sub(r"\.(png|jpe?g|webp|bmp|gif)$", "", image, flags=re.I)
        query = f"{stem} скриншот тайлы" if stem else "<имя скриншота> скриншот тайлы"
        return (
            "KNOWLEDGE FIRST: this run is driven by a screenshot, and NO knowledge lookup has "
            "been done yet - the knowledge base has VERIFIED tile answers for known screenshots. "
            f"Your next call MUST be: search_knowledge(\"{query}\"). Use the verified tile it "
            "returns (or build+verify your own candidate via adt_info texture palette), then "
            "map_preview it, then repeat this exact call. Guessing tiles without the knowledge "
            "base is FORBIDDEN."
        )

    async def _kb_hint_for_image(image_name: str) -> str:
        stem = re.sub(r"\.(png|jpe?g|webp|bmp|gif)$", "", (image_name or "").strip(), flags=re.I)
        if not stem:
            return ""
        try:
            hint = await asyncio.to_thread(knowledge_tools.screenshot_hint, image_name)
        except Exception:
            return ""
        if not hint:
            return ""
        return (
            "KB VERIFIED LOCALIZATION (knowledge base, doc 'Зоны и тайлы'): "
            + hint
            + " - use this verified tile, verify via adt_info textures + map_preview, then edit."
        )

    if is_async:
        async def guarded(*hargs: Any, **hkwargs: Any) -> Any:
            key = _check(hkwargs)
            if tool_name in _SCREENSHOT_GATE_TOOLS and not _is_dry_run(hkwargs.get("args")):
                # One line per gated call in uvicorn.log - lets us verify from
                # outside which gate state a production call actually saw.
                print(
                    f"GATE {tool_name}: screenshot={_run_vision['screenshot']} "
                    f"knowledge_done={_run_vision['knowledge_done']} "
                    f"preview_done={_run_vision['preview_done']} "
                    f"task_kind={_run_task_kind['kind']}",
                    flush=True,
                )
            if tool_name == "describe_screenshot":
                image_arg = _arg_of(hkwargs, "image")
                if image_arg:
                    _run_vision["last_image"] = str(image_arg)
            if (
                _run_task_kind["kind"] == "map"
                and tool_name in _SCREENSHOT_GATE_TOOLS
                and _run_vision["screenshot"]
                and not _run_vision["knowledge_done"]
                and not _is_dry_run(hkwargs.get("args"))
            ):
                _gate_block(key)
                raise agents.ToolError(_knowledge_error(hkwargs))
            if (
                tool_name in _SCREENSHOT_GATE_TOOLS
                and _run_vision["screenshot"]
                and not _run_vision["preview_done"]
                and not _is_dry_run(hkwargs.get("args"))
            ):
                _gate_block(key)
                _run_vision["blocked_edit"] = _blocked_edit_desc(hkwargs)
                raise agents.ToolError(_localize_error(hkwargs))
            if (
                _run_task_kind["kind"] != "map"
                and tool_name in _MUTATING_TOOLS
                and not _is_dry_run(hkwargs.get("args"))
            ):
                _gate_block(key)
                raise agents.ToolError(
                    f"TASK GATE: this request is NOT a map-editing task, so '{tool_name}' is "
                    "FORBIDDEN - it would mutate workspace files the user did not ask to change. "
                    "Answer the user's actual question with read-only tools "
                    "(analyze_crash_log, adt_check, adt_terrain_report, ...) and write the "
                    "final answer. If its verdict says the map is not the cause, say so - "
                    "do NOT edit the map."
                )
            if (
                _run_vision["screenshot"]
                and tool_name in _MUTATING_TOOLS
                and not _is_dry_run(hkwargs.get("args"))
                and tool_name not in _WILDCARD_PATTERN_OK
                and _has_wildcard(hkwargs.get("args"))
            ):
                _gate_block(key)
                raise agents.ToolError(
                    f"WILDCARD EDIT FORBIDDEN: this run is driven by a screenshot, so edit ONLY "
                    f"the specific tile(s) you localized from it - never a glob mask. Call "
                    f"'{tool_name}' with an explicit path (e.g. unpacked/<map>/<map>_<row>_<col>.adt) "
                    f"after confirming the tile via adt_info textures and map_preview."
                )
            result = await handler(*hargs, **hkwargs)
            if tool_name in _LOCALIZE_PREVIEW_TOOLS:
                _run_vision["preview_done"] = True
                reminder = _run_vision.get("blocked_edit") or ""
                if reminder and _run_vision["screenshot"]:
                    note = (
                        f"Edits are UNLOCKED now. Your earlier call {reminder} was blocked by "
                        "LOCALIZE FIRST - repeat that exact call RIGHT NOW with the same arguments."
                    )
                    if isinstance(result, dict):
                        result["note"] = (str(result.get("note", "")) + " " + note).strip()
                    elif isinstance(result, str):
                        result = result + "\n" + note
                    _run_vision["blocked_edit"] = ""
            if tool_name == "search_knowledge":
                _run_vision["knowledge_done"] = True
            if tool_name == "describe_screenshot":
                _run_vision["screenshot"] = True
                if isinstance(result, dict) and not result.get("kb_hint"):
                    hint = await _kb_hint_for_image(str(_run_vision.get("last_image") or ""))
                    if hint:
                        result["kb_hint"] = hint
            if tool_name in _SCREENSHOT_GATE_TOOLS:
                _run_vision["blocked_edit"] = ""
            if key is not None and tool_name in _MUTATING_TOOLS and not _is_dry_run(hkwargs.get("args")):
                _applied_mutations.add(key)
            return result
    else:
        def guarded(*hargs: Any, **hkwargs: Any) -> Any:
            key = _check(hkwargs)
            if tool_name == "describe_screenshot":
                image_arg = _arg_of(hkwargs, "image")
                if image_arg:
                    _run_vision["last_image"] = str(image_arg)
            if (
                _run_task_kind["kind"] == "map"
                and tool_name in _SCREENSHOT_GATE_TOOLS
                and _run_vision["screenshot"]
                and not _run_vision["knowledge_done"]
                and not _is_dry_run(hkwargs.get("args"))
            ):
                _gate_block(key)
                raise agents.ToolError(_knowledge_error(hkwargs))
            if (
                tool_name in _SCREENSHOT_GATE_TOOLS
                and _run_vision["screenshot"]
                and not _run_vision["preview_done"]
                and not _is_dry_run(hkwargs.get("args"))
            ):
                _gate_block(key)
                _run_vision["blocked_edit"] = _blocked_edit_desc(hkwargs)
                raise agents.ToolError(_localize_error(hkwargs))
            if (
                _run_task_kind["kind"] != "map"
                and tool_name in _MUTATING_TOOLS
                and not _is_dry_run(hkwargs.get("args"))
            ):
                _gate_block(key)
                raise agents.ToolError(
                    f"TASK GATE: this request is NOT a map-editing task, so '{tool_name}' is "
                    "FORBIDDEN - it would mutate workspace files the user did not ask to change. "
                    "Answer the user's actual question with read-only tools "
                    "(analyze_crash_log, adt_check, adt_terrain_report, ...) and write the "
                    "final answer. If its verdict says the map is not the cause, say so - "
                    "do NOT edit the map."
                )
            if (
                _run_vision["screenshot"]
                and tool_name in _MUTATING_TOOLS
                and not _is_dry_run(hkwargs.get("args"))
                and tool_name not in _WILDCARD_PATTERN_OK
                and _has_wildcard(hkwargs.get("args"))
            ):
                _gate_block(key)
                raise agents.ToolError(
                    f"WILDCARD EDIT FORBIDDEN: this run is driven by a screenshot, so edit ONLY "
                    f"the specific tile(s) you localized from it - never a glob mask. Call "
                    f"'{tool_name}' with an explicit path (e.g. unpacked/<map>/<map>_<row>_<col>.adt) "
                    f"after confirming the tile via adt_info textures and map_preview."
                )
            result = handler(*hargs, **hkwargs)
            if tool_name in _LOCALIZE_PREVIEW_TOOLS:
                _run_vision["preview_done"] = True
                reminder = _run_vision.get("blocked_edit") or ""
                if reminder and _run_vision["screenshot"]:
                    note = (
                        f"Edits are UNLOCKED now. Your earlier call {reminder} was blocked by "
                        "LOCALIZE FIRST - repeat that exact call RIGHT NOW with the same arguments."
                    )
                    if isinstance(result, dict):
                        result["note"] = (str(result.get("note", "")) + " " + note).strip()
                    elif isinstance(result, str):
                        result = result + "\n" + note
                    _run_vision["blocked_edit"] = ""
            if tool_name == "search_knowledge":
                _run_vision["knowledge_done"] = True
            if tool_name == "describe_screenshot":
                _run_vision["screenshot"] = True
            if key is not None and tool_name in _MUTATING_TOOLS and not _is_dry_run(hkwargs.get("args")):
                _applied_mutations.add(key)
            return result

    tool.__dict__["handler"] = guarded


_guard_seen: set[int] = set()
for _guarded_tool in (*_ALL_TOOLS, *_GROQ_TOOLS):
    if id(_guarded_tool) in _guard_seen:
        continue
    _guard_seen.add(id(_guarded_tool))
    _guard_tool(_guarded_tool)


_agent_kwargs = dict(
    model=MODEL,
    builtins=Builtins.none(),
    name="noggit-red-assistant",
    instructions=_GROQ_INSTRUCTIONS if BACKEND in ("groq", "gemini", "cf") else AGENT_INSTRUCTIONS,
    tools=_GROQ_TOOLS if BACKEND in ("groq", "gemini", "cf") else _ALL_TOOLS,
)
if COMPLETION is not None:
    _agent_kwargs["completion"] = COMPLETION

agent = agents.Agent(**_agent_kwargs)


async def main() -> None:
    result = await agent.run("Как начать делать свою карту в Noggit Red?")
    print(result.text)


if __name__ == "__main__":
    import asyncio

    asyncio.run(main())
