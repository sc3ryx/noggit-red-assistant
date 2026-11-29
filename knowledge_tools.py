"""Knowledge base search tool for the Noggit Red assistant."""

import os
from pathlib import Path

from mistralai import agents

KNOWLEDGE_DIR = Path(__file__).resolve().parent / "knowledge"


def _sections() -> list[tuple[str, str]]:
    result: list[tuple[str, str]] = []
    for path in sorted(KNOWLEDGE_DIR.glob("*.md")):
        current_title = path.stem
        current_lines: list[str] = []
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.startswith("## "):
                if current_lines:
                    result.append((f"{path.stem} / {current_title}", "\n".join(current_lines)))
                current_title = line[3:].strip()
                current_lines = [line]
            else:
                current_lines.append(line)
        if current_lines:
            result.append((f"{path.stem} / {current_title}", "\n".join(current_lines)))
    return result


@agents.tool(model_access="direct")
async def search_knowledge(query: str) -> list[dict[str, object]]:
    """Search the built-in Noggit/WoW-modding knowledge base.

    Use it for hotkeys, workflows, known bugs/errors (including 9.2.7 and modern-client
    conversion), and format details. Returns the most relevant sections with their titles.
    """
    terms = [t for t in query.lower().replace(",", " ").split() if len(t) > 2]
    scored: list[tuple[float, str, str]] = []
    for title, body in _sections():
        haystack = (title + "\n" + body).lower()
        score = float(sum(haystack.count(term) for term in terms))
        if score > 0:
            scored.append((score, title, body))
    scored.sort(key=lambda item: -item[0])
    groq = os.environ.get("NOGGIT_BACKEND", "").strip().lower() == "groq"
    top, body_cap = (2, 1200) if groq else (6, 2600)
    return [
        {"section": title, "text": body[:body_cap]}
        for _, title, body in scored[:top]
    ]
