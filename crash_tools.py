"""Crash log analysis for WoW/Noggit: parse a pasted or attached log file and extract
the exception, the failing module, referenced map files and rule-based hints."""

import json
import re
import struct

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

# --- .dmp (Windows minidump) -------------------------------------------------
# A .dmp is binary; Blizzard dumps also contain vendor streams (type 0x1000)
# that break third-party parsers, so we read the directory ourselves and take
# only the two streams we need: ExceptionStream (6) and ModuleListStream (4).
_EXC_CODES = {
    0xC0000005: "ACCESS_VIOLATION (0xC0000005) — обращение к недопустимой памяти",
    0xC0000094: "деление на ноль (0xC0000094)",
    0xC00000FD: "переполнение стека (0xC00000FD)",
    0x80000003: "breakpoint (0x80000003)",
    0xC0000409: "stack buffer overrun (0xC0000409)",
}
_ACCESS_KIND = {0: "чтение", 1: "запись", 8: "исполнение (DEP)"}


def _read_minidump_string(fh, rva: int) -> str:
    fh.seek(rva)
    raw_len = fh.read(4)
    if len(raw_len) < 4:
        return ""
    (length,) = struct.unpack("<I", raw_len)
    if length <= 0 or length > 4096:
        return ""
    return fh.read(length).decode("utf-16-le", "replace").rstrip("\x00")


def parse_minidump(path) -> dict[str, object]:
    """Extract the exception code/address and the module list from a .dmp.
    Never raises for a dump that is not parseable - returns {} instead."""
    out: dict[str, object] = {}
    try:
        with open(path, "rb") as fh:
            head = fh.read(16)
            if len(head) < 16 or head[:4] != b"MDMP":
                return out
            (n_streams, dir_rva) = struct.unpack("<II", head[8:16])
            exception_info: dict[str, object] = {}
            modules: list[dict[str, object]] = []
            for i in range(min(n_streams, 256)):
                fh.seek(dir_rva + i * 12)
                entry = fh.read(12)
                if len(entry) < 12:
                    break
                stream_type, data_size, rva = struct.unpack("<III", entry)
                if stream_type == 6 and not exception_info:  # ExceptionStream
                    fh.seek(rva)
                    data = fh.read(min(data_size, 200))
                    if len(data) >= 40:
                        (code,) = struct.unpack("<I", data[8:12])
                        exception_info["code"] = code
                        (addr,) = struct.unpack("<Q", data[24:32])
                        exception_info["address"] = addr
                        (n_params,) = struct.unpack("<I", data[32:36])
                        if n_params >= 1 and len(data) >= 48:
                            (kind,) = struct.unpack("<Q", data[40:48])
                            exception_info["access"] = kind
                elif stream_type == 4:  # ModuleListStream
                    fh.seek(rva)
                    (n_modules,) = struct.unpack("<I", fh.read(4))
                    for j in range(min(n_modules, 512)):
                        rec = fh.read(108)
                        if len(rec) < 108:
                            break
                        base, size = struct.unpack("<QI", rec[0:12])
                        name_rva = struct.unpack("<I", rec[16:20])[0]
                        name = _read_minidump_string(fh, name_rva)
                        if name:
                            modules.append({"name": name, "base": base, "size": size})
            if exception_info:
                code = int(exception_info["code"])
                addr = int(exception_info.get("address") or 0)
                name = _EXC_CODES.get(code, f"0x{code:08X}")
                access = exception_info.get("access")
                if code == 0xC0000005 and access in _ACCESS_KIND:
                    name += f", тип: {_ACCESS_KIND[access]}"
                out["exception"] = name
                out["exception_address"] = hex(addr) if addr else ""
                for m in modules:
                    if m["base"] <= addr < m["base"] + m["size"]:
                        out["faulting_module"] = m["name"]
                        break
            if modules:
                out["modules"] = [m["name"] for m in modules[:12]]
    except Exception:
        return out
    return out


# --- tool --------------------------------------------------------------------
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
    dmp_info: dict[str, object] = {}
    if target.suffix.lower() == ".dmp":
        dmp_info = parse_minidump(target)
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
        if sibling is None and not dmp_info:
            raise agents.ToolError(
                f"'{target.name}' — бинарный минидамп, текстово его не разобрать, и текстового отчёта "
                "рядом нет. Попроси пользователя прикрепить текстовый отчёт о краше (.txt или .log)."
            )
        if sibling is not None:
            if dmp_info:
                dmp_note = (
                    f"Бинарный дамп '{target.name}' разобран напрямую; текстовый отчёт "
                    f"'{sibling.name}' использован как дополнение."
                )
            else:
                dmp_note = (
                    f"Бинарный дамп '{target.name}' текстово не читается — разобран "
                    f"текстовый отчёт о том же краше '{sibling.name}'."
                )
            target = sibling
        elif dmp_info:
            dmp_note = f"Бинарный дамп '{target.name}' разобран напрямую."
    oversize_note = ""
    if target.stat().st_size > MAX_LOG_BYTES:
        # Big logs (multi-MB ERROR reports) are still parseable: the exception,
        # stack and addon list live in the header. Read the head instead of
        # refusing - a weak model then asks the user to resend files it already
        # attached.
        with open(target, "rb") as fh:
            raw = fh.read(MAX_LOG_BYTES)
        text = raw.decode("utf-8", errors="replace")
        oversize_note = (
            f"Лог {target.stat().st_size // 1024 // 1024} МБ - разобрана первая часть "
            "(исключение, стек и список аддонов всегда в шапке краш-лога)."
        )
    else:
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

    versions = []
    for v in (m.strip() for m in _VERSION_RE.findall(text)):
        # Binary dumps (read as raw text) match "Version"/"Build" inside PDB
        # blobs - keep only human-readable single-line version strings.
        if not v.isprintable() or "\x00" in v or len(v) > 200:
            continue
        if v not in versions:
            versions.append(v)
        if len(versions) >= 5:
            break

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

    # Classification first: the concrete failure type decides the verdict.
    # Generic map-file hints misdirected the model on CLIENT crashes - run
    # crash1: an ERROR #132 "could not be executed" (code injection) got a
    # map-seam "fix" instead of an addon/reinstall verdict. Map hints only
    # apply when the crash class itself is map-compatible.
    fail_kind = ""
    fail_addr = ""
    mem_ref = ""
    m_exec = re.search(
        r'The instruction at "([0-9A-Fa-fx]+)" referenced memory at "([0-9A-Fa-fx]+)"'
        r'[\s\S]{0,200}?could not be "([^"]+)"',
        text,
    )
    if m_exec:
        fail_addr = m_exec.group(1)
        fail_kind = m_exec.group(3).lower()
        try:
            mem_ref = m_exec.group(2)
            mem_ref_val = int(mem_ref, 16)
        except ValueError:
            mem_ref = ""
    addons = [a.strip() for a in re.findall(r"<Set\.Addons\.All\.Loaded>\s*(\S.*)", text)][:25]
    # Where the player was: map id and coordinates name the content that was loaded
    # at the crash moment (custom map edits, teleports, custom models nearby).
    map_id = ""
    player_pos = ""
    m_map = re.search(r"<MapId>\s*(\d+)", text)
    if m_map:
        map_id = m_map.group(1)
    m_pos = re.search(r"Local Player:.*?\((\d+),\s*(-?[\d.]+),\s*(-?[\d.]+),\s*(-?[\d.]+)\)", text)
    if m_pos:
        player_pos = f"map {m_pos.group(1)}, ({m_pos.group(2)}, {m_pos.group(3)}, {m_pos.group(4)})"
    map_names = {
        "0": "Eastern Kingdoms", "1": "Kalimdor", "30": "Alterac Valley (pvpzone01)",
        "530": "Outland", "571": "Northrend", "870": "Pandaria", "1116": "Broken Isles",
        "1642": "Zandalar", "1643": "Kul Tiras", "2222": "The War Within zones",
    }
    if map_id in map_names:
        player_pos = (
            f"map {map_id} = {map_names[map_id]}"
            + (f", ({m_pos.group(2)}, {m_pos.group(3)}, {m_pos.group(4)})" if m_pos else "")
        )
    # NotableModules are non-game dlls Blizzard saw in the process (overlays,
    # capture tools): nvspcap64.dll / NvCamera64.dll = NVIDIA ShadowPlay - a
    # known crash contributor that never shows up in the stack itself.
    notable = [
        a.strip()
        for a in re.findall(r"<Set\.NotableModules>\s*(\S+)", text)
        if a.strip().lower() != "wow.exe"
    ][:6]
    if notable and notable not in hints:
        hint = (
            "Notable modules in the process: "
            + ", ".join(notable)
            + " - сторонние dll в игре (оверлеи, захват, RivaTuner и т.п.). "
            "Отключи их (особенно NVIDIA ShadowPlay/In-Game Overlay, NvCamera) и проверь, повторится ли краш."
        )
        if hint not in hints:
            hints.append(hint)
    # A binary minidump speaks through dmp_info, not through `text` (binary
    # bytes read as text) - classify from it as well.
    dmp_text = str(dmp_info.get("exception") or "")
    exception_all = f"{exception or ''} {dmp_text}"
    crash_class = ""
    verdict = ""
    steps: list[str] = []
    if "STACK_OVERFLOW" in exception_all.upper() or re.search(r"0xC00000FD", text):
        crash_class = "stack_overflow"
        verdict = "Бесконечная рекурсия (переполнение стека): в стеке один и тот же кадр десятки раз. Это код/Lua, а не файл карты."
        steps = [
            "Отключи ВСЕ аддоны и включай по одному - рекурсивный цикл почти всегда в аддоне.",
            "Если падает и без аддонов - обнови/переустанови клиент.",
        ]
    elif re.search(r"Duplicate\s+['\"]?unique key['\"]?\s+\d+", text, re.I) or "ERROR #134" in text:
        crash_class = "db_cache_duplicate"
        verdict = "Битый кэш игровой базы (дубликат ключа в таблице): файлы данных не повреждены, виноват кэш клиента."
        steps = [
            "Закрой игру и полностью удали папку Cache в папке клиента - она пересоздастся чистой.",
            "Если повторится - удали кэш снова и переустанови последний патч клиента.",
        ]
    elif fail_kind == "executed" or "DEP" in dmp_text or "исполнение" in dmp_text:
        crash_class = "dep_execute"
        fail_addr = fail_addr or str(dmp_info.get("exception_address") or "")
        verdict = (
            f"DEP-краш: инструкция исполнила страницу ДАННЫХ (адрес {fail_addr}) — прыжок по "
            "мусорному/повреждённому указателю. Так бывает и от подменённого кода (инжект, "
            "модифицированный exe/dll), И от повреждённого контента, который клиент загрузил "
            "перед крашем (битые ADT/WMO/M2, пустые текстурные слои в ручных правках карты): "
            "испорченные структуры данных ведут к дикому переходу. Определи по контексту."
        )
        steps = [
            f"Сопоставь краш с действиями игрока{f' ({player_pos})' if player_pos else ''}: что грузилось в эту минуту — телепорт на правленную карту, кастомная модель, новая зона? Если краш повторяется на одном действии — виноват этот контент.",
            "Если краш случился после правок ADT: прогони adt_texture_qa + adt_check + adt_validate_after_edit на правленых тайлах; пустые слои/дыры чинятся в Ноггите или adt_texture_autopaint.",
            "Если краш не привязан к контенту: проверь клиент на модификации (чистая переустановка) и отключи аддоны/оверлеи по очереди.",
        ]
    elif (
        "ACCESS_VIOLATION" in exception_all.upper()
        or re.search(r"0xC0000005", text)
        # A text report can say just "Exception: ACCESS_VIOLATION" with no
        # hex code anywhere (run: 10520.txt analyzed as .txt -> "unclear").
        or re.search(r"Exception:\s*ACCESS_VIOLATION", text)
    ):
        crash_class = "access_violation"
        if mem_ref and mem_ref_val < 0x10000:
            verdict = (
                f"Обращение по почти нулевому адресу ({mem_ref}) — разыменование нулевого "
                "указателя. Это не «железо» и не кэш: клиент получил пустую ссылку на данные — "
                "обычно отсутствующий или несовместимый контент (кастомная модель/текстура/объект) "
                "либо битый файл данных. Первый модуль в стеке Wow.exe — значит данные клиент/сервер-контента."
            )
        else:
            verdict = "Обращение к недопустимой памяти. Смотри первый модуль в стеке: если Wow.exe сам по себе - повреждённые данные/клиент; если dll - её."
        steps = [
            "Сопоставь краш с тем, что делал игрок: если падение повторяется при приближении к конкретному NPC/объекту/зоне - виноват этот контент на сервере (битая или несовместимая кастомная модель), а не ПК.",
            "Если краши повторяются на одном действии - сравни несколько логов из Errors: одинаковый хвост адресов = одна и та же причина.",
            "Заполненная ОЗУ/кэш может усугублять краши, но почти нулевой адрес чтения - это плохая ссылка на данные, а не нехватка памяти; нехватка даёт другие ошибки (OOM/вылеты аллокаций).",
        ]
    if crash_class in {"dep_execute", "db_cache_duplicate", "stack_overflow"}:
        # Client-side classes: map-file hints are noise here.
        hints = [verdict] + steps
    elif crash_class:
        hints = [verdict] + steps + hints[:3]

    # Notable modules matter for every class - append after the class-specific
    # hints rebuild above so the advice is never overwritten.
    if notable:
        hint = (
            "Notable modules in the process: "
            + ", ".join(notable)
            + " - сторонние dll в игре (оверлеи, захват и т.п.). Это ВЕРСИЯ для проверки, "
            "не установленная причина: сначала сопоставь краш с действиями игрока и контентом, "
            "и только потом проверяй, повторяется ли краш с отключёнными оверлеями."
        )
        if hint not in hints:
            hints.append(hint)

    result = {
        "file": target.name,
        "exception": exception or "явный код исключения в логе не найден",
        "crash_class": crash_class or "unclear",
        "verdict": verdict or "",
        "steps": steps,
        "addons_loaded": addons,
        "fail_address": fail_addr,
        "fail_kind": fail_kind,
        "modules": modules[:6],
        "notable_modules": notable,
        "versions": versions,
        "map_files_mentioned": assets,
        "map_id": map_id,
        "player_position": player_pos,
        "stack_top": stack_top,
        "hints": hints or ["По этому логу точных подсказок нет — разбери контекст вручную."],
    }
    # Data straight from the binary dump wins over the text report when present.
    if dmp_info:
        result["dump"] = dmp_info
        if dmp_info.get("exception"):
            result["exception"] = dmp_info["exception"]
        if dmp_info.get("faulting_module"):
            result["faulting_module"] = dmp_info["faulting_module"]
            mods = [str(x) for x in result["modules"]]
            if str(dmp_info["faulting_module"]) not in mods:
                result["modules"] = ([dmp_info["faulting_module"]] + mods)[:6]
    if dmp_note:
        result["note"] = dmp_note
    if oversize_note:
        result["note"] = (result.get("note", "") + " " + oversize_note).strip()
    return result
