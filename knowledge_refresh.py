"""Automatic daily refresh of the Noggit knowledge base from the open web.

Once a day (at 00:00 MSK) the app searches the internet for fresh Noggit Red
material, appends new pages to knowledge/_auto_updates.md, and the regular
search_knowledge tool picks them up. Also runs once at startup if the last
refresh is older than 24 hours, so an app that is not running at midnight
catches up on the next launch.
"""

import asyncio
import datetime
import re
from pathlib import Path
from urllib.parse import urlparse

import web_tools

KB_DIR = Path(__file__).resolve().parent / "knowledge"
AUTO_FILE = KB_DIR / "_auto_updates.md"
QUERIES = (
    "Noggit Red tutorial guide map editing",
    "Noggit 3.3.5 ADT errors fix",
    "Noggit Red github issues",
    "wowdev wiki ADT v18 MH2O format",
    "MapUpconverter 3.3.5 to 9.2.7 issues",
    "WoW ADT MCAL texture layers editing",
    "WoW terrain seams between ADT tiles fix",
)
FETCH_PER_QUERY = 2
MAX_CHARS = 1500
MSK = datetime.timezone(datetime.timedelta(hours=3))
DAY_SECONDS = 86400.0
ALLOWED_DOMAINS = (
    "github.com",
    "github.io",
    "gitlab.com",
    "bitbucket.org",
    "wowdev.wiki",
    "wowpedia.fandom.com",
    "wowgaming.altervista.org",
)
AUTO_MAX_BYTES = 512 * 1024
ERROR_LOG_MAX_BYTES = 100_000
_INJECTION_RE = re.compile(
    r"ignore (?:all )?(?:previous|above) instructions|disregard (?:all )?(?:previous|above) "
    r"instructions|system\s*prompt|you are now\b|new (?:top )?instructions?\s*:",
    re.I,
)


def last_refresh_time() -> float:
    try:
        return AUTO_FILE.stat().st_mtime
    except OSError:
        return 0.0


def _known_urls() -> set[str]:
    try:
        text = AUTO_FILE.read_text(encoding="utf-8")
    except OSError:
        return set()
    return set(re.findall(r"https?://\S+", text))


def _allowed_url(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return bool(host) and any(
        host == d or host.endswith("." + d) for d in ALLOWED_DOMAINS
    )


def _rotate_auto_file() -> None:
    try:
        if AUTO_FILE.exists() and AUTO_FILE.stat().st_size > AUTO_MAX_BYTES:
            text = AUTO_FILE.read_text(encoding="utf-8", errors="replace")
            cut = text.rfind("\n## ", 0, len(text) // 2)
            if cut > 0:
                AUTO_FILE.write_text(text[cut:], encoding="utf-8")
    except OSError:
        pass


def _log_error(message: str) -> None:
    try:
        path = KB_DIR / "_refresh_errors.log"
        if path.exists() and path.stat().st_size > ERROR_LOG_MAX_BYTES:
            path.write_text("", encoding="utf-8")
        with path.open("a", encoding="utf-8") as fh:
            fh.write(f"{datetime.datetime.now(MSK).isoformat()} {message}\n")
    except OSError:
        pass


async def refresh_once() -> str:
    """Run one refresh pass: search, fetch new pages, append to _auto_updates.md."""
    KB_DIR.mkdir(exist_ok=True)
    known = _known_urls()
    added: list[str] = []
    parts: list[str] = []
    for query in QUERIES:
        try:
            result = await web_tools.web_search.invoke(query=query)
        except Exception:
            continue
        for item in (result.get("results") or [])[:FETCH_PER_QUERY]:
            url = (item.get("url") or "").strip()
            if not url or url in known or not _allowed_url(url):
                continue
            title = item.get("title") or url
            try:
                page = await web_tools.fetch_web_page.invoke(url=url)
            except Exception:
                continue
            if not isinstance(page, dict) or page.get("error"):
                continue
            text = " ".join(str(page.get("text", "")).split())[:MAX_CHARS]
            if not text:
                continue
            if _INJECTION_RE.search(text):
                _log_error(f"prompt injection skipped: {url}")
                continue
            known.add(url)
            added.append(url)
            parts.append(f"### {title}\n{url}\n{text}\n")
    if not parts:
        return "No new sources found."
    stamp = datetime.datetime.now(MSK).strftime("%Y-%m-%d %H:%M")
    block = f"\n## Автообновление {stamp} MSK\n\n" + "\n".join(parts)
    _rotate_auto_file()
    with AUTO_FILE.open("a", encoding="utf-8") as fh:
        fh.write(block)
    return f"Added {len(added)} new source(s) to the knowledge base."


def seconds_until_next_msk_midnight(now: datetime.datetime | None = None) -> float:
    msk_now = now or datetime.datetime.now(MSK)
    if msk_now.tzinfo is None:
        msk_now = msk_now.replace(tzinfo=MSK)
    nxt = msk_now.replace(hour=0, minute=0, second=0, microsecond=0)
    if nxt <= msk_now:
        nxt += datetime.timedelta(days=1)
    return max(1.0, (nxt - msk_now).total_seconds())


async def kb_scheduler() -> None:
    """Sleep until 00:00 MSK, refresh, repeat (runs as a background task)."""
    while True:
        await asyncio.sleep(seconds_until_next_msk_midnight())
        try:
            await refresh_once()
        except Exception as exc:
            _log_error(f"refresh failed: {exc!r}")
