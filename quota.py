"""Daily-quota tracking for the online backends (Cloudflare / Groq / Gemini).

Collects rate-limit data from response headers and usage from finished
completions, keeps it in quota_state.json and serves it to the UI indicator
(GET /api/quota). Also probes limits on its own so the indicator is up to
date even before the first chat request.

Data sources per backend:
- Cloudflare: GraphQL analytics API returns exact Neurons spent today
  (needs the token to have Account Analytics read access); falls back to a
  token-based estimate counted from completion usage.
- Groq: response headers carry remaining daily REQUESTS (RPD) and remaining
  per-minute tokens; daily tokens (TPD) are counted locally per model.
- Gemini: Google exposes no remaining-quota data at all, so only the app's
  own request count for today is shown (approximate daily cap) plus the
  exhausted state after a 429.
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
_GROQ_TPD = {
    "openai/gpt-oss-120b": 200_000,
    "openai/gpt-oss-20b": 200_000,
}
_GEMINI_APPROX_RPD = 250
_GROQ_BASE_URL = "https://api.groq.com/openai/v1"
_CF_GRAPHQL_URL = "https://api.cloudflare.com/client/v4/graphql"
_REFRESH_INTERVAL_SECONDS = 3600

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
        gemini.pop("requests_day", None)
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


def is_exhausted(backend: str) -> bool:
    """True while a provider's daily limit is known to be spent (skip side jobs)."""
    return _exhausted(_load_state(), backend)[0]


def _neuron_price(model: str) -> tuple[int, int] | None:
    if model in _NEURONS_PER_MTOK:
        return _NEURONS_PER_MTOK[model]
    for known, price in _NEURONS_PER_MTOK.items():
        if model.startswith(known.rsplit("/", 1)[-1].split("-fast")[0]):
            return price
    return None


def _h(items: dict[str, str], *names: str) -> int | None:
    for name in names:
        raw = items.get(name)
        if raw is not None:
            try:
                return int(float(raw))
            except ValueError:
                continue
    return None


def note_headers(backend: str, headers: dict[str, str] | Any) -> None:
    """Store rate-limit numbers seen in provider response headers."""
    try:
        if not hasattr(headers, "items"):
            return
        items = {str(k).lower(): str(v) for k, v in dict(headers).items()}
        if backend == "groq":
            req_rem = _h(items, "x-ratelimit-remaining-requests")
            req_lim = _h(items, "x-ratelimit-limit-requests")
            tok_rem = _h(items, "x-ratelimit-remaining-tokens")
            tok_lim = _h(items, "x-ratelimit-limit-tokens")
            if req_rem is None and req_lim is None and tok_rem is None:
                return
            state = _load_state()
            groq = state["groq"]
            if req_rem is not None:
                groq["remaining_requests_day"] = req_rem
            if req_lim is not None:
                groq["limit_requests_day"] = req_lim
            if tok_rem is not None:
                groq["remaining_tokens_minute"] = tok_rem
            if tok_lim is not None:
                groq["limit_tokens_minute"] = tok_lim
            if (groq.get("remaining_requests_day") or 0) > 0:
                groq["exhausted_until"] = 0
            _save_state(state)
    except Exception:
        pass


def note_usage(backend: str, model: str, prompt_tokens: int, completion_tokens: int) -> None:
    """Account token usage of a finished completion against the daily quota."""
    try:
        state = _load_state()
        if backend == "cf":
            price = _neuron_price(model or "")
            if price is not None:
                cf = state["cf"]
                neurons = cf.get("neurons_used") or 0
                neurons += prompt_tokens / 1_000_000 * price[0] + completion_tokens / 1_000_000 * price[1]
                cf["neurons_used"] = round(neurons, 2)
                _save_state(state)
        elif backend == "groq" and (model or "") in _GROQ_TPD:
            groq = state["groq"]
            groq["tokens_used_day"] = (groq.get("tokens_used_day") or 0) + prompt_tokens + completion_tokens
            _save_state(state)
        elif backend == "gemini":
            gemini = state["gemini"]
            gemini["requests_day"] = (gemini.get("requests_day") or 0) + 1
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


def _state_by_pct(pct: float) -> str:
    if pct >= 0.5:
        return "green"
    if pct >= 0.2:
        return "orange"
    return "red"


def _groq_row(state: dict[str, Any]) -> dict[str, str]:
    exhausted, until = _exhausted(state, "groq")
    groq = state["groq"]
    if exhausted:
        return _row("groq", "red", f"закончился · обновится в {_reset_at_msk(datetime.fromtimestamp(until, timezone.utc))}")
    candidates: list[tuple[float, str]] = []
    used = groq.get("tokens_used_day") or 0
    tpd = _GROQ_TPD.get(_groq_model())
    tokens_left = None
    if tpd:
        tokens_left = max(0, tpd - used)
        if tokens_left <= 0:
            return _row("groq", "red", "закончился · обновится в " + _reset_at_msk(datetime.fromtimestamp(_next_utc_midnight(), timezone.utc)))
        candidates.append((tokens_left / tpd, f"{_fmt_int(tokens_left)} из {_fmt_int(tpd)} токенов"))
    req_rem, req_lim = groq.get("remaining_requests_day"), groq.get("limit_requests_day")
    if req_rem is not None and req_lim:
        if req_rem <= 0:
            return _row("groq", "red", "закончился · обновится в " + _reset_at_msk(datetime.fromtimestamp(_next_utc_midnight(), timezone.utc)))
        candidates.append((req_rem / req_lim, f"{_fmt_int(req_rem)} из {_fmt_int(req_lim)} запросов"))
    if not candidates:
        return _row("groq", "gray", "нет данных")
    pct, text = min(candidates, key=lambda item: item[0])
    detail = ""
    tok_min = groq.get("remaining_tokens_minute")
    if tok_min is not None:
        detail = f"токенов в минуту сейчас доступно: {_fmt_int(tok_min)}"
    if req_rem is not None and req_lim and not text.endswith("запросов"):
        detail = f"запросов сегодня осталось: {_fmt_int(req_rem)} из {_fmt_int(req_lim)}"
    return _row("groq", _state_by_pct(pct), text, detail)


def _gemini_row(state: dict[str, Any]) -> dict[str, str]:
    exhausted, until = _exhausted(state, "gemini")
    if exhausted:
        return _row("gemini", "red", f"закончился · обновится в {_reset_at_msk(datetime.fromtimestamp(until, timezone.utc))}")
    used = state["gemini"].get("requests_day") or 0
    pct = used / _GEMINI_APPROX_RPD
    text = f"{_fmt_int(used)} запросов сегодня из ~{_fmt_int(_GEMINI_APPROX_RPD)}"
    detail = "Google не сообщает точный остаток лимита — счётчик запросов этого приложения"
    return _row("gemini", _state_by_pct(1 - pct) if pct < 1 else "red", text, detail)


def _cf_row(state: dict[str, Any]) -> dict[str, str]:
    exhausted, until = _exhausted(state, "cf")
    cf = state["cf"]
    used_api = cf.get("neurons_used_api")
    api_at = cf.get("neurons_used_api_at") or 0
    if used_api is not None and time.time() - api_at > 86400:
        used_api = None
    used_est = cf.get("neurons_used") or 0
    if exhausted:
        return _row("cf", "red", f"закончился · обновится в {_reset_at_msk(datetime.fromtimestamp(until, timezone.utc))}")
    used = used_api if used_api is not None else used_est
    remaining = max(0.0, _CF_FREE_NEURONS - used)
    text = f"{_fmt_int(remaining)} из {_fmt_int(_CF_FREE_NEURONS)} нейронов"
    if remaining <= 0:
        return _row("cf", "red", "закончился · обновится в " + _reset_at_msk(datetime.fromtimestamp(_next_utc_midnight(), timezone.utc)))
    detail = ""
    if used_api is None:
        text += " (оценка)"
        if cf.get("api_error"):
            detail = f"точная аналитика Cloudflare недоступна ({cf['api_error']}) — показана оценка по токенам"
        else:
            detail = "показана оценка по токенам, точная аналитика ещё не отвечала"
    return _row("cf", _state_by_pct(remaining / _CF_FREE_NEURONS), text, detail)


def status() -> list[dict[str, str]]:
    """Quota rows for the left-menu indicator, one per backend."""
    state = _load_state()
    return [
        _row("ollama", "green", "без лимита"),
        _groq_row(state),
        _gemini_row(state),
        _cf_row(state),
    ]


def _read_file(name: str) -> str:
    try:
        return (_ROOT / name).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _groq_key() -> str:
    key = os.environ.get("NOGGIT_GROQ_API_KEY", "").strip() or os.environ.get("GROQ_API_KEY", "").strip()
    return key or _read_file("groq_key.txt")


def _groq_model() -> str:
    saved = _read_file("model.txt")
    return saved if saved in _GROQ_TPD else "openai/gpt-oss-120b"


def _cf_credentials() -> tuple[str, str]:
    account = os.environ.get("NOGGIT_CF_ACCOUNT_ID", "").strip() or os.environ.get("CLOUDFLARE_ACCOUNT_ID", "").strip()
    key = os.environ.get("NOGGIT_CF_API_KEY", "").strip() or os.environ.get("CLOUDFLARE_API_TOKEN", "").strip()
    if not account:
        account = _read_file("cf_account.txt")
    if not key:
        key = _read_file("cf_key.txt")
    return account, key


async def _refresh_groq(client: httpx.AsyncClient) -> None:
    key = _groq_key()
    if not key:
        return
    try:
        response = await client.post(
            f"{_GROQ_BASE_URL}/chat/completions",
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            json={
                "model": _groq_model(),
                "messages": [{"role": "user", "content": "ping"}],
                "max_tokens": 16,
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
        "$since, datetime_lt: $until}) { dimensions { modelId } sum { totalNeurons "
        "totalInputTokens totalOutputTokens } } } } }"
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
    if response.status_code != 200:
        _record_cf_error(response.status_code)
        return
    errors = payload.get("errors") or []
    if errors:
        message = str(errors[0].get("message", ""))[:120] if isinstance(errors[0], dict) else str(errors[0])[:120]
        _record_cf_error(message)
    try:
        groups = payload["data"]["viewer"]["accounts"][0]["aiInferenceAdaptiveGroups"]
    except (KeyError, IndexError, TypeError):
        return
    if not isinstance(groups, list):
        return
    used = 0.0
    exact = False
    for group in groups:
        totals = group.get("sum") or {}
        neurons = totals.get("totalNeurons")
        if neurons is not None:
            used += neurons
            exact = True
            continue
        model = ((group.get("dimensions") or {}).get("modelId") or "")
        price = _neuron_price(model)
        if price is None:
            continue
        used += (totals.get("totalInputTokens") or 0) / 1_000_000 * price[0]
        used += (totals.get("totalOutputTokens") or 0) / 1_000_000 * price[1]
    state = _load_state()
    cf = state["cf"]
    if exact or used > 0:
        cf["neurons_used_api"] = round(used, 2)
        cf["neurons_used_api_at"] = time.time()
        cf.pop("api_error", None)
        if used < _CF_FREE_NEURONS * 0.98:
            cf["exhausted_until"] = 0
        _save_state(state)


def _record_cf_error(reason: str) -> None:
    state = _load_state()
    state["cf"]["api_error"] = reason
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
