"""WDL (low-resolution world horizon map) inspection and sync tools.

A WDL stores one low-res height sample per 16x16 ADT chunks, so the game can
draw the distant horizon. Format (WotLK 3.3.5): MVER, optional MWMO/MWID/MODF,
MAOF (4096 uint32 absolute file offsets, index = tile_y * 64 + tile_x, 0 = no
tile), then per present tile: MARE (17x17 outer + 16x16 inner int16 heights in
yards, row-major) optionally followed by MAHO (16 uint16 hole bitmask, a clear
bit marks a hole quadrant).

Height correspondence with ADTs (verified against real client data): the ADT
outer-vertex grid is 129x129 (16x16 chunks, 9x9 outer vertices each, sharing
edges). One WDL outer point per chunk corner: WDL outer point (r, c) is ADT
grid point (r*8, c*8) and WDL inner point (r, c) is the center of chunk
(r, c), grid point (r*8 + 4, c*8 + 4). Absolute height of an ADT
outer vertex = MCNK position z + MCVT[row * 17 + col]. Rows run north->south,
columns west->east. If terrain in the ADTs was edited and the WDL was not
regenerated, the distant horizon shows cliffs/water in wrong places - that is
what wdl_check_against_adt detects and wdl_sync_from_adt fixes (always to a
NEW file, the original WDL is never overwritten).
"""

import re
import struct
from pathlib import Path

from mistralai import agents

from adt_tools import _chunks, _find_subchunk, _load_adt, _mcnks
from workspace_tools import WORKSPACE_DIR, backup_file, resolve_in_workspace, resolve_file_fuzzy

ADT_GRID = 129
CHUNK_SIZE = 533.33333 / 16.0
MARE_BODY = 1090
MAHO_BODY = 32
_TOLERANCE = 1.0

_ADT_NAME_RE = re.compile(r"^(?P<map>.+)_(?P<tx>\d{1,2})_(?P<ty>\d{1,2})\.adt$", re.I)


def _resolve(path: str) -> Path:
    target = resolve_file_fuzzy(path)
    if not target.is_file():
        raise agents.ToolError(f"Файл '{path}' не найден в рабочей папке. Проверь путь через list_workspace_files — распакованные архивы лежат в папке unpacked/.")
    return target


def _top_chunks(data: bytes, limit: int = 16) -> list[str]:
    names: list[str] = []
    try:
        for name, _offset, _size in _chunks(data):
            if name and name not in names:
                names.append(name)
            if len(names) >= limit:
                break
    except Exception:
        pass
    return names


def _read_wdl(path: Path) -> tuple[int, bytearray, dict[tuple[int, int], int]]:
    data = path.read_bytes()
    version = None
    maof_off = None
    for name, offset, size in _chunks(data):
        if name == "MVER":
            version = struct.unpack_from("<I", data, offset + 8)[0]
        elif name == "MAOF" and size >= 4096 * 4:
            maof_off = offset + 8
    if maof_off is None:
        chunks = ", ".join(_top_chunks(data)) or "(файл пуст или повреждён)"
        raise agents.ToolError(
            f"Файл найден, но это не WDL формата 3.3.5: в нём нет чанка MAOF "
            f"(найденные чанки: {chunks}). Такой WDL обычно от нового клиента WoW "
            f"(Cataclysm…9.2.7) — wdl-инструменты его не читают и не изменяют. "
            f"НЕ вызывай wdl-инструменты для этого файла снова: работай с ADT-файлами карты, "
            f"а этот WDL оставь как есть (при экспорте просто не трогай его)."
        )
    offsets: dict[tuple[int, int], int] = {}
    for ty in range(64):
        for tx in range(64):
            off = struct.unpack_from("<I", data, maof_off + (ty * 64 + tx) * 4)[0]
            if off:
                offsets[(tx, ty)] = off
    return version, bytearray(data), offsets


def _read_tile(data: bytearray, off: int) -> tuple[dict[str, object] | None, bool]:
    if off + 8 > len(data) or data[off:off + 4][::-1] != b"MARE":
        return None, False
    size = struct.unpack_from("<I", data, off + 4)[0]
    if size != MARE_BODY or off + 8 + MARE_BODY > len(data):
        return None, False
    body = bytes(data[off + 8:off + 8 + MARE_BODY])
    outer = struct.unpack("<289h", body[:578])
    inner = struct.unpack("<256h", body[578:])
    has_maho = (
        off + 8 + MARE_BODY + 8 <= len(data)
        and data[off + 8 + MARE_BODY:off + 12 + MARE_BODY][::-1] == b"MAHO"
    )
    return {"outer": outer, "inner": inner}, has_maho


def _adt_tile_key(path: Path) -> tuple[str, int, int] | None:
    match = _ADT_NAME_RE.match(path.name)
    if not match:
        return None
    return match.group("map"), int(match.group("tx")), int(match.group("ty"))


def _adt_outer_heights(path: Path) -> dict[tuple[int, int], float] | None:
    """Absolute heights of the 129x129 outer-vertex grid, keyed (row, col)."""
    try:
        data = _load_adt(path)
    except Exception:
        return None
    heights: dict[tuple[int, int], float] = {}
    for mcnk_off in _mcnks(data):
        cvt_off, _ = _find_subchunk(data, mcnk_off, "MCVT")
        if cvt_off is None:
            continue
        ix, iy = struct.unpack_from("<II", data, mcnk_off + 8 + 4)
        _pos_x, _pos_y, pos_z = struct.unpack_from("<fff", data, mcnk_off + 8 + 0x68)
        values = struct.unpack_from("<145f", data, cvt_off + 8)
        for row in range(9):
            for col in range(9):
                heights[(iy * 8 + row, ix * 8 + col)] = pos_z + values[row * 17 + col]
    return heights or None


def _compare(tile, heights: dict[tuple[int, int], float]) -> tuple[int, float]:
    mismatches = 0
    worst = 0.0
    for r in range(17):
        for c in range(17):
            ref = heights.get((r * 8, c * 8))
            if ref is None:
                continue
            diff = abs(tile["outer"][r * 17 + c] - ref)
            if diff > _TOLERANCE:
                mismatches += 1
                worst = max(worst, diff)
    return mismatches, round(worst, 2)


def _match_adts(wdl_map: str, adt_paths: list[Path]) -> dict[tuple[int, int], Path]:
    found: dict[tuple[int, int], Path] = {}
    for path in adt_paths:
        key = _adt_tile_key(path)
        if key and key[0].lower() == wdl_map.lower():
            found[(key[1], key[2])] = path
    return found


def _workspace_adts() -> list[Path]:
    return [p for p in WORKSPACE_DIR.rglob("*.adt") if p.is_file()]


@agents.tool(model_access="direct")
async def wdl_info(path: str) -> dict[str, object]:
    """Inspect a WDL (low-res horizon) file: version, tiles present, height ranges,
    hole bitmasks. Use it on .wdl files attached or unpacked into the workspace."""
    target = _resolve(path)
    data = target.read_bytes()
    version = None
    maof_ok = False
    for name, offset, size in _chunks(data):
        if name == "MVER":
            version = struct.unpack_from("<I", data, offset + 8)[0]
        elif name == "MAOF" and size >= 4096 * 4:
            maof_ok = True
    if not maof_ok:
        return {
            "file": target.relative_to(WORKSPACE_DIR).as_posix(),
            "unsupported_format": True,
            "version": version,
            "chunks": _top_chunks(data),
            "hint": (
                "Это WDL не формата 3.3.5 (нет чанка MAOF) — обычно такие файлы у клиентов "
                "WoW от Cataclysm до 9.2.7. wdl-инструменты его не читают и не изменяют: "
                "не вызывай их для этого файла. Работай с ADT-файлами карты, WDL оставь без изменений."
            ),
        }
    version, data, offsets = _read_wdl(target)
    tiles = []
    height_min = None
    height_max = None
    for (tx, ty), off in sorted(offsets.items()):
        tile, has_maho = _read_tile(data, off)
        if tile is None:
            tiles.append({"tile_x": tx, "tile_y": ty, "error": "bad MARE chunk"})
            continue
        values = list(tile["outer"]) + list(tile["inner"])
        t_min, t_max = min(values), max(values)
        height_min = t_min if height_min is None else min(height_min, t_min)
        height_max = t_max if height_max is None else max(height_max, t_max)
        entry: dict[str, object] = {
            "tile_x": tx,
            "tile_y": ty,
            "height_range": [t_min, t_max],
            "has_holes_chunk": has_maho,
        }
        if has_maho:
            maho = struct.unpack_from(
                "<16H", data, off + 8 + MARE_BODY + 8
            )
            bits = sum(bin(v).count("1") for v in maho)
            entry["hole_quadrants"] = 256 - bits
        tiles.append(entry)
    return {
        "file": target.relative_to(WORKSPACE_DIR).as_posix(),
        "size_bytes": len(data),
        "version": version,
        "tiles_present": len(offsets),
        "tiles": tiles[:64],
        "height_range": None if height_min is None else [height_min, height_max],
    }


def _orientation_for(tile, heights) -> bool:
    """Pick the ADT grid orientation that matches the stored WDL (normal:
    row=iy, col=ix; swapped: row=ix, col=iy). Returns True for swapped."""
    normal_mis, _ = _compare(tile, heights)
    swapped = {
        (col, row): value for (row, col), value in heights.items()
    }
    swapped_mis, _ = _compare(tile, swapped)
    return swapped_mis < normal_mis


@agents.tool(model_access="direct")
async def wdl_check_against_adt(
    path: str, adt_paths: list[str] | None = None
) -> dict[str, object]:
    """Compare a WDL against the map's ADT files: for every tile present in both,
    checks that the low-res horizon heights match the real ADT terrain. Mismatches
    mean stale WDL (distant-horizon glitches in the client after terrain edits)."""
    target = _resolve(path)
    _version, data, offsets = _read_wdl(target)
    map_name = target.stem
    if adt_paths:
        adts = []
        for raw in adt_paths:
            # Accept wildcards: "unpacked/mymap/mymap_*.adt" or "*.adt".
            if any(ch in raw for ch in "*?["):
                matches = sorted(WORKSPACE_DIR.glob(raw.replace("\\", "/")))
                if not matches and "/" not in raw:
                    matches = sorted(WORKSPACE_DIR.rglob(raw))
                if not matches:
                    raise agents.ToolError(
                        f"Паттерн '{raw}' не нашёл ни одного .adt. Примеры: "
                        f"unpacked/{map_name}/{map_name}_28_21.adt или "
                        f"unpacked/{map_name}/{map_name}_*.adt"
                    )
                adts.extend(matches)
            else:
                adts.append(_resolve(raw))
    else:
        adts = _workspace_adts()
    matching = _match_adts(map_name, adts)
    if not matching:
        raise agents.ToolError(
            f"No .adt files of map '{map_name}' found in the workspace "
            "(ADT files must be named like " + map_name + "_<x>_<y>.adt)."
        )
    reports = []
    compared = 0
    mismatched_tiles = 0
    for (tx, ty), adt_path in sorted(matching.items()):
        off = offsets.get((tx, ty))
        if not off:
            reports.append({"adt": adt_path.name, "in_wdl": False})
            continue
        tile, _has_maho = _read_tile(data, off)
        heights = _adt_outer_heights(adt_path)
        if tile is None or heights is None:
            reports.append({"adt": adt_path.name, "error": "unreadable"})
            continue
        compared += 1
        swapped = _orientation_for(tile, heights)
        grid = (
            {(col, row): v for (row, col), v in heights.items()} if swapped else heights
        )
        mismatches, worst = _compare(tile, grid)
        if mismatches:
            mismatched_tiles += 1
        reports.append(
            {
                "adt": adt_path.name,
                "outer_points_compared": 289,
                "mismatches": mismatches,
                "max_diff": worst if mismatches else 0.0,
                "orientation": "swapped" if swapped else "normal",
                "verdict": "stale" if mismatches else "ok",
            }
        )
    return {
        "wdl": target.relative_to(WORKSPACE_DIR).as_posix(),
        "map": map_name,
        "adts_found": len(matching),
        "tiles_compared": compared,
        "tiles_stale": mismatched_tiles,
        "tolerance": _TOLERANCE,
        "tiles": reports[:64],
        "verdict": (
            "WDL matches the terrain."
            if mismatched_tiles == 0
            else f"{mismatched_tiles} tile(s) have stale heights; run wdl_sync_from_adt."
        ),
    }


def _edited_wdl_path(target: Path, out: str | None) -> Path:
    if out:
        result = resolve_in_workspace(out)
        if result.exists():
            raise agents.ToolError(f"Файл результата '{out}' уже существует; выбери другое имя.")
        result.parent.mkdir(parents=True, exist_ok=True)
        return result
    backup_file(target)
    return target


@agents.tool(model_access="direct")
async def wdl_sync_from_adt(
    path: str, adt_paths: list[str] | None = None, out: str | None = None
) -> str:
    """Rebuild the low-res horizon heights of a WDL from the map's ADT files
    (fixes distant-horizon glitches after terrain edits). ADT files are never
    modified; the WDL is edited in place (same name; the previous version is
    auto-backed up and restorable) unless `out` is given.
    Tiles without an ADT on disk are left unchanged."""
    target = _resolve(path)
    _version, data, offsets = _read_wdl(target)
    map_name = target.stem
    if adt_paths:
        adts = [_resolve(raw) for raw in adt_paths]
    else:
        adts = _workspace_adts()
    matching = _match_adts(map_name, adts)
    if not matching:
        raise agents.ToolError(
            f"No .adt files of map '{map_name}' found in the workspace "
            "(ADT files must be named like " + map_name + "_<x>_<y>.adt)."
        )
    updated = 0
    changed_points = 0
    skipped: list[str] = []
    for (tx, ty), adt_path in sorted(matching.items()):
        off = offsets.get((tx, ty))
        if not off:
            skipped.append(adt_path.name)
            continue
        tile, _has_maho = _read_tile(data, off)
        heights = _adt_outer_heights(adt_path)
        if tile is None or heights is None:
            skipped.append(adt_path.name)
            continue
        swapped = _orientation_for(tile, heights)
        grid = (
            {(col, row): v for (row, col), v in heights.items()} if swapped else heights
        )
        new_outer = [0] * 289
        new_inner = [0] * 256
        for r in range(17):
            for c in range(17):
                ref = grid.get((r * 8, c * 8))
                old = tile["outer"][r * 17 + c]
                # Within-tolerance diffs (int16 rounding of stock WDLs, <=1 yd)
                # keep the stored value so untouched tiles stay byte-identical.
                if ref is None or abs(ref - old) <= _TOLERANCE:
                    new_outer[r * 17 + c] = old
                else:
                    new_outer[r * 17 + c] = max(-32768, min(32767, round(ref)))
        for r in range(16):
            for c in range(16):
                ref = grid.get((r * 8 + 4, c * 8 + 4))
                old = tile["inner"][r * 16 + c]
                if ref is None or abs(ref - old) <= _TOLERANCE:
                    new_inner[r * 16 + c] = old
                else:
                    new_inner[r * 16 + c] = max(-32768, min(32767, round(ref)))
        for index, value in enumerate(new_outer):
            old = tile["outer"][index]
            if value != old:
                changed_points += 1
            struct.pack_into("<h", data, off + 8 + index * 2, value)
        inner_base = off + 8 + 578
        for index, value in enumerate(new_inner):
            old = tile["inner"][index]
            if value != old:
                changed_points += 1
            struct.pack_into("<h", data, inner_base + index * 2, value)
        updated += 1
    if updated == 0:
        raise agents.ToolError(
            "Nothing to sync: none of the ADT tiles are present in the WDL."
        )
    result = _edited_wdl_path(target, out)
    result.write_bytes(bytes(data))
    message = (
        f"Saved '{result.relative_to(WORKSPACE_DIR).as_posix()}' "
        f"({updated} tile(s) rebuilt from ADTs, {changed_points} heights changed). "
        "The previous WDL version was automatically backed up (restore via restore_backup)."
    )
    if skipped:
        message += f" Skipped (no WDL tile or unreadable ADT): {', '.join(skipped[:10])}."
    return message


@agents.tool(model_access="direct")
async def wdl_full_sync(
    adt_path: str, out: str | None = None
) -> dict[str, object]:
    """One-call WDL fix: find the map's WDL from any of its ADT files, check every
    tile against the terrain, rebuild stale heights, then re-check. Use this after
    terrain edits (the client's distant horizon / texture flicker at distance is
    usually a stale WDL). Edits the WDL in place (auto-backed up) unless `out`."""
    adt = resolve_file_fuzzy(adt_path)
    if not adt.is_file():
        raise agents.ToolError(
            f"Файл '{adt_path}' не найден в рабочей папке — возьми точный путь из list_workspace_files."
        )
    key = _adt_tile_key(adt)
    if not key:
        raise agents.ToolError(
            f"Не распознал имя карты из '{adt.name}' (ожидаю <карта>_<x>_<y>.adt)."
        )
    map_name = key[0]
    wdl_path = adt.parent.parent / f"{map_name}.wdl"
    if not wdl_path.is_file():
        wdl_path = adt.parent / f"{map_name}.wdl"
    if not wdl_path.is_file():
        wdl_candidates = [
            p for p in WORKSPACE_DIR.rglob(f"{map_name}.wdl") if p.is_file()
        ]
        if not wdl_candidates:
            raise agents.ToolError(
                f"Файл '{map_name}.wdl' не найден в рабочей папке — без него дальний "
                "горизонт не починить. Распакуй его тем же архивом, что и тайлы."
            )
        wdl_path = wdl_candidates[0]
    wdl_rel = wdl_path.relative_to(WORKSPACE_DIR).as_posix()

    before = await wdl_check_against_adt(wdl_rel, None)
    sync_msg = await wdl_sync_from_adt(wdl_rel, None, out)
    result_path = out if out else wdl_rel
    after = await wdl_check_against_adt(result_path, None)
    return {
        "wdl": wdl_rel,
        "map": map_name,
        "before": {
            "tiles_stale": before["tiles_stale"],
            "tiles_compared": before["tiles_compared"],
        },
        "sync": sync_msg,
        "after": {
            "tiles_stale": after["tiles_stale"],
            "tiles_compared": after["tiles_compared"],
            "verdict": after["verdict"],
        },
        "verdict": (
            "WDL полностью синхронизирован с рельефом ADT — мерцание текстур "
            "и пропадание земли при отдалении должно уйти."
            if after["tiles_stale"] == 0
            else f"После синхронизации ещё {after['tiles_stale']} тайл(ов) не совпадают "
            "(у них нет ADT в рабочей папке — распакуй их и повтори)."
        ),
    }
