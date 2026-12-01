"""Persistent chat transcripts for the Noggit Red assistant.

Every conversation is saved as JSON under chats/ next to the app, so the
agent (and the UI) keep the full history across app restarts.
"""

import json
import re
import time
import uuid
from pathlib import Path

from workspace_tools import WORKSPACE_DIR

CHATS_DIR = WORKSPACE_DIR.parent / "chats"
CHATS_DIR.mkdir(exist_ok=True)

_CID_RE = re.compile(r"^[A-Za-z0-9_-]{6,64}$")
HISTORY_MSGS = 8
HISTORY_CHARS = 900


def new_chat_id() -> str:
    return uuid.uuid4().hex


def _chat_path(chat_id: str) -> Path:
    if not isinstance(chat_id, str) or not _CID_RE.match(chat_id):
        raise ValueError("invalid chat id")
    return CHATS_DIR / f"{chat_id}.json"


def ensure_chat(chat_id: str | None) -> dict:
    if chat_id:
        chat = load_chat(chat_id)
        if chat is not None:
            return chat
    return {
        "id": new_chat_id(),
        "title": "",
        "created": time.time(),
        "updated": time.time(),
        "messages": [],
    }


def load_chat(chat_id: str) -> dict | None:
    try:
        path = _chat_path(chat_id)
    except ValueError:
        return None
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(data, dict) or not isinstance(data.get("messages"), list):
        return None
    data.setdefault("id", chat_id)
    data.setdefault("title", "")
    data.setdefault("created", 0.0)
    data.setdefault("updated", 0.0)
    return data


def save_chat(chat: dict) -> None:
    path = _chat_path(chat["id"])
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(
        json.dumps(chat, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    for attempt in range(3):
        try:
            tmp.replace(path)
            return
        except OSError:
            if attempt == 2:
                tmp.unlink(missing_ok=True)
                raise
            time.sleep(0.05)


def append_message(
    chat: dict, role: str, text: str, attachments: list[str] | None = None
) -> None:
    chat["messages"].append(
        {
            "role": role,
            "text": text,
            "attachments": list(attachments or []),
            "ts": time.time(),
        }
    )
    chat["updated"] = time.time()
    if role == "user" and not chat.get("title"):
        title = " ".join(text.split())
        chat["title"] = title[:42] + "…" if len(title) > 43 else (title or "Чат")


def append_and_save(
    chat: dict, role: str, text: str, attachments: list[str] | None = None
) -> None:
    append_message(chat, role, text, attachments)
    save_chat(chat)


def pop_last_assistant(chat: dict) -> bool:
    """Drop the trailing assistant message (answer regeneration)."""
    messages = chat["messages"]
    if messages and messages[-1]["role"] == "assistant":
        messages.pop()
        chat["updated"] = time.time()
        save_chat(chat)
        return True
    return False


def truncate_from(chat: dict, index: int) -> int:
    """Drop messages[index:] and later (used when a user message is edited)."""
    messages = chat["messages"]
    index = max(0, min(int(index), len(messages)))
    removed = len(messages) - index
    if removed:
        chat["messages"] = messages[:index]
        chat["updated"] = time.time()
        save_chat(chat)
    return removed


def delete_chat(chat_id: str) -> bool:
    try:
        path = _chat_path(chat_id)
    except ValueError:
        return False
    if not path.is_file():
        return False
    path.unlink()
    return True


def list_chats() -> list[dict[str, object]]:
    out = []
    for path in CHATS_DIR.glob("*.json"):
        chat = load_chat(path.stem)
        if chat is None or chat.get("id") != path.stem:
            continue
        out.append(
            {
                "id": chat["id"],
                "title": chat["title"] or "Чат",
                "updated": chat["updated"],
                "message_count": len(chat["messages"]),
            }
        )
    out.sort(key=lambda c: float(c["updated"]), reverse=True)
    return out


_SENT_RE = re.compile(r"(?<=[.!?…])\s+|\n+")
_FILE_EXT_RE = re.compile(r"\.(adt|wdt|zip|rar|png|jpg|jpeg|blp|wmo|m2|tex|obj|csv|txt)\b", re.I)
_TOPIC_KEYWORDS = (
    "adt", "wdt", "noggit", "тайл", "карт", "рельеф", "текстур", "объект", "ошибк",
    "экспорт", "конвертац", "высот", "модел", "бэкап", "backup", "height", "texture",
    "object", "error", "tile", "map", "уникальн", "unique", "архив",
)

# Service notes the app appends to replies (self-checks, timeout summaries).
# They describe ONE past turn's tooling, so feeding them back into the restored
# history re-primes the model to repeat that turn instead of answering the new
# question - cut them before building any history block.
_SERVICE_NOTE_RE = re.compile(
    r"\n\n(?:⚠️|🔍|⏱|✋|🚫)[^\n]*(?:\n(?![\n⚠️🔍⏱✋🚫])[^\n]*)*"
)


def _strip_service_notes(text: str) -> str:
    return _SERVICE_NOTE_RE.sub("", text).strip()


def _compress_text(text: str, budget: int) -> str:
    """Extractive compression: keep the highest-value sentences within budget
    (file names, numbers, map-editing keywords, the opening sentence) instead of
    a blind cut in the middle."""
    text = " ".join(_strip_service_notes(text).split())
    if len(text) <= budget:
        return text
    sentences = [s.strip() for s in _SENT_RE.split(text) if s.strip()]
    scored = []
    for i, sentence in enumerate(sentences):
        low = sentence.lower()
        score = 0
        if _FILE_EXT_RE.search(sentence):
            score += 3
        score += 2 * sum(1 for k in _TOPIC_KEYWORDS if k in low)
        if re.search(r"\d", sentence):
            score += 1
        if i == 0:
            score += 2
        scored.append((i, sentence, score))
    kept = []
    used = 0
    for i, sentence, _score in sorted(scored, key=lambda t: (-t[2], t[0])):
        if used + len(sentence) + 3 > budget:
            continue
        kept.append((i, sentence))
        used += len(sentence) + 3
        if used >= int(budget * 0.9):
            break
    if not kept:
        return text[:budget] + " …"
    kept.sort()
    return " … ".join(sentence for _, sentence in kept)


def history_block(messages: list[dict], msgs: int = HISTORY_MSGS, chars: int = HISTORY_CHARS) -> str:
    lines = []
    selected = [m for m in messages[-msgs:] if (m.get("text") or "").strip()]
    total = len(selected)
    for pos, m in enumerate(selected):
        budget = max(200, int(chars * (0.5 ** (total - 1 - pos))))
        text = _compress_text(m.get("text") or "", budget)
        who = "User" if m.get("role") == "user" else "Assistant"
        lines.append(f"{who}: {text}")
    return "\n".join(lines)


def search_history(
    query: str, limit: int = 8, snippet: int = 300
) -> list[dict[str, object]]:
    terms = [t for t in re.findall(r"\w+", query.lower()) if len(t) > 2]
    if not terms:
        return []
    results = []
    for meta in list_chats():
        chat = load_chat(meta["id"])
        if chat is None:
            continue
        for i, m in enumerate(chat.get("messages", [])):
            text = m.get("text") or ""
            low = text.lower()
            score = sum(low.count(t) for t in terms)
            if score == 0:
                continue
            positions = [p for p in (low.find(t) for t in terms) if p >= 0]
            start = max(0, (min(positions) if positions else 0) - 60)
            excerpt = text[start : start + snippet]
            if start > 0:
                excerpt = "…" + excerpt
            if start + snippet < len(text):
                excerpt += "…"
            results.append(
                {
                    "chat": meta["title"],
                    "role": m.get("role"),
                    "message_index": i,
                    "excerpt": excerpt,
                    "score": score,
                }
            )
    results.sort(key=lambda r: int(r["score"]), reverse=True)
    return results[:limit]
