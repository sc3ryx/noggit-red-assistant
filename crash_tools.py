"""Crash log analysis for WoW/Noggit: parse a pasted or attached log file and extract
the exception, the failing module, referenced map files and rule-based hints."""

import re
from pathlib import Path

from mistralai import agents

from workspace_tools import resolve_file_fuzzy, resolve_in_workspace

MAX_LOG_BYTES = 4 * 1024 * 1024

_ASSET_RE = re.compile(
    r"\b[\w\-.]+\.(?:adt|wdl|wdt|wmo|m2|mdx|mpq|dbc|db2|ldt|tex|blp|bls)\b", re.IGNORECASE
)
_EXCEPTION_RE = re.compile(
    r"(Exception code[:\s]*(0x[0-9A-Fa-f]+)|EXCEPTION_(?:ACCESS_VIOLATION|INTEGER_DIVIDE_BY_ZERO|"
    r"STACK_OVERFLOW|BREAKPOINT|IN_PAGE_ERROR)|Access violation at address)"
)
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
    (re.compile(r"Access violation|EXCEPTION_ACCESS_VIOLATION|0xC0000005", re.I),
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
    if target.stat().st_size > MAX_LOG_BYTES:
        raise agents.ToolError("Лог больше 4 МБ — прикрепи только текстовую часть отчёта.")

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
            if not line.strip():
                if stack_top:
                    break
                continue
            stack_top.append(line.strip()[:120])
            if len(stack_top) >= 12:
                break

    hints = []
    for pattern, hint in _HINTS:
        if pattern.search(text) and hint not in hints:
            hints.append(hint)
        if len(hints) >= 5:
            break

    return {
        "file": target.name,
        "exception": exception or "явный код исключения в логе не найден",
        "modules": modules[:6],
        "versions": versions,
        "map_files_mentioned": assets,
        "stack_top": stack_top,
        "hints": hints or ["По этому логу точных подсказок нет — разбери контекст вручную."],
    }
