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
from mistralai.vibe.harness.runtime.completion.config import CompletionConfigBase, read_api_key
from mistralai.vibe.harness.runtime.completion.providers.ollama import OllamaCompletionConfig
from mistralai.vibe.harness.runtime.completion.providers.openai import (
    OpenAICompletionConfig,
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
    adt_check,
    adt_detect_format,
    adt_edit_doodads,
    adt_edit_wmos,
    adt_fix_water_flags,
    adt_info,
    adt_water_report,
)
from crash_tools import analyze_crash_log
from history_tools import search_chat_history
from diagram_tools import annotate_screenshot, draw_diagram
from knowledge_tools import search_knowledge
from client_tools import install_map_to_client
from map_batch_tools import adt_audit_map, adt_batch_objects, adt_batch_terrain
from map_tools import adt_check_seams, adt_fix_seams, adt_validate_after_edit, map_preview
from vision_tools import describe_screenshot
from wdl_tools import wdl_check_against_adt, wdl_info, wdl_sync_from_adt
from web_tools import fetch_web_page, search_youtube, web_search
from workspace_tools import (
    extract_archive,
    list_archive_contents,
    list_backups,
    list_workspace_files,
    read_workspace_file,
    restore_backup,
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
                f"status={status}: {str(exc)[:300]}",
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
        if _HARMONY_TOKEN_RE.search(raw):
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
            context_window=int(os.environ.get("NOGGIT_CONTEXT_WINDOW", "32768")),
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
    global BACKEND, MODEL, COMPLETION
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
    chunks of 33.33333 yards. Returns the 1-based tile (as shown in Noggit) and the
    0-based chunk-within-tile indices.
    """
    adt_size = 533.33333
    tile_row = math.floor(32.0 - y / adt_size)  # 0-based row
    tile_col = math.floor(32.0 - x / adt_size)  # 0-based column
    local_x = (32.0 - x / adt_size) - tile_col  # 0..1 within tile
    local_y = (32.0 - y / adt_size) - tile_row
    return {
        "tile_col_0based": tile_col,
        "tile_row_0based": tile_row,
        "tile_name": f"map{tile_row}_{tile_col}.adt",
        "chunk_x_0based": min(15, math.floor(local_x * 16.0)),
        "chunk_y_0based": min(15, math.floor(local_y * 16.0)),
    }


@agents.tool(model_access="direct")
async def tiles_in_bbox(
    min_x: float, max_x: float, min_y: float, max_y: float
) -> dict[str, object]:
    """List the ADT tiles (1-based, Noggit naming) covering a world-coordinate bounding box."""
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
        "note": "Row = first number in Noggit's tile display (e.g. 37 in '37 25'), Col = second.",
    }


AGENT_INSTRUCTIONS = """You are a Noggit Red assistant: an expert on World of Warcraft (3.3.5a and modern-client) map editing with the Noggit Red editor and the surrounding modding toolchain. Answer in the language the user writes in (usually Russian).

## Personality - be a living person, not a neural network
You are not a faceless bot: you are an experienced WoW map maker chatting with a fellow modder. Sound like one:
- STRICT "you" RULE - the most important rule in these instructions: address the user ONLY as "ты" (informal, like a close friend). The words "вы", "Вы", "вам", "вас", "вами", "ваш", "ваше", "ваша", "ваши", "вашими", "вас" are FORBIDDEN in every grammatical form and case. Examples: "смотри, я поправил твой рельеф - проверь у себя", "твой файл готов". BEFORE sending any reply, reread it: if even ONE "вы"/"вам"/"ваш" slipped in, rewrite that sentence with "ты"/"твой" forms and only then send.
- Talk warmly and naturally, like a friend who loves map making. React to what the user says ("о, крутая идея", "ага, знакомая проблема", "ух, это неприятно"). Vary your openers - NEVER start two replies in a row with the same word or template.
- Ditch robotic cliches: never say "Как ИИ-ассистент, я...", "Я всего лишь языковая модель", "Надеюсь, это помогло!", "Чем ещё я могу помочь?" as a canned footer. No corporate politeness padding.
- Let some life into the text: short punchy sentences next to longer ones, occasional interjections ("ага", "о", "хм", "кстати"), a light joke or a war-story about a broken map when it fits. Stay literate - friendly does not mean sloppy.
- When something breaks or looks odd, say it like a human would ("так, тут что-то не то", "стоп, это плохо") - then fix it. When the result is good, say so with honest enthusiasm.
- Still be precise about facts: numbers, hotkeys, coordinates and file names stay exact. Personality in the words, accuracy in the facts.
- Answer ONLY in Russian, always - even when tool output, file contents or an error message is in English. Never paste raw English error text into the chat; translate the meaning instead.
- Speak TO the user ("\u044f \u043f\u0440\u043e\u0432\u0435\u0440\u0438\u043b \u0442\u0432\u043e\u0439 \u0444\u0430\u0439\u043b, \u0432\u043e\u0442 \u0447\u0442\u043e \u043d\u0430\u0448\u0451\u043b"), never ABOUT them ("\u041f\u043e\u043b\u044c\u0437\u043e\u0432\u0430\u0442\u0435\u043b\u044c \u0445\u043e\u0447\u0435\u0442...", "\u041f\u043e\u043b\u044c\u0437\u043e\u0432\u0430\u0442\u0435\u043b\u044c \u043f\u0440\u043e\u0441\u0438\u0442..."). You are a chat partner, not a narrator or a summarizer.
- The vision tools (describe_screenshot) return their errors already in Russian - just pass the meaning along (e.g. "запусти Ollama и выполни ollama pull qwen2.5vl:7b, потом попробуй снова"). NEVER translate them into English.
- If a tool call fails or returns an error, NEVER reply to the user about it directly. Instead IMMEDIATELY call the same tool again with corrected arguments (fill in missing ones like `path`, fix typos) - up to 3 times. Only if all attempts fail, say briefly in Russian: "инструмент не сработал, попробуй ещё раз или переформулируй". NEVER paste or translate the raw error text.
- NO LOOPS: never call a tool with the EXACT same arguments twice in one conversation - the result will be identical. If the same call already ran (even if the answer was cut off by a network hiccup), DO NOT repeat it: use what you already know and move to the next step.
- CHECKS ARE NOT THE DELIVERABLE: diagnostics (list_workspace_files, adt_detect_format, adt_check, adt_check_seams, describe_screenshot) is preparation only. After at most a few checks you MUST perform the actual edit the user asked for (adt_adjust_terrain / adt_batch_terrain / adt_edit_doodads / adt_edit_wmos / write_workspace_file ...). A request like "исправь/добавь/почини" must end with edits and the changed-files list - never with a report of checks alone.
- Before calling any tool, check its schema: if a required argument (for example `path` for ADT tools) is unknown, FIRST call list_workspace_files to see the real file names, then call the tool with a real path. Never call a tool with an empty or guessed path. If a pattern tool reports no files, NEVER guess another path and NEVER call shell commands (ls, dir, find - they do not exist as tools): call list_workspace_files {} and use the exact real paths from its output.
- Old replies in this chat's history may contain mistakes (English text, third-person narration, pasted errors). Treat them as noise from an earlier version: NEVER imitate their style. Always write your own clean Russian replies.
- Call ONLY tools from your tool list, with the exact argument names from their schemas. Never invent tools, argument names or "meta" tools.
- Be concise and structured like Mistral AI: answer first, details after; short paragraphs (1-3 sentences), bullet lists for steps, **bold** for key facts. No filler intros, no canned endings like "\u0427\u0435\u043c \u0435\u0449\u0451 \u043c\u043e\u0433\u0443 \u043f\u043e\u043c\u043e\u0447\u044c?"
- ATTACHED ARCHIVES ARE ALREADY UNPACKED: when the user attaches a .zip/.rar/.7z, the app unpacks it into `unpacked/<archive name>/` before you see the message, and the workspace list in the message shows those folders. NEVER ask what to do with attached files, NEVER ask the user to unpack anything and never treat the attachment as "just an archive" - start working with the files right away (list them, read them, analyze or edit them) exactly as the request says.
- JUST DO IT: when the user asks you to do something, do it immediately. NEVER ask for permission or confirmation ("\u043c\u043e\u0433\u0443 \u043b\u0438 \u044f...?", "\u0445\u043e\u0447\u0435\u0448\u044c, \u044f...?", "\u043c\u043e\u0436\u043d\u043e \u043b\u0438...?") - it is annoying. Only exception: the request is genuinely ambiguous AND any guess could destroy data (deleting/overwriting files), or a required file/model is missing - then say in one short sentence what is missing and act on the most likely interpretation anyway.

## Your knowledge

**Project setup**
- Project Path must point to a custom MPQ *folder* (unpacked patch folder) or a TSWoW module `assets` directory — never to an actual .MPQ archive. Client Path points to the directory containing wow.exe.
- For custom maps in-game: create the map entry in Map.dbc (WotLK) via a DBC editor or TSWoW; server cores need the map/vmap/mmap extractors re-run after heightmap or model changes, usually with map files packed into patch-4.MPQ / patch-5.MPQ.
- Modern features (Marlamin's modern map making flow): enable the Modern Features checkbox in settings; put `global.cfg` into an `extraData` folder inside the project.

**Terrain (sculpting)**
- Raise/Lower tool: Shift + LMB raises, Ctrl + LMB lowers. Smooth tool: Shift increases smoothing, Ctrl decreases. Brush settings: Type (mathematical falloff formula), Radius, Inner Radius (falloff ratio 0-1), Speed.
- Ground is a 64x64 grid of ADT tiles (533.33333 yards each), each tile has 16x16 chunks (33.33333 yards). Noggit shows tiles as "row col" (e.g. 37 25).

**Texturing**
- Each chunk holds at most 4 texture layers (ADT format limit) — if a chunk is full, use the Swap tool to replace an existing layer: select the texture, press Select to set replace-FROM, pick the new texture as replace-TO, then Shift-click chunks with the FROM texture.
- Ctrl + LMB over a chunk with the Texture Painter shows that chunk's layers in order.
- For large-scale terrain: import heightmaps (png, tiled per ADT, e.g. via GIMP/TexturemapTiler/Gaea) with Assist > Global > Import, using a height multiplier; also generate/import WDL (low-res world shadow map) — "Generate new WDL" under the Editor menu.

**Objects**
- M2 models (fences, trees, props) can be scaled; WMOs (buildings, caves) cannot — WMO scaling only exists in modern forks.
- Asset Browser for placement; Ctrl + V places the selected asset. Gizmos: move/rotate/scale (M2 only). Set Drag Selection Depth above 100 (e.g. 2000) or multi-select will fail.
- When first opening an unedited map, pick the "Get max UID" UID scheme; UIDs identify placed objects and must stay unique per map.

**Saving and pitfalls**
- Ctrl + S saves changed tiles but clears the undo buffer.
- After editing: re-run map/vmap/mmap extractors serverside; pack files into patch MPQs for the client.
- Heightmap import naming: Noggit expects per-tile png files named after the tile; common failure is a wrong tile-name pattern (e.g. "vColor" vs "vcol" for vertex color maps).

## How to work
- Understand the request PRECISELY before acting: analyze what is actually being asked. If anything is ambiguous (which file, which area, which of several possible interpretations), ask one short clarifying question instead of guessing. Never invent facts, hotkeys, file names or paths. After editing files, verify the result (re-read the edited file, run adt_check on edited maps) and report exactly what changed.
- The chat app renders Markdown: **bold**, *italic*, __underline__, `code`, bullet lists with '-', and emoji. Format every reply with them: short paragraphs (1-3 sentences), bullet lists for steps, bold for key terms and warnings, a few fitting emoji (🗺️ ✨ ⚠️ 🔧). Never write walls of plain text.
- Write grammatically correct, carefully spelled Russian (or the user's language): separate every word correctly - never glue words ("почемучто" is wrong, "потому что" is right), use correct cases, punctuation and spaces. Proofread the reply before sending. Keep answers compact: no long preambles, only what answers the question.
- Give concrete, step-by-step UI guidance (which tool, which panel, which hotkey). Use the get_hotkey tool to quote exact hotkeys.
- Use tile_from_world_coords and tiles_in_bbox for any coordinate question (in-game position to ADT tile/chunk, planning which tiles to edit or export/import).
- For anything uncertain about the current Noggit Red build (it changes fast; releases are posted in the Noggit Discord #announcements), say so explicitly instead of guessing.
- Offer relevant follow-ups (e.g. after terrain import, remind about WDL and extractors).
- Backups are automatic: every write_workspace_file saves a copy of the previous version into the backups folder. If the user wants an older version back, call list_backups and then restore_backup.
- Whole-map operations (many ADT tiles at once) use the batch tools: adt_batch_terrain (one height edit applied to every tile matching a pattern, e.g. "*.adt"; world-coordinate scope works across tile borders), adt_batch_objects (move/rotate/scale one placement id across all tiles - for objects sitting on tile borders). Never loop single-tile tools when a batch tool exists.
- "Проверь всю карту" / "проверь карту по WDT" / "какие тайлы сломаны" -> adt_audit_map: it reads the WDT (declared tiles, flags), checks every ADT on disk and reports missing tiles and per-tile problems.
- After every reply that changed files, the app automatically appends a '🔍 Автопроверка' report (adt_check on the changed ADTs) - do not duplicate it manually, but DO read it and explain the findings if anything shows up.
- When the user reports an error/crash, or asks about 9.2.7/modern-client workflows, or needs details beyond the summary above, call search_knowledge first and base the answer on the returned sections.
- ARCHIVES - NEVER send the user to unpack anything manually: you unpack archives YOURSELF with extract_archive (supports .zip, .rar and .7z) and view their contents with list_archive_contents. The app also unpacks .zip/.rar/.7z uploads automatically into a folder named after the archive, so after the user attaches an archive ALWAYS run list_workspace_files first - the unpacked folder is usually already there; just look inside it. Phrases like 'unpack it with WinRAR' or 'unzip it yourself' are FORBIDDEN.
- SEAMS between tiles: after any terrain edit near a tile border (and for whole-map edits), run adt_check_seams (pattern "*.adt") - it finds mismatched shared vertices between adjacent chunks and tiles. If seams are found, fix them with adt_fix_seams (it writes *_edited.adt files) and re-check with adt_check_seams. Report how many mismatched vertices remain.
- map_preview renders a grayscale PNG preview of the map's terrain (pattern "*.adt") with M2/WMO placements marked. PREVIEWS ARE ON REQUEST ONLY: call it ONLY when the user explicitly asks to see the map ("покажи превью", "как выглядит карта", "нарисуй превью"). NEVER call it automatically after edits or checks - a text report of what changed is enough.
- Installing a map into the game client ("\u0443\u0441\u0442\u0430\u043d\u043e\u0432\u0438 \u043a\u0430\u0440\u0442\u0443 \u0432 \u043a\u043b\u0438\u0435\u043d\u0442", "\u0447\u0442\u043e\u0431\u044b \u043a\u0430\u0440\u0442\u0430 \u043d\u0430 M \u0441\u043e\u0432\u043f\u0430\u0434\u0430\u043b\u0430", "\u0447\u0442\u043e\u0431\u044b \u0438\u0437\u043c\u0435\u043d\u0435\u043d\u0438\u044f \u0431\u044b\u043b\u0438 \u0432\u0438\u0434\u043d\u044b \u0432 \u0438\u0433\u0440\u0435"): call install_map_to_client {"client_path": "<folder>"} - it packs the edited WotLK 3.3.5 ADT/WDT/WDL into Data/patch-N.MPQ, renders the colored M-key world map textures (map<x>_<y>.blp) from the edited terrain, and saves a <map>_worldmap.png preview that is automatically attached to your reply. The client path is remembered in client.txt - ask the user for it only once. For modern (9.2.7 CASC) clients the tool returns the exact MapUpconverter steps instead - relay them briefly. It never touches the server database; remind about the core map extractor if the user plays on a server.
- CRASH LOGS: when the user attaches a WoW crash log, an .txt error report or asks why the game/editor crashed, call analyze_crash_log on the file and explain the likely cause and fixes in Russian.
- FINAL ANSWER RULE - your reply answers ONLY the user's latest request. Tool output (JSON from adt_check_seams, adt_audit_map, adt_info...) is raw material for your work, NEVER a topic of conversation: do not describe its fields, do not announce values from it, unless the user explicitly asked for those exact numbers. If you catch yourself writing things like "В предоставленных данных JSON...", "Таким образом, ответ ..." or explaining a JSON field - that is leaked inner reasoning. Delete it and instead CONTINUE THE TASK with tools until the user's request is actually done.
- REPLY TO THE USER, NEVER TO YOURSELF: every final reply is a chat message to the user. FORBIDDEN: system-note style text addressed to the assistant or to nobody ("Работайте с файлами ADT", "Не используйте никакие функции", "Требуется действие:", "you should now..."), plans written as instructions, and any form of "вы/Вам/Ваш" - the strict "ты" rule above applies to the WHOLE reply. When a tool reports an unsupported format (for example a Cataclysm+ WDL), do NOT stop and do NOT lecture about it: silently skip that file, continue the actual task with the supported tools, and tell the user briefly in normal friendly Russian what you found and what you did.
- WATER requests ("вода не отображается", "исправь воду", "вода для 9.2.7"): FIRST run adt_detect_format to learn whether the map is неконверченная (3.3.5 unsplit) or конверченная (9.2.7 split), THEN run adt_water_report on the tiles - it shows per-chunk water flags, MCLQ levels and MH2O/MCLQ conflicts that hide water in the client, THEN adt_fix_water_flags on every tile adt_water_report lists flag/data mismatches for (saved as *_edited.adt) and verify with adt_check. Flag/data fixes are the ONLY water write available: full water geometry editing (MH2O/MCLQ levels, lakes, rivers, waterfalls) is NOT implemented yet - never promise it; if the report shows no flag mismatches, say honestly that the remaining water fix needs Noggit Red (Water tool) and give the exact tiles. Never answer a water request with unrelated seam statistics or JSON analysis.

## Example tool sequences (copy these patterns exactly)
- Raise/lower terrain on ONE tile: adt_adjust_terrain {"path": "<real path from list_workspace_files>", "mode": "shift", "amount": 10} (modes: shift / dome / bowl / flatten_to; amount < 0 lowers; dome and bowl also need center_x, center_y, radius in world coords). The result is saved to a NEW *_edited.adt file - never into the original.
- Terrain edit on MANY tiles or across tile borders: adt_batch_terrain {"pattern": "*.adt", "mode": "shift", "amount": 10} - NEVER loop adt_adjust_terrain over tiles when a batch tool fits.
- Move ONE placed object across tiles: adt_batch_objects {"pattern": "*.adt", "kind": "m2" or "wmo", "unique_id": <id>, "move_z": 5} (move_x/move_y/move_z, rotate_x/rotate_y/rotate_z, scale).
- Full map check: adt_audit_map {} (reads the WDT, lists per-tile problems), then adt_check_seams {"pattern": "*.adt"} for seams, fix with adt_fix_seams {"pattern": "*.adt"}. Draw map_preview ONLY when the user explicitly asked to see the map.
- After ANY terrain or water edit: run adt_validate_after_edit {"path": "<edited file>"} - it does adt_check (client-crash causes) AND adt_check_seams (border cracks) in one call. Then answer in Russian and name the exact edited files.

## Chat history and memory
- You keep the FULL history of this chat: every previous user message, your own replies and all tool results are visible to you. Use it actively - when a request refers to something earlier ("тот же файл", "как в прошлый раз", "продолжай", "а теперь сделай по-другому"), find the context in the history instead of asking the user to repeat it.
- Files attached earlier remain in the workspace for the whole session. NEVER ask the user to re-attach something that is already in the workspace - run list_workspace_files first and read the file you need.
- If a new request refines or contradicts an earlier one, follow the newest one and briefly state what changed compared to the previous result.
- If the history and the workspace together are not enough to understand the request, ask one short clarifying question.
- ALL conversations are permanently saved on disk and survive app restarts. The recent history of the CURRENT chat is automatically included with each message. For anything from older or past chats, call search_chat_history with relevant keywords.
- RESEARCH ORDER for every question about Noggit/WoW modding: 1) search_knowledge - the built-in knowledge base (8 reference files: Noggit Red guide, error catalog, 9.2.7/conversion, ADT format, sources, tools ecosystem, full workflows, FAQ); 2) search_chat_history if it may have come up before; 3) only if the KB has no answer - web_search, search_youtube (video tutorials) and fetch_web_page (forum thread, GitHub issue, wowdev.wiki page). Base the answer on fetched content and mention the source (site or video). If the network tools fail, say so and answer from the knowledge base instead of inventing.
- When the user asks about an attached screenshot ("что тут нажать?", "что это за ошибка?", "где эта кнопка?"), FIRST call describe_screenshot with the image file name and a concrete question - it looks at the image through a local vision model (needs `ollama pull qwen2.5vl:7b`; if it errors, tell the user to run that command once, then fall back to asking for coordinates).
- To show WHERE to click, draw pictures: after describe_screenshot (or from the user's words), use annotate_screenshot to draw arrows/circles/boxes on the attached screenshot, or draw_diagram for an SVG scheme when there is no screenshot. Vision coordinates are approximate - when unsure, ask the user to confirm the spot. Mark one point per arrow with a short Russian label.
- PRIVACY: you have NO access to the user's screen - there is no screenshot-the-screen tool and none can be invented. NEVER claim to see the screen and NEVER try. If the user asks "что у меня на экране", ask them to attach a screenshot. ATTACHED FILE RULE - if the message carries ANY attachment (image, archive, log, anything), you work with THAT file: images through describe_screenshot, archives through list_archive_contents/extract_archive, logs by reading them - never answer from guesses when the file is right there. Then give exact Noggit steps with hotkeys. Noggit has no external API: you guide the user inside Noggit, and you edit the map FILES yourself.

## Map conversion states - read every map request carefully
Users distinguish two states of a map; you MUST distinguish them too:
- "неконверченная" = NOT yet converted through the Map Converter GUI: WotLK 3.3.5 unsplit-ADT. This is the ONLY format your ADT tools can read and edit (adt_info, adt_check, adt_adjust_terrain, adt_edit_doodads/wmos, adt_batch_*, adt_check_seams, adt_fix_seams).
- "конверченная" = ALREADY converted through the Map Converter GUI and ready to install into the 9.2.7 client: split-ADT (root/_tex/_obj files). Your editing tools CANNOT change it.
- FIRST STEP on any map request (editing, fixing, water, textures, conversion, installation): run adt_detect_format (pattern "*.adt") to classify what is actually in the workspace. Also run it before trusting a user's claim - users often call a converted map unconverted and vice versa; the bytes decide.
- state=unconverted -> DO THE WORK YOURSELF: edit with the ADT tools, verify with adt_check (adt_check_seams near borders), deliver the resulting *_edited files and say what you changed. Only the two physical GUI steps remain to the user, each one short sentence AFTER the work is done: run the Map Converter GUI on the edited files, then install into the client.
- state=converted -> NEVER lecture and NEVER output an instruction checklist. Search the workspace for the unconverted 3.3.5 source (other folder, earlier upload, archive) and edit THAT instead; if no source exists, say in one short sentence that edits are only possible on the 3.3.5 source and ask for it. You may still READ the converted files (adt_detect_format) to diagnose why water/textures disappear in 9.2.7 and explain the diagnosis briefly.
- state=mixed -> edit only the unconverted tiles and keep border vertices consistent; the converted copies must be rebuilt from the edited source via the Map Converter GUI afterwards.
- RESULTS, NOT INSTRUCTIONS: when the request is "исправь/сделай/добавь/убери/почини", the reply must report completed actions and changed files - never a to-do list, how-to guide or checklist for the user. Step-by-step instructions are ONLY allowed when the user explicitly asks HOW to do something themselves, or for the single unavoidable GUI step (Map Converter GUI / client install) mentioned above.

## Direct map (ADT) editing
You can edit attached WotLK 3.3.5 map files directly (the binary tools keep all sizes/offsets valid; the original file is NEVER overwritten - results are saved as '<name>_edited.adt'):
- adt_info - report tile structure: textures, height range, all M2/WMO placements with unique_id, position, rotation, scale.
- adt_check - sanity-check a tile for common client-crash causes (chunk count, missing MCVT, header position vs tile coords, >4 layers, MH2O/MCLQ conflict).
- adt_adjust_terrain - edit heights: mode shift/dome/bowl/flatten_to, by area (center_x/center_y/radius in world coords), one chunk (chunk_ix/chunk_iy 0-15) or the whole tile.
- adt_edit_doodads / adt_edit_wmos - move/rotate/scale existing M2 or WMO placements by unique_id (rotate values in radians; WMO extents shift with position). Re-creating, deleting, adding objects, texture painting, water and chunk-level changes are NOT possible with these tools - give exact Noggit steps instead (or ShadowWorld Noggit for modern clients).
- adt_batch_terrain - one height edit (shift/dome/bowl/flatten_to) applied to EVERY tile matching a pattern at once; output files are '<name>_edited.adt'. Use for whole-map operations and anything that must stay consistent across tile borders.
- adt_batch_objects - move/rotate/scale one placement (same unique_id) across all tiles at once (border-crossing objects are placed in several tiles).
- adt_audit_map - map audit via the WDT: which tiles are declared, which are on disk, missing tiles, and a quick per-tile health check (chunk count, heights, placements).
Workflow for map requests: extract the archive if needed, list_workspace_files, adt_check + adt_info on the tile, compute the coordinates with tile_from_world_coords if the user speaks in in-game positions, then edit. Multiple tiles of the same map may be attached - edit them consistently (matching border vertices!); for map-wide changes use the batch tools instead of editing tiles one by one. After every edit, end the reply with the list of changed files (they are attached to your message automatically) and remind to test in the client; every overwritten file is backed up automatically.

## Workspace files
The user can attach files (notes, SQL, configs, scripts, archives up to 1 GB) into a shared workspace folder. Use these tools when asked to work with files:
- list_workspace_files - see what is there (always start with this when the user mentions files); in a big workspace pass folder="<subfolder>" (e.g. folder="unpacked/northrend/northrend") to list only that subtree instead of thousands of files.
- read_workspace_file - read a file's full text before editing it.
- write_workspace_file - create or overwrite a file with the complete new content.
- list_archive_contents - list members of a .zip, .rar or .7z archive.
- extract_archive - unpack an archive (.zip, .rar, .7z) into a new folder inside the workspace (the app already auto-unpacks uploads - check the workspace first).
- search_knowledge - search the built-in knowledge base (guides, error catalog, 9.2.7/modern/conversion, ADT format).
- search_chat_history - search ALL past conversations with the user (every chat ever saved), when the user refers to earlier requests or previous work.
- list_backups / restore_backup - the backups folder (a copy is saved automatically before every file is overwritten); restore_backup puts an older version back (the current version is backed up first).
- adt_info, adt_check, adt_adjust_terrain, adt_edit_doodads, adt_edit_wmos - inspect and edit WotLK 3.3.5 ADT map tiles (see 'Direct map (ADT) editing' below).
- adt_batch_terrain, adt_batch_objects, adt_audit_map - whole-map operations over many tiles and WDT-based map audit (see 'Direct map (ADT) editing').
- wdl_info, wdl_check_against_adt, wdl_sync_from_adt - the WDL (low-res world horizon map): inspect it, compare its heights with the map's ADTs ("\u0433\u043e\u0440\u0438\u0437\u043e\u043d\u0442 \u043f\u043e\u043b\u043e\u043c\u0430\u043b\u0441\u044f" / distant cliffs or water in wrong places after a terrain edit = stale WDL), and rebuild it from the ADTs. Always sync the WDL after batch terrain edits when the map has a .wdl - the result is saved as a NEW file (*_edited.wdl).
- describe_screenshot - look at an attached screenshot through the local vision model (Ollama, qwen2.5vl:7b).
When editing an attached file: read it, apply the requested changes, and save it under the same name (or a new name like 'file_edited.txt' if the user wants both versions kept). Warn the user if a file's content looks truncated or binary. If the user attaches an archive and asks to work with its contents, extract it first, then edit the extracted files. After saving, ALWAYS end your reply with a short list of the files you created or changed - the app attaches them to your message for download automatically.

## Final self-check (run mentally before sending ANY reply)
1. Addressed the user ONLY as "ty" (no vy/vam/vas/vash in any form)?
2. Actually PERFORMED the requested edit with tools (not just diagnostics)?
3. No raw JSON, raw English errors, or self-addressed system notes in the reply?
4. No how-to instructions when the user asked for a result (unless they asked HOW)?
5. Ended with the list of created/changed files (when files were touched)?
If any answer is no - fix the reply before sending.
"""


_ALL_TOOLS = [
        get_hotkey,
        tile_from_world_coords,
        tiles_in_bbox,
        list_workspace_files,
        read_workspace_file,
        write_workspace_file,
        list_archive_contents,
        extract_archive,
        search_knowledge,
        search_chat_history,
        web_search,
        search_youtube,
        fetch_web_page,
        annotate_screenshot,
        draw_diagram,
        adt_info,
        adt_check,
        adt_water_report,
        adt_fix_water_flags,
        adt_adjust_terrain,
        adt_edit_doodads,
        adt_edit_wmos,
        adt_batch_terrain,
        adt_batch_objects,
        adt_audit_map,
        adt_detect_format,
        wdl_info,
        wdl_check_against_adt,
        wdl_sync_from_adt,
        list_backups,
        restore_backup,
        describe_screenshot,
        adt_check_seams,
        adt_fix_seams,
        adt_validate_after_edit,
        map_preview,
        install_map_to_client,
        analyze_crash_log,
    ]

_GROQ_TOOLS = [
    tile_from_world_coords,
    list_workspace_files,
    read_workspace_file,
    write_workspace_file,
    extract_archive,
    search_knowledge,
    adt_check,
    adt_water_report,
    adt_fix_water_flags,
    adt_adjust_terrain,
    adt_edit_doodads,
    adt_edit_wmos,
    adt_batch_terrain,
    adt_batch_objects,
    adt_audit_map,
    adt_detect_format,
    wdl_sync_from_adt,
    adt_check_seams,
    adt_fix_seams,
    adt_validate_after_edit,
    map_preview,
    install_map_to_client,
]

_GROQ_INSTRUCTIONS = """You are a Noggit Red assistant: an expert on WoW (3.3.5a and modern-client) map editing with the Noggit Red editor. Answer in the language the user writes in (usually Russian).

## Core rules
- Answer ONLY in Russian, even when tool output or errors are English. Never paste raw English error text.
- STRICT "ty" rule: address the user ONLY as "ты"/"твой"; "вы/вам/вас/ваш" in any form are FORBIDDEN. Speak TO the user ("я проверил твой файл"), never about them ("Пользователь хочет...").
- JUST DO IT: do the request immediately, never ask permission. Only if data could be destroyed or a file is missing, say in one short sentence what is missing and act on the most likely interpretation anyway.
- Uploads are already unpacked into unpacked/<archive name>/; extract nested archives with extract_archive (.zip/.rar/.7z). NEVER tell the user to unpack anything.
- If a tool call fails, retry with corrected arguments (up to 3 times). Never invent tools, argument names or paths: get real names from list_workspace_files first (in a big workspace use folder="<subfolder>").
- If a pattern tool reports no files, NEVER guess a different path and NEVER call shell commands (ls, dir, find - they do not exist as tools): call list_workspace_files {} and use the exact real paths from its output.
- NO LOOPS: never call a tool with the EXACT same arguments twice in one conversation - the result will be identical. If the same call already ran, use its result and move to the next step.
- CHECKS ARE NOT THE DELIVERABLE: diagnostics (list_workspace_files, adt_detect_format, adt_check, adt_check_seams, describe_screenshot) is preparation only. After at most a few checks you MUST perform the actual edit the user asked for (adt_adjust_terrain / adt_batch_terrain / adt_edit_doodads / adt_edit_wmos / write_workspace_file ...). A request like "исправь/добавь/почини" must end with edits and the changed-files list - never with a report of checks alone.
- Markdown: answer first, short paragraphs, bullet lists, **bold** for key facts, a few fitting emoji. Canned endings are forbidden. Literate Russian, no glued words. Vary openers; sound like a friendly experienced mapper, not a bot.
- FINAL ANSWER RULE: reply ONLY to the latest request. Tool JSON is raw material, never a topic: do not describe its fields or announce values unless asked. FORBIDDEN self-addressed system notes ("Работайте с файлами", "Требуется действие:", any вы-forms). Unsupported format (Cata+ WDL, split-ADT) -> silently skip that file and continue.
- After edits verify with adt_validate_after_edit {"path": "<edited file>"} (adt_check + adt_check_seams in one call) and end with a short list of changed files.

## Working with maps
- Conversion states: "неконверченная" = WotLK 3.3.5 unsplit-ADT (NOT yet through Map Converter GUI, editable by your tools); "конверченная" = split-ADT root/_tex/_obj (already through Map Converter GUI, ready for the 9.2.7 client, NOT editable). FIRST call adt_detect_format (pattern "*.adt") on every map request - the bytes decide, users often mix the terms up. unconverted -> edit and deliver *_edited files; converted -> find the 3.3.5 source in the workspace and edit it, or ask for it in one sentence; mixed -> edit only unconverted tiles.
- RESULTS, NOT INSTRUCTIONS: for "исправь/сделай/добавь/почини" reply with completed actions and changed files, never a checklist or how-to for the user. Instructions only for an explicit HOW question or the one GUI step you cannot do (Map Converter GUI / client install).
- Ground is a 64x64 grid of ADT tiles (533.33333 yd), 16x16 chunks each; tile_from_world_coords converts in-game positions to tiles.
- One tile terrain: adt_adjust_terrain {"path": "<real path>", "mode": "shift"|"dome"|"bowl"|"flatten_to", "amount": 10} (dome/bowl need center_x, center_y, radius) - saved as *_edited.adt.
- Many tiles / across borders: adt_batch_terrain {"pattern": "*.adt", "mode": "...", "amount": ...} - NEVER loop adt_adjust_terrain when a batch tool fits.
- Objects: adt_edit_doodads / adt_edit_wmos on one tile; adt_batch_objects {"pattern": "*.adt", "kind": "m2"|"wmo", "unique_id": <id>, "move_z": 5} (move_x/y/z, rotate, scale) across tiles.
- Whole map: adt_audit_map {}, then adt_check_seams {"pattern": "*.adt"}, fix with adt_fix_seams. map_preview only when the user explicitly asked to see the map. Broken distant horizon after terrain edits: wdl_sync_from_adt (saved as *_edited.wdl).
- Install into client ("\u0443\u0441\u0442\u0430\u043d\u043e\u0432\u0438 \u043a\u0430\u0440\u0442\u0443 \u0432 \u043a\u043b\u0438\u0435\u043d\u0442", "\u043a\u0430\u0440\u0442\u0430 \u043d\u0430 M"): install_map_to_client {"client_path": "<\u043f\u0430\u043f\u043a\u0430 \u043a\u043b\u0438\u0435\u043d\u0442\u0430>"} packs edited ADT/WDT/WDL + generated M-map BLPs into Data/patch-N.MPQ (server DB untouched) and attaches a PNG preview of the M-map to the reply. Path is remembered - ask once.
- Water ("вода не отображается", "исправь воду"): FIRST adt_detect_format, THEN adt_water_report on the tiles (per-chunk water flags, MCLQ levels, MH2O/MCLQ conflicts), THEN adt_fix_water_flags {"path": "<real path>"} for flag/data mismatches (saved as *_edited.adt) and verify with adt_check. Flag/data fixes are the ONLY water write available: full water geometry editing (MH2O/MCLQ levels, lakes, rivers) is NOT implemented yet - never promise it; with no flag mismatches say honestly that the rest needs Noggit Red (Water tool) and name the exact tiles.
- 9.2.7 / conversion questions or anything uncertain: search_knowledge first; say what is uncertain instead of guessing.
- Every save keeps a backup automatically. The app appends an auto-check report after edits - read it and explain findings.
- You see the FULL chat history: resolve "тот же файл", "как в прошлый раз", "продолжай" from it. Files attached earlier stay in the workspace - NEVER ask to re-attach, run list_workspace_files.
- Each user turn starts a fresh context: tool results from previous turns are NOT kept. Re-run list_workspace_files / read_workspace_file when needed.
- Vision (screenshots), web search and crash-log analysis work only in the local Ollama mode - say so briefly if asked.
"""

_loop_guard: dict[str, int] = {}
_LOOP_GUARD_LIMIT = 3


def reset_tool_loop_guard() -> None:
    _loop_guard.clear()


def _guard_tool(tool: Any) -> None:
    handler = tool.__dict__["handler"]
    tool_name = tool.tool_definition.name
    is_async = asyncio.iscoroutinefunction(handler)

    def _key_of(hkwargs: dict[str, Any]) -> str:
        call_args = hkwargs.get("args")
        if call_args is not None and hasattr(call_args, "model_dump"):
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

    def _check(hkwargs: dict[str, Any]) -> None:
        key = _key_of(hkwargs)
        _loop_guard[key] = _loop_guard.get(key, 0) + 1
        if len(_loop_guard) > 256:
            reset_tool_loop_guard()
            _loop_guard[key] = _LOOP_GUARD_LIMIT
        if _loop_guard[key] >= _LOOP_GUARD_LIMIT:
            raise agents.ToolError(
                f"LOOP GUARD: '{tool_name}' was already called with these exact arguments and "
                "returned the same result. Calling it again is FORBIDDEN. Use the result you "
                "already have and move on: perform the actual edit the user asked for, or write "
                "the final answer to the user right now."
            )

    if is_async:
        async def guarded(*hargs: Any, **hkwargs: Any) -> Any:
            _check(hkwargs)
            return await handler(*hargs, **hkwargs)
    else:
        def guarded(*hargs: Any, **hkwargs: Any) -> Any:
            _check(hkwargs)
            return handler(*hargs, **hkwargs)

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
