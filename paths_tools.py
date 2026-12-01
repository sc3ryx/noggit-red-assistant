"""Saved folder paths (paths.json) + tools to manage them and move map files around.

Four user-configured locations:
- client_wotlk: 3.3.5 game client - destination for edited maps (World/Maps).
- noggit_red: Noggit Red editor folder.
- upconverter: MapUpconverter inputDir (9.2.7 conversion input).
- upconverter_output: folder where MapUpconverter writes converted maps.
"""

import json
import re
import shutil
from pathlib import Path

from mistralai import agents

PATH_KEYS = ("client_wotlk", "noggit_red", "upconverter", "upconverter_output")
_PATHS_FILE = Path(__file__).resolve().parent / "paths.json"
_PART_SUFFIXES = {"tex": "_tex", "obj": "_obj", "lod": "_lod"}
_TILE_REST_RE = re.compile(r"^\d{1,2}_\d{1,2}")
_FOUND_CAP = 500


def load_paths() -> dict[str, str]:
    if not _PATHS_FILE.is_file():
        return {key: "" for key in PATH_KEYS}
    try:
        data = json.loads(_PATHS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {key: "" for key in PATH_KEYS}
    return {key: str(data.get(key, "") or "") for key in PATH_KEYS}


def save_paths(paths: dict[str, str]) -> None:
    _PATHS_FILE.write_text(
        json.dumps({key: paths.get(key, "") for key in PATH_KEYS}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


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
    for base in (root / "World" / "Maps" / map_name, root):
        if not base.is_dir():
            continue
        try:
            for path in base.rglob("*"):
                if len(found) >= _FOUND_CAP:
                    return found
                if not path.is_file():
                    continue
                if _map_kind(path.stem.lower(), path.suffix.lower(), map_name.lower()):
                    found.append(path)
        except OSError:
            continue
        if found and base != root:
            return found
    return found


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


def _resolve_destination(destination: str, map_name: str) -> Path:
    destination = _clean(destination)
    if destination:
        dest = Path(destination)
    else:
        client_path = load_paths()["client_wotlk"]
        client = Path(client_path) if client_path else None
        if client is None:
            raise agents.ToolError(
                "Не указана папка клиента 3.3.5. Запроси путь у пользователя и сохрани через "
                "set_paths (client_wotlk), либо передай destination явно."
            )
        dest = client / "World" / "Maps" / map_name
    dest.mkdir(parents=True, exist_ok=True)
    return dest


@agents.tool(model_access="direct")
async def set_paths(
    client_wotlk: str = "", noggit_red: str = "", upconverter: str = "", upconverter_output: str = ""
) -> dict[str, object]:
    """Save the user's folder paths for map work (pass any subset; empty = keep the saved value).
    client_wotlk: 3.3.5 game client folder - destination for edited 3.3.5 maps (World/Maps).
    noggit_red: Noggit Red editor folder (its World/Maps holds maps being edited).
    upconverter: MapUpconverter folder (inputDir for 9.2.7 conversion).
    upconverter_output: folder where MapUpconverter writes converted maps.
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
    """Show all saved folder paths (client 3.3.5, Noggit Red, MapUpconverter, converter output)
    with exists flags. Call it before locate_map_files when paths may not be set yet."""
    return show_paths_sync(load_paths())


def show_paths_sync(paths: dict[str, str]) -> dict[str, object]:
    return {
        "client_wotlk": {"path": paths["client_wotlk"], "exists": bool(paths["client_wotlk"]) and Path(paths["client_wotlk"]).is_dir()},
        "noggit_red": {"path": paths["noggit_red"], "exists": bool(paths["noggit_red"]) and Path(paths["noggit_red"]).is_dir()},
        "upconverter": {"path": paths["upconverter"], "exists": bool(paths["upconverter"]) and Path(paths["upconverter"]).is_dir()},
        "upconverter_output": {"path": paths["upconverter_output"], "exists": bool(paths["upconverter_output"]) and Path(paths["upconverter_output"]).is_dir()},
    }


@agents.tool(model_access="direct")
async def locate_map_files(map_name: str) -> dict[str, object]:
    """Find all files of one map across the saved folders: <map>_X_Y.adt tiles (root) plus
    _tex/_obj/_lod parts, <map>.wdt and <map>.wdl. Searches client_wotlk, noggit_red, upconverter,
    upconverter_output (World/Maps/<map> first, then the whole folder). Use this instead of asking
    the user where map files are. map_name without extension, e.g. 'northrend'."""
    map_name = _clean(map_name)
    if not map_name:
        raise agents.ToolError("Укажи имя карты, например 'northrend'.")
    paths = load_paths()
    locations = []
    total_root = total_parts = 0
    for key in PATH_KEYS:
        value = paths[key]
        if not value:
            continue
        root = Path(value)
        summary = _summarize(root, map_name)
        summary["key"] = key
        counts = summary["counts"]
        total_root += counts["root"]
        total_parts += counts["tex"] + counts["obj"] + counts["lod"]
        locations.append(summary)
    if not locations:
        raise agents.ToolError(
            "Ни один путь ещё не сохранён. Запроси папки у пользователя и сохрани через set_paths."
        )
    note = (
        "Полный набор найден: root-тайлы + _tex/_obj + wdt/wdl - можно редактировать всё."
        if total_root and total_parts
        else (
            f"Найдено root-тайлов: {total_root}, частей _tex/_obj: {total_parts}. "
            + (
                "Частей _tex/_obj нет - текстуры и объекты этой карты недоступны; попроси пользователя "
                "добавить их из папки карты Noggit Red (World/Maps) или пересохранить карту в Noggit Red."
                if total_root
                else "Root-тайлы не найдены ни в одной папке - проверь пути через show_paths."
            )
        )
    )
    return {"map": map_name, "locations": locations, "note": note}


@agents.tool(model_access="direct")
async def copy_map_files(map_name: str, destination: str = "", kinds: str = "root,wdt,wdl") -> dict[str, object]:
    """Copy a map's files from the saved folders into a destination folder - normally into the
    3.3.5 client so the user does not move files by hand: default destination is
    <client_wotlk>/World/Maps/<map> (created as needed). kinds: comma list from
    root,tex,obj,lod,wdt,wdl (default root,wdt,wdl). Existing files at the destination are
    overwritten with the source copy. Returns copied file names and the destination path."""
    map_name = _clean(map_name)
    if not map_name:
        raise agents.ToolError("Укажи имя карты, например 'northrend'.")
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
        raise agents.ToolError(
            f"Файлы карты '{map_name}' по выбранным kinds не найдены. Сначала вызови locate_map_files."
        )
    dest = _resolve_destination(destination, map_name)
    skipped = 0
    for name, source in selected.items():
        target = dest / name
        if source.exists() and target.exists() and source.samefile(target):
            skipped += 1
            continue
        shutil.copy2(source, target)
    return {
        "destination": str(dest),
        "copied": sorted(selected),
        "copied_count": len(selected) - skipped,
        "already_in_place": skipped,
    }
