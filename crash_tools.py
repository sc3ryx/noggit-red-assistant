"""Crash log analysis for WoW/Noggit: parse a pasted or attached log file and extract
the exception, the failing module, referenced map files and rule-based hints."""

import re

from mistralai import agents

from workspace_tools import resolve_file_fuzzy

MAX_LOG_BYTES = 4 * 1024 * 1024

_ASSET_RE = re.compile(
    r"\b[\w\-.]+\.(?:adt|wdl|wdt|wmo|m2|mdx|mpq|dbc|db2|ldt|tex|blp|bls)\b", re.IGNORECASE
)
_EXCEPTION_RE = re.compile(
    r"(Exception code[:\s]*(0x[0-9A-Fa-f]+)|ERROR #\d+ \((0x[0-9A-Fa-f]+)\)"
    r"|EXCEPTION_(?:ACCESS_VIOLATION|INTEGER_DIVIDE_BY_ZERO|"
    r"STACK_OVERFLOW|BREAKPOINT|IN_PAGE_ERROR)"
    r"|\bException:\s*(ACCESS_VIOLATION|ASSERT|OUT_OF_MEMORY|MEMORY_ACCESS_VIOLATION)"
    r"|Access violation at address)",
    re.IGNORECASE,
)
# Modern retail-style reports (ERROR #132) carry the call stack as
# DBG-ADDR<addr>("module") lines instead of a "stack" section.
_DBG_ADDR_RE = re.compile(r'DBG-ADDR<[0-9a-fA-F]+>\("([^"<>]+)"\)')
_MODULE_RE = re.compile(
    r"(?:Faulting (?:module|application)[^:\r\n]*:\s*|(?:In|Module)\s+)([\w\-.]+\.(?:exe|dll))",
    re.IGNORECASE,
)
_VERSION_RE = re.compile(r"(?:Version|Build|Client Version)[^\r\n]*", re.IGNORECASE)
_STACK_LINE_RE = re.compile(r"^\s*[\d)+\s]*([\w\-.]+\.(?:exe|dll))\s*\+?\s*(0x[0-9A-Fa-f]+)?", re.IGNORECASE | re.MULTILINE)

_HINTS = [
    (re.compile(r"\.adt", re.I), "Упоминаются .adt файлы — прогони adt_check по ним: обычно это битые чанки, высоты или флаги воды."),
    (re.compile(r"\.wdl", re.I), "Упоминается .wdl — горизонт не синхронизирован с рельефом, нужен wdl_sync_from_adt."),
    (re.compile(r"\.(wmo|m2)", re.I), "Упоминаются модели (.wmo/.m2) — часто виноват битый или отсутствующий объект: проверь adt_info, нет ли placement за пределами карты."),
    (re.compile(r"\.mpq", re.I), "Упоминаются MPQ — проверь, что патч-папка подключена в настройках проекта Noggit, а путь Project Path ведёт на папку, а не на .MPQ файл."),
    (re.compile(r"\.(dbc|db2)", re.I), "Упоминаются DBC/DB2 — проверь запись карты в Map.dbc (ID, имя, внутреннее имя совпадают)."),
    (re.compile(r"Access violation|ACCESS_VIOLATION|EXCEPTION_ACCESS_VIOLATION|0xC0000005|0x85100084", re.I),
     "Access Violation (0xC0000005) — клиент обратился к плохой памяти: почти всегда битый файл карты или несовпадение версий клиента и данных."),
    (re.compile(r"noggit", re.I), "Падает сам Noggit — пришли скриншот или лог целиком: часто не хватает памяти на большие карты или битый ADT в Project Path."),
    (re.compile(r"out of memory|not enough memory", re.I), "Не хватает памяти — закрой лишние программы; для больших карт нужен запас ОЗУ."),
    (re.compile(r"vmap|mmap", re.I), "Упоминаются vmap/mmap — после правок рельефа нужно заново прогнать map/vmap/mmap экстракторы на сервере."),
]


@agents.tool(model_access="direct")
async def analyze_crash_log(path: str) -> dict[str, object]:
    """Parse a WoW or Noggit crash/error log (.txt, .log, .dmp-as-text) attached to the
    workspace and extract: exception code, failing module, client version lines, every
    map/asset file mentioned, the top of the call stack, and rule-based hints in Russian
    about the likely cause. Pass `path` - the log file name in the workspace."""
    target = resolve_file_fuzzy(path)
    if not target.is_file():
        raise agents.ToolError(f"Файл '{path}' не найден в рабочей папке. Вызови list_workspace_files и возьми точный путь.")
    # A .dmp is a binary minidump: reading it as text is useless and it usually
    # exceeds MAX_LOG_BYTES. A weak model then gives up and asks the user to
    # resend files, ignoring the text report it already analyzed. Substitute the
    # sibling text report automatically instead.
    dmp_note = ""
    if target.suffix.lower() == ".dmp":
        sibling = next(
            (
                cand
                for cand in (
                    target.with_suffix(".txt"),
                    target.with_suffix(".log"),
                )
                if cand.is_file()
            ),
            None,
        )
        if sibling is None:
            raise agents.ToolError(
                f"'{target.name}' — бинарный минидамп, текстово его не разобрать, и текстового отчёта "
                "рядом нет. Попроси пользователя прикрепить текстовый отчёт о краше (.txt или .log)."
            )
        dmp_note = (
            f"Бинарный дамп '{target.name}' текстово не читается — разобран текстовый отчёт "
            f"о том же краше '{sibling.name}'."
        )
        target = sibling
    if target.stat().st_size > MAX_LOG_BYTES:
        raise agents.ToolError(
            f"Лог больше 4 МБ ({target.stat().st_size // 1024 // 1024} МБ) — прикрепи только текстовую часть отчёта (.txt/.log)."
        )

    text = target.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()

    exception = None
    for line in lines:
        m = _EXCEPTION_RE.search(line)
        if m:
            exception = (m.group(1) or m.group(0)).strip()
            break

    modules: list[str] = []
    for line in lines[:200]:
        m = _MODULE_RE.search(line)
        if m and m.group(1).lower() not in [x.lower() for x in modules]:
            modules.append(m.group(1))
    # Retail-style reports name modules only inside DBG-ADDR<addr>("Wow.exe").
    if not modules:
        for m in _DBG_ADDR_RE.finditer(text):
            name = m.group(1)
            if name != "<unknown>" and name.lower() not in [x.lower() for x in modules]:
                modules.append(name)
            if len(modules) >= 6:
                break

    versions = [v.strip() for v in _VERSION_RE.findall(text)][:5]

    assets: list[str] = []
    for m in _ASSET_RE.finditer(text):
        name = m.group(0)
        if name.lower() not in [x.lower() for x in assets]:
            assets.append(name)
        if len(assets) >= 25:
            break

    stack_top = []
    in_stack = False
    for line in lines:
        if re.search(r"stack|call stack|backtrace", line, re.I):
            in_stack = True
            continue
        if in_stack:
            if not line.strip() or set(line.strip()) <= {"-"}:
                if stack_top:
                    break
                continue
            stack_top.append(line.strip()[:120])
            if len(stack_top) >= 12:
                break
    if not stack_top:
        # No textual stack section: fall back to the DBG-ADDR chain of the
        # first Exception.Assertion / HashBlock block.
        for line in lines:
            if _DBG_ADDR_RE.search(line):
                modules_in_line = ", ".join(dict.fromkeys(_DBG_ADDR_RE.findall(line)))
                stack_top.append(line.strip()[:160] if "<unknown>" in line else modules_in_line)
            if len(stack_top) >= 12:
                break

    hints = []
    for pattern, hint in _HINTS:
        if pattern.search(text) and hint not in hints:
            hints.append(hint)
        if len(hints) >= 5:
            break

    result = {
        "file": target.name,
        "exception": exception or "явный код исключения в логе не найден",
        "modules": modules[:6],
        "versions": versions,
        "map_files_mentioned": assets,
        "stack_top": stack_top,
        "hints": hints or ["По этому логу точных подсказок нет — разбери контекст вручную."],
    }
    if dmp_note:
        result["note"] = dmp_note
    return result
