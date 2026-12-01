"""Free web access tools for the Noggit Red assistant (no API keys needed)."""

import asyncio
import html as html_mod
import ipaddress
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from urllib.parse import urlparse

from mistralai import agents

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36 NoggitRedAssistant/1.0"
)
MAX_BYTES = 400_000
TIMEOUT = 20
PAGE_TEXT_LIMIT = 12_000


def _redirect_allowed(newurl: str) -> bool:
    return bool(re.match(r"^https?://", newurl, re.I)) and _is_public(newurl)


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _redirect_allowed(newurl):
            raise urllib.error.HTTPError(
                newurl, code, "redirect to a private address is blocked", headers, fp
            )
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_OPENER = urllib.request.build_opener(_SafeRedirectHandler)

_ALLOWED_CONTENT_TYPES = ("text/html", "text/plain", "application/json", "application/xhtml", "application/xml", "text/xml")


def _fetch(url: str, max_bytes: int = MAX_BYTES) -> str:
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept-Language": "ru,en;q=0.8",
            "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
        },
    )
    with _OPENER.open(request, timeout=TIMEOUT) as response:
        final_url = response.geturl()
        if final_url != url and not _is_public(final_url):
            raise ValueError("redirected to a non-public address - blocked")
        ctype = (response.headers.get_content_type() or "").split(";")[0]
        if ctype and not ctype.startswith(_ALLOWED_CONTENT_TYPES):
            raise ValueError(
                f"unsupported content type '{ctype}' - only text pages and JSON are fetched"
            )
        declared = response.headers.get("Content-Length") or ""
        if declared.isdigit() and int(declared) > max_bytes * 5:
            raise ValueError(
                f"response too large: Content-Length {int(declared)} bytes exceeds limit"
            )
        data = response.read(max_bytes)
        charset = response.headers.get_content_charset() or "utf-8"
    return data.decode(charset, errors="replace")


def _strip_html(raw: str) -> str:
    raw = re.sub(r"(?is)<(script|style|noscript|svg|head|template)[^>]*>.*?</\1>", " ", raw)
    raw = re.sub(r"(?s)<!--.*?-->", " ", raw)
    raw = re.sub(r"(?i)<(br|/p|/div|/li|/h[1-6]|/tr|/article|/section)[^>]*>", "\n", raw)
    raw = re.sub(r"(?s)<[^>]+>", " ", raw)
    raw = html_mod.unescape(raw)
    raw = re.sub(r"[ \t\r\f\v]+", " ", raw)
    raw = re.sub(r" ?\n ?", "\n", raw)
    raw = re.sub(r"\n{2,}", "\n", raw)
    return raw.strip()


_SEARCH_CACHE: dict[str, tuple[float, list[dict[str, str]]]] = {}
_SEARCH_CACHE_TTL = 3600.0


def _ddg_search(query: str, limit: int = 6) -> list[dict[str, str]]:
    now = time.monotonic()
    cached = _SEARCH_CACHE.get(query.lower())
    if cached is not None and now - cached[0] < _SEARCH_CACHE_TTL:
        return cached[1][:limit]
    encoded = urllib.parse.quote_plus(query)
    page = _fetch(f"https://html.duckduckgo.com/html/?q={encoded}")
    results: list[dict[str, str]] = []
    for match in re.finditer(
        r'class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', page, re.S
    ):
        href = match.group(1)
        title = _strip_html(match.group(2))
        if "uddg=" in href:
            href = urllib.parse.unquote(href.split("uddg=", 1)[1].split("&", 1)[0])
        if href.startswith("//"):
            href = "https:" + href
        if not href.startswith("http"):
            continue
        snippet = ""
        snippet_match = re.search(
            r'class="result__snippet"[^>]*>(.*?)</a>',
            page[match.end() : match.end() + 2500],
            re.S,
        )
        if snippet_match:
            snippet = _strip_html(snippet_match.group(1))[:300]
        results.append({"title": title, "url": href, "snippet": snippet})
        if len(results) >= limit:
            break
    _SEARCH_CACHE[query.lower()] = (now, results)
    if len(_SEARCH_CACHE) > 64:
        for key in [
            k for k, (ts, _) in _SEARCH_CACHE.items() if now - ts >= _SEARCH_CACHE_TTL
        ]:
            _SEARCH_CACHE.pop(key, None)
    return results


def _is_public(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    if not host:
        return False
    try:
        infos = socket.getaddrinfo(host, None)
    except Exception:
        return False
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0])
        except ValueError:
            return False
        if not ip.is_global:
            return False
    return True


@agents.tool(model_access="direct")
async def web_search(query: str) -> dict[str, object]:
    """Search the open internet (DuckDuckGo) for up-to-date information.

    Use for anything beyond the built-in knowledge base: fresh Noggit Red
    releases and downloads, modding forum threads, GitHub issues, guides.
    Returns titles, URLs and snippets; follow up with fetch_web_page.
    """
    try:
        results = _ddg_search(query)
    except Exception as exc:
        return {"error": f"search failed: {exc}", "results": []}
    if not results:
        return {"query": query, "found": 0, "results": []}
    return {
        "query": query,
        "found": len(results),
        "results": results,
        "note": "Use fetch_web_page on a promising URL to read the full page.",
    }


@agents.tool(model_access="direct")
async def search_youtube(query: str) -> dict[str, object]:
    """Find YouTube videos about a topic (e.g. Noggit Red tutorials).

    Returns video links with titles and short snippets. Video transcripts are
    not available; use fetch_web_page on a video URL to read its full title
    and description.
    """
    try:
        results = _ddg_search(f"site:youtube.com {query}", limit=8)
    except Exception as exc:
        return {"error": f"search failed: {exc}", "videos": []}
    videos = [
        r for r in results if "youtube.com/watch" in r["url"] or "youtu.be" in r["url"]
    ]
    chosen = videos or results
    if not chosen:
        return {"query": query, "found": 0, "videos": []}
    return {
        "query": query,
        "found": len(chosen),
        "videos": chosen,
        "note": "Transcripts are not available; fetch_web_page on a video URL gives title and description.",
    }


@agents.tool(model_access="direct")
async def fetch_web_page(url: str) -> dict[str, object]:
    """Download a web page and return its readable text content.

    Works for modding forums, GitHub issues and wikis, YouTube video pages
    (title, description, visible text). Only http/https URLs are supported.
    """
    clean = url.strip()
    if not re.match(r"^https?://", clean, re.I):
        return {"error": "Only http/https URLs are supported."}
    if not await asyncio.to_thread(_is_public, clean):
        return {"error": "Private or local addresses are not allowed - only public web pages."}
    try:
        raw = await asyncio.wait_for(asyncio.to_thread(_fetch, clean), timeout=30.0)
    except asyncio.TimeoutError:
        return {"error": "fetch timed out after 30 s"}
    except Exception as exc:
        return {"error": f"fetch failed: {exc}"}
    text = _strip_html(raw)
    if not text:
        return {"error": "Page contains no readable text (probably JS-only content)."}
    return {
        "url": clean,
        "length": len(text),
        "truncated": len(text) > PAGE_TEXT_LIMIT,
        "text": text[:PAGE_TEXT_LIMIT],
    }
