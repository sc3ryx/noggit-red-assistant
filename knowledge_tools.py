"""Knowledge base search for the Noggit Red assistant.

Documents live in knowledge/*.md. Sections are indexed into an SQLite FTS5
database (knowledge/_index.db) that rebuilds itself whenever any .md file is
newer than the index. Document metadata (category, WoW version, source,
credibility) comes from a built-in registry. Russian queries are expanded with
a RU/EN synonym map (вода -> MH2O, тайл -> tile, ...), and if FTS5 is
unavailable or matches nothing the tool falls back to keyword counting.
"""

import os
import re
import sqlite3
from pathlib import Path

from mistralai import agents

KNOWLEDGE_DIR = Path(__file__).resolve().parent / "knowledge"
DB_PATH = KNOWLEDGE_DIR / "_index.db"
SCHEMA_VERSION = 1
TEXT_CAP = 24_000

DOC_META: dict[str, dict[str, str]] = {
    "01_noggit_red_guide": {
        "title": "Noggit Red — гайд по редактору",
        "category": "noggit",
        "wow_version": "3.3.5 / 9.2.7",
        "source": "project notes",
        "credibility": "practice-verified",
    },
    "02_errors_and_fixes": {
        "title": "Ошибки и исправления",
        "category": "errors",
        "wow_version": "3.3.5 / 9.2.7",
        "source": "project notes",
        "credibility": "practice-verified",
    },
    "03_modern_927_and_conversion": {
        "title": "Современный клиент 9.2.7 и конвертация",
        "category": "conversion",
        "wow_version": "9.2.7",
        "source": "project notes",
        "credibility": "practice-verified",
    },
    "04_adt_format": {
        "title": "Формат ADT — чанки и структура",
        "category": "formats",
        "wow_version": "3.3.5 / 9.2.7",
        "source": "project notes + wowdev.wiki",
        "credibility": "documentation + code",
    },
    "05_sources": {
        "title": "Источники знаний",
        "category": "sources",
        "wow_version": "any",
        "source": "project notes",
        "credibility": "documentation",
    },
    "06_tools_and_databases": {
        "title": "Инструменты и базы данных",
        "category": "tools",
        "wow_version": "any",
        "source": "project notes",
        "credibility": "practice-verified",
    },
    "07_workflows": {
        "title": "Рабочие процессы (workflows)",
        "category": "workflows",
        "wow_version": "3.3.5 / 9.2.7",
        "source": "project notes",
        "credibility": "practice-verified",
    },
    "08_faq_and_errors": {
        "title": "FAQ и частые ошибки",
        "category": "errors",
        "wow_version": "3.3.5 / 9.2.7",
        "source": "project notes",
        "credibility": "practice-verified",
    },
    "09_adt_chunks_reference": {
        "title": "Справочник чанков ADT (MVER..MH2O, версии)",
        "category": "formats",
        "wow_version": "3.3.5 / 9.2.7",
        "source": "wowdev.wiki ADT/v18 + real files",
        "credibility": "documentation + code",
    },
    "10_wdt_wdl_reference": {
        "title": "Справочник WDT и WDL",
        "category": "formats",
        "wow_version": "3.3.5 / 9.2.7",
        "source": "wowdev.wiki WDT/WDL + real files",
        "credibility": "documentation + code",
    },
    "11_errors_catalog": {
        "title": "Каталог ошибок: симптомы и решения",
        "category": "errors",
        "wow_version": "3.3.5 / 9.2.7",
        "source": "wowdev.wiki + project notes + issues",
        "credibility": "mixed (per record)",
    },
    "12_zone_tiles": {
        "title": "Зоны и тайлы: где какая зона на карте",
        "category": "zones",
        "wow_version": "3.3.5 / 9.2.7",
        "source": "project notes + measured from real map files",
        "credibility": "approximate (verify with tools)",
    },
}

SYNONYMS: dict[str, tuple[str, ...]] = {
    "вода": ("water", "mh2o", "mclq", "liquid"),
    "воды": ("water", "mh2o", "mclq"),
    "воде": ("water", "mh2o"),
    "воду": ("water", "mh2o"),
    "water": ("вода", "mh2o", "liquid"),
    "mh2o": ("вода", "water"),
    "mclq": ("вода", "water"),
    "тайл": ("tile", "adt"),
    "тайла": ("tile", "adt"),
    "тайлу": ("tile", "adt"),
    "тайлов": ("tile", "adt"),
    "tile": ("тайл", "adt"),
    "adt": ("тайл",),
    "конвертация": ("conversion", "unsplit", "split"),
    "конвертации": ("conversion", "unsplit", "split"),
    "конвертированная": ("conversion", "unsplit"),
    "conversion": ("конвертация",),
    "швы": ("seams", "стыки"),
    "швов": ("seams",),
    "seams": ("швы", "стыки"),
    "стыки": ("seams",),
    "рельеф": ("terrain", "mcvt", "heights"),
    "рельефа": ("terrain", "mcvt"),
    "terrain": ("рельеф", "mcvt"),
    "высоты": ("mcvt", "heights"),
    "высот": ("mcvt", "heights"),
    "высоту": ("mcvt", "heights"),
    "heights": ("mcvt",),
    "mcvt": ("heights", "высоты"),
    "текстур": ("texture", "blp", "mcly"),
    "текстуры": ("texture", "blp", "mcly"),
    "текстура": ("texture", "blp"),
    "texture": ("текстура", "blp"),
    "textures": ("текстуры", "texture", "blp"),
    "crash": ("краш", "вылет", "клиент"),
    "вылет": ("crash", "краш"),
    "вылета": ("crash",),
    "краш": ("crash", "вылет"),
    "клиент": ("client",),
    "client": ("клиент",),
    "объект": ("m2", "wmo", "doodad"),
    "объекты": ("m2", "wmo", "doodad"),
    "doodad": ("m2", "объекты"),
    "ошибка": ("error", "fix"),
    "ошибки": ("error", "fix"),
    "ошибок": ("error", "fix"),
    "error": ("ошибка", "fix"),
    "исправить": ("fix", "error"),
    "починить": ("fix",),
    "fix": ("исправить",),
    "клавиши": ("hotkey",),
    "горячие": ("hotkey",),
    "hotkey": ("клавиши",),
    "декор": ("doodad", "m2"),
}


def _doc_meta(stem: str) -> dict[str, str]:
    if stem in DOC_META:
        return dict(DOC_META[stem])
    if stem.startswith("_auto_updates"):
        return {
            "title": "Автообновление из интернета",
            "category": "web",
            "wow_version": "any",
            "source": "auto web refresh",
            "credibility": "unverified",
        }
    return {
        "title": stem,
        "category": "general",
        "wow_version": "any",
        "source": "unknown",
        "credibility": "unverified",
    }


def _sections(kb_dir: Path) -> list[tuple[Path, str, str]]:
    result: list[tuple[Path, str, str]] = []
    for path in sorted(kb_dir.glob("*.md")):
        current_title = path.stem
        current_lines: list[str] = []
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.startswith("## "):
                if current_lines:
                    result.append((path, f"{path.stem} / {current_title}", "\n".join(current_lines)))
                current_title = line[3:].strip()
                current_lines = [line]
            else:
                current_lines.append(line)
        if current_lines:
            result.append((path, f"{path.stem} / {current_title}", "\n".join(current_lines)))
    return result


def _expand_terms(query: str) -> list[str]:
    raw = re.findall(r"\w+", query.lower())
    terms: list[str] = []
    for term in raw:
        if len(term) < 3 or term in terms:
            continue
        terms.append(term)
        for extra in SYNONYMS.get(term, ()):
            if extra not in terms:
                terms.append(extra)
    return terms[:12]


def _is_stale(kb_dir: Path, db_path: Path) -> bool:
    if not db_path.exists():
        return True
    db_mtime = db_path.stat().st_mtime
    for path in kb_dir.glob("*.md"):
        # ">=": on filesystems with coarse timestamps a source edited in the
        # same tick as the index build would never trigger a rebuild otherwise.
        if path.stat().st_mtime >= db_mtime:
            return True
    return False


def _build_index(kb_dir: Path, db_path: Path) -> None:
    db_path.parent.mkdir(exist_ok=True)
    tmp_path = db_path.with_suffix(".tmp")
    if tmp_path.exists():
        tmp_path.unlink()
    conn = sqlite3.connect(tmp_path)
    try:
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        conn.execute(
            "CREATE VIRTUAL TABLE kb USING fts5("
            "doc UNINDEXED, section UNINDEXED, body, "
            "path UNINDEXED, category UNINDEXED, wow_version UNINDEXED, "
            "source UNINDEXED, credibility UNINDEXED)"
        )
        rows = []
        for path, section, body in _sections(kb_dir):
            meta = _doc_meta(path.stem)
            rows.append(
                (meta["title"], section, body, path.name, meta["category"],
                 meta["wow_version"], meta["source"], meta["credibility"])
            )
        conn.executemany("INSERT INTO kb VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows)
        conn.commit()
    finally:
        conn.close()
    os.replace(tmp_path, db_path)


def _fts_search(query: str, kb_dir: Path, db_path: Path) -> list[dict[str, object]]:
    if _is_stale(kb_dir, db_path):
        _build_index(kb_dir, db_path)
    terms = _expand_terms(query)
    if not terms:
        return []
    match = " OR ".join(f'"{t}"' for t in terms)
    conn = sqlite3.connect(db_path)
    try:
        cursor = conn.execute(
            "SELECT section, body, doc, category, wow_version, source, credibility "
            "FROM kb WHERE kb MATCH ? ORDER BY rank", (match,)
        )
        rows = cursor.fetchall()[:40]
        core = [t for t in re.findall(r"\w+", query.lower()) if len(t) > 2]
        def _score(row: tuple) -> tuple:
            title_hits = sum(1 for t in core if t in row[0].lower())
            return (-title_hits, len(rows))
        indexed = list(enumerate(rows))
        indexed.sort(key=lambda pair: (_score(pair[1]), pair[0]))
        return [
            {
                "section": row[0],
                "text": row[1],
                "doc": row[2],
                "category": row[3],
                "wow_version": row[4],
                "source": row[5],
                "credibility": row[6],
            }
            for _, row in indexed
        ]
    except sqlite3.OperationalError:
        return []
    finally:
        conn.close()


def _keyword_search(query: str, kb_dir: Path) -> list[dict[str, object]]:
    terms = [t for t in re.findall(r"\w+", query.lower()) if len(t) > 2]
    scored: list[tuple[float, Path, str, str]] = []
    for path, section, body in _sections(kb_dir):
        haystack = (section + "\n" + body).lower()
        score = float(sum(haystack.count(term) for term in terms))
        if score > 0:
            scored.append((score, path, section, body))
    scored.sort(key=lambda item: -item[0])
    return [
        {**_doc_meta(path.stem), "section": section, "text": body}
        for _, path, section, body in scored
    ]


def _search(query: str, kb_dir: Path = KNOWLEDGE_DIR) -> list[dict[str, object]]:
    results: list[dict[str, object]] = []
    try:
        results = _fts_search(query, kb_dir, kb_dir / "_index.db")
    except sqlite3.Error:
        results = []
    if not results:
        results = _keyword_search(query, kb_dir)
    return results


_ZONE_RANGE_RE = re.compile(r"(\d+)(?:\s*-\s*(\d+))?\s*[×x]\s*(\d+)(?:\s*-\s*(\d+))?")
_ZONE_CENTER_RE = re.compile(r"(?<!\d)(\d{1,2})[_ ](\d{1,2})(?!\d)")


def zone_for_tile(map_name: str, row: int, col: int, kb_dir: Path = KNOWLEDGE_DIR) -> list[str]:
    """Zones from the KB zone-tile table covering (row, col) of map_name.

    Parses the markdown tables in knowledge/11_zone_tiles.md ("| Зона |
    Строки × Столбцы |" rows) under the "##" heading matching the map name.
    Returns zone names (may be several at border tiles) or [] when unknown.
    Rows that mark this exact tile as a zone center ("центр 17_24") come
    first - a range overlap is weaker evidence than an explicit center.
    """
    doc = kb_dir / "11_zone_tiles.md"
    if not doc.exists():
        return []
    mkey = (map_name or "").strip().lower()
    try:
        lines = doc.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    zones: list[str] = []
    exact: list[str] = []
    section = ""
    for line in lines:
        if line.startswith("## "):
            section = line[3:].strip()
            continue
        if not line.startswith("|"):
            continue
        if mkey and mkey not in section.lower():
            continue
        parts = [p.strip() for p in line.strip().strip("|").split("|")]
        if len(parts) < 2:
            continue
        m = _ZONE_RANGE_RE.search(parts[1])
        if not m:
            continue
        r1 = int(m.group(1))
        r2 = int(m.group(2)) if m.group(2) else r1
        c1 = int(m.group(3))
        c2 = int(m.group(4)) if m.group(4) else c1
        if r1 <= row <= r2 and c1 <= col <= c2:
            name = parts[0]
            if not name or name in zones or name in exact:
                continue
            if any(
                int(cm.group(1)) == row and int(cm.group(2)) == col
                for cm in _ZONE_CENTER_RE.finditer(parts[1])
            ):
                exact.append(name)
            else:
                zones.append(name)
    return exact + zones


def screenshot_hint(image_name: str) -> str:
    """KB-verified localization for a known screenshot file, or ''.

    Searches the zone-tiles document for the exact file name (e.g.
    'icecrown_mountain.png = тайл northrend_28_21.adt') and returns the
    matching section text so the caller can inject it into the agent's
    context without relying on the model to call search_knowledge.
    """
    stem = re.sub(r"\.(png|jpe?g|webp|bmp|gif)$", "", (image_name or "").strip(), flags=re.I)
    if not stem:
        return ""
    for query in (f"{stem}.png", f"{stem} скриншот тайлы"):
        try:
            results = _search(query)
        except Exception:
            results = []
        for item in results[:3]:
            text = str(item.get("text", ""))
            if ".adt" in text and stem.lower() in text.lower():
                # The verified record sits inside a larger zone section -
                # keep enough of it that tile number and palette survive.
                return text[:1600]
    return ""


@agents.tool(model_access="direct")
async def search_knowledge(query: str) -> list[dict[str, object]]:
    """Search the built-in Noggit/WoW-modding knowledge base (guides, hotkeys,
    error catalog, 9.2.7/conversion, ADT format, workflows). Understands Russian
    and English queries; Russian terms are auto-expanded (вода -> MH2O/water,
    тайл -> tile). Returns the most relevant sections with titles and metadata
    (doc, category, wow_version, source, credibility). Read it BEFORE guessing
    or searching the web.
    """
    results = _search(query)
    groq = os.environ.get("NOGGIT_BACKEND", "").strip().lower() == "groq"
    top, body_cap = (2, 1200) if groq else (6, 2600)
    capped: list[dict[str, object]] = []
    for item in results[:top]:
        capped.append({**item, "text": str(item["text"])[:body_cap]})
    return capped


@agents.tool(model_access="direct")
async def get_document(name: str) -> dict[str, object]:
    """Read one knowledge base document in full by its file name or title
    (e.g. 'adt_format', 'errors_and_fixes'). Use after search_knowledge when a
    section looks relevant but is truncated. Lists available documents in the
    error message when nothing matches.
    """
    wanted = name.strip().lower().replace(" ", "_")
    matches: list[Path] = []
    for path in sorted(KNOWLEDGE_DIR.glob("*.md")):
        stem = path.stem.lower()
        if wanted and (wanted in stem or wanted in _doc_meta(path.stem)["title"].lower()):
            matches.append(path)
    if not matches:
        available = ", ".join(p.stem for p in sorted(KNOWLEDGE_DIR.glob("*.md")))
        raise agents.ToolError(
            f"Документ '{name}' не найден в базе знаний. Доступные документы: {available}."
        )
    path = matches[0]
    meta = _doc_meta(path.stem)
    text = path.read_text(encoding="utf-8")[:TEXT_CAP]
    return {**meta, "doc": path.stem, "text": text}


_ERRORS_DOC = "11_errors_catalog"


def _parse_error_entries() -> list[dict[str, str]]:
    path = KNOWLEDGE_DIR / f"{_ERRORS_DOC}.md"
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return []
    entries: list[dict[str, str]] = []
    for part in text.split("\n## ")[1:]:
        head, _, body = part.partition("\n")
        symptom = head.replace("Симптом:", "").strip()
        if symptom:
            entries.append({"symptom": symptom, "text": f"Симптом: {symptom}\n{body}".strip()})
    return entries


@agents.tool(model_access="direct")
async def diagnose(symptom: str) -> list[dict[str, object]]:
    """Diagnose a WoW/Noggit problem by its symptom in plain language (Russian or English),
    e.g. 'вода видна в Noggit, но в клиенте её нет', 'текстуры пропадают при отдалении',
    'клиент крашится при загрузке карты', 'client crash on map load'. Matches entries of the
    verified error catalog: symptom -> likely causes -> diagnostics -> fix -> sources ->
    credibility. Returns up to 3 best entries; EMPTY list means no known entry - then use
    search_knowledge or web_search, and never present a guess as an established cause."""
    symptom = (symptom or "").strip()
    if not symptom:
        raise agents.ToolError("Опиши симптом проблемы, например 'вода есть в Noggit, но нет в клиенте'.")
    terms = _expand_terms(symptom)
    if not terms:
        terms = [symptom.lower()]
    scored: list[tuple[int, dict[str, str]]] = []
    for entry in _parse_error_entries():
        haystack = f"{entry['symptom']}\n{entry['text']}".lower()
        score = sum(1 for term in terms if term in haystack)
        if score:
            scored.append((score, entry))
    scored.sort(key=lambda pair: (-pair[0], len(pair[1]["symptom"])))
    return [
        {"symptom": entry["symptom"], "text": entry["text"][:3000], "matched_terms": score}
        for score, entry in scored[:3]
    ]
