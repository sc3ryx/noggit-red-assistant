"""Daily-quota tracking for the online backends (Cloudflare / Groq / Gemini).

Collects rate-limit data from response headers and usage from finished
completions, keeps it in quota_state.json and serves it to the UI indicator
(GET /api/quota). Also probes limits on its own so the indicator is up to
date even before the first chat request.
"""

import asyncio
import json
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx

_ROOT = Path(__file__).resolve().parent
_STATE_PATH = _ROOT / "quota_state.json"

_CF_FREE_NEURONS = 10_000
_NEURONS_PER_MTOK = {
    "@cf/openai/gpt-oss-120b": (31_818, 68_182),
    "@cf/openai/gpt-oss-20b": (18_182, 27_273),
    "@cf/meta/llama-3.3-70b-instruct-fp8-fast": (26_668, 204_805),
    "@cf/meta/llama-3.1-8b-instruct-fast": (4_119, 34_868),
}
_GROQ_BASE_URL = "https://api.groq.com/openai/v1"
_CF_GRAPHQL_URL = "https://api.cloudflare.com/client/v4/graphql"
_REFRESH_INTERVAL_SECONDS = 300

_MONTHS_RU = ("января", "февраля", "марта", "апреля", "мая", "июня",
              "июля", "августа", "сентября", "октября", "ноября", "декабря")
_MSK_TZ = timezone(timedelta(hours=3))


def _reset_at_msk(reset_utc: datetime) -> str:
    msk = reset_utc.astimezone(_MSK_TZ)
    return f"{msk.day} {_MONTHS_RU[msk.month - 1]} в {msk.strftime('%H:%M')} по МСК"


def _next_utc_midnight() -> float:
    now = datetime.now(timezone.utc)
    return (now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)).timestamp()


def _next_pacific_midnight() -> float:
    now = datetime.now(timezone.utc)
    try:
        from zoneinfo import ZoneInfo
        local = now.astimezone(ZoneInfo("America/Los_Angeles"))
    except Exception:
        local = now - timedelta(hours=8)
    return (local.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)).timestamp()


def _utc_today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _load_state() -> dict[str, Any]:
    state: dict[str, Any] = {"date": _utc_today(), "cf": {}, "groq": {}, "gemini": {}}
    try:
        raw = json.loads(_STATE_PATH.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            state.update(raw)
    except (OSError, ValueError):
        pass
    if state.get("date") != _utc_today():
        state["date"] = _utc_today()
        state["cf"] = {}
        state["groq"] = {}
        gemini = state.get("gemini") or {}
        gemini.pop("exhausted_until", None)
        state["gemini"] = gemini
    for backend in ("cf", "groq", "gemini"):
        if not isinstance(state.get(backend), dict):
            state[backend] = {}
    return state


def _save_state(state: dict[str, Any]) -> None:
    try:
        _STATE_PATH.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def _exhausted(state: dict[str, Any], backend: str) -> tuple[bool, float]:
    until = float((state.get(backend) or {}).get("exhausted_until") or 0)
    return until > time.time(), until


def _neuron_price(model: str) -> tuple[int, int] | None:
    if model in _NEURONS_PER_MTOK:
        return _NEURONS_PER_MTOK[model]
    for known, price in _NEURONS_PER_MTOK.items():
        if model.startswith(known.rsplit("/", 1)[-1].split("-fast")[0]):
            return price
    return None


def note_headers(backend: str, headers: dict[str, str] | Any) -> None:
    """Store daily rate-limit numbers seen in provider response headers."""
    try:
        if hasattr(headers, "items"):
            items = {str(k).lower(): str(v) for k, v in dict(headers).items()}
        else:
            return
        if backend == "groq":
            remaining = items.get("x-ratelimit-remaining-tokens-day")
            limit = items.get("x-ratelimit-limit-tokens-day")
            if remaining is None and limit is None:
                return
            state = _load_state()
            groq = state["groq"]
            if remaining is not None:
                try:
                    groq["remaining_tokens_day"] = int(float(remaining))
                except ValueError:
                    pass
            if limit is not None:
                try:
                    groq["limit_tokens_day"] = int(float(limit))
                except ValueError:
                    pass
            if int(groq.get("remaining_tokens_day") or 0) > 0:
                groq["exhausted_until"] = 0
            _save_state(state)
    except Exception:
        pass


def note_usage(backend: str, model: str, prompt_tokens: int, completion_tokens: int) -> None:
    """Account token usage of a finished completion against the daily quota."""
    try:
        if backend != "cf":
            return
        price = _neuron_price(model or "")
        if price is None:
            return
        state = _load_state()
        cf = state["cf"]
        neurons = cf.get("neurons_used") or 0
        neurons += prompt_tokens / 1_000_000 * price[0] + completion_tokens / 1_000_000 * price[1]
        cf["neurons_used"] = round(neurons, 2)
        _save_state(state)
    except Exception:
        pass


def note_error(err_msg: str) -> None:
    """Mark the daily quota exhausted when a provider reports its daily cap."""
    try:
        low = (err_msg or "").lower()
        daily = "per day" in low or "perday" in low or "tpd" in low or "rpd" in low
        if "neurons" in low or "daily free allocation" in low:
            state = _load_state()
            state["cf"]["exhausted_until"] = _next_utc_midnight()
            _save_state(state)
        elif daily and ("resource_exhausted" in low or "gemini" in low or "generativelanguage" in low or "exceeded your current quota" in low):
            state = _load_state()
            state["gemini"]["exhausted_until"] = _next_pacific_midnight()
            _save_state(state)
        elif daily:
            state = _load_state()
            state["groq"]["exhausted_until"] = _next_utc_midnight()
            _save_state(state)
    except Exception:
        pass


def _fmt_int(value: float) -> str:
    return f"{int(round(value)):,}".replace(",", " ")


def _row(backend: str, state: str, text: str, detail: str = "") -> dict[str, str]:
    return {"backend": backend, "state": state, "text": text, "detail": detail}


def status() -> list[dict[str, str]]:
    """Quota rows for the left-menu indicator, one per backend."""
    state = _load_state()
    rows: list[dict[str, str]] = [_row("ollama", "green", "без лимита")]

    groq = state["groq"]
    exhausted, until = _exhausted(state, "groq")
    remaining, limit = groq.get("remaining_tokens_day"), groq.get("limit_tokens_day")
    if exhausted:
        rows.append(_row("groq", "red", f"закончился · обновится в {_reset_at_msk(datetime.fromtimestamp(until, timezone.utc))}"))
    elif remaining is None:
        rows.append(_row("groq", "gray", "нет данных"))
    else:
        pct = remaining / limit if limit else 0
        if pct >= 0.5:
            state_name = "green"
        elif pct >= 0.2:
            state_name = "orange"
        else:
            state_name = "red"
        text = f"{_fmt_int(remaining)} из {_fmt_int(limit)} токенов" if limit else f"осталось {_fmt_int(remaining)} токенов"
        if remaining <= 0:
            rows.append(_row("groq", "red", "закончился · обновится в 03:00 по МСК"))
        else:
            rows.append(_row("groq", state_name, text))

    gemini = state["gemini"]
    exhausted, until = _exhausted(state, "gemini")
    if exhausted:
        rows.append(_row("gemini", "red", f"закончился · обновится в {_reset_at_msk(datetime.fromtimestamp(until, timezone.utc))}"))
    else:
        rows.append(_row("gemini", "green", "лимит не сообщается"))

    cf = state["cf"]
    exhausted, until = _exhausted(state, "cf")
    used = cf.get("neurons_used_api")
    if used is None:
        used = cf.get("neurons_used") or 0
    if exhausted:
        rows.append(_row("cf", "red", f"закончился · обновится в {_reset_at_msk(datetime.fromtimestamp(until, timezone.utc))}"))
    else:
        remaining_neurons = max(0.0, _CF_FREE_NEURONS - used)
        pct = remaining_neurons / _CF_FREE_NEURONS
        if pct >= 0.5:
            state_name = "green"
        elif pct >= 0.2:
            state_name = "orange"
        else:
            state_name = "red"
        if remaining_neurons <= 0:
            rows.append(_row("cf", "red", "закончился · обновится в 03:00 по МСК"))
        else:
            rows.append(_row("cf", state_name, f"{_fmt_int(remaining_neurons)} из {_fmt_int(_CF_FREE_NEURONS)} нейронов"))
    return rows


def _read_file(name: str) -> str:
    try:
        return (_ROOT / name).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _groq_key() -> str:
    key = os.environ.get("NOGGIT_GROQ_API_KEY", "").strip() or os.environ.get("GROQ_API_KEY", "").strip()
    return key or _read_file("groq_key.txt")


def _cf_credentials() -> tuple[str, str]:
    account = os.environ.get("NOGGIT_CF_ACCOUNT_ID", "").strip() or os.environ.get("CLOUDFLARE_ACCOUNT_ID", "").strip()
    key = os.environ.get("NOGGIT_CF_API_KEY", "").strip() or os.environ.get("CLOUDFLARE_API_TOKEN", "").strip()
    if not account:
        account = _read_file("cf_account.txt")
    if not key:
        key = _read_file("cf_key.txt")
    return account, key


def _cf_model(model: str) -> str | None:
    for known in _NEURONS_PER_MTOK:
        if model == known:
            return known
    return None


async def _refresh_groq(client: httpx.AsyncClient) -> None:
    key = _groq_key()
    if not key:
        return
    model = "openai/gpt-oss-120b"
    try:
        response = await client.post(
            f"{_GROQ_BASE_URL}/chat/completions",
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            json={
                "model": model,
                "messages": [{"role": "user", "content": "ping"}],
                "max_tokens": 1,
                "temperature": 0,
            },
            timeout=20.0,
        )
    except httpx.HTTPError:
        return
    note_headers("groq", dict(response.headers))


async def _refresh_cf(client: httpx.AsyncClient) -> None:
    account, key = _cf_credentials()
    if not account or not key:
        return
    since = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    query = (
        "query($account: String!, $since: Time!, $until: Time!) { viewer { accounts(filter: "
        "{accountTag: $account}) { aiInferenceAdaptiveGroups(limit: 100, filter: {datetime_geq: "
        "$since, datetime_lt: $until}) { dimensions { model } sum { inputTokens outputTokens } } } } }"
    )
    try:
        response = await client.post(
            _CF_GRAPHQL_URL,
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            json={
                "query": query,
                "variables": {
                    "account": account,
                    "since": since.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "until": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                },
            },
            timeout=20.0,
        )
        payload = response.json()
    except (httpx.HTTPError, ValueError):
        return
    if response.status_code != 200 or payload.get("errors"):
        return
    try:
        groups = payload["data"]["viewer"]["accounts"][0]["aiInferenceAdaptiveGroups"]
    except (KeyError, IndexError, TypeError):
        return
    used = 0.0
    for group in groups:
        model = ((group.get("dimensions") or {}).get("model") or "")
        price = _neuron_price(model)
        if price is None:
            continue
        totals = group.get("sum") or {}
        used += (totals.get("inputTokens") or 0) / 1_000_000 * price[0]
        used += (totals.get("outputTokens") or 0) / 1_000_000 * price[1]
    state = _load_state()
    cf = state["cf"]
    cf["neurons_used_api"] = round(used, 2)
    if used < _CF_FREE_NEURONS * 0.98:
        cf["exhausted_until"] = 0
    _save_state(state)


async def refresh_backends() -> None:
    """Actively probe Groq and Cloudflare daily quotas without a chat request."""
    async with httpx.AsyncClient() as client:
        await asyncio.gather(_refresh_groq(client), _refresh_cf(client))


async def refresh_loop() -> None:
    while True:
        try:
            await refresh_backends()
        except Exception:
            pass
        await asyncio.sleep(_REFRESH_INTERVAL_SECONDS)
