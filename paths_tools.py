"""Saved folder paths (paths.json) + tools to manage them and move map files around.

Four user-configured locations:
- client_wotlk: folder with the 3.3.5 maps the user edits in Noggit (its World/Maps) - a
  SOURCE for reading only.
- noggit_red: the Noggit Red program folder itself (no maps there).
- upconverter: MapUpconverter inputDir (9.2.7 conversion input).
- upconverter_output: delivery folder - where MapUpconverter writes converted maps AND where
  the assistant copies edited files. The assistant never writes anywhere else.
"""

import json
import os
import re
import shutil
import time
from datetime import datetime
from pathlib import Path

from mistralai import agents

PATH_KEYS = ("client_wotlk", "noggit_red", "upconverter", "upconverter_output")

# A zone is NOT a map: a weak local model keeps passing zone names (icecrown,
# "Ледяная Корона") as map_name. Resolve known zones to their continent map so
# the tools work whatever the model guessed. Keys are normalized (lowercase,
# apostrophes/dashes dropped).
ZONE_TO_MAP: dict[str, str] = {
    # Northrend
    "icecrown": "northrend", "ледяная корона": "northrend",
    "шолозар": "northrend", "sholazar basin": "northrend", "sholazar": "northrend",
    "зулдрак": "northrend", "zul drak": "northrend", "zuldraq": "northrend",
    "драконий погост": "northrend", "dragonblight": "northrend",
    "борейская тундра": "northrend", "borean tundra": "northrend",
    "ревущий фьорд": "northrend", "howling fjord": "northrend",
    "гризли холмы": "northrend", "grizzly hills": "northrend",
    "штормовые пики": "northrend", "storm peaks": "northrend",
    "озеро ледяных оков": "northrend", "wintergrasp": "northrend",
    "даларан": "northrend", "dalaran": "northrend",
    "кристалл сонг": "northrend", "crystalsong forest": "northrend",
    "зулдрак": "northrend",
    # Kalimdor
    "дуротар": "kalimdor", "durotar": "kalimdor",
    "мульгор": "kalimdor", "mulgore": "kalimdor",
    "пустоши": "kalimdor", "the barrens": "kalimdor", "barrens": "kalimdor",
    "ясный лес": "kalimdor", "ashenvale": "kalimdor",
    "стоналон": "kalimdor", "stonetalon": "kalimdor",
    "опустошенные земли": "kalimdor", "desolace": "kalimdor",
    "пыльное болото": "kalimdor", "dustwallow": "kalimdor",
    "фералас": "kalimdor", "feralas": "kalimdor",
    "тысяча игл": "kalimdor", "thousand needles": "kalimdor",
    "танарис": "kalimdor", "tanaris": "kalimdor",
    "кратер унгоро": "kalimdor", "un goro crater": "kalimdor", "ungoro": "kalimdor",
    "силитус": "kalimdor", "silithus": "kalimdor",
    "оскверненный лес": "kalimdor", "felwood": "kalimdor",
    "зимняя пустошь": "kalimdor", "winterspring": "kalimdor",
    "азшара": "kalimdor", "azshara": "kalimdor",
    "телдрассил": "kalimdor", "teldrassil": "kalimdor",
    "темные берега": "kalimdor", "darkshore": "kalimdor",
    # Eastern kingdoms
    "элвинн": "azeroth", "elwynn": "azeroth",
    "западный край": "azeroth", "westfall": "azeroth",
    "красногорье": "azeroth", "redridge": "azeroth",
    "сумеречный лес": "azeroth", "duskwood": "azeroth",
    "тернистая долина": "azeroth", "stranglethorn": "azeroth",
    "пылающие степи": "azeroth", "burning steppes": "azeroth",
    "палящее ущелье": "azeroth", "searing gorge": "azeroth",
    "бедлендс": "azeroth", "badlands": "azeroth",
    "болото печали": "azeroth", "swamp of sorrows": "azeroth",
    "нагорье араты": "azeroth", "arathi highlands": "azeroth", "arathi": "azeroth",
    "влажные земли": "azeroth", "wetlands": "azeroth",
    "лох модан": "azeroth", "loch modan": "azeroth",
    "дун морог": "azeroth", "dun morogh": "azeroth",
    "тирифал": "azeroth", "tirisfal": "azeroth",
    "серебряный бор": "azeroth", "silverpine": "azeroth",
    "альтерак": "azeroth", "alterac": "azeroth",
    "хилсбрад": "azeroth", "hillsbrad": "azeroth",
    "восточные чумные земли": "azeroth", "eastern plaguelands": "azeroth",
    "западные чумные земли": "azeroth", "western plaguelands": "azeroth",
    # Outland
    "полуостров адского пламени": "outland", "hellfire peninsula": "outland",
    "зангартопь": "outland", "zangarmarsh": "outland",
    "лес тероккар": "outland", "terokkar": "outland",
    "пустоверть": "outland", "netherstorm": "outland",
    "долина призрачной луны": "outland", "shadowmoon valley": "outland",
    "награнд": "outland", "nagrand": "outland",
    # Draenor (WoD) - only unambiguous zones; nagrand/shadowmoon are ambiguous
    "горгронд": "draenor", "gorgrond": "draenor",
    "таладор": "draenor", "talador": "draenor",
    "шпили арака": "draenor", "spires of arak": "draenor",
    "джунгли танаана": "draenor", "tanaan jungle": "draenor",
    "гребень мороза и огня": "draenor", "frostfire ridge": "draenor",
    # Pandaria
    "нефритовый лес": "pandaria", "jade forest": "pandaria",
    "долина четырех ветров": "pandaria", "valley of the four winds": "pandaria",
    "вершина кунь лай": "pandaria", "kun lai summit": "pandaria",
    "жуткие пустоши": "pandaria", "dread wastes": "pandaria",
    "долина вечного цвета": "pandaria", "vale of eternal blossoms": "pandaria",
    # Broken Isles
    "штормхейм": "brokenisles", "stormheim": "brokenisles",
    "вальшара": "brokenisles", "val sharah": "brokenisles",
    "высокогорье": "brokenisles", "highmountain": "brokenisles",
    "сурамар": "brokenisles", "suramar": "brokenisles",
    "азсуна": "brokenisles", "azsuna": "brokenisles",
    # Zandalar / Kul Tiras
    "зулдазар": "zandalar", "zul dar": "zandalar", "zuldazar": "zandalar",
    "назмир": "zandalar", "nazmir": "zandalar",
    "вольдун": "zandalar", "vol dun": "zandalar",
    "тирагард": "kultiras", "tiragarde sound": "kultiras",
    "друствар": "kultiras", "drustvar": "kultiras",
    "долина штормовых песней": "kultiras", "stormsong valley": "kultiras",
}

_CONTINENTS = {"northrend", "kalimdor", "azeroth", "outland", "pandaria", "draenor",
               "brokenisles", "zandalar", "kultiras"}


def _zone_key(name: str) -> str:
    low = name.lower().replace("'", "").replace("’", "").replace("-", " ")
    return re.sub(r"[^a-zа-яё0-9]+", " ", low).strip()


_ZONE_LOOKUP = {k: v for k, v in ZONE_TO_MAP.items()}
_ZONE_LOOKUP.update({_zone_key(k): v for k, v in ZONE_TO_MAP.items()})
_ZONE_LOOKUP.update({_zone_key(k).replace(" ", ""): v for k, v in ZONE_TO_MAP.items()})


def _available_maps(paths: dict[str, str]) -> list[str]:
    """Maps actually present in the saved folders: dirs under ...\\Maps that
    hold at least one .adt or .wdt file."""
    found: dict[str, None] = {}
    for key in PATH_KEYS:
        value = paths.get(key)
        if not value:
            continue
        root = Path(value)
        if not root.is_dir():
            continue
        try:
            for dirpath, dirnames, _ in os.walk(root):
                if len(Path(dirpath).parts) - len(root.parts) > 6:
                    dirnames[:] = []
                    continue
                if Path(dirpath).name.lower() != "maps":
                    continue
                for child in dirnames:
                    base = Path(dirpath) / child
                    try:
                        has_files = any(
                            p.suffix.lower() in (".adt", ".wdt")
                            for p in base.iterdir()
                            if p.is_file()
                        ) or any(base.rglob("*.adt"))
                    except OSError:
                        continue
                    if has_files:
                        found.setdefault(child, None)
        except OSError:
            continue
    return sorted(found, key=str.lower)


def resolve_zone_to_map(map_name: str) -> tuple[str, str]:
    """Return (map_name, note): exact/substring zone->continent lookup, identity
    for continent names and everything unknown (the caller's normal search and
    error handling still apply to those)."""
    raw = map_name.strip()
    key = _zone_key(raw)
    if not key:
        return raw, ""
    if key in _CONTINENTS:
        return raw, ""
    if key in _ZONE_LOOKUP:
        resolved = _ZONE_LOOKUP[key]
        return resolved, f"'{raw}' — это зона внутри карты {resolved}, искал карту {resolved}."
    # substring match both ways ("icecrown citadel" -> icecrown)
    for zone, resolved in _ZONE_LOOKUP.items():
        if len(zone) < 4:
            continue
        if len(key) >= 4 and (key in zone or zone in key):
            return resolved, f"'{raw}' — это зона внутри карты {resolved}, искал карту {resolved}."
    return raw, ""
_PATHS_FILE = Path(__file__).resolve().parent / "paths.json"
_PART_SUFFIXES = {"tex": "_tex", "obj": "_obj", "lod": "_lod"}
_TILE_REST_RE = re.compile(r"^\d{1,2}_\d{1,2}")
_FOUND_CAP = 500
_PRUNE_DIRS = {
    "cache", "logs", "errors", "wdb", "webcache", "interface",
    "screenshots", "temp", "tmp", "unpacked", "backups", "__pycache__",
}
_WALK_MAX_DEPTH = 6
_DISCOVER_DEPTH = 6
_DISCOVER_DRIVE_DEPTH = 1
_DISCOVER_CACHE_TTL = 300.0
_DISCOVER_CACHE: tuple[float, list[Path]] | None = None
_DISCOVER_CAP = 8


def _pruned_walk(base: Path):
    base_depth = len(base.parts)
    for dirpath, dirnames, filenames in os.walk(base):
        if len(Path(dirpath).parts) - base_depth >= _WALK_MAX_DEPTH:
            dirnames[:] = []
        dirnames[:] = [d for d in dirnames if d.lower() not in _PRUNE_DIRS and not d.startswith(".")]
        for name in filenames:
            yield Path(dirpath) / name


def _map_search_bases(root: Path, map_name: str) -> list[Path]:
    bases = [root / "World" / "Maps" / map_name]
    root_depth = len(root.parts)
    lower_map = map_name.lower()
    try:
        for dirpath, dirnames, _ in os.walk(root):
            depth = len(Path(dirpath).parts) - root_depth
            if depth >= _WALK_MAX_DEPTH:
                dirnames[:] = []
                continue
            dirnames[:] = [d for d in dirnames if d.lower() not in _PRUNE_DIRS and not d.startswith(".")]
            if Path(dirpath).name.lower() == "maps":
                for name in dirnames:
                    if name.lower() == lower_map:
                        candidate = Path(dirpath) / name
                        if candidate not in bases:
                            bases.append(candidate)
    except OSError:
        pass
    return bases


def _discover_bases() -> list[Path]:
    bases: list[Path] = []
    for letter in "CDEFGH":
        drive = Path(f"{letter}:\\")
        if not drive.is_dir():
            continue
        bases.append(drive)
        games = drive / "Games"
        if games.is_dir():
            bases.append(games)
            noggit = games / "Noggit"
            if noggit.is_dir():
                bases.append(noggit)
    return bases


def _maps_weight(root: Path) -> int:
    try:
        world = next((d for d in root.iterdir() if d.is_dir() and d.name.lower() == "world"), None)
        if world is None:
            return 0
        maps = next((d for d in world.iterdir() if d.is_dir() and d.name.lower() == "maps"), None)
        if maps is None:
            return 0
        return len([d for d in maps.iterdir() if d.is_dir()])
    except OSError:
        return 0


def _discover_map_roots(bases: list[Path] | None = None) -> list[Path]:
    global _DISCOVER_CACHE
    if bases is None:
        now = time.monotonic()
        if _DISCOVER_CACHE is not None and now - _DISCOVER_CACHE[0] < _DISCOVER_CACHE_TTL:
            return list(_DISCOVER_CACHE[1])
        bases = _discover_bases()
    found: list[Path] = []
    seen: set[Path] = set()
    for base in bases:
        if not base.is_dir():
            continue
        base_depth = len(base.parts)
        limit = _DISCOVER_DRIVE_DEPTH if len(base.parts) == 1 else _DISCOVER_DEPTH
        try:
            for dirpath, dirnames, _ in os.walk(base):
                depth = len(Path(dirpath).parts) - base_depth
                dirnames[:] = [d for d in dirnames if d.lower() not in _PRUNE_DIRS and not d.startswith(".")]
                if Path(dirpath).name.lower() == "world" and any(d.lower() == "maps" for d in dirnames):
                    root = Path(dirpath).parent
                    if root not in seen:
                        seen.add(root)
                        found.append(root)
                if depth >= limit:
                    dirnames[:] = []
        except OSError:
            continue
    result = sorted(found[:_DISCOVER_CAP], key=_maps_weight, reverse=True)
    if bases is None:
        _DISCOVER_CACHE = (time.monotonic(), list(result))
    return result


def load_paths() -> dict[str, str]:
    if not _PATHS_FILE.is_file():
        return {key: "" for key in PATH_KEYS}
    try:
        data = json.loads(_PATHS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {key: "" for key in PATH_KEYS}
    return {key: str(data.get(key, "") or "") for key in PATH_KEYS}


def save_paths(paths: dict[str, str]) -> None:
    global _DISCOVER_CACHE
    _PATHS_FILE.write_text(
        json.dumps({key: paths.get(key, "") for key in PATH_KEYS}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    _DISCOVER_CACHE = None


def _clean(value: str) -> str:
    return (value or "").strip().strip('"').strip("'")


def _map_kind(stem: str, suffix: str, map_name: str) -> str | None:
    if suffix not in (".adt", ".wdt", ".wdl"):
        return None
    if stem == map_name:
        return {".adt": "root", ".wdt": "wdt", ".wdl": "wdl"}[suffix]
    if not stem.startswith(map_name + "_"):
        return None
    rest = stem[len(map_name) + 1:]
    if suffix != ".adt":
        return None
    for kind, part in _PART_SUFFIXES.items():
        if rest == part:
            return kind
        if rest.endswith(part) and _TILE_REST_RE.match(rest[: -len(part)]):
            return kind
    if _TILE_REST_RE.match(rest):
        return "root"
    return None


def _find_map_files(root: Path, map_name: str) -> list[Path]:
    if not root.is_dir():
        return []
    found: list[Path] = []
    seen: set[Path] = set()
    lower_map = map_name.lower()

    def _collect(paths) -> None:
        for path in paths:
            if len(found) >= _FOUND_CAP:
                return
            if not path.is_file() or path in seen:
                continue
            if _map_kind(path.stem.lower(), path.suffix.lower(), lower_map):
                seen.add(path)
                found.append(path)

    for base in _map_search_bases(root, map_name):
        if not base.is_dir():
            continue
        try:
            _collect(base.rglob("*"))
        except OSError:
            continue
        if found:
            return found
    if root.is_dir():
        try:
            _collect(_pruned_walk(root))
        except OSError:
            pass
    return found


def find_map_files(root: str | Path, map_name: str) -> list[Path]:
    return _find_map_files(Path(root), map_name)


def map_file_kind(stem: str, suffix: str, map_name: str) -> str | None:
    return _map_kind(stem.lower(), suffix.lower(), map_name.lower())


def _summarize(root: Path, map_name: str) -> dict[str, object]:
    files = _find_map_files(root, map_name)
    counts = {"root": 0, "tex": 0, "obj": 0, "lod": 0, "wdt": 0, "wdl": 0}
    for path in files:
        kind = _map_kind(path.stem.lower(), path.suffix.lower(), map_name.lower())
        if kind:
            counts[kind] += 1
    return {
        "path": str(root),
        "files_found": len(files),
        "counts": counts,
        "examples": [p.name for p in files[:8]],
    }


def _guard_protected_destination(dest: Path) -> None:
    paths = load_paths()
    protected = [paths.get(key, "") for key in ("client_wotlk", "noggit_red", "upconverter")]
    protected = [p for p in protected if p]
    if not protected:
        return
    dest_res = dest.resolve()
    for raw in protected:
        base = Path(raw).resolve()
        if dest_res == base or base in dest_res.parents or dest_res in base.parents:
            raise agents.ToolError(
                f"Запись в '{dest_res}' запрещена: это защищённая папка или внутри неё ('{raw}'). "
                "Агент никогда не пишет в папку карт 3.3.5, в Noggit Red и в MapUpconverter. "
                "Укажи отдельную папку выгрузки или опусти destination."
            )


def _resolve_destination(destination: str, map_name: str) -> Path:
    destination = _clean(destination)
    if destination:
        dest = Path(destination)
    else:
        import workspace_tools

        dest = workspace_tools.UNPACKED_DIR / map_name
    _guard_protected_destination(dest)
    dest.mkdir(parents=True, exist_ok=True)
    return dest


@agents.tool(model_access="direct")
async def set_paths(
    client_wotlk: str = "",
    noggit_red: str = "",
    upconverter: str = "",
    upconverter_output: str = "",
) -> dict[str, object]:
    """Save the user's folder paths for map work (pass any subset; empty = keep the saved value).
    client_wotlk: folder with the 3.3.5 maps the user works on in Noggit (its World/Maps) -
    read-only source, NEVER a write target.
    noggit_red: the Noggit Red program folder itself (no maps inside).
    upconverter: MapUpconverter folder (inputDir for 9.2.7 conversion).
    upconverter_output: delivery folder where MapUpconverter writes converted maps and where
    the assistant copies every edited file. The assistant never writes into the Noggit Red
    folder or into client_wotlk.
    Returns all saved paths with exists flags. Paths are remembered permanently."""
    paths = load_paths()
    for key in PATH_KEYS:
        value = _clean(locals()[key])
        if not value:
            continue
        if not Path(value).is_dir():
            raise agents.ToolError(f"Папка не найдена: {value}. Проверь путь и вызови set_paths ещё раз.")
        paths[key] = value
    save_paths(paths)
    try:
        import client_tools

        if paths["client_wotlk"]:
            client_tools._CLIENT_FILE.write_text(paths["client_wotlk"], encoding="utf-8")
        if paths["upconverter"]:
            client_tools._UPCONVERTER_FILE.write_text(paths["upconverter"], encoding="utf-8")
    except OSError:
        pass
    return show_paths_sync(paths)


@agents.tool(model_access="direct")
async def show_paths() -> dict[str, object]:
    """Show all saved folder paths (3.3.5 maps source, Noggit Red program, MapUpconverter,
    delivery folder) with exists flags. Call it before locate_map_files when paths may not be
    set yet."""
    return show_paths_sync(load_paths())


def show_paths_sync(paths: dict[str, str]) -> dict[str, object]:
    return {
        key: {
            "path": paths[key],
            "exists": bool(paths[key]) and Path(paths[key]).is_dir(),
        }
        for key in PATH_KEYS
    }


@agents.tool(model_access="direct")
async def locate_map_files(map_name: str) -> dict[str, object]:
    """Find all files of one map across the saved folders: <map>_X_Y.adt tiles (root) plus
    _tex/_obj/_lod parts, <map>.wdt and <map>.wdl. Searches the 3.3.5 maps source (client_wotlk),
    upconverter, upconverter_output (World/Maps/<map> first, then the whole folder, including
    nested World\\Maps). If no folders are saved yet, auto-detects a maps folder on the disk
    (C:\\Games\\Noggit\\... and drive roots, folder containing World\\Maps) and saves it as
    client_wotlk. Use this instead of asking the user where map files are. map_name without
    extension, e.g. 'northrend'."""
    map_name = _clean(map_name)
    if not map_name:
        raise agents.ToolError("Укажи имя карты, например 'northrend'.")
    map_name, zone_note = resolve_zone_to_map(map_name)
    paths = load_paths()
    locations = []
    total_root = total_parts = 0

    def _collect(current: dict[str, str]) -> None:
        nonlocal total_root, total_parts
        locations.clear()
        total_root = total_parts = 0
        for key in PATH_KEYS:
            value = current[key]
            if not value:
                continue
            summary = _summarize(Path(value), map_name)
            summary["key"] = key
            counts = summary["counts"]
            total_root += counts["root"]
            total_parts += counts["tex"] + counts["obj"] + counts["lod"]
            locations.append(summary)

    _collect(paths)
    auto_detected = ""
    if not locations:
        roots = _discover_map_roots()
        if roots:
            paths["client_wotlk"] = str(roots[0])
            save_paths(paths)
            auto_detected = str(roots[0])
            _collect(paths)
    if not locations:
        hint = (
            "Ни один путь ещё не сохранён, автопоиск папки карт на диске тоже ничего не нашёл. "
            "Запроси папку с картами у пользователя и сохрани через set_paths."
        )
        raise agents.ToolError(hint)
    note = (
        (zone_note + " ") if zone_note else ""
    ) + (
        f"Папка карт найдена автоматически и сохранена как источник 3.3.5: {auto_detected} "
        "(изменить или уточнить - set_paths). "
        if auto_detected
        else ""
    ) + (
        "Полный набор найден: root-тайлы + _tex/_obj + wdt/wdl - можно редактировать всё."
        if total_root and total_parts
        else (
            f"Найдено root-тайлов: {total_root}, частей _tex/_obj: {total_parts}. "
            + (
                "Частей _tex/_obj нет - текстуры и объекты этой карты недоступны; попроси пользователя "
                "добавить их из папки карты Noggit Red (World/Maps) или пересохранить карту в Noggit Red."
                if total_root
                else (
                f"Root-тайлы не найдены ни в одной папке (включая вложенные World\\Maps) - проверь пути через show_paths и покажи пользователю, какие карты реально лежат в сохранённых папках."
                + (
                    f" Карты, реально найденные в сохранённых папках: {', '.join(_available_maps(paths)[:15])}."
                    if _available_maps(paths)
                    else ""
                )
            )
            )
        )
    )
    if total_root:
        note += (
            " СЛЕДУЮЩИЙ ШАГ: файлы ещё НЕ в рабочей папке - СРАЗУ вызови "
            f"copy_map_files('{map_name}') (без kinds - по умолчанию копируются root+wdt+wdl), "
            "затем adt_detect_format по скопированным файлам и работай. "
            "Не вызывай map_preview или list_workspace_files до копирования."
        )
    return {"map": map_name, "locations": locations, "note": note}


@agents.tool(model_access="direct")
async def copy_map_files(map_name: str, destination: str = "", kinds: str = "root,wdt,wdl") -> dict[str, object]:
    """Copy a map's source files (from the saved read-only locations) into the workspace at
    unpacked/<map> by default, so the editing tools (adt_detect_format, adt_info, terrain edits)
    can work with them right away - this is the standard step after locate_map_files. Pass an
    explicit destination to copy elsewhere (e.g. the delivery folder for conversion). The
    assistant never writes into client_wotlk or the Noggit Red folder. kinds: comma list from
    root,tex,obj,lod,wdt,wdl (default root,wdt,wdl). Existing files at the destination are
    overwritten with the source copy. Returns copied file names and the destination path."""
    map_name = _clean(map_name)
    if not map_name:
        raise agents.ToolError("Укажи имя карты, например 'northrend'.")
    map_name, _zone_note_copy = resolve_zone_to_map(map_name)
    wanted = {k.strip().lower() for k in _clean(kinds).split(",") if k.strip()}
    unknown = wanted - set(_PART_SUFFIXES) - {"root", "wdt", "wdl"}
    if unknown:
        raise agents.ToolError(
            f"Неизвестные kinds: {', '.join(sorted(unknown))}. Допустимо: root,tex,obj,lod,wdt,wdl."
        )
    paths = load_paths()
    selected: dict[str, Path] = {}
    for key in PATH_KEYS:
        value = paths[key]
        if not value:
            continue
        for path in _find_map_files(Path(value), map_name):
            kind = _map_kind(path.stem.lower(), path.suffix.lower(), map_name.lower())
            if kind in wanted and path.name not in selected:
                selected[path.name] = path
    if not selected:
        maps_hint = _available_maps(paths)
        raise agents.ToolError(
            f"Файлы карты '{map_name}' по выбранным kinds не найдены. Сначала вызови locate_map_files."
            + (
                f" Карты, реально найденные в сохранённых папках: {', '.join(maps_hint[:15])}."
                if maps_hint
                else ""
            )
        )
    dest = _resolve_destination(destination, map_name)
    skipped = 0
    for name, source in selected.items():
        target = dest / name
        if source.exists() and target.exists():
            try:
                if source.samefile(target):
                    skipped += 1
                    continue
            except OSError:
                pass
        try:
            shutil.copy2(source, target)
        except shutil.SameFileError:
            skipped += 1
            continue
    copied_names = sorted(selected)
    # A full map copy can be thousands of files: the harness truncates huge tool
    # results, the model stops seeing the destination and repeats the call. Cap
    # the name list and lead with the destination and counts.
    copied_shown = copied_names[:12]
    more = len(copied_names) - len(copied_shown)
    tile_re = re.compile(r"_(\d+)_(\d+)\.adt$", re.I)
    coords = [
        (int(m.group(1)), int(m.group(2)))
        for n in copied_names
        if (m := tile_re.search(n))
    ]
    tiles_note = ""
    if coords:
        cols = [c for c, _r in coords]
        rows = [r for _c, r in coords]
        tiles_note = (
            f"Тайлы, реально присутствующие у этой карты: колонки {min(cols)}-{max(cols)}, "
            f"ряды {min(rows)}-{max(rows)} — выбирай тайл только из этого диапазона, "
            "например через map_preview. "
        )
    return {
        "destination": str(dest),
        "copied_count": len(selected) - skipped,
        "already_in_place": skipped,
        "map": map_name,
        "copied": copied_shown,
        "copied_total": len(copied_names),
        "note": (
            f"Файлы лежат в {dest} — используй ЭТИ пути (unpacked/{map_name}/...), "
            "не имя зоны. " + tiles_note
            + (f"Показаны первые {len(copied_shown)} из {len(copied_names)}; " if more > 0 else "")
            + "точный список — search_workspace_files."
        ),
    }


_ARCHIVE_STAMP_RE = re.compile(r"edited_(\d{8}-\d{6})")


def _archive_sort_key(path: Path) -> tuple[float, float]:
    match = _ARCHIVE_STAMP_RE.fullmatch(path.stem)
    if match:
        try:
            return (datetime.strptime(match.group(1), "%Y%m%d-%H%M%S").timestamp(), path.stat().st_mtime)
        except ValueError:
            pass
    return (0.0, path.stat().st_mtime)


@agents.tool(model_access="direct")
async def export_edited_files(pattern: str = "") -> dict[str, object]:
    """Deliver edited files to the user's delivery folder (upconverter_output, set once via
    set_paths). Without arguments it copies the LATEST edited_<time>.rar archive (all files
    changed in the last edit round; edited files keep their original names - the archive name
    is the marker). With an explicit pattern (fnmatch mask on names, e.g. '*.adt') it copies
    matching workspace files keeping the folder structure. Existing files at the destination
    are overwritten. Never copy anything into the Noggit Red folder or the 3.3.5 maps source -
    the user installs or converts the delivered files himself."""
    from fnmatch import fnmatch

    from workspace_tools import WORKSPACE_DIR

    out_path = load_paths()["upconverter_output"]
    if not out_path or not Path(out_path).is_dir():
        raise agents.ToolError(
            "Не указана папка выгрузки изменённых файлов. Попроси пользователя назначить её "
            "через set_paths (upconverter_output) или кнопкой «Пути к папкам»."
        )
    dest = Path(out_path)
    mask = _clean(pattern)
    if not mask:
        archives = sorted(
            (p for p in WORKSPACE_DIR.iterdir() if p.is_file() and p.name.startswith("edited_") and p.suffix.lower() in (".rar", ".zip")),
            key=_archive_sort_key,
        )
        if not archives:
            raise agents.ToolError(
                "В рабочей папке нет архива edited_*.rar - сначала отредактируй карту, "
                "архив со всеми изменёнными файлами появится автоматически."
            )
        archive = archives[-1]
        target = dest / archive.name
        shutil.copy2(archive, target)
        return {
            "destination": str(dest),
            "copied": [archive.name],
            "copied_count": 1,
            "note": (
                f"DELIVERED ARCHIVE: {archive.name}. In your reply name ONLY this archive - "
                "never reference older edited_* archives, the user installs exactly this file."
            ),
        }
    copied: list[str] = []
    ws_res = WORKSPACE_DIR.resolve()
    for path in sorted(WORKSPACE_DIR.rglob("*")):
        if not path.is_file() or not fnmatch(path.name.lower(), mask.lower()):
            continue
        if path.is_symlink():
            path.unlink(missing_ok=True)
            continue
        try:
            if ws_res not in path.resolve().parents:
                continue
        except OSError:
            continue
        rel = path.relative_to(WORKSPACE_DIR)
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
        copied.append(rel.as_posix())
    if not copied:
        raise agents.ToolError(
            f"В рабочей папке нет файлов под маску '{mask}'. Сначала отредактируй карту - "
            "изменённые файлы появятся в рабочей папке под исходными именами."
        )
    return {
        "destination": str(dest),
        "copied": copied,
        "copied_count": len(copied),
        "note": "DELIVERED to " + str(dest) + ". In your reply list exactly these files - never reference older edited_* archives.",
    }
