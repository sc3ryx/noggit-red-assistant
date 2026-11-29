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
    tmp.replace(path)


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
        if chat is None:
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


def history_block(messages: list[dict], msgs: int = HISTORY_MSGS, chars: int = HISTORY_CHARS) -> str:
    lines = []
    for m in messages[-msgs:]:
        text = " ".join((m.get("text") or "").split())
        if not text:
            continue
        if len(text) > chars:
            text = text[:chars] + " …"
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
