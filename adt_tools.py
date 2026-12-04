"""Binary ADT (WotLK 3.3.5 unsplit) inspection and editing tools.

All edits only modify float/int fields in place (chunk sizes never change), so every
offset in the file stays valid. Output is always written to a new file - the original
is never overwritten. Two ADT layouts are supported: WotLK 3.3.5 unsplit (MCIN + 256
MCNK) and modern split ROOT files as saved natively by Noggit Red (256 top-level MCNK
chunks with real size fields, no MCIN - terrain and water flags live in the root).
_tex/_obj/_lod part files hold textures/placements and are rejected with a clear error.
"""

import json
import math
import os
import random
import re
import struct
from pathlib import Path

from mistralai import agents

from workspace_tools import (
    WORKSPACE_DIR,
    _active_tool_name,
    backup_file,
    match_pattern,
    note_map_change,
    resolve_file_fuzzy,
    resolve_in_workspace,
)
import workspace_tools

TILE_SIZE = 533.33333
_MCVT_UNIT = TILE_SIZE / 16 / 8


def _chunks(data: bytes):
    offset = 0
    while offset + 8 <= len(data):
        magic = data[offset:offset + 4][::-1]
        try:
            name = magic.decode("ascii")
        except UnicodeDecodeError:
            return
        size = struct.unpack_from("<I", data, offset + 4)[0]
        if offset + 8 + size > len(data):
            return
        yield name, offset, size
        offset += 8 + size


def _split_part_suffix(path: Path) -> str | None:
    stem = path.stem.lower()
    for suffix in ("_tex", "_obj", "_lod"):
        if stem.endswith(suffix):
            return suffix
    return None


_ADT_CACHE: dict[Path, tuple[int, int, bytes]] = {}
_ADT_CACHE_LIMIT = 48


def _cache_stamp(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size)


def store_adt_bytes(path: Path, data: bytes | bytearray) -> None:
    """Write ADT bytes atomically (tmp + os.replace) and drop the stale cache entry."""
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(bytes(data))
    try:
        os.replace(tmp, path)
    except OSError:
        tmp.unlink(missing_ok=True)
        raise
    _ADT_CACHE.pop(path, None)
    try:
        note_map_change(
            _active_tool_name.get(),
            path.relative_to(WORKSPACE_DIR).as_posix(),
        )
    except Exception:
        pass


def _load_adt(path: Path) -> bytes:
    part = _split_part_suffix(path)
    if part:
        raise agents.ToolError(
            f"'{path.name}' — это файл текстур или объектов конверченной карты (9.2.7), рельефа и воды "
            "в нём нет. Правь root-файл этого тайла — файл с тем же именем, но без суффикса."
        )
    stamp = _cache_stamp(path)
    if stamp is not None:
        cached = _ADT_CACHE.get(path)
        if cached is not None and (cached[0], cached[1]) == stamp:
            return cached[2]
    data = path.read_bytes()
    names = [name for name, _, _ in _chunks(data)]
    if "MVER" not in names:
        raise agents.ToolError(
            f"'{path.name}' — это не файл ADT (нет чанка MVER)."
        )
    if "MCIN" not in names and "MCNK" not in names:
        raise agents.ToolError(
            f"'{path.name}' — файл конверченной карты (9.2.7) без данных рельефа: это root-файл без "
            "террейна либо повреждённый файл."
        )
    for name, offset, size in _chunks(data):
        if name == "MCIN" and size != 256 * 16:
            raise agents.ToolError(
                f"'{path.name}' — файл повреждён или усечён: чанк MCIN содержит {size // 16} "
                f"энтри вместо 256."
            )
    mcnk_count = sum(1 for _ in _mcnks(data))
    if mcnk_count != 256:
        raise agents.ToolError(
            f"'{path.name}' — файл усечён или повреждён: найдено {mcnk_count} MCNK-чанков вместо 256."
        )
    if stamp is not None:
        _ADT_CACHE[path] = (stamp[0], stamp[1], data)
        if len(_ADT_CACHE) > _ADT_CACHE_LIMIT:
            _ADT_CACHE.pop(next(iter(_ADT_CACHE)))
    return data


def _mcnks(data: bytes):
    """Yield absolute MCNK offsets. 3.3.5 unsplit: via MCIN (MCNK's own size field is
    often 0 there). Modern split root (Noggit Red native): no MCIN - scan top-level
    MCNK chunks, which carry real size fields there."""
    for name, offset, size in _chunks(data):
        if name == "MCIN":
            for i in range(size // 16):
                entry_offset = struct.unpack_from("<I", data, offset + 8 + i * 16)[0]
                if entry_offset and entry_offset + 8 <= len(data):
                    yield entry_offset
            return
    found = False
    for name, offset, size in _chunks(data):
        if name == "MCNK":
            if size < 0x80:
                raise agents.ToolError(
                    "Повреждённый MCNK-чанк: размер меньше 0x80-байтового заголовка."
                )
            found = True
            yield offset
    if not found:
        raise agents.ToolError("В ADT нет ни MCIN, ни MCNK — данные рельефа отсутствуют.")


_MCNK_SUBCHUNKS = {"MCVT", "MCNR", "MCLY", "MCRF", "MCAL", "MCSH", "MCSE", "MCLQ", "MTFX", "MCCV", "MCLV"}


def _subchunks(data: bytes, mcnk_off: int):
    header_start = mcnk_off + 8
    offset = header_start + 0x80
    while offset + 8 <= len(data):
        magic = data[offset:offset + 4][::-1]
        try:
            name = magic.decode("ascii")
        except UnicodeDecodeError:
            return
        if name not in _MCNK_SUBCHUNKS:
            return
        size = struct.unpack_from("<I", data, offset + 4)[0]
        if offset + 8 + size > len(data):
            return
        yield name, offset, size
        end = offset + 8 + size
        offset = end
        if name == "MCNR" and size == 435 and end + 13 + 8 <= len(data):
            nxt = data[end + 13:end + 17][::-1]
            try:
                nxt_name = nxt.decode("ascii")
            except UnicodeDecodeError:
                nxt_name = ""
            if nxt_name in _MCNK_SUBCHUNKS:
                offset = end + 13


def _find_subchunk(data: bytes, mcnk_off: int, wanted: str):
    for name, offset, size in _subchunks(data, mcnk_off):
        if name == wanted:
            return offset, size
    return None, 0


def _mcvt_heights(data: bytes, mcnk_off: int) -> list[float] | None:
    cvt_off, cvt_size = _find_subchunk(data, mcnk_off, "MCVT")
    if cvt_off is None or cvt_size < 145 * 4:
        return None
    if cvt_off + 8 + 145 * 4 > len(data):
        return None
    try:
        heights = struct.unpack_from("<145f", data, cvt_off + 8)
    except struct.error:
        return None
    if not all(math.isfinite(h) for h in heights):
        return None
    return list(heights)


def _normal_component(v_prev: float | None, v_mid: float, v_next: float | None) -> float:
    if v_prev is not None and v_next is not None:
        return (v_next - v_prev) / 2.0
    if v_next is not None:
        return v_next - v_mid
    if v_prev is not None:
        return v_mid - v_prev
    return 0.0


def _normals_from_heights(heights: list[float]) -> bytes:
    """Compute 145 MCNR normals (XYZ int8, 127 = 1.0) from 145 MCVT heights.
    Layout mirrors _MCVT_OFFSETS: for k in 0..8 nine inner vertices (k*17+j, j=0..8;
    row 8 -> 136+j), then for k<8 eight outer vertices (k*17+9+j)."""

    def inner(k: int, j: int) -> float:
        return heights[k * 17 + j] if k < 8 else heights[136 + j]

    def inner_ok(k: int, j: int) -> bool:
        return 0 <= k <= 8 and 0 <= j <= 8

    def outer(k: int, j: int) -> float:
        return heights[k * 17 + 9 + j]

    def outer_ok(k: int, j: int) -> bool:
        return 0 <= k <= 7 and 0 <= j <= 7

    out = bytearray()
    for i in range(145):
        row, col = divmod(i, 17)
        if col < 9:
            get, ok, kj, ki = inner, inner_ok, col, row
        else:
            get, ok, kj, ki = outer, outer_ok, col - 9, row
        gj = _normal_component(
            get(ki, kj - 1) if ok(ki, kj - 1) else None,
            get(ki, kj),
            get(ki, kj + 1) if ok(ki, kj + 1) else None,
        )
        gk = _normal_component(
            get(ki - 1, kj) if ok(ki - 1, kj) else None,
            get(ki, kj),
            get(ki + 1, kj) if ok(ki + 1, kj) else None,
        )
        nx, ny, nz = gj, gk, _MCVT_UNIT
        length = math.sqrt(nx * nx + ny * ny + nz * nz)
        if length <= 0:
            nx, ny, nz = 0.0, 0.0, 1.0
            length = 1.0
        packed = bytearray()
        for comp in (nx / length, ny / length, nz / length):
            value = int(round(comp * 127))
            value = max(-127, min(127, value))
            packed += struct.pack("<b", value)
        out += packed
    return bytes(out)


def _recalc_mcnr(data: bytearray) -> int:
    """Recompute MCNR normals from MCVT heights for every chunk that has both.
    Returns the number of chunks updated."""
    updated = 0
    for mcnk_off in _mcnks(bytes(data)):
        heights = _mcvt_heights(data, mcnk_off)
        if heights is None:
            continue
        cnr_off, cnr_size = _find_subchunk(data, mcnk_off, "MCNR")
        if cnr_off is None or cnr_size < 435:
            continue
        if cnr_off + 8 + 435 > len(data):
            continue
        data[cnr_off + 8:cnr_off + 8 + 435] = _normals_from_heights(heights)
        updated += 1
    return updated


def _resolve(path: str) -> Path:
    target = resolve_file_fuzzy(path)
    if not target.is_file():
        sample = sorted(
            p.relative_to(WORKSPACE_DIR).as_posix()
            for p in WORKSPACE_DIR.rglob("*.adt")
            if p.is_file()
        )[:8]
        hint = f" Примеры существующих .adt: {', '.join(sample)}." if sample else ""
        raise agents.ToolError(
            f"Файл '{path}' не найден в рабочей папке. Возьми точный путь из list_workspace_files или adt_detect_format "
            f"(в большой рабочей папке вызывай list_workspace_files с folder=\"<папка>\", например folder=\"unpacked/northrend\"; "
            f"тайлы называются <карта>_<x>_<y>.adt, например *_17_34.adt).{hint}"
        )
    return target


def _edited_path(target: Path, out: str | None) -> Path:
    if out:
        result = resolve_in_workspace(out)
        if result.exists():
            raise agents.ToolError(f"Output file '{out}' already exists; pick another name.")
        result.parent.mkdir(parents=True, exist_ok=True)
        return result
    backup_file(target)
    return target


@agents.tool(model_access="direct")
async def adt_info(path: str) -> dict[str, object]:
    """Report the structure of an ADT map tile (3.3.5 unsplit or split root): terrain height
    range, textures and M2/WMO placements when present. Use it before any edit and to inspect attached maps."""
    target = _resolve(path)
    data = _load_adt(target)

    textures: list[str] = []
    m2_objects: list[dict[str, object]] = []
    wmo_objects: list[dict[str, object]] = []
    height_min = None
    height_max = None
    mcnk_count = 0
    no_height_chunks = 0

    for name, offset, size in _chunks(data):
        payload = data[offset + 8:offset + 8 + size]
        if name == "MTEX":
            textures = [s.decode("utf-8", "replace") for s in payload.split(b"\x00") if s]
        elif name == "MDDF" and len(payload) % 36 == 0:
            for i in range(len(payload) // 36):
                entry = payload[i * 36:(i + 1) * 36]
                name_id, unique_id = struct.unpack_from("<II", entry, 0)
                pos = struct.unpack_from("<fff", entry, 8)
                rot = struct.unpack_from("<fff", entry, 20)
                scale, flags = struct.unpack_from("<HH", entry, 32)
                m2_objects.append({
                    "index": i, "name_id": name_id, "unique_id": unique_id,
                    "position": [round(v, 2) for v in pos],
                    "rotation": [round(v, 4) for v in rot],
                    "scale": scale / 1024.0, "flags": flags,
                })
        elif name == "MODF" and len(payload) % 64 == 0:
            for i in range(len(payload) // 64):
                entry = payload[i * 64:(i + 1) * 64]
                name_id, unique_id = struct.unpack_from("<II", entry, 0)
                pos = struct.unpack_from("<fff", entry, 8)
                rot = struct.unpack_from("<fff", entry, 20)
                wmo_objects.append({
                    "index": i, "name_id": name_id, "unique_id": unique_id,
                    "position": [round(v, 2) for v in pos],
                    "rotation": [round(v, 4) for v in rot],
                })
        elif name == "MCNK":
            pass

    for mcnk_off in _mcnks(data):
        mcnk_count += 1
        for sub_name, sub_off, _sub_size in _subchunks(data, mcnk_off):
            if sub_name == "MCVT":
                heights = struct.unpack_from("<145f", data, sub_off + 8)
                chunk_min = min(heights)
                chunk_max = max(heights)
                if height_min is None or chunk_min < height_min:
                    height_min = chunk_min
                if height_max is None or chunk_max > height_max:
                    height_max = chunk_max
                break
        else:
            no_height_chunks += 1

    has_mcin = any(name == "MCIN" for name, _, _ in _chunks(data))
    return {
        "file": target.relative_to(WORKSPACE_DIR).as_posix(),
        "size_bytes": len(data),
        "format": (
            "неконверченная карта (WotLK 3.3.5)" if has_mcin
            else "конверченная карта (9.2.7), формат Noggit Red - рельеф редактируется"
        ),
        "chunks_mcnk": mcnk_count,
        "chunks_without_height_data": no_height_chunks,
        "textures": textures,
        "m2_doodad_placements": m2_objects[:200],
        "wmo_placements": wmo_objects[:200],
        "m2_placements_total": len(m2_objects),
        "wmo_placements_total": len(wmo_objects),
        "terrain_height_range": (
            None if height_min is None else [round(height_min, 2), round(height_max, 2)]
        ),
    }


def _adt_check_report(target: Path) -> dict[str, object]:
    data = _load_adt(target)
    has_mcin = any(name == "MCIN" for name, _, _ in _chunks(data))

    warnings: list[str] = []
    semantic: list[str] = []
    mcnk_count = 0
    water_chunks_mclq = 0
    height_abs_min: float | None = None
    height_abs_max: float | None = None
    step_max = 0.0
    step_chunk: tuple[int, int] | None = None
    sound_notes: list[str] = []

    tile_match = None
    stem = target.stem
    parts = stem.rsplit("_", 2)
    if len(parts) == 3 and parts[1].lstrip("-").isdigit() and parts[2].lstrip("-").isdigit():
        tile_match = (int(parts[1]), int(parts[2]))

    mcnk_offsets = list(_mcnks(data))
    for mcnk_off in mcnk_offsets:
        mcnk_count += 1
        flags, index_x, index_y, n_layers = struct.unpack_from("<IIII", data, mcnk_off + 8)
        pos_x, pos_y, pos_z = struct.unpack_from("<fff", data, mcnk_off + 8 + 0x68)
        cvt_off, cvt_size = _find_subchunk(data, mcnk_off, "MCVT")
        if cvt_off is None:
            warnings.append(f"chunk [{index_x},{index_y}]: no MCVT height data")
        elif cvt_size >= 145 * 4:
            try:
                heights = struct.unpack_from("<145f", data, cvt_off + 8)
            except struct.error:
                heights = None
            if heights is not None:
                lo, hi = min(heights), max(heights)
                if height_abs_min is None:
                    height_abs_min, height_abs_max = pos_z + lo, pos_z + hi
                else:
                    height_abs_min = min(height_abs_min, pos_z + lo)
                    height_abs_max = max(height_abs_max, pos_z + hi)
                for i, j in _MCVT_NEIGHBOR_PAIRS:
                    step = abs(heights[i] - heights[j])
                    if step > step_max:
                        step_max = step
                        step_chunk = (index_x, index_y)
                se_off, se_size = _find_subchunk(data, mcnk_off, "MCSE")
                if se_off is not None and se_size >= 52:
                    for si in range(se_size // 52):
                        se_base = se_off + 8 + si * 52
                        try:
                            emitter_z = struct.unpack_from("<f", data, se_base + 16)[0]
                        except struct.error:
                            break
                        if not math.isfinite(emitter_z):
                            continue
                        ground_z = pos_z + hi
                        if emitter_z - ground_z > 50:
                            sound_notes.append(
                                f"chunk [{index_x},{index_y}]: sound emitter #{si} floats "
                                f"{emitter_z - ground_z:.0f} yards above the terrain "
                                "(inaudible / misplaced)"
                            )
                if flags & 0x4:
                    clq_off, clq_size = _find_subchunk(data, mcnk_off, "MCLQ")
                    if clq_off is not None and clq_size >= 16:
                        wmin, wmax = struct.unpack_from("<ff", data, clq_off + 8)
                        if wmax - (pos_z + hi) > _SEMANTIC_WATER_ABOVE:
                            semantic.append(
                                f"chunk [{index_x},{index_y}]: water level {wmax:.0f} is "
                                f"{wmax - (pos_z + hi):.0f} yards above the highest terrain "
                                "point - inverted or flooded water"
                            )
        if has_mcin and n_layers > 4:
            warnings.append(f"chunk [{index_x},{index_y}]: {n_layers} texture layers (3.3.5 supports max 4)")
        if flags & 0x4:
            water_chunks_mclq += 1
        if tile_match is not None:
            delta_x = pos_x - (32 - tile_match[1]) * TILE_SIZE
            if not (-TILE_SIZE - 0.5 < delta_x <= 0.5):
                warnings.append(
                    f"chunk [{index_x},{index_y}]: header position X={pos_x:.1f} does not match "
                    f"tile {tile_match[0]}_{tile_match[1]} coordinates (client crash risk)"
                )

    if mcnk_count != 256:
        warnings.append(f"expected 256 MCNK chunks, found {mcnk_count}")
    if height_abs_min is not None and (
        height_abs_min < _SEMANTIC_HEIGHT_MIN or height_abs_max > _SEMANTIC_HEIGHT_MAX
    ):
        semantic.insert(
            0,
            f"terrain heights [{height_abs_min:.0f}..{height_abs_max:.0f}] yards are outside the "
            "sane range [-2000..10000] - the client may show void or float the camera",
        )
    if step_max > _SEMANTIC_STEP_MAX and step_chunk is not None:
        semantic.append(
            f"near-vertical wall: {step_max:.0f} yards between adjacent vertices in chunk "
            f"[{step_chunk[0]},{step_chunk[1]}] (~86°+ slope) - usually an edit artifact"
        )
    if semantic:
        warnings.extend(semantic[:_SEMANTIC_WARN_CAP])
        if len(semantic) > _SEMANTIC_WARN_CAP:
            warnings.append(
                f"...and {len(semantic) - _SEMANTIC_WARN_CAP} more terrain-geometry "
                "warnings (water/height/slope)"
            )
    if sound_notes:
        warnings.extend(sound_notes[:2])
        if len(sound_notes) > 2:
            warnings.append(f"...and {len(sound_notes) - 2} more floating sound emitters")
    if water_chunks_mclq and "MH2O" in [n for n, _, _ in _chunks(data)]:
        warnings.append(
            "both MH2O and MCLQ water present; MCLQ flag mismatch can crash the client"
        )

    if tile_match is not None and height_abs_max is not None:
        # Lone-peak check: a raised tile that towers over ALL its neighbours is a
        # dome that stops at the tile borders - the landform continues into them.
        try:
            _map_name = target.stem.rsplit("_", 2)[0]
            _folder = target.parent
            _nb: list[tuple[str, float]] = []
            for _dx in (-1, 0, 1):
                for _dy in (-1, 0, 1):
                    if _dx == 0 and _dy == 0:
                        continue
                    _nb_path = _folder / f"{_map_name}_{tile_match[0] + _dx}_{tile_match[1] + _dy}.adt"
                    if not _nb_path.is_file():
                        continue
                    _nb.append((_nb_path.name, _tile_max_height(_load_adt(_nb_path))))
            if _nb:
                _nb_max = max(h for _, h in _nb)
                if height_abs_max - _nb_max > 80:
                    _ranked = ", ".join(n for n, _ in sorted(_nb, key=lambda x: -x[1])[:3])
                    warnings.append(
                        f"this tile's highest point ({round(height_abs_max)}) is "
                        f"{round(height_abs_max - _nb_max)} yd above every neighbouring tile - "
                        "the peak stands alone like a detached dome; a real mountain continues "
                        f"into the neighbouring tiles (highest: {_ranked}) - extend the same "
                        "shaping there, then redo seams and WDL"
                    )
        except Exception:
            pass

    top_chunks, walk_complete = _walk_chunks(data)
    if not walk_complete:
        warnings.append(
            "цепочка чанков обрывается до конца файла — данные усечены или повреждены"
        )
    _check_placement_refs(data, top_chunks, warnings)

    return {
        "file": target.relative_to(WORKSPACE_DIR).as_posix(),
        "chunks_mcnk": mcnk_count,
        "water_mclq_flagged_chunks": water_chunks_mclq,
        "warnings": warnings if warnings else ["no problems detected"],
    }


@agents.tool(model_access="direct")
async def adt_check(path: str) -> dict[str, object]:
    """Sanity-check an ADT (3.3.5 unsplit or split root) for common corruption that crashes
    the client: chunk count, missing height data, header position vs tile coordinates, layer
    counts, water type flags - plus terrain geometry sanity (heights in [-2000..10000] yards,
    near-vertical walls 86°+, water far above terrain). Run it on any ADT that crashes Noggit
    or the game, and after any terrain edit."""
    return _adt_check_report(_resolve(path))


_SEMANTIC_HEIGHT_MIN = -2000.0
_SEMANTIC_HEIGHT_MAX = 10000.0
_SEMANTIC_STEP_MAX = 60.0
_SEMANTIC_WATER_ABOVE = 100.0
_SEMANTIC_WARN_CAP = 4
_AUDIT_PROBLEM_CAP = 40


@agents.tool(model_access="direct")
async def adt_audit_batch(pattern: str = "*.adt") -> dict[str, object]:
    """Run the adt_check corruption audit on MANY ADT tiles at once (pattern: filename
    wildcard, "*.adt" for the whole map) and return ONE summary: files checked, clean,
    with problems, and the first warnings of the worst files. Use it for whole-map audits
    instead of looping adt_check per tile - one call, one result."""
    if not pattern.strip():
        pattern = "*.adt"
    pattern = pattern.strip().lower()
    found = sorted(
        p for p in WORKSPACE_DIR.rglob("*")
        if p.is_file() and p.suffix.lower() == ".adt" and match_pattern(p, pattern)
    )
    if not found:
        raise agents.ToolError(
            f"\u043f\u043e \u043c\u0430\u0441\u043a\u0435 '{pattern}' \u0444\u0430\u0439\u043b\u044b .adt \u043d\u0435 \u043d\u0430\u0439\u0434\u0435\u043d\u044b. "
            "\u0412\u044b\u0437\u043e\u0432\u0438 list_workspace_files \u0438\u043b\u0438 adt_detect_format \u0441 \u0442\u043e\u0447\u043d\u043e\u0439 \u043c\u0430\u0441\u043a\u043e\u0439."
        )
    clean = 0
    problems: list[dict[str, object]] = []
    errors = 0
    for target in found:
        rel = target.relative_to(WORKSPACE_DIR).as_posix()
        try:
            report = _adt_check_report(target)
        except agents.ToolError as exc:
            errors += 1
            problems.append({"file": rel, "error": str(exc)})
            continue
        warnings = report["warnings"]
        if warnings == ["no problems detected"]:
            clean += 1
            continue
        problems.append({
            "file": rel,
            "warnings_total": len(warnings),
            "warnings": list(warnings[:3]),
        })
    summary: dict[str, object] = {
        "files_found": len(found),
        "files_clean": clean,
        "files_with_problems": len(problems),
        "files_with_errors": errors,
        "problems": problems[:_AUDIT_PROBLEM_CAP],
    }
    if len(problems) > _AUDIT_PROBLEM_CAP:
        summary["note"] = (
            f"showing the first {_AUDIT_PROBLEM_CAP} problem files of {len(problems)}; "
            "fix these first, then re-run the audit"
        )
    if not problems:
        summary["note"] = "all checked tiles are clean"
    return summary


_KNOWN_ROOT_CHUNKS = {
    "MVER", "MHDR", "MCIN", "MCNK", "MTEX", "MMDX", "MMID", "MWMO", "MWID",
    "MDDF", "MODF", "MH2O", "MFBO", "MTFX", "MAMP",
}
_EDITABLE_SUBCHUNKS = {"MCVT", "MCNR", "MCLY", "MCRF", "MCAL", "MCSH", "MCSE", "MCLQ", "MTFX"}
_MDDF_ENTRY = 0x24
_MODF_ENTRY = 0x40


def _walk_chunks(data: bytes) -> tuple[list[tuple[str, int, int]], bool]:
    chunks: list[tuple[str, int, int]] = []
    offset = 0
    while offset < len(data):
        if offset + 8 > len(data):
            return chunks, False
        magic = data[offset:offset + 4][::-1]
        try:
            name = magic.decode("ascii")
        except UnicodeDecodeError:
            return chunks, False
        size = struct.unpack_from("<I", data, offset + 4)[0]
        if offset + 8 + size > len(data):
            return chunks, False
        chunks.append((name, offset, size))
        offset += 8 + size
    return chunks, True


def _strings_count(data: bytes, chunk_off: int, chunk_size: int) -> int:
    return sum(1 for part in data[chunk_off + 8:chunk_off + 8 + chunk_size].split(b"\x00") if part)


def _check_placement_refs(data: bytes, top_chunks: list[tuple[str, int, int]], warnings: list[str]) -> None:
    single: dict[str, tuple[int, int]] = {}
    for name, offset, size in top_chunks:
        single.setdefault(name, (offset, size))
    mmdx = single.get("MMDX")
    mddf = single.get("MDDF")
    if mmdx and mddf:
        count = _strings_count(data, *mmdx)
        for i in range(mddf[1] // _MDDF_ENTRY):
            name_id = struct.unpack_from("<I", data, mddf[0] + 8 + i * _MDDF_ENTRY)[0]
            if name_id >= count:
                warnings.append(
                    f"MDDF[{i}]: ссылка на модель {name_id} вне диапазона MMDX ({count} имён) — клиент вылетит"
                )
    mwmo = single.get("MWMO")
    modf = single.get("MODF")
    if mwmo and modf:
        count = _strings_count(data, *mwmo)
        for i in range(modf[1] // _MODF_ENTRY):
            name_id = struct.unpack_from("<I", data, modf[0] + 8 + i * _MODF_ENTRY)[0]
            if name_id >= count:
                warnings.append(
                    f"MODF[{i}]: ссылка на WMO {name_id} вне диапазона MWMO ({count} имён) — клиент вылетит"
                )


def _mcnk_changed_parts(old: bytes, old_off: int, new: bytes, new_off: int) -> set[str]:
    changed: set[str] = set()
    if old[old_off + 8:old_off + 8 + 0x80] != new[new_off + 8:new_off + 8 + 0x80]:
        changed.add("MCNK-header")
    old_subs = {name: (off, size) for name, off, size in _subchunks(old, old_off)}
    new_subs = {name: (off, size) for name, off, size in _subchunks(new, new_off)}
    for name in set(old_subs) | set(new_subs):
        if name not in old_subs or name not in new_subs:
            changed.add(name)
            continue
        o, osz = old_subs[name]
        n, nsz = new_subs[name]
        if osz != nsz or old[o:o + osz] != new[n:n + nsz]:
            changed.add(name)
    return changed


@agents.tool(model_access="direct")
async def adt_verify_edit(path: str) -> dict[str, object]:
    """Verify an edited ADT against the backup that was made right before the edit: which chunks
    changed, whether ONLY terrain/water data moved while every unknown chunk stayed byte-identical,
    and whether placement references (MDDF/MODF into MMDX/MWMO) are intact. Run it after in-place
    edits when adt_check alone is not enough. Fails for files that were never edited in the app
    (no pre-edit backup) - use adt_check for those."""
    target = _resolve(path)
    new = _load_adt(target)
    rel = target.relative_to(WORKSPACE_DIR)
    backup_dir = workspace_tools.BACKUPS_DIR / rel.parent
    candidates = sorted(
        backup_dir.glob(f"{rel.stem}.*{rel.suffix}.bak"),
        key=lambda p: p.stat().st_mtime,
    )
    if not candidates:
        raise agents.ToolError(
            f"Для '{rel.as_posix()}' нет бэкапа перед правкой — сравнивать не с чем. "
            "Так бывает с файлами, которые не редактировались в приложении; используй adt_check."
        )
    backup = candidates[-1]
    old = backup.read_bytes()

    old_top, old_ok = _walk_chunks(old)
    new_top, new_ok = _walk_chunks(new)
    warnings: list[str] = []
    notes: list[str] = []
    if not new_ok:
        warnings.append("цепочка чанков в отредактированном файле обрывается — структура повреждена")
    if not old_ok:
        warnings.append("цепочка чанков в бэкапе обрывается — сравнение неполное")

    changed_top: dict[str, int] = {}
    changed_subs: set[str] = set()
    unknown_changed: set[str] = set()
    if old_ok and new_ok and [n for n, _, _ in old_top] == [n for n, _, _ in new_top]:
        for (name, o_off, o_size), (_, n_off, n_size) in zip(old_top, new_top):
            if o_size == n_size and old[o_off + 8:o_off + 8 + o_size] == new[n_off + 8:n_off + 8 + n_size]:
                continue
            changed_top[name] = changed_top.get(name, 0) + 1
            if name not in _KNOWN_ROOT_CHUNKS:
                unknown_changed.add(name)
            if name == "MCNK":
                changed_subs |= _mcnk_changed_parts(old, o_off, new, n_off)
        unexpected_subs = changed_subs - _EDITABLE_SUBCHUNKS - {"MCNK-header"}
        if unexpected_subs:
            warnings.append(
                "изменились данные MCNK, не относящиеся к правке: " + ", ".join(sorted(unexpected_subs))
            )
    elif old_ok and new_ok:
        warnings.append("набор или порядок чанков верхнего уровня изменился — структура не сохранена")

    changed_top.pop("MCNK", None)
    if unknown_changed:
        warnings.append(
            "изменились неизвестные чанки верхнего уровня: " + ", ".join(sorted(unknown_changed))
        )
    if changed_top:
        notes.append("изменились чанки верхнего уровня: " + ", ".join(sorted(changed_top)))
    _check_placement_refs(new, new_top, warnings)

    if warnings:
        verdict = f"ЗАМЕЧАНИЯ ({len(warnings)}): " + "; ".join(warnings[:6])
    else:
        known_edited = changed_subs & _EDITABLE_SUBCHUNKS
        what = ", ".join(sorted(known_edited)) if known_edited else "ничего в MCNK"
        verdict = f"OK: правка коснулась только {what}; неизвестные данные сохранены."
    return {
        "file": rel.as_posix(),
        "backup": backup.name,
        "chunks_total": len(new_top),
        "chunks_changed": changed_top,
        "changed_subchunks": sorted(changed_subs),
        "warnings": warnings,
        "notes": notes,
        "verdict": verdict,
    }


def _mcvt_outer_grid(data: bytes, mcnk_off: int):
    cvt_off, cvt_size = _find_subchunk(data, mcnk_off, "MCVT")
    if cvt_off is None or cvt_size < 145 * 4:
        return None
    heights = struct.unpack_from("<145f", data, cvt_off + 8)
    # MCVT layout (verified against stock Blizzard tiles and _MCVT_OFFSETS):
    # 17 floats per row - 9 outer vertices, then 8 inner. The 9x9 OUTER grid
    # lives at stride 17: vertex (k, j) = heights[k * 17 + j].
    return [[heights[k * 17 + j] for j in range(9)] for k in range(9)]


def _slope_bucket(angle: float) -> str:
    if angle < 12:
        return "flat"
    if angle < 35:
        return "moderate"
    if angle < 60:
        return "steep"
    return "cliff"


@agents.tool(model_access="direct")
async def adt_terrain_report(
    path: str,
    center_x: float | None = None,
    center_y: float | None = None,
    radius: float | None = None,
    chunk_ix: int | None = None,
    chunk_iy: int | None = None,
) -> dict[str, object]:
    """Analyze terrain, texture layers and objects of an ADT tile area WITHOUT editing
    anything (3.3.5 unsplit or split root). Scope: center_x/center_y + radius (world yards,
    same coordinate convention as adt_adjust_terrain), or chunk_ix/chunk_iy (0-15), or
    neither = whole tile. Returns height statistics (min/max/mean), a slope distribution
    (flat/moderate/steep/cliff), the steepest chunk, texture layers with chunk coverage,
    and M2/WMO placements inside the scope with their model file names. Use it to study
    the surroundings BEFORE artistic terrain edits ("make the mountain fit the zone style")
    and to compare the spot with the rest of the map. Textures are read-only here:
    repainting is done in Noggit Red."""
    target = _resolve(path)
    data = _load_adt(target)
    _require_finite(center_x=center_x, center_y=center_y, radius=radius)
    if (center_x is None) != (center_y is None):
        raise agents.ToolError("Передай center_x и center_y вместе (или не передавай ни тот, ни другой).")
    _validate_chunk_scope(chunk_ix, chunk_iy)
    if radius is not None and (center_x is None or center_y is None):
        raise agents.ToolError("radius requires center_x and center_y")

    textures: list[str] = []
    mmid: list[int] = []
    mmdx = b""
    for name, offset, size in _chunks(data):
        payload = data[offset + 8:offset + 8 + size]
        if name == "MTEX":
            textures = [s.decode("utf-8", "replace") for s in payload.split(b"\x00") if s]
        elif name == "MMID" and len(payload) % 4 == 0:
            mmid = list(struct.unpack_from(f"<{len(payload) // 4}I", payload, 0))
        elif name == "MMDX":
            mmdx = bytes(payload)

    def model_name(name_id: int) -> str:
        if 0 <= name_id < len(mmid):
            off = mmid[name_id]
            end = mmdx.find(b"\x00", off)
            if end != -1:
                return mmdx[off:end].decode("utf-8", "replace")
        return f"name_id={name_id}"

    chunk_size = _MCVT_UNIT * 8
    chunks_in_scope = 0
    heights_all: list[float] = []
    edges = {"flat": 0, "moderate": 0, "steep": 0, "cliff": 0}
    max_slope = 0.0
    steepest_chunk: list[int] | None = None
    layer_chunks: dict[int, int] = {}
    m2_in_scope: list[dict[str, object]] = []
    wmo_in_scope: list[dict[str, object]] = []

    for mcnk_off in _mcnks(data):
        index_x, index_y = struct.unpack_from("<II", data, mcnk_off + 8 + 4)
        pos_x, pos_y, _ = struct.unpack_from("<fff", data, mcnk_off + 8 + 0x68)
        if chunk_ix is not None:
            if index_x != chunk_ix or index_y != chunk_iy:
                continue
        elif center_x is not None:
            corners = (
                (pos_x, pos_y),
                (pos_x - chunk_size, pos_y),
                (pos_x, pos_y - chunk_size),
                (pos_x - chunk_size, pos_y - chunk_size),
            )
            if min(math.dist(c, (center_x, center_y)) for c in corners) > radius:
                continue
        chunks_in_scope += 1
        grid = _mcvt_outer_grid(data, mcnk_off)
        if grid is not None:
            for row in grid:
                heights_all.extend(row)
            for k in range(9):
                for j in range(9):
                    for other in ((k, j + 1), (k + 1, j)):
                        ok, ol = other
                        if ok > 8 or ol > 8:
                            continue
                        angle = math.degrees(
                            math.atan2(abs(grid[ok][ol] - grid[k][j]), _MCVT_UNIT)
                        )
                        if angle > max_slope:
                            max_slope = angle
                            steepest_chunk = [index_x, index_y]
                        edges[_slope_bucket(angle)] += 1
        mcly_off, mcly_size = _find_subchunk(data, mcnk_off, "MCLY")
        if mcly_off is not None:
            for i in range(mcly_size // 16):
                (tex_id,) = struct.unpack_from("<I", data, mcly_off + 8 + i * 16)
                layer_chunks[tex_id] = layer_chunks.get(tex_id, 0) + 1

    for name, offset, size in _chunks(data):
        payload = data[offset + 8:offset + 8 + size]
        if name == "MDDF" and len(payload) % 36 == 0:
            for i in range(len(payload) // 36):
                name_id, unique_id = struct.unpack_from("<II", payload, i * 36)
                pos = struct.unpack_from("<fff", payload, i * 36 + 8)
                if center_x is not None and math.dist(pos[:2], (center_x, center_y)) > radius:
                    continue
                m2_in_scope.append({
                    "model": model_name(name_id), "unique_id": unique_id,
                    "position": [round(v, 2) for v in pos],
                })
        elif name == "MODF" and len(payload) % 64 == 0:
            for i in range(len(payload) // 64):
                name_id, unique_id = struct.unpack_from("<II", payload, i * 64)
                pos = struct.unpack_from("<fff", payload, i * 64 + 8)
                if center_x is not None and math.dist(pos[:2], (center_x, center_y)) > radius:
                    continue
                wmo_in_scope.append({
                    "model": model_name(name_id), "unique_id": unique_id,
                    "position": [round(v, 2) for v in pos],
                })

    total_edges = sum(edges.values()) or 1
    return {
        "file": target.relative_to(WORKSPACE_DIR).as_posix(),
        "chunks_in_scope": chunks_in_scope,
        "height_min": round(min(heights_all), 2) if heights_all else None,
        "height_max": round(max(heights_all), 2) if heights_all else None,
        "height_mean": (
            round(sum(heights_all) / len(heights_all), 2) if heights_all else None
        ),
        "max_slope_deg": round(max_slope, 1),
        "steepest_chunk": steepest_chunk,
        "slope_distribution_percent": {
            k: round(v / total_edges * 100, 1) for k, v in edges.items()
        },
        "texture_layers": [
            {
                "texture": textures[t] if 0 <= t < len(textures) else f"MTEX#{t}",
                "chunks_using": c,
            }
            for t, c in sorted(layer_chunks.items())
        ],
        "m2_objects_in_scope": m2_in_scope[:100],
        "wmo_objects_in_scope": wmo_in_scope[:100],
        "m2_in_scope_total": len(m2_in_scope),
        "wmo_in_scope_total": len(wmo_in_scope),
        "note": "texture layers are read-only; repainting is done in Noggit Red",
    }


@agents.tool(model_access="direct")
async def adt_terrain_qa(path: str) -> dict[str, object]:
    """Quality-check the terrain of an ADT tile WITHOUT editing it: single-vertex
    spikes (needles), unnaturally steep cliff walls, hole flags (MCNK header,
    render as transparent terrain), chunks without texture layers, layer/alpha
    inconsistencies and NaN heights (3.3.5 unsplit or split root). Run it after
    terrain edits (adt_adjust_terrain / adt_batch_terrain / adt_fix_seams)
    BEFORE answering the user; fix reported issues with adt_adjust_terrain
    and re-run this check until clean."""
    target = _resolve(path)
    data = _load_adt(target)

    n_mtex = 0
    for name, _offset, size in _chunks(data):
        if name == "MTEX" and size:
            n_mtex = sum(1 for s in data[_offset + 8:_offset + 8 + size].split(b"\x00") if s)

    spikes: list[dict[str, object]] = []
    spikes_total = 0
    cliff_edges = 0
    worst_cliffs: list[dict[str, object]] = []
    total_edges = 0
    holes_chunks: list[dict[str, object]] = []
    holes_total = 0
    texture_issues: list[dict[str, object]] = []
    texture_issues_total = 0
    nan_vertices_total = 0

    for mcnk_off in _mcnks(data):
        index_x, index_y = struct.unpack_from("<II", data, mcnk_off + 8 + 4)
        holes = struct.unpack_from("<I", data, mcnk_off + 8 + 0x3C)[0]
        if holes:
            holes_total += bin(holes).count("1")
            if len(holes_chunks) < 20:
                holes_chunks.append({
                    "chunk": [index_x, index_y],
                    "hole_mask": f"0x{holes:08X}",
                    "note": "hole bits set - terrain renders transparent there",
                })
        n_layers = struct.unpack_from("<I", data, mcnk_off + 8 + 0x0C)[0]
        mcly_off, mcly_size = _find_subchunk(data, mcnk_off, "MCLY")
        n_mcly = mcly_size // 16 if mcly_off is not None and mcly_size else 0
        mcal_off, mcal_size = _find_subchunk(data, mcnk_off, "MCAL")
        chunk_tex_issue = None
        if n_mtex and n_mcly == 0:
            chunk_tex_issue = "no texture layers - chunk renders transparent"
        elif n_mcly >= 2 and (mcal_off is None or mcal_size == 0):
            chunk_tex_issue = f"{n_mcly} layers but no MCAL alpha map"
        if chunk_tex_issue is None and mcly_off is not None and n_mtex:
            for i in range(n_mcly):
                tex_id = struct.unpack_from("<I", data, mcly_off + 8 + i * 16)[0]
                if tex_id >= n_mtex:
                    chunk_tex_issue = f"MCLY textureId {tex_id} >= MTEX count {n_mtex}"
                    break
        if chunk_tex_issue:
            texture_issues_total += 1
            if len(texture_issues) < 20:
                texture_issues.append({
                    "chunk": [index_x, index_y],
                    "issue": chunk_tex_issue,
                })
        grid = _mcvt_outer_grid(data, mcnk_off)
        if grid is None:
            continue
        cvt_off, _cvt_size = _find_subchunk(data, mcnk_off, "MCVT")
        if cvt_off is not None:
            cvt_vals = struct.unpack_from("<145f", data, cvt_off + 8)
            nan_vertices_total += sum(
                1 for v in cvt_vals if math.isnan(v) or math.isinf(v)
            )
        for k in range(9):
            for j in range(9):
                neighbors = [
                    grid[nk][nj]
                    for nk, nj in ((k - 1, j), (k + 1, j), (k, j - 1), (k, j + 1))
                    if 0 <= nk < 9 and 0 <= nj < 9
                ]
                if len(neighbors) >= 2:
                    s = sorted(neighbors)
                    median = (s[len(s) // 2] + s[(len(s) - 1) // 2]) / 2
                    delta = abs(grid[k][j] - median)
                    if delta > 6.0:
                        spikes_total += 1
                        if len(spikes) < 50:
                            spikes.append({
                                "chunk": [index_x, index_y],
                                "vertex": [k, j],
                                "height": round(grid[k][j], 2),
                                "neighbor_median": round(median, 2),
                                "delta": round(delta, 2),
                            })
                if j < 8:
                    for other in (grid[k][j + 1],):
                        angle = math.degrees(
                            math.atan2(abs(other - grid[k][j]), _MCVT_UNIT)
                        )
                        total_edges += 1
                        if angle > 60:
                            cliff_edges += 1
                            if len(worst_cliffs) < 20:
                                worst_cliffs.append({
                                    "chunk": [index_x, index_y],
                                    "between": [[k, j], [k, j + 1]],
                                    "angle_deg": round(angle, 1),
                                    "height_drop": round(abs(other - grid[k][j]), 2),
                                })
                if k < 8:
                    angle = math.degrees(
                        math.atan2(abs(grid[k + 1][j] - grid[k][j]), _MCVT_UNIT)
                    )
                    total_edges += 1
                    if angle > 60:
                        cliff_edges += 1
                        if len(worst_cliffs) < 20:
                            worst_cliffs.append({
                                "chunk": [index_x, index_y],
                                "between": [[k, j], [k + 1, j]],
                                "angle_deg": round(angle, 1),
                                "height_drop": round(abs(grid[k + 1][j] - grid[k][j]), 2),
                            })

    cliff_share = round(cliff_edges / total_edges * 100, 1) if total_edges else 0.0
    ok = (
        spikes_total == 0
        and cliff_share < 5.0
        and holes_total == 0
        and texture_issues_total == 0
        and nan_vertices_total == 0
    )
    notes: list[str] = []
    if spikes_total > 2000:
        notes.append(
            "spike count is very high - on naturally jagged mountains (Icecrown, "
            "Storm Peaks) this is normal rock detail; only spikes inside the area "
            "you actually edited need fixing"
        )
    if holes_total:
        notes.append(
            "hole bits make terrain transparent in the client and Noggit; clear them "
            "only if they are not intentional (caves/tunnels use them)"
        )
    verdict = "ok" if ok else "issues found - fix them with adt_adjust_terrain"
    if notes:
        verdict += f" (NOTE: {notes[0]})"
    return {
        "file": target.relative_to(WORKSPACE_DIR).as_posix(),
        "verdict": verdict,
        "notes": notes,
        "spikes_total": spikes_total,
        "spikes": spikes,
        "cliff_edges": cliff_edges,
        "cliff_edge_share_percent": cliff_share,
        "worst_cliffs": worst_cliffs,
        "holes_chunks_total": holes_total,
        "holes_chunks": holes_chunks,
        "texture_issues_total": texture_issues_total,
        "texture_issues": texture_issues,
        "nan_vertices_total": nan_vertices_total,
    }


def _hash2(xi: int, yi: int, seed: int) -> float:
    h = (xi * 374761393 + yi * 668265263 + seed * 2246822519) & 0xFFFFFFFF
    h = ((h ^ (h >> 13)) * 1274126177) & 0xFFFFFFFF
    return ((h ^ (h >> 16)) & 0xFFFFFF) / float(0xFFFFFF)


def _value_noise(x: float, y: float, seed: int) -> float:
    xi, yi = math.floor(x), math.floor(y)
    fx, fy = x - xi, y - yi
    fx, fy = fx * fx * (3 - 2 * fx), fy * fy * (3 - 2 * fy)
    a, b = _hash2(xi, yi, seed), _hash2(xi + 1, yi, seed)
    c, d = _hash2(xi, yi + 1, seed), _hash2(xi + 1, yi + 1, seed)
    return a + (b - a) * fx + (c - a) * fy + (a - b - c + d) * fx * fy


def _ridged_noise(x: float, y: float, seed: int) -> float:
    n1 = 1.0 - abs(2.0 * _value_noise(x, y, seed) - 1.0)
    n2 = 1.0 - abs(2.0 * _value_noise(x * 2.17, y * 2.17, seed + 17) - 1.0)
    return n1 * 0.7 + n2 * 0.3


def _smoothstep(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return t * t * (3.0 - 2.0 * t)


def _wdl_staleness_note(result: Path) -> str:
    """After a terrain edit, tell the model when the low-res horizon map (WDL)
    no longer matches the edited tile - the game draws distant terrain from the
    WDL, so a stale WDL shows cliffs/water in wrong places at distance."""
    try:
        import wdl_tools  # lazy: wdl_tools imports helpers from this module

        wdl_path = WORKSPACE_DIR / "unpacked" / result.stem.split("_")[0] / f"{result.stem.split('_')[0]}.wdl"
        if not wdl_path.exists():
            return ""
        match = re.match(r"(.+)_(\d+)_(\d+)\.adt$", result.name)
        if not match:
            return ""
        map_name, tx, ty = match.group(1), int(match.group(2)), int(match.group(3))
        _v, _data, offsets = wdl_tools._read_wdl(wdl_path)
        if (tx, ty) not in offsets:
            return ""
        tile, _maho = wdl_tools._read_tile(
            bytearray(wdl_path.read_bytes()), offsets[(tx, ty)]
        )
        heights = wdl_tools._adt_outer_heights(result)
        if tile is None or heights is None:
            return ""
        mismatches, worst = wdl_tools._compare(tile, heights)
        if mismatches == 0:
            return ""
        return (
            f" IMPORTANT: the map's low-res horizon file ({wdl_path.relative_to(WORKSPACE_DIR).as_posix()}) "
            f"is now stale for this tile ({mismatches}/289 horizon points mismatch, up to {worst} yd) - "
            "the game draws DISTANT terrain from it, so without a sync the far view will show broken/"
            "missing terrain here. Run wdl_sync_from_adt for this ADT."
        )
    except Exception:
        return ""


def _post_edit_suffix(result: Path, dry_stats: dict | None) -> str:
    """Append the applied delta range and an automatic adt_check summary so validation
    happens in code, not by hoping the model remembers the prompt."""
    note = ""
    if dry_stats is not None and dry_stats.get("delta_min") is not None:
        note += (
            f" Applied height delta range [{dry_stats['delta_min']:.2f}.."
            f"{dry_stats['delta_max']:.2f}] yards."
        )
        note += (
            " Stale MCSH shadows after a terrain edit render as black patches - run "
            "adt_fix_shadows if the user reports dark spots."
        )
        note += (
            " Sculpting can leave chunks without texture coverage (black/green faces in "
            "the client) - run adt_texture_qa on this tile and fix what it reports."
        )
        note += (
            " If the landform continues into neighbouring tiles, repeat the same edit on "
            "ALL of them - a one-tile mountain ends in a raw cliff cut at the border."
        )
        note += _isolated_peak_note(result, dry_stats)
        note += (
            " Slope style: the shaped slopes must visually continue the surrounding "
            "terrain (ridge lines, jaggedness, snow/rock line) - avoid stair-step "
            "'ladder' terraces and a smooth dome with a lone spire stuck on top UNLESS "
            "the user explicitly asked for terraces. If flat steps appeared by accident "
            "(not requested), re-run with terrace=0, add noise 0.2-0.4 and smooth the "
            "transition rings."
        )
    try:
        warnings_ = _adt_check_report(result)["warnings"]
    except Exception:
        return note + _wdl_staleness_note(result) + _border_mismatch_note(result) + _water_status_note(result)
    if warnings_ and warnings_ != ["no problems detected"]:
        shown = "; ".join(str(w) for w in warnings_[:2])
        extra = f" (+{len(warnings_) - 2} more)" if len(warnings_) > 2 else ""
        note += f" Auto-check found: {shown}{extra}. Run adt_check for the full list."
    else:
        note += " Auto-check: no problems detected."
    return note + _wdl_staleness_note(result) + _border_mismatch_note(result) + _water_status_note(result)


def _validate_shape_args(preset: str, radius: float, noise: float, terrace: int) -> str:
    if radius <= 0:
        raise agents.ToolError("radius must be > 0")
    if not 0 <= noise <= 1:
        raise agents.ToolError("noise must be within 0..1")
    preset = preset.strip().lower()
    if preset not in ("peak", "hill", "plateau", "canyon"):
        raise agents.ToolError(f"unknown preset '{preset}'; use peak, hill, plateau or canyon")
    if terrace and not 2 <= terrace <= 10:
        raise agents.ToolError("terrace must be 0 (off) or within 2..10")
    return preset


def _shape_transform(
    preset: str,
    center_x: float,
    center_y: float,
    radius: float,
    height: float,
    noise: float,
    terrace: int,
    seed: int,
):
    """World-coords height transform for terrain shapes. Noise is sampled at each
    vertex's WORLD position (not distance from center), so features are not concentric;
    attenuation happens once via the falloff term."""

    def transform(value: float, pos_x: float, pos_y: float, pos_z: float) -> float:
        dist = math.dist((pos_x, pos_y), (center_x, center_y))
        if dist >= radius:
            return value
        falloff = 1.0 - dist / radius
        if preset == "peak":
            ridge = _ridged_noise(
                pos_x / 50.0 + seed * 0.13, pos_y / 50.0 - seed * 0.31, seed
            )
            delta = height * pow(falloff, 1.4) * (1.0 - noise * (1.0 - ridge))
        elif preset == "hill":
            wobble = 1.0 + noise * (
                2.0 * _value_noise(pos_x / 50.0, pos_y / 50.0, seed) - 1.0
            )
            delta = height * falloff * falloff * wobble
        elif preset == "plateau":
            delta = height * _smoothstep(falloff * 2.2)
        else:
            delta = -height * _smoothstep(falloff * 1.6)
        if terrace:
            step = height / terrace
            delta = round(delta / step) * step
        return value + delta

    return transform


@agents.tool(model_access="direct")
async def adt_shape_terrain(
    path: str,
    preset: str,
    radius: float,
    height: float,
    center_x: float | None = None,
    center_y: float | None = None,
    noise: float = 0.3,
    terrace: int = 0,
    seed: int = 1,
    out: str | None = None,
    dry_run: bool = False,
) -> str:
    """Generate natural terrain shapes on a WotLK 3.3.5 or split-root ADT, in place
    (auto-backed up, restorable via restore_backup). The shape is ADDED to the current
    heights, so 'height' means how much to RAISE (peak/hill/plateau) or DEEPEN (canyon)
    relative to the existing terrain, in yards. dry_run: true = predict the change and
    change NOTHING - use it before big shapes.
    preset: "peak" (mountain with sharp ridged crests), "hill" (smooth rounded hill),
    "plateau" (flat top, steep stylized sides), "canyon" (deepening with stepped walls).
    center_x/center_y optional (default = tile center), radius in world yards (same
    convention as adt_adjust_terrain):
    1 chunk = 33.33 yards, 1 tile = 533.33 yards, so radius=100 covers ~3 chunks around the center.
    World coords from the tile name <map>_<row>_<col>: X = (32 - col - 0.5) * 533.33,
    Y = (32 - row - 0.5) * 533.33 (tile 32_17 -> center ≈ (7733, -267)); NEVER multiply the
    row/col indices by 533 - the axes run the opposite way.
    noise: 0..1 amount of natural unevenness (0 = perfectly smooth). terrace: 0 or 2..10 -
    quantize the shape into N stylized steps (Warcraft plateaus/canyons). seed: any int,
    different seeds give different natural variations.
    Typical workflow: adt_terrain_report first, shape here, then adt_terrain_qa,
    adt_erode for weathering, adt_check; run wdl_sync_from_adt after big height changes."""
    target = _resolve(path)
    data = bytearray(_load_adt(target))
    if center_x is None or center_y is None:
        # Default: tile center, derived from the MCNK positions (works for any
        # file name; the model keeps omitting center_x/center_y for whole-tile
        # shapes and losing an attempt to the schema error).
        xs: list[float] = []
        ys: list[float] = []
        for mcnk_off in _mcnks(data):
            px, py, _pz = struct.unpack_from("<fff", data, mcnk_off + 8 + 0x68)
            xs.append(px)
            ys.append(py)
        if center_x is None:
            center_x = sum(xs) / len(xs) if xs else 0.0
        if center_y is None:
            center_y = sum(ys) / len(ys) if ys else 0.0
    _require_finite(center_x=center_x, center_y=center_y, radius=radius, height=height, noise=noise)
    preset = _validate_shape_args(preset, radius, noise, terrace)
    transform = _shape_transform(
        preset, center_x, center_y, radius, height, noise, terrace, seed
    )

    changed_chunks = 0
    changed_vertices = 0
    dry_stats: dict = {"delta_min": None, "delta_max": None}
    for mcnk_off in _mcnks(data):
        changed = _edit_mcnk_heights(
            data, mcnk_off, transform, mutate=not dry_run, dry_stats=dry_stats
        )
        if changed:
            changed_chunks += 1
            changed_vertices += changed
    if changed_vertices == 0:
        raise agents.ToolError(
            "nothing changed: the shape area has no vertices (check center_x/center_y/radius). "
            + _world_bounds_hint(data)
        )
    if dry_run:
        return (
            f"DRY RUN (no files changed): '{target.relative_to(WORKSPACE_DIR).as_posix()}' "
            f"would be updated: {changed_chunks} chunks, {changed_vertices} vertices, "
            f"height delta range [{dry_stats['delta_min']:.2f} .. {dry_stats['delta_max']:.2f}] yards. "
            "Re-run with dry_run=false to apply (the file will be auto-backed up)."
        )
    _recalc_mcnr(data)
    result = _edited_path(target, out)
    store_adt_bytes(result, data)
    return (
        f"Saved '{result.relative_to(WORKSPACE_DIR).as_posix()}' "
        f"(preset={preset}, height={height}, noise={noise}, terrace={terrace}; "
        f"{changed_chunks} chunks, {changed_vertices} vertices updated). "
        "The previous version was automatically backed up."
        + _post_edit_suffix(result, dry_stats)
    )


def _global_height_grid(data: bytes) -> tuple[list[list[float | None]], int]:
    size = 129
    acc = [[0.0] * size for _ in range(size)]
    counts = [[0] * size for _ in range(size)]
    seams = 0
    for mcnk_off in _mcnks(data):
        index_x, index_y = struct.unpack_from("<II", data, mcnk_off + 8 + 4)
        grid = _mcvt_outer_grid(data, mcnk_off)
        if grid is None:
            continue
        for k in range(9):
            for j in range(9):
                gy, gx = index_y * 8 + k, index_x * 8 + j
                if not (0 <= gy < size and 0 <= gx < size):
                    continue
                if counts[gy][gx] and abs(acc[gy][gx] / counts[gy][gx] - grid[k][j]) > 0.5:
                    seams += 1
                acc[gy][gx] += grid[k][j]
                counts[gy][gx] += 1
    grid_out: list[list[float | None]] = [
        [acc[y][x] / counts[y][x] if counts[y][x] else None for x in range(size)]
        for y in range(size)
    ]
    return grid_out, seams


_ERODE_PROFILES = {
    "mountain": (20, 3.0, 100),
    "hills": (8, 1.0, 400),
    "plains": (5, 0.6, 200),
}


@agents.tool(model_access="direct")
async def adt_erode(
    path: str,
    profile: str = "",
    passes: int = 12,
    talus: float = 1.2,
    droplets: int = 250,
    seed: int = 7,
    out: str | None = None,
    dry_run: bool = False,
) -> str:
    """Weather the terrain of a WotLK 3.3.5 or split-root ADT: thermal erosion (talus
    slippage smoothens overly steep slopes) plus simple hydraulic droplets (carve small
    gullies and deposit sediment downhill), in place (auto-backed up). Also averages the
    duplicated border vertices between neighbouring chunks, which removes small height
    seams. profile: "mountain" (passes=20, talus=3.0, droplets=100 - steep rock keeps its
    shape), "hills" (passes=8, talus=1.0, droplets=400 - gentle smoothing), "plains"
    (passes=5, talus=0.6, droplets=200 - light touch). When profile is set it OVERRIDES
    passes/talus/droplets. Manual tuning: passes: 5..40 thermal passes. talus: min height
    difference (yards) that starts slipping - bigger = only the steepest walls erode.
    droplets: 0..2000 hydraulic droplets (0 = thermal only). dry_run: true = predict the
    change and change NOTHING. Run adt_terrain_qa + adt_check afterwards and
    wdl_sync_from_adt after big height changes."""
    if profile:
        if profile not in _ERODE_PROFILES:
            raise agents.ToolError(
                f"unknown profile '{profile}'. Available: {', '.join(_ERODE_PROFILES)}"
            )
        passes, talus, droplets = _ERODE_PROFILES[profile]
    target = _resolve(path)
    data = bytearray(_load_adt(target))
    passes = int(passes)
    droplets = int(droplets)
    if not 1 <= passes <= 40:
        raise agents.ToolError("passes must be within 1..40")
    if not 0 <= droplets <= 2000:
        raise agents.ToolError("droplets must be within 0..2000")
    if talus <= 0:
        raise agents.ToolError("talus must be > 0")

    grid, seams_before = _global_height_grid(data)
    size = len(grid)

    def at(gy: int, gx: int):
        if 0 <= gy < size and 0 <= gx < size:
            return grid[gy][gx]
        return None

    for _ in range(passes):
        for gy in range(size):
            for gx in range(size):
                h = grid[gy][gx]
                if h is None:
                    continue
                neighbors = [
                    (n, ny, nx)
                    for ny, nx in ((gy - 1, gx), (gy + 1, gx), (gy, gx - 1), (gy, gx + 1))
                    if (n := at(ny, nx)) is not None
                ]
                if not neighbors:
                    continue
                lowest, ly, lx = min(neighbors, key=lambda item: item[0])
                drop = h - lowest
                if drop > talus:
                    move = (drop - talus) * 0.25
                    grid[gy][gx] = h - move
                    grid[ly][lx] = lowest + move

    rng = random.Random(seed)
    for _ in range(droplets):
        gy = rng.randrange(1, size - 1)
        gx = rng.randrange(1, size - 1)
        carry = 0.0
        for _step in range(24):
            h = grid[gy][gx]
            if h is None:
                break
            neighbors = [
                (n, ny, nx)
                for ny, nx in ((gy - 1, gx), (gy + 1, gx), (gy, gx - 1), (gy, gx + 1))
                if (n := at(ny, nx)) is not None
            ]
            if not neighbors:
                break
            lowest, ly, lx = min(neighbors, key=lambda item: item[0])
            drop = h - lowest
            if drop <= 0.001:
                break
            erode = min(0.15, drop * 0.3)
            grid[gy][gx] = h - erode
            carry += erode
            if drop < 0.05 and carry > 0:
                grid[gy][gx] = grid[gy][gx] + carry * 0.6
                carry *= 0.4
            gy, gx = ly, lx
        h = grid[gy][gx]
        if h is not None and carry:
            grid[gy][gx] = h + carry

    changed_vertices = 0
    for mcnk_off in _mcnks(data):
        index_x, index_y = struct.unpack_from("<II", data, mcnk_off + 8 + 4)
        cvt_off, cvt_size = _find_subchunk(data, mcnk_off, "MCVT")
        if cvt_off is None or cvt_size < 145 * 4:
            continue
        for i in range(145):
            if i < 81:
                k, j = divmod(i, 9)
                value = at(index_y * 8 + k, index_x * 8 + j)
            else:
                k, j = divmod(i - 81, 8)
                fy, fx = index_y * 8 + k + 0.5, index_x * 8 + j + 0.5
                corners = [at(math.floor(fy), math.floor(fx)), at(math.floor(fy), math.ceil(fx)),
                           at(math.ceil(fy), math.floor(fx)), at(math.ceil(fy), math.ceil(fx))]
                if any(c is None for c in corners):
                    continue
                ty, tx = fy - math.floor(fy), fx - math.floor(fx)
                value = (
                    corners[0] * (1 - ty) * (1 - tx) + corners[1] * (1 - ty) * tx
                    + corners[2] * ty * (1 - tx) + corners[3] * ty * tx
                )
            if value is None:
                continue
            value_off = cvt_off + 8 + i * 4
            (old,) = struct.unpack_from("<f", data, value_off)
            new = round(float(value), 4)
            if abs(new - old) > 1e-4:
                if not dry_run:
                    struct.pack_into("<f", data, value_off, new)
                changed_vertices += 1

    if changed_vertices == 0:
        raise agents.ToolError(
            "nothing to erode: terrain is already smooth (no slope above the talus)"
        )
    if dry_run:
        return (
            f"DRY RUN (no files changed): '{target.relative_to(WORKSPACE_DIR).as_posix()}' "
            f"would be weathered: {changed_vertices} vertices updated, "
            f"{seams_before} border mismatches averaged. "
            "Re-run with dry_run=false to apply (the file will be auto-backed up)."
        )
    _recalc_mcnr(data)
    result = _edited_path(target, out)
    store_adt_bytes(result, data)
    return (
        f"Saved '{result.relative_to(WORKSPACE_DIR).as_posix()}' "
        f"({changed_vertices} vertices weathered, {seams_before} border mismatches averaged). "
        "The previous version was automatically backed up; if heights changed a lot, "
        "run wdl_sync_from_adt."
        + _post_edit_suffix(result, None)
    )


# ---------------------------------------------------------------------------
# Texture painting (MCLY/MCAL). Alpha-map mode follows the map WDT's MPHD:
# 0x4 = big alpha (64x64 = 4096 bytes per layer, straight row-major), otherwise
# small alpha (8x8 = 64 bytes, odd rows mirrored). MCLY flags per wowdev:
# 0x100 = layer has an alpha map, 0x200 = alpha compressed (0x28 bytes, 5-bit
# packed). Painting always writes uncompressed alpha and clears 0x200.
# ---------------------------------------------------------------------------

_MCLY_USE_ALPHA = 0x100
_MCLY_ALPHA_COMPRESSED = 0x200
_ALPHA_BIG = 4096
_ALPHA_SMALL = 64
_MCAL_COMPRESSED_BYTES = 0x28
_MCNK_MAX_LAYERS = 4
_MCIN_ENTRY = 16


def _map_name_of_adt(path: Path) -> str:
    stem = path.stem
    for sep in ("_", "-", " "):
        if sep in stem:
            return stem.rsplit(sep, 1)[0]
    return stem


def _big_alpha_mode(path: Path) -> bool:
    """True when the map WDT's MPHD has the 0x4 (big alpha) flag."""
    candidates = [path.parent / f"{_map_name_of_adt(path)}.wdt"]
    for candidate in candidates:
        if not candidate.is_file():
            continue
        wdt = candidate.read_bytes()
        for name, offset, size in _chunks(wdt):
            if name == "MPHD" and size >= 4:
                return bool(struct.unpack_from("<I", wdt, offset + 8)[0] & 0x4)
    return True  # most retail-era maps are big alpha; painting matches that


def _alpha_bytes_per_layer(path: Path) -> int:
    return _ALPHA_BIG if _big_alpha_mode(path) else _ALPHA_SMALL


def _decode_mcal_small_compressed(raw: bytes) -> list[int]:
    """3.3.5 compressed alpha (0x28 bytes): 64 values packed 5 bits each."""
    out = []
    if len(raw) < _MCAL_COMPRESSED_BYTES:
        raw = raw + b"\x00" * (_MCAL_COMPRESSED_BYTES - len(raw))
    for i in range(64):
        bit = i * 5
        byte_i = bit >> 3
        shift = bit & 7
        window = raw[byte_i] | (raw[byte_i + 1] << 8 if byte_i + 1 < len(raw) else 0)
        value = (window >> shift) & 0x1F
        out.append((value << 3) | (value >> 2))
    return out


def _mcal_payload_start(data: bytes, mcnk_off: int, alpha_ofs_field: int = 0x24) -> int | None:
    """Absolute offset of the MCAL payload (after its 8-byte header), or None."""
    mcly_ofs = struct.unpack_from("<I", data, mcnk_off + 8 + 0x24)[0]
    if mcly_ofs == 0:
        return None
    # Header offsets are relative to the MCNK chunk start (verified against MCVT
    # in _mcnk_offset_base); MCAL starts with its own 8-byte chunk header.
    start = mcnk_off + mcly_ofs + 8
    if start >= len(data):
        return None
    return start


def _read_mcal_alphas(
    data: bytes, mcnk_off: int, alpha_size: int
) -> list[list[int]] | None:
    """Alpha maps of layers 1..n as flat value lists (4096 or 64 ints), or None
    when the chunk has no MCAL/alpha data."""
    layers = _mcly_layers(data, mcnk_off)
    start = _mcal_payload_start(data, mcnk_off)
    if start is None:
        return None
    alphas: list[list[int]] = []
    for index, layer in enumerate(layers):
        if index == 0 or not (layer["flags"] & _MCLY_USE_ALPHA):
            continue
        offs = layer["offset_in_mcal"]
        if layer["flags"] & _MCLY_ALPHA_COMPRESSED:
            raw = data[start + offs:start + offs + _MCAL_COMPRESSED_BYTES]
            alphas.append(_decode_mcal_small_compressed(raw))
        else:
            raw = data[start + offs:start + offs + alpha_size]
            if len(raw) < alpha_size:
                return None
            alphas.append(list(raw))
    return alphas


def _mcly_layers(data: bytes, mcnk_off: int) -> list[dict[str, int]]:
    mcly_off, mcly_size = _find_subchunk(data, mcnk_off, "MCLY")
    if mcly_off is None:
        return []
    layers = []
    for i in range(mcly_size // 16):
        tex_id, flags, offset, effect = struct.unpack_from(
            "<IIII", data, mcly_off + 8 + i * 16
        )
        layers.append({
            "texture_id": tex_id,
            "flags": flags,
            "offset_in_mcal": offset,
            "effect_id": effect,
        })
    return layers


def _encode_small_alpha(values: list[int]) -> bytes:
    """8x8 alpha with the odd-row mirroring the 3.3.5 client expects."""
    out = bytearray(64)
    for row in range(8):
        for col in range(8):
            value = max(0, min(255, int(values[row * 8 + col])))
            out[row * 8 + (7 - col if row % 2 else col)] = value
    return bytes(out)


def _replace_range(
    data: bytearray,
    start: int,
    end: int,
    new_bytes: bytes,
    mcnk_off: int,
    mcnk_offsets: list[int],
    mhdr_off: int | None,
    base: int,
    has_mcin: bool,
) -> None:
    """Splice bytes inside one MCNK and fix every absolute pointer that crosses
    the edit point: MCIN entries, earlier MCNK header offsets, MHDR offsets, and
    the edited MCNK's declared size."""
    delta = len(new_bytes) - (end - start)
    data[start:end] = new_bytes
    if delta:
        struct.pack_into("<I", data, mcnk_off + 4, struct.unpack_from("<I", data, mcnk_off + 4)[0] + delta)
    if not delta:
        return
    if has_mcin:
        for name, offset, size in _chunks(bytes(data)):
            if name != "MCIN":
                continue
            for i in range(size // _MCIN_ENTRY):
                ptr = offset + 8 + i * _MCIN_ENTRY
                entry_off = struct.unpack_from("<I", data, ptr)[0]
                if entry_off == mcnk_off:
                    struct.pack_into(
                        "<I", data, ptr + 4,
                        struct.unpack_from("<I", data, ptr + 4)[0] + delta,
                    )
                elif entry_off >= end:
                    struct.pack_into("<I", data, ptr, entry_off + delta)
            break
    for other in mcnk_offsets:
        if other >= end:
            continue
        for field in _MCNK_OFFSET_FIELDS:
            value = struct.unpack_from("<I", data, other + 8 + field)[0]
            # 0xFFFFFFFF is the "no offset" sentinel, not a real pointer.
            if value and value != 0xFFFFFFFF and other + base + value >= end:
                struct.pack_into("<I", data, other + 8 + field, value + delta)
    if mhdr_off is not None:
        for field in _MHDR_OFFSET_FIELDS:
            value = struct.unpack_from("<I", data, mhdr_off + 8 + field)[0]
            if value and value != 0xFFFFFFFF and mhdr_off + 8 + value >= end:
                struct.pack_into("<I", data, mhdr_off + 8 + field, value + delta)


def _write_chunk_alphas(
    data: bytearray,
    mcnk_off: int,
    layers: list[dict[str, int]],
    alphas: list[list[int]] | None,
    alpha_size: int,
    mcnk_offsets: list[int],
    mhdr_off: int | None,
    base: int,
    has_mcin: bool,
) -> None:
    """Rebuild the chunk's MCLY entries and MCAL payload so that layers 1..n each
    carry an uncompressed alpha map of alpha_size bytes. `alphas` aligns with
    layers[1:]. Updates nLayers/sizeAlpha header fields."""
    n_layers = len(layers)
    struct.pack_into("<I", data, mcnk_off + 8 + 0x0C, n_layers)

    mcly_off, mcly_size = _find_subchunk(data, mcnk_off, "MCLY")
    entries = bytearray()
    for index, layer in enumerate(layers):
        flags = layer["flags"] & ~_MCLY_ALPHA_COMPRESSED
        if index == 0:
            flags &= ~_MCLY_USE_ALPHA
            offset = 0
        else:
            flags |= _MCLY_USE_ALPHA
            offset = (index - 1) * alpha_size
        entries += struct.pack(
            "<IIII", layer["texture_id"], flags, offset, layer["effect_id"]
        )
    if mcly_off is not None:
        _replace_range(
            data, mcly_off + 8, mcly_off + 8 + mcly_size, bytes(entries),
            mcnk_off, mcnk_offsets, mhdr_off, base, has_mcin,
        )
        struct.pack_into("<I", data, mcly_off + 4, len(entries))
    else:
        # No MCLY at all: append one at the chunk payload end.
        end = _mcnk_payload_end(data, mcnk_off)
        chunk = b"YLCM" + struct.pack("<I", len(entries)) + bytes(entries)
        _replace_range(
            data, end, end, chunk, mcnk_off, mcnk_offsets, mhdr_off, base, has_mcin,
        )
        struct.pack_into("<I", data, mcnk_off + 8 + 0x1C, end - mcnk_off)
        mcly_off = end
    # The MCLY replace shifted every later chunk; refresh absolute positions so the
    # MCAL replace below fixes the right pointers.
    mcnk_offsets = list(_mcnks(bytes(data)))

    mcal_off, mcal_size = _find_subchunk(data, mcnk_off, "MCAL")
    payload = b"".join(
        (bytes(a) if alpha_size == _ALPHA_BIG else _encode_small_alpha(a))
        for a in (alphas or [])
    )
    new_size = len(payload)
    if mcal_off is not None:
        _replace_range(
            data, mcal_off + 8, mcal_off + 8 + mcal_size, payload,
            mcnk_off, mcnk_offsets, mhdr_off, base, has_mcin,
        )
        struct.pack_into("<I", data, mcal_off + 4, new_size)
    else:
        end = _mcnk_payload_end(data, mcnk_off)
        chunk = b"LACM" + struct.pack("<I", new_size) + payload
        _replace_range(
            data, end, end, chunk, mcnk_off, mcnk_offsets, mhdr_off, base, has_mcin,
        )
        mcal_off = end
    if n_layers > 1:
        struct.pack_into("<I", data, mcnk_off + 8 + 0x24, mcal_off - mcnk_off)
        struct.pack_into("<I", data, mcnk_off + 8 + 0x28, new_size + 8)
    else:
        struct.pack_into("<I", data, mcnk_off + 8 + 0x24, 0)
        struct.pack_into("<I", data, mcnk_off + 8 + 0x28, 0)


def _chunk_in_scope(
    pos_x: float,
    pos_y: float,
    center_x: float | None,
    center_y: float | None,
    radius: float | None,
) -> bool:
    if center_x is None or center_y is None:
        return True
    dist = math.hypot(
        pos_x - _CHUNK_SIZE / 2 - center_x, pos_y - _CHUNK_SIZE / 2 - center_y
    )
    return radius is not None and dist <= radius


def _paint_texture_on_chunk(
    data: bytearray,
    mcnk_off: int,
    texture_id: int,
    alpha_values: list[int] | None,
    remove_layer: bool,
    alpha_size: int,
    mhdr_off: int | None,
    base: int,
    has_mcin: bool,
) -> bool:
    """Apply one paint op (texture_id -> alpha_values or remove) to one chunk.
    Returns True when the chunk changed."""
    # Painting grows/shrinks MCAL, which shifts every later chunk; always work
    # with freshly located MCNK positions, never a caller's stale list.
    mcnk_offsets = list(_mcnks(bytes(data)))
    layers = _mcly_layers(data, mcnk_off)
    if not layers:
        if remove_layer:
            return False
        if not data[mcnk_off + 8 + 0x0C]:
            # Empty chunk: the painted texture becomes its opaque base layer.
            layers = [{
                "texture_id": texture_id, "flags": 0,
                "offset_in_mcal": 0, "effect_id": 0xFFFFFFFF,
            }]
            _write_chunk_alphas(
                data, mcnk_off, layers, [], alpha_size,
                mcnk_offsets, mhdr_off, base, has_mcin,
            )
            return True
        layers = _mcly_layers(data, mcnk_off)
        if not layers:
            return False
    index = next(
        (i for i, layer in enumerate(layers) if layer["texture_id"] == texture_id),
        None,
    )
    if index == 0:
        # The base layer is always fully opaque; painting it is a no-op.
        return False
    if remove_layer:
        if index is None:
            return False
        layers.pop(index)
        alphas = _read_mcal_alphas(bytes(data), mcnk_off, alpha_size) or []
        alphas = alphas[:index] + alphas[index + 1:] if index else alphas
        alphas = alphas[: max(0, len(layers) - 1)]
        _write_chunk_alphas(
            data, mcnk_off, layers, alphas or None, alpha_size,
            mcnk_offsets, mhdr_off, base, has_mcin,
        )
        return True
    if index is None:
        if len(layers) >= _MCNK_MAX_LAYERS:
            return False  # caller reports a layer-limit problem for this chunk
        layers.append({
            "texture_id": texture_id,
            "flags": _MCLY_USE_ALPHA,
            "offset_in_mcal": 0,
            "effect_id": 0xFFFFFFFF,
        })
        index = len(layers) - 1
    alphas = _read_mcal_alphas(bytes(data), mcnk_off, alpha_size)
    if alphas is None:
        alphas = [[255] * alpha_size for _ in range(len(layers) - 1)]
    while len(alphas) < len(layers) - 1:
        alphas.append([255] * alpha_size)
    slot = index - 1
    alphas[slot] = list(alpha_values)
    _write_chunk_alphas(
        data, mcnk_off, layers, alphas, alpha_size,
        mcnk_offsets, mhdr_off, base, has_mcin,
    )
    return True


def _texture_id_by_name(data: bytes, texture: str) -> int | None:
    texture = texture.strip().replace("\\", "/").lower()
    if not texture.endswith(".blp"):
        texture += ".blp"
    for name, offset, size in _chunks(data):
        if name != "MTEX":
            continue
        names = [s.decode("latin1") for s in data[offset + 8:offset + 8 + size].split(b"\x00") if s]
        for i, candidate in enumerate(names):
            if candidate.replace("\\", "/").lower() == texture or candidate.replace("\\", "/").lower().endswith("/" + texture):
                return i
        return None
    return None


def _mtex_names(data: bytes) -> list[str]:
    for name, offset, size in _chunks(data):
        if name == "MTEX":
            return [s.decode("latin1") for s in data[offset + 8:offset + 8 + size].split(b"\x00") if s]
    return []


def _chunk_cell_stats(data: bytes, mcnk_off: int) -> list[tuple[float, float]] | None:
    """Per 8x8 cell: (avg height, max slope in degrees) from the 9x9 MCVT grid."""
    grid = _mcvt_outer_grid(data, mcnk_off)
    if grid is None:
        return None
    stats = []
    for k in range(8):
        for j in range(8):
            corners = (grid[k][j], grid[k][j + 1], grid[k + 1][j], grid[k + 1][j + 1])
            avg = sum(corners) / 4.0
            slope = 0.0
            for a, b in ((corners[0], corners[1]), (corners[0], corners[2]),
                         (corners[1], corners[3]), (corners[2], corners[3]),
                         (corners[0], corners[3]), (corners[1], corners[2])):
                slope = max(slope, math.degrees(math.atan2(abs(b - a), _MCVT_UNIT)))
            stats.append((avg, slope))
    return stats


@agents.tool(model_access="direct")
async def adt_texture_report(path: str) -> dict[str, object]:
    """Read-only texture report of an ADT: alpha-map mode (big/small), the MTEX
    palette, and per chunk the layers with alpha coverage percent. Run before
    adt_paint_texture / adt_texture_autopaint."""
    target = _resolve(path)
    data = _load_adt(target)
    alpha_size = _alpha_bytes_per_layer(target)
    textures = _mtex_names(data)
    if not textures:
        raise agents.ToolError(
            f"В '{target.name}' нет чанка MTEX — текстурные слои отсутствуют."
        )
    chunks: list[dict[str, object]] = []
    for mcnk_off in _mcnks(data):
        index_x, index_y = struct.unpack_from("<II", data, mcnk_off + 8 + 4)
        layers = _mcly_layers(data, mcnk_off)
        if not layers:
            continue
        alphas = _read_mcal_alphas(data, mcnk_off, alpha_size)
        layer_rows: list[dict[str, object]] = []
        for i, layer in enumerate(layers):
            row: dict[str, object] = {
                "index": i,
                "texture": textures[layer["texture_id"]] if layer["texture_id"] < len(textures) else f"MTEX#{layer['texture_id']}",
                "ground_effect": layer["effect_id"] if layer["effect_id"] not in (0, 0xFFFFFFFF) else None,
            }
            if i > 0 and alphas and i - 1 < len(alphas):
                a = alphas[i - 1]
                row["alpha_coverage_percent"] = round(
                    100.0 * sum(1 for v in a if v >= 128) / len(a), 1
                )
            layer_rows.append(row)
        chunks.append({
            "chunk": [index_x, index_y],
            "layers": layer_rows,
        })
    mode = "big alpha (64x64)" if alpha_size == _ALPHA_BIG else "small alpha (8x8)"
    return {
        "file": target.relative_to(WORKSPACE_DIR).as_posix(),
        "alpha_mode": mode,
        "mtex_palette": textures,
        "chunks_reported": len(chunks),
        "chunks": chunks[:64],
        "truncated": len(chunks) > 64,
        "note": (
            "Read-only. Paint with adt_paint_texture (uniform) or "
            "adt_texture_autopaint (per-cell by height/slope rules)."
        ),
    }


@agents.tool(model_access="direct")
async def adt_paint_texture(
    path: str,
    texture: str,
    alpha: int = 255,
    chunk_ix: int | None = None,
    chunk_iy: int | None = None,
    center_x: float | None = None,
    center_y: float | None = None,
    radius: float | None = None,
    remove_layer: bool = False,
    out: str | None = None,
    dry_run: bool = False,
) -> str:
    """Paint ONE texture layer on an ADT (3.3.5 unsplit). texture = filename from the
    tile's MTEX palette (run adt_texture_report first). alpha 0..255: 255 = this layer
    fully covers the chunk, 0 = hidden. Scope: chunk_ix/chunk_iy (0-15), or center_x/
    center_y + radius (world coords), or neither = whole tile. remove_layer=true deletes
    the layer instead of painting. Layer 0 (base) cannot be painted. dry_run=true predicts
    without writing. Verify with adt_texture_report and adt_check afterwards."""
    target = _resolve(path)
    data = bytearray(_load_adt(target))
    _require_finite(center_x=center_x, center_y=center_y, radius=radius)
    _validate_chunk_scope(chunk_ix, chunk_iy)
    alpha = max(0, min(255, int(alpha)))
    alpha_size = _alpha_bytes_per_layer(target)
    textures = _mtex_names(data)
    texture_id = _texture_id_by_name(data, texture)
    if texture_id is None:
        raise agents.ToolError(
            f"Текстуры '{texture}' нет в MTEX тайла. Доступная палитра: "
            + "; ".join(textures)
            + ". Добавить новые текстуры в MTEX нельзя — крась только ими."
        )
    base = _mcnk_offset_base(data, list(_mcnks(data)))
    top_chunks, complete = _walk_chunks(data)
    mhdr_off = next((o for n, o, s in top_chunks if n == "MHDR"), None)
    has_mcin = any(n == "MCIN" for n, o, s in top_chunks)
    mcnk_offsets = list(_mcnks(data))
    if base is None:
        raise agents.ToolError(
            "Смещения под-чанков MCNK неоднородны — правка текстур небезопасна для этого файла."
        )

    uniform = [alpha] * alpha_size
    changed_chunks = 0
    layer_limit_chunks: list[list[int]] = []
    # Capture the scope from the original layout, then re-locate each chunk by
    # its index on every iteration: painting shifts later chunks' positions.
    scope: list[tuple[int, int]] = []
    for mcnk_off in mcnk_offsets:
        index_x, index_y = struct.unpack_from("<II", data, mcnk_off + 8 + 4)
        if chunk_ix is not None and (index_x, index_y) != (chunk_ix, chunk_iy):
            continue
        if center_x is not None:
            pos_x, pos_y, _ = struct.unpack_from("<fff", data, mcnk_off + 8 + 0x68)
            if not _chunk_in_scope(pos_x, pos_y, center_x, center_y, radius):
                continue
        scope.append((index_x, index_y))
    for index_x, index_y in scope:
        mcnk_off = _find_mcnk_by_index(data, index_x, index_y)
        if mcnk_off is None:
            continue
        try:
            changed = _paint_texture_on_chunk(
                data, mcnk_off, texture_id, uniform, remove_layer, alpha_size,
                mhdr_off, base, has_mcin,
            )
        except agents.ToolError:
            raise
        if changed:
            changed_chunks += 1
        else:
            current = _mcly_layers(data, mcnk_off)
            if (
                not remove_layer
                and all(layer["texture_id"] != texture_id for layer in current)
                and len(current) >= _MCNK_MAX_LAYERS
            ):
                layer_limit_chunks.append([index_x, index_y])
    if changed_chunks == 0 and not layer_limit_chunks:
        raise agents.ToolError(
            "Ничего не изменено: ни один чанк в scope не подошёл "
            "(слои уже в нужном состоянии, либо scope пуст)."
        )
    if dry_run:
        return (
            f"DRY RUN (no files changed): '{target.relative_to(WORKSPACE_DIR).as_posix()}' "
            f"would repaint '{texture}' (alpha={alpha}"
            + (", remove" if remove_layer else "")
            + f") on {changed_chunks} chunk(s)."
            + (f" Skipped (4-layer limit): {layer_limit_chunks[:8]}." if layer_limit_chunks else "")
        )
    if changed_chunks:
        result = _edited_path(target, out)
        store_adt_bytes(result, data)
    else:
        result = target
    message = (
        f"Saved '{result.relative_to(WORKSPACE_DIR).as_posix()}': texture '{texture}' "
        + ("removed from " if remove_layer else f"painted with alpha={alpha} on ")
        + f"{changed_chunks} chunk(s)."
    )
    if layer_limit_chunks:
        message += (
            f" Skipped (already 4 texture layers, remove one first): "
            f"{layer_limit_chunks[:8]}."
        )
    message += (
        " The previous version was automatically backed up (restore via restore_backup)."
        + _post_edit_suffix(result, None)
    )
    return message


@agents.tool(model_access="direct")
async def adt_texture_autopaint(
    path: str,
    rules: str,
    chunk_ix: int | None = None,
    chunk_iy: int | None = None,
    center_x: float | None = None,
    center_y: float | None = None,
    radius: float | None = None,
    out: str | None = None,
    dry_run: bool = False,
) -> str:
    """Auto-paint an ADT per 8x8 cell by terrain height and slope (3.3.5 unsplit).
    rules = JSON list, each {"texture": <MTEX filename>, "min_height"?, "max_height"?,
    "min_slope_deg"?, "max_slope_deg"?}; FIRST matching rule wins, cells matching no
    rule show the base texture. Heights are absolute Z (yard), slope in degrees
    (0=flat, >45=cliff). Use adt_info height range to pick thresholds. Whole tile or
    chunk_ix/chunk_iy or center+radius scope. dry_run=true predicts without writing."""
    target = _resolve(path)
    data = bytearray(_load_adt(target))
    _require_finite(center_x=center_x, center_y=center_y, radius=radius)
    _validate_chunk_scope(chunk_ix, chunk_iy)
    alpha_size = _alpha_bytes_per_layer(target)
    try:
        parsed = json.loads(rules) if isinstance(rules, str) else rules
    except json.JSONDecodeError as exc:
        raise agents.ToolError(f"rules is not valid JSON: {exc}")
    if not isinstance(parsed, list) or not parsed:
        raise agents.ToolError("rules must be a non-empty JSON list")
    textures = _mtex_names(data)
    rule_list: list[dict[str, object]] = []
    for i, rule in enumerate(parsed):
        if not isinstance(rule, dict) or "texture" not in rule:
            raise agents.ToolError(f"rules[{i}] must be an object with 'texture'")
        texture_id = _texture_id_by_name(data, str(rule["texture"]))
        if texture_id is None:
            raise agents.ToolError(
                f"rules[{i}]: текстуры '{rule['texture']}' нет в MTEX тайла. Палитра: "
                + "; ".join(textures)
            )
        rule_list.append({
            "texture_id": texture_id,
            "min_height": rule.get("min_height"),
            "max_height": rule.get("max_height"),
            "min_slope": rule.get("min_slope_deg"),
            "max_slope": rule.get("max_slope_deg"),
        })

    base = _mcnk_offset_base(data, list(_mcnks(data)))
    top_chunks, complete = _walk_chunks(data)
    mhdr_off = next((o for n, o, s in top_chunks if n == "MHDR"), None)
    has_mcin = any(n == "MCIN" for n, o, s in top_chunks)
    mcnk_offsets = list(_mcnks(data))
    if base is None:
        raise agents.ToolError(
            "Смещения под-чанков MCNK неоднородны — правка текстур небезопасна для этого файла."
        )

    def rule_matches(rule: dict[str, object], height: float, slope: float) -> bool:
        if rule["min_height"] is not None and height < float(rule["min_height"]):
            return False
        if rule["max_height"] is not None and height > float(rule["max_height"]):
            return False
        if rule["min_slope"] is not None and slope < float(rule["min_slope"]):
            return False
        if rule["max_slope"] is not None and slope > float(rule["max_slope"]):
            return False
        return True

    used_ids = sorted({int(rule["texture_id"]) for rule in rule_list})
    changed_chunks = 0
    painted_cells_total = 0
    skipped_no_terrain = 0
    total_cells_in_scope = 0
    # Capture the scope from the original layout, then re-locate each chunk by
    # its index on every iteration: painting shifts later chunks' positions.
    scope: list[tuple[int, int]] = []
    for mcnk_off in mcnk_offsets:
        index_x, index_y = struct.unpack_from("<II", data, mcnk_off + 8 + 4)
        if chunk_ix is not None and (index_x, index_y) != (chunk_ix, chunk_iy):
            continue
        if center_x is not None:
            pos_x, pos_y, _ = struct.unpack_from("<fff", data, mcnk_off + 8 + 0x68)
            if not _chunk_in_scope(pos_x, pos_y, center_x, center_y, radius):
                continue
        scope.append((index_x, index_y))
    for index_x, index_y in scope:
        mcnk_off = _find_mcnk_by_index(data, index_x, index_y)
        if mcnk_off is None:
            skipped_no_terrain += 1
            continue
        stats = _chunk_cell_stats(data, mcnk_off)
        if stats is None:
            skipped_no_terrain += 1
            continue
        if alpha_size == _ALPHA_BIG:
            texels_per_cell = 8
        else:
            texels_per_cell = 1
        # Per rule-texture layer: 255 where a cell matched, 0 elsewhere.
        cell_choice: list[int | None] = []
        for cell in range(64):
            height, slope = stats[cell]
            choice = None
            for rule in rule_list:
                if rule_matches(rule, height, slope):
                    choice = int(rule["texture_id"])
                    break
            cell_choice.append(choice)
        painted_cells_total += sum(1 for c in cell_choice if c is not None)
        changed = False
        # Only create alpha layers for textures at least one cell actually chose;
        # a never-chosen texture would just waste one of the 4 layer slots.
        matched_ids = {c for c in cell_choice if c is not None}
        for texture_id in sorted(matched_ids):
            if alpha_size == _ALPHA_BIG:
                values = [0] * _ALPHA_BIG
                for cell in range(64):
                    if cell_choice[cell] != texture_id:
                        continue
                    row0, col0 = divmod(cell, 8)
                    for r in range(texels_per_cell):
                        row_start = (row0 * 8 + r) * 64
                        for c in range(texels_per_cell):
                            values[row_start + col0 * 8 + c] = 255
            else:
                values = [255 if cell_choice[cell] == texture_id else 0 for cell in range(64)]
            chunk_changed = _paint_texture_on_chunk(
                data, mcnk_off, texture_id, values, False, alpha_size,
                mhdr_off, base, has_mcin,
            )
            changed = changed or chunk_changed
        if changed:
            changed_chunks += 1
    if changed_chunks == 0:
        raise agents.ToolError(
            "Ничего не покрашено: ни одна ячейка не совпала с правилами "
            "(сверь min/max_height с adt_info и уклоны с adt_terrain_report)."
        )
    summary = (
        f"{'DRY RUN (no files changed): ' if dry_run else ''}"
        f"'{target.relative_to(WORKSPACE_DIR).as_posix()}' autopainted by {len(rule_list)} rule(s): "
        f"{changed_chunks} chunk(s), {painted_cells_total} of "
        f"{len(scope) * 64} cells matched."
    )
    if skipped_no_terrain:
        summary += f" {skipped_no_terrain} chunk(s) skipped (no terrain data)."
    if dry_run:
        return summary
    result = _edited_path(target, out)
    store_adt_bytes(result, data)
    return (
        summary
        + " Saved '"
        + result.relative_to(WORKSPACE_DIR).as_posix()
        + "'. The previous version was automatically backed up (restore via restore_backup)."
        + _post_edit_suffix(result, None)
    )


@agents.tool(model_access="direct")
async def adt_water_report(path: str) -> dict[str, object]:
    """Report water data of an ADT (3.3.5 unsplit or split root) per chunk: MCNK water flag,
    legacy MCLQ levels, MH2O instances (layers, liquid type, level min/max, water cells), and
    flag/data mismatches that hide water in the client or crash it.
    Read-only diagnosis - run it before any water fix (this tool does not write)."""
    target = _resolve(path)
    data = _load_adt(target)
    has_mh2o = "MH2O" in [n for n, _, _ in _chunks(data)]

    chunks: list[dict[str, object]] = []
    flag_no_sub = 0
    sub_no_flag = 0
    conflict = 0
    for mcnk_off in _mcnks(data):
        flags, index_x, index_y, _n = struct.unpack_from("<IIII", data, mcnk_off + 8)
        mclq_off, mclq_size = _find_subchunk(data, mcnk_off, "MCLQ")
        flagged = bool(flags & 0x4)
        if not flagged and mclq_off is None:
            continue
        entry: dict[str, object] = {"chunk": [index_x, index_y], "water_flag": flagged}
        if mclq_off is not None:
            entry["mclq_size"] = mclq_size
            if mclq_size >= 8:
                wmin, wmax = struct.unpack_from("<ff", data, mclq_off + 8)
                entry["water_level_min"] = round(wmin, 2)
                entry["water_level_max"] = round(wmax, 2)
        if flagged and mclq_off is None:
            flag_no_sub += 1
            entry["problem"] = "MCNK water flag set but no MCLQ subchunk - client shows no water here"
        if mclq_off is not None and not flagged:
            sub_no_flag += 1
            entry["problem"] = "MCLQ data present but MCNK water flag clear - water invisible in the client"
        if flagged and has_mh2o:
            conflict += 1
            entry["problem"] = (
                "MH2O also present in this ADT while this chunk uses MCLQ - "
                "MCLQ/MH2O conflict can hide water or crash the client"
            )
        chunks.append(entry)

    mh2o = _mh2o_summary(data) if has_mh2o else None
    problems = [str(c["problem"]) for c in chunks if "problem" in c]
    result = {
        "file": target.relative_to(WORKSPACE_DIR).as_posix(),
        "mh2o_present": has_mh2o,
        "water_chunks": len(chunks),
        "flag_without_data": flag_no_sub,
        "data_without_flag": sub_no_flag,
        "mh2o_mclq_conflict_chunks": conflict,
        "chunks": chunks[:64],
        "problems": problems if problems else ["no water flag conflicts detected"],
    }
    if mh2o is not None:
        result["mh2o"] = mh2o
        result["water_note"] = (
            "Вода хранится в новом формате (MH2O, см. mh2o). Её уровни и форму моими инструментами "
            "править нельзя - меняй их в Noggit Red (Water tool). Другие плитки не проверяй."
        )
    return result


def _mh2o_summary(data: bytes) -> dict[str, object] | None:
    """Read-only parse of MH2O (wowdev ADT/v18): 256 directory entries of 12 bytes
    (ofs_instance, instance_count, ofs_attributes, offsets relative to MH2O data start),
    then 24-byte instances (u16 liquid_type, u16 liquid_object_or_lvf, f32 min/max level,
    u8 x/y/width/height, u32 ofs_exists_bitmap, u32 ofs_vertex_data)."""
    for name, offset, size in _chunks(data):
        if name != "MH2O":
            continue
        base = offset + 8
        if size < 256 * 12 or base + 256 * 12 > len(data):
            return {"error": f"MH2O too small ({size} bytes) - skipped"}
        entries: list[dict[str, object]] = []
        total_layers = 0
        total_cells = 0
        for i in range(256):
            ofs_inst, count, _ofs_attr = struct.unpack_from("<III", data, base + i * 12)
            if ofs_inst == 0 or count == 0 or count > 32:
                continue
            for layer in range(count):
                inst_base = base + ofs_inst + layer * 24
                if inst_base + 24 > len(data) or not 0 < ofs_inst < size:
                    break
                liquid_type, _lvf, hmin, hmax, xo, yo, w, h, ofs_exists, _ofs_vertex = struct.unpack_from(
                    "<HHff4BII", data, inst_base
                )
                cells = 0
                if ofs_exists and 0 < ofs_exists < size and base + ofs_exists + 8 <= len(data):
                    bitmap = struct.unpack_from("<Q", data, base + ofs_exists)[0]
                    cells = bin(bitmap).count("1")
                entries.append({
                    "chunk": [i % 16, i // 16],
                    "liquid_type": liquid_type,
                    "level_min": round(hmin, 2),
                    "level_max": round(hmax, 2),
                    "rect": [xo, yo, w, h],
                    "water_cells": cells,
                })
                total_layers += 1
                total_cells += cells
        return {
            "layers_total": total_layers,
            "water_cells_total": total_cells,
            "layers": entries[:64],
            "truncated": len(entries) > 64,
        }
    return None


_WATER_TYPE_MASK = 0x4 | 0x8 | 0x10 | 0x20


# ---------------------------------------------------------------------------
# Texture coverage QA, shadow maps, tile-border checks
# ---------------------------------------------------------------------------

def _tex_mtex_names(data: bytes) -> list[str]:
    for name, offset, size in _chunks(data):
        if name == "MTEX" and size:
            return [s.decode("utf-8", "replace") for s in data[offset + 8:offset + 8 + size].split(b"\x00") if s]
    return []


@agents.tool(model_access="direct")
async def adt_texture_qa(path: str) -> dict[str, object]:
    """Quality-check texture layers of an ADT tile WITHOUT editing it: chunks without
    texture layers (render as black/green holes in the client), textureIds outside MTEX,
    missing/broken MCAL alpha maps, degenerate alpha (a blend layer that is all-zero or
    all-opaque), and suspicious MTEX entries. Run it after texture painting or after
    big terrain edits, and before shipping files to the user; fix with adt_paint_texture."""
    target = _resolve(path)
    data = _load_adt(target)
    mtex = _tex_mtex_names(data)
    alpha_size = _alpha_bytes_per_layer(Path(str(target)))
    issues: list[dict[str, object]] = []
    degenerate: list[dict[str, object]] = []
    issues_total = 0
    for mcnk_off in _mcnks(data):
        index_x, index_y = struct.unpack_from("<II", data, mcnk_off + 8 + 4)
        chunk_key = [index_x, index_y]
        layers = _mcly_layers(data, mcnk_off)
        if not layers and mtex:
            issues_total += 1
            issues.append({"chunk": chunk_key, "issue": "no texture layers - renders as a hole"})
            continue
        for i, layer in enumerate(layers):
            tid = layer["texture_id"]
            if tid >= len(mtex):
                issues_total += 1
                issues.append({"chunk": chunk_key, "issue": f"layer {i}: textureId {tid} outside MTEX ({len(mtex)})"})
        mcly_ofs = struct.unpack_from("<I", data, mcnk_off + 8 + 0x24)[0]
        mcal = _find_subchunk(data, mcnk_off, "MCAL")
        needs_alpha = any(
            i > 0 and (l["flags"] & _MCLY_USE_ALPHA) for i, l in enumerate(layers)
        )
        if needs_alpha and (mcly_ofs == 0 or mcal[0] is None or mcal[1] == 0):
            issues_total += 1
            issues.append({"chunk": chunk_key, "issue": "blend layers present but MCAL is missing"})
            continue
        alphas = _read_mcal_alphas(data, mcnk_off, alpha_size) if mcly_ofs else None
        if alphas:
            for ai, values in enumerate(alphas):
                non_zero = sum(1 for v in values if v > 2)
                share = non_zero / len(values)
                if share < 0.005:
                    degenerate.append({
                        "chunk": chunk_key, "layer": ai + 1,
                        "kind": "all-zero alpha (layer never visible)",
                    })
                elif share > 0.995:
                    degenerate.append({
                        "chunk": chunk_key, "layer": ai + 1,
                        "kind": "all-opaque alpha (layer fully covers the base)",
                    })
    bad_names = [t for t in mtex if not t.lower().endswith(".blp")]
    ok = issues_total == 0 and not bad_names
    return {
        "file": target.relative_to(WORKSPACE_DIR).as_posix(),
        "verdict": "ok" if ok else "texture issues found - repaint with adt_paint_texture",
        "mtex_count": len(mtex),
        "issues_total": issues_total,
        "issues": issues[:40],
        "degenerate_alpha_count": len(degenerate),
        "degenerate_alpha": degenerate[:20],
        "suspicious_mtex_names": bad_names,
    }


@agents.tool(model_access="direct")
async def adt_fix_shadows(path: str) -> str:
    """Clear stale MCSH shadow maps of an ADT tile (3.3.5 unsplit or split root). After
    big terrain edits the old shadows no longer match the new heights and render as
    hard black patches in the client; zeroing them removes the patches (terrain becomes
    evenly lit; Noggit can bake fresh shadows later). Edits in place (previous version
    auto-backed up). Verify with adt_check."""
    target = _resolve(path)
    data = bytearray(_load_adt(target))
    cleared = 0
    for mcnk_off in _mcnks(data):
        sh = _find_subchunk(data, mcnk_off, "MCSH")
        if sh[0] is None or sh[1] <= 8:
            continue
        payload = sh[0] + 8
        if any(data[payload:payload + sh[1] - 8]):
            data[payload:payload + sh[1] - 8] = b"\x00" * (sh[1] - 8)
            cleared += 1
    if cleared == 0:
        return "Shadow maps are already empty - nothing to clear."
    _recalc_mcnr(data)
    store_adt_bytes(target, data)
    return (
        f"Cleared stale shadow maps in {cleared} chunk(s) of "
        f"'{target.relative_to(WORKSPACE_DIR).as_posix()}'. Black patches from outdated "
        "shadows are gone; the previous version was auto-backed up."
    )


def _tile_border_max_gap(tile_a: bytes, side_a: str, tile_b: bytes, side_b: str) -> float:
    """Max height gap between the facing outer-edge vertices of two ADT tiles."""

    def edge(data: bytes, side: str) -> dict[int, list[float]]:
        out: dict[int, list[float]] = {}
        for mcnk_off in _mcnks(data):
            ix, iy = struct.unpack_from("<II", data, mcnk_off + 8 + 4)
            _px, _py, pz = struct.unpack_from("<fff", data, mcnk_off + 8 + 0x68)
            grid = _mcvt_outer_grid(data, mcnk_off)
            if grid is None:
                continue
            if side == "e" and ix == 15:
                key, vals = iy, [grid[r][8] for r in range(9)]
            elif side == "w" and ix == 0:
                key, vals = iy, [grid[r][0] for r in range(9)]
            elif side == "s" and iy == 15:
                key, vals = ix, [grid[8][c] for c in range(9)]
            elif side == "n" and iy == 0:
                key, vals = ix, [grid[0][c] for c in range(9)]
            else:
                continue
            out[key] = [pz + v for v in vals]
        return out

    a, b = edge(tile_a, side_a), edge(tile_b, side_b)
    worst = 0.0
    for key, vals in a.items():
        other = b.get(key)
        if not other:
            continue
        for x, y in zip(vals, other):
            worst = max(worst, abs(x - y))
    return worst


def _border_mismatch_note(result: Path) -> str:
    """After a terrain edit, warn when the edited tile's outer borders no longer
    match neighbouring tiles loaded in the workspace - the visible 'hanging skirt'
    artifact at tile boundaries."""
    try:
        match = re.match(r"(.+)_(\d+)_(\d+)\.adt$", result.name)
        if not match:
            return ""
        map_name, tx, ty = match.group(1), int(match.group(2)), int(match.group(3))
        folder = result.parent
        edited = _load_adt(result)
        worst = 0.0
        for dx, dy, side_a, side_b in (
            (-1, 0, "w", "e"), (1, 0, "e", "w"), (0, -1, "n", "s"), (0, 1, "s", "n"),
        ):
            neighbor = folder / f"{map_name}_{tx + dx}_{ty + dy}.adt"
            if not neighbor.is_file() or neighbor == result:
                continue
            gap = _tile_border_max_gap(edited, side_a, _load_adt(neighbor), side_b)
            worst = max(worst, gap)
        if worst <= 1.0:
            return ""
        return (
            f" IMPORTANT: this tile's borders now mismatch neighbouring tiles by up to "
            f"{worst:.1f} yd - in the client this shows as a 'hanging skirt' of ragged terrain "
            "at the tile edge. Run adt_fix_seams with a pattern covering this tile AND its "
            "neighbours (e.g. a wildcard) to re-align the shared border vertices."
        )
    except Exception:
        return ""


def _tile_max_height(data: bytes) -> float:
    """Highest absolute terrain vertex of a loaded ADT (full 145-value MCVT grids)."""
    best = -10**9
    for mcnk_off in _mcnks(data):
        _px, _py, pos_z = struct.unpack_from("<fff", data, mcnk_off + 8 + 0x68)
        cvt_off, _ = _find_subchunk(data, mcnk_off, "MCVT")
        if cvt_off is None:
            continue
        rel = struct.unpack_from("<145f", data, cvt_off + 8)
        best = max(best, max(pos_z + v for v in rel))
    return best


def _isolated_peak_note(result: Path, dry_stats: dict | None) -> str:
    """Warn when the edit lifted the tile far above every neighbour: a lone spike
    that stops at the tile borders - a real landform continues into them, so the
    same shaping must be extended there (and seams/WDL redone afterwards)."""
    # Isolation is a property of the CURRENT terrain, not of the last edit's
    # delta: a small touch-up on an already-lone peak must warn all the same.
    try:
        match = re.match(r"(.+)_(\d+)_(\d+)\.adt$", result.name)
        if not match:
            return ""
        map_name, tx, ty = match.group(1), int(match.group(2)), int(match.group(3))
        folder = result.parent
        edited_max = _tile_max_height(_load_adt(result))
        neighbours: list[tuple[str, float]] = []
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                if dx == 0 and dy == 0:
                    continue
                nb = folder / f"{map_name}_{tx + dx}_{ty + dy}.adt"
                if not nb.is_file():
                    continue
                neighbours.append((nb.name, _tile_max_height(_load_adt(nb))))
        if not neighbours:
            return ""
        highest_nb = max(h for _, h in neighbours)
        if edited_max - highest_nb <= 80:
            return ""
        ranked = ", ".join(n for n, _ in sorted(neighbours, key=lambda x: -x[1])[:3])
        return (
            f" IMPORTANT: this tile's highest point is now {round(edited_max - highest_nb)} yd "
            "above every neighbouring tile - the raised peak stands alone and will look like a "
            "detached dome in the client. A mountain does not end at a tile border: apply the "
            f"same shaping passes to the neighbouring tiles that carry the landform (highest: "
            f"{ranked}), then redo seams and WDL."
        )
    except Exception:
        return ""


def _water_status_note(result: Path) -> str:
    """After a terrain edit, report the tile's actual MH2O water state so the model
    reports measured facts instead of inventing 'water is fixed'."""
    try:
        data = _load_adt(result)
        mh2o = _mh2o_summary(data)
        if mh2o is None:
            return ""
        layers = mh2o.get("layers") or []
        if not layers:
            return ""
        terrain: dict[tuple[int, int], float] = {}
        for mcnk_off in _mcnks(data):
            index_x, index_y = struct.unpack_from("<II", data, mcnk_off + 8 + 4)
            grid = _mcvt_outer_grid(data, mcnk_off)
            if grid is None:
                continue
            _px, _py, pos_z = struct.unpack_from("<fff", data, mcnk_off + 8 + 0x68)
            terrain[(index_x, index_y)] = min(pos_z + v for row in grid for v in row)
        visible = buried = 0
        for layer in layers:
            chunk = layer.get("chunk")
            level = layer.get("level_max") or 0.0
            tmin = terrain.get((chunk[0], chunk[1]))
            if tmin is None:
                continue
            if level > tmin:
                visible += 1
            else:
                buried += 1
        if visible:
            return (
                f" Water: {visible} of {len(layers)} MH2O layer(s) sit above the terrain "
                f"(will render), {buried} buried - details: adt_water_diagnose."
            )
        return (
            f" Water: all {len(layers)} MH2O layer(s) are BELOW the terrain - the client "
            "draws none of them (ocean layers buried under a mountain are stock-normal). "
            "Never claim water is fixed without running adt_water_diagnose."
        )
    except Exception:
        return ""


@agents.tool(model_access="direct")
async def adt_water_diagnose(path: str) -> dict[str, object]:
    """Diagnose why water in an ADT tile is invisible or flickers in the game client:
    compares every MH2O water layer (level, cells) with the actual terrain heights of
    the same chunks. Statuses: 'buried' - the whole water plane is BELOW the terrain
    (terrain min is above the water level), so the client never draws it; 'partially
    buried' - only some terrain dips below the water level; 'floating' - water above
    all terrain; 'ok' - normal depth. Water itself (MH2O levels) can NOT be edited by
    these tools: to fix buried water, LOWER the lakebed terrain instead (adt_adjust_terrain
    preset=flatten_to below the water level, target only the reported chunks), or edit
    water levels manually in Noggit Red Water tool. Read-only check."""
    target = _resolve(path)
    data = _load_adt(target)
    mh2o = _mh2o_summary(data)
    if mh2o is None:
        return {
            "file": target.relative_to(WORKSPACE_DIR).as_posix(),
            "mh2o_present": False,
            "verdict": "no MH2O water data in this tile - use adt_water_report for MCLQ water",
        }
    terrain: dict[tuple[int, int], tuple[float, float]] = {}
    for mcnk_off in _mcnks(data):
        index_x, index_y = struct.unpack_from("<II", data, mcnk_off + 8 + 4)
        grid = _mcvt_outer_grid(data, mcnk_off)
        if grid is None:
            continue
        # MCVT heights are relative to the MCNK base position; make them absolute.
        _px, _py, pos_z = struct.unpack_from("<fff", data, mcnk_off + 8 + 0x68)
        flat = [pos_z + v for row in grid for v in row]
        terrain[(index_x, index_y)] = (min(flat), max(flat))
    layers: list[dict[str, object]] = []
    buried = partially = floating = ok = 0
    for entry in mh2o.get("layers", []):  # type: ignore[union-attr]
        chunk = tuple(entry["chunk"])  # type: ignore[index]
        tmin, tmax = terrain.get(chunk, (None, None))
        if tmin is None:
            continue
        lvl_min = float(entry["level_min"])  # type: ignore[index]
        lvl_max = float(entry["level_max"])  # type: ignore[index]
        depth = round(lvl_max - tmin, 2)
        if tmin > lvl_max:
            status = "buried"
            buried += 1
        elif tmax <= lvl_min:
            status = "floating"
            floating += 1
        elif tmin > lvl_min:
            status = "partially buried"
            partially += 1
        else:
            status = "ok"
            ok += 1
        if len(layers) < 64:
            layers.append({
                "chunk": list(chunk),
                "water_level": lvl_max,
                "terrain_min": round(tmin, 2),
                "terrain_max": round(tmax, 2),
                "max_depth_yards": depth,
                "water_cells": entry["water_cells"],
                "status": status,
            })
    total = buried + partially + floating + ok
    if total == 0:
        verdict = "no water layers with readable terrain data"
    elif buried + partially > 0:
        verdict = (
            f"{buried + partially} of {total} water layer(s) are at or below the terrain - "
            "the client draws NO water there. Fix: lower the lakebed terrain in the listed "
            "chunks below the water level (adt_adjust_terrain preset=flatten_to), or edit "
            "the water level in Noggit Red Water tool."
        )
    else:
        verdict = "water levels are above terrain - water should render"
    return {
        "file": target.relative_to(WORKSPACE_DIR).as_posix(),
        "mh2o_present": True,
        "layers_total": mh2o.get("layers_total"),  # type: ignore[union-attr]
        "layers": layers,
        "buried_layers": buried,
        "partially_buried_layers": partially,
        "floating_layers": floating,
        "ok_layers": ok,
        "verdict": verdict,
    }


@agents.tool(model_access="direct")
async def adt_fix_water_flags(path: str, out: str | None = None) -> str:
    """Fix MCNK water flag / MCLQ data mismatches in an ADT (3.3.5 unsplit or split root) -
    the usual cause of water visible in Noggit but missing in the client (and vice versa).
    If a chunk has MCLQ data but no water flag, sets the River flag (0x4).
    If a chunk claims water but has no MCLQ data, clears its water-type bits (River/Ocean/Magma/Slime) -
    EXCEPT in files with MH2O water, where MCLQ absence is normal and clearing could hide real water.
    Does not touch MH2O, ofsMCLQ or sizeLiquid. Edits the file in place (same name; the previous version is auto-backed up and restorable via restore_backup) unless 'out' is given.
    Run adt_water_report first; verify with adt_check afterwards."""
    target = _resolve(path)
    data = bytearray(_load_adt(target))
    has_mh2o = any(name == "MH2O" for name, _, _ in _chunks(bytes(data)))

    flag_added = 0
    flag_cleared = 0
    touched_chunks: list[list[int]] = []
    for mcnk_off in _mcnks(data):
        flags = struct.unpack_from("<I", data, mcnk_off + 8)[0]
        index_x, index_y = struct.unpack_from("<II", data, mcnk_off + 8 + 4)
        mclq_off, _mclq_size = _find_subchunk(data, mcnk_off, "MCLQ")
        claimed = bool(flags & _WATER_TYPE_MASK)
        if mclq_off is not None and not claimed:
            struct.pack_into("<I", data, mcnk_off + 8, flags | 0x4)
            flag_added += 1
            touched_chunks.append([index_x, index_y])
        elif mclq_off is None and claimed and not has_mh2o:
            struct.pack_into("<I", data, mcnk_off + 8, flags & ~_WATER_TYPE_MASK)
            flag_cleared += 1
            touched_chunks.append([index_x, index_y])

    if flag_added == 0 and flag_cleared == 0:
        if has_mh2o:
            raise agents.ToolError(
                "Вода в этом файле хранится в новом формате (MH2O): флаги чинить не нужно. "
                "Уровень воды правится инструментом adt_add_water (mode='set', level=<высота>, "
                "chunk_ix/chunk_iy или scope), удалить воду - adt_add_water(mode='remove'). "
                "Сначала adt_water_report, затем adt_add_water с нужным уровнем. "
                "Do NOT run more water diagnostics on other tiles."
            )
        raise agents.ToolError(
            "nothing to fix: no flag/data mismatches found (run adt_water_report for details)"
        )
    result = _edited_path(target, out)
    store_adt_bytes(result, data)
    return (
        f"Saved '{result.relative_to(WORKSPACE_DIR).as_posix()}' "
        f"(water flag set on {flag_added} chunks, cleared on {flag_cleared}; "
        f"chunks: {touched_chunks[:64]}). "
        "The previous version was automatically backed up (restore via restore_backup). Verify with adt_check and test in the client."
    )


_MCVT_OFFSETS: list[tuple[float, float]] = []
# MCVT index i -> (d_pos_x, d_pos_y) of the vertex in world yards. VERIFIED
# against stock tiles and header positions: MCVT rows (i // 17) run along the
# world X axis (row 8 touches the -X neighbour chunk), columns (i % 17 <= 8)
# run along world Y (column 8 touches the -Y neighbour). Swapping the axes
# here mirrors the sampled world position inside every chunk and desyncs any
# world-space transform at tile borders (seams).
for _k in range(9):
    for _col in range(9):
        _MCVT_OFFSETS.append((-_k * _MCVT_UNIT, -_col * _MCVT_UNIT))
    if _k < 8:
        for _col in range(8):
            _MCVT_OFFSETS.append(((-_k - 0.5) * _MCVT_UNIT, (-_col - 0.5) * _MCVT_UNIT))

_MCVT_NEIGHBOR_PAIRS: list[tuple[int, int]] = []
for _i, (_x1, _y1) in enumerate(_MCVT_OFFSETS):
    for _j in range(_i + 1, len(_MCVT_OFFSETS)):
        _x2, _y2 = _MCVT_OFFSETS[_j]
        if (
            abs(abs(_x1 - _x2) - _MCVT_UNIT) < 0.01 and abs(_y1 - _y2) < 0.01
        ) or (
            abs(abs(_y1 - _y2) - _MCVT_UNIT) < 0.01 and abs(_x1 - _x2) < 0.01
        ):
            _MCVT_NEIGHBOR_PAIRS.append((_i, _j))


def _require_finite(**named: float | None) -> None:
    for name, value in named.items():
        if value is not None and not math.isfinite(value):
            raise agents.ToolError(
                f"parameter '{name}' must be a finite number (got {value})"
            )


def _validate_chunk_scope(chunk_ix: int | None, chunk_iy: int | None) -> None:
    if (chunk_ix is None) != (chunk_iy is None):
        raise agents.ToolError("chunk_ix and chunk_iy must be passed together")
    if chunk_ix is not None and not (0 <= chunk_ix <= 15 and 0 <= chunk_iy <= 15):
        raise agents.ToolError("chunk_ix/chunk_iy must be within 0..15")


def _world_bounds_hint(data: bytes) -> str:
    """Self-correcting hint for 'no vertices in scope' errors: the tile's real
    world-coordinate rectangle (from MCNK header positions) with its center, plus
    the tile-name -> world-coords formula. Models keep multiplying the tile indices
    by 533.33 instead of going the opposite direction - this unblocks them."""
    xs: list[float] = []
    ys: list[float] = []
    for mcnk_off in _mcnks(data):
        pos_x, pos_y, _ = struct.unpack_from("<fff", data, mcnk_off + 8 + 0x68)
        xs.append(pos_x)
        ys.append(pos_y)
    if not xs:
        return ""
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    return (
        f"Этот файл в мировых координатах покрывает X {x0:.0f}..{x1:.0f}, Y {y0:.0f}..{y1:.0f}; "
        f"его центр ≈ ({(x0 + x1) / 2:.0f}, {(y0 + y1) / 2:.0f}) - вызови ещё раз с center_x/center_y внутри этой области. "
        "Пересчёт из имени тайла <карта>_<row>_<col>: X = (32 - col - 0.5) * 533.33, "
        "Y = (32 - row - 0.5) * 533.33 (тайл 32_17 -> центр ≈ (7733, -267)); "
        "НЕ умножай номер строки/столбца на 533 - оси идут в обратную сторону."
    )


def _edit_mcnk_heights(
    data: bytearray,
    mcnk_off: int,
    transform,
    mutate: bool = True,
    dry_stats: dict | None = None,
) -> int:
    cvt_off, cvt_size = _find_subchunk(data, mcnk_off, "MCVT")
    if cvt_off is None:
        return 0
    if cvt_size < 145 * 4:
        raise agents.ToolError(
            f"MCVT subchunk is too small ({cvt_size} bytes, expected {145 * 4}) - file is corrupt"
        )
    if cvt_off + 8 + 145 * 4 > len(data):
        raise agents.ToolError("MCVT выходит за пределы файла - файл усечён")
    pos_x, pos_y, pos_z = struct.unpack_from("<fff", data, mcnk_off + 8 + 0x68)
    changed = 0
    for i in range(145):
        value_off = cvt_off + 8 + i * 4
        (value,) = struct.unpack_from("<f", data, value_off)
        off_a, off_b = _MCVT_OFFSETS[i]
        new_value = transform(value, pos_x + off_a, pos_y + off_b, pos_z)
        if new_value != value:
            if mutate:
                struct.pack_into("<f", data, value_off, new_value)
            changed += 1
            if dry_stats is not None:
                delta = new_value - value
                if dry_stats.get("delta_min") is None:
                    dry_stats["delta_min"] = delta
                else:
                    dry_stats["delta_min"] = min(dry_stats["delta_min"], delta)
                if dry_stats.get("delta_max") is None:
                    dry_stats["delta_max"] = delta
                else:
                    dry_stats["delta_max"] = max(dry_stats["delta_max"], delta)
    return changed


@agents.tool(model_access="direct")
async def adt_adjust_terrain(
    path: str,
    mode: str,
    amount: float,
    center_x: float | None = None,
    center_y: float | None = None,
    radius: float | None = None,
    chunk_ix: int | None = None,
    chunk_iy: int | None = None,
    out: str | None = None,
    dry_run: bool = False,
) -> str:
    """Edit terrain heights of a WotLK 3.3.5 ADT; edits the file in place (same name; the previous version is auto-backed up and restorable via restore_backup) unless 'out' is given.
    mode: "shift" (amount<0 lowers), "dome" (raise toward center fading to 0 at radius), "bowl" (lower), "flatten_to" (set absolute Z=amount).
    Scope: center_x/center_y + radius (world coords; from tile name <map>_<row>_<col>:
    X = (32 - col - 0.5) * 533.33, Y = (32 - row - 0.5) * 533.33, e.g. 32_17 -> (7733, -267)), or chunk_ix/chunk_iy (0-15), or neither = whole tile.
    dry_run: true = predict the change (chunks, vertices, height delta range) and change NOTHING; use it for big edits before applying.
    Verify with adt_check afterwards.
    """
    target = _resolve(path)
    data = bytearray(_load_adt(target))
    mode = mode.strip().lower()
    if mode not in ("shift", "dome", "bowl", "flatten_to"):
        raise agents.ToolError(f"unknown mode '{mode}'; use shift, dome, bowl or flatten_to")
    _require_finite(amount=amount, center_x=center_x, center_y=center_y, radius=radius)
    if mode in ("dome", "bowl") and (
        center_x is None or center_y is None or radius is None or radius <= 0
    ):
        raise agents.ToolError("modes 'dome'/'bowl' need center_x, center_y and a radius > 0")
    _validate_chunk_scope(chunk_ix, chunk_iy)

    def transform(value: float, pos_x: float, pos_y: float, pos_z: float) -> float:
        if mode == "shift":
            return value + amount
        if mode == "flatten_to":
            return amount - pos_z
        if mode in ("dome", "bowl"):
            if center_x is None or center_y is None or radius is None or radius <= 0:
                raise agents.ToolError("modes 'dome'/'bowl' need center_x, center_y and radius")
            dist = ((pos_x - center_x) ** 2 + (pos_y - center_y) ** 2) ** 0.5
            factor = max(0.0, 1.0 - dist / radius)
            return value + amount * factor if mode == "dome" else value - amount * factor
        raise agents.ToolError(
            f"unknown mode '{mode}'; use shift, dome, bowl or flatten_to"
        )

    changed_chunks = 0
    changed_vertices = 0
    dry_stats: dict = {"delta_min": None, "delta_max": None}
    for mcnk_off in _mcnks(data):
        if chunk_ix is not None and chunk_iy is not None:
            chunk_index_x, chunk_index_y = struct.unpack_from("<II", data, mcnk_off + 8 + 4)
            if chunk_index_x != chunk_ix or chunk_index_y != chunk_iy:
                continue
        pos_x, pos_y, _ = struct.unpack_from("<fff", data, mcnk_off + 8 + 0x68)
        changed = _edit_mcnk_heights(
            data, mcnk_off, transform, mutate=not dry_run, dry_stats=dry_stats
        )
        if changed:
            changed_chunks += 1
            changed_vertices += changed

    if changed_vertices == 0:
        raise agents.ToolError(
            "nothing changed: no matching chunks with height data in scope. "
            + _world_bounds_hint(data)
        )
    if dry_run:
        return (
            f"DRY RUN (no files changed): '{target.relative_to(WORKSPACE_DIR).as_posix()}' "
            f"would be updated: {changed_chunks} chunks, {changed_vertices} vertices, "
            f"height delta range [{dry_stats['delta_min']:.2f} .. {dry_stats['delta_max']:.2f}] yards. "
            "Re-run with dry_run=false to apply (the file will be auto-backed up)."
        )
    _recalc_mcnr(data)
    result = _edited_path(target, out)
    store_adt_bytes(result, data)
    return (
        f"Saved '{result.relative_to(WORKSPACE_DIR).as_posix()}' "
        f"({changed_chunks} chunks, {changed_vertices} vertices updated). "
        "The previous version was automatically backed up (restore via restore_backup). "
        "Then test in the client."
        + _post_edit_suffix(result, dry_stats)
    )


_MCNK_OFFSET_FIELDS = (0x14, 0x18, 0x1C, 0x20, 0x24, 0x2C, 0x58, 0x60, 0x74, 0x78)
_MHDR_OFFSET_FIELDS = tuple(range(0x04, 0x30, 4))
_MCNK_N_DOODAD_REFS = 0x10
_MCNK_N_WMO_REFS = 0x38
_MCNK_OFS_MCRF = 0x20
_CHUNK_SIZE = TILE_SIZE / 16.0
_MCRF_FALLBACK_NOTE = (
    "MCRF update skipped (unexpected file layout) - if the object crossed a chunk border "
    "it may not render; check with adt_check or adt_verify_edit."
)


def _mcnk_geometry(data: bytes) -> list[tuple[int, int, int, float, float]]:
    out = []
    for mcnk_off in _mcnks(data):
        index_x, index_y = struct.unpack_from("<II", data, mcnk_off + 8 + 4)
        pos_x, pos_y, _pos_z = struct.unpack_from("<fff", data, mcnk_off + 8 + 0x68)
        out.append((mcnk_off, index_x, index_y, pos_x, pos_y))
    return out


def _chunks_at_point(geom, x: float, y: float):
    exact = [g for g in geom if g[3] - _CHUNK_SIZE <= x < g[3] and g[4] - _CHUNK_SIZE <= y < g[4]]
    if exact:
        return exact
    nearest = min(
        geom,
        key=lambda g: abs((g[3] - _CHUNK_SIZE / 2) - x) + abs((g[4] - _CHUNK_SIZE / 2) - y),
    )
    return [nearest]


def _chunks_overlapping(geom, box):
    lo_x, lo_y, hi_x, hi_y = box
    hits = [
        g for g in geom
        if lo_x < g[3] and hi_x > g[3] - _CHUNK_SIZE and lo_y < g[4] and hi_y > g[4] - _CHUNK_SIZE
    ]
    if hits:
        return hits
    center_x, center_y = (lo_x + hi_x) / 2, (lo_y + hi_y) / 2
    nearest = min(
        geom,
        key=lambda g: abs((g[3] - _CHUNK_SIZE / 2) - center_x)
        + abs((g[4] - _CHUNK_SIZE / 2) - center_y),
    )
    return [nearest]


def _find_mcnk_by_index(data: bytes, index_x: int, index_y: int) -> int | None:
    for mcnk_off in _mcnks(data):
        if struct.unpack_from("<II", data, mcnk_off + 8 + 4) == (index_x, index_y):
            return mcnk_off
    return None


def _placement_index(data: bytes, chunk_name: str, entry_size: int, unique_id: int) -> int | None:
    di = 0
    for name, offset, size in _chunks(data):
        if name != chunk_name:
            continue
        count = size // entry_size
        for i in range(count):
            if struct.unpack_from("<I", data, offset + 8 + i * entry_size + 4)[0] == unique_id:
                return di + i
        di += count
    return None


def _mcnk_offset_base(data: bytes, mcnk_offsets) -> int | None:
    """Derive whether MCNK header subchunk offsets are relative to the MCNK magic (0)
    or to the 0x80-byte header (8), verified against ofsMCVT of every chunk that has one."""
    base = None
    for mcnk_off in mcnk_offsets:
        declared_cvt = struct.unpack_from("<I", data, mcnk_off + 8 + 0x14)[0]
        if declared_cvt == 0:
            continue
        cvt_off, _cvt_size = _find_subchunk(data, mcnk_off, "MCVT")
        if cvt_off is None:
            continue
        if mcnk_off + declared_cvt == cvt_off:
            current = 0
        elif mcnk_off + 8 + declared_cvt == cvt_off:
            current = 8
        else:
            return None
        if base is None:
            base = current
        elif base != current:
            return None
    return base


def _mcnk_payload_end(data: bytes, mcnk_off: int) -> int:
    end = mcnk_off + 8 + 0x80
    last = None
    for name, off, size in _subchunks(data, mcnk_off):
        last = off + 8 + size
        if name == "MCNR" and size == 435:
            last += 13
    return last if last is not None else end


def _fix_mcin_after_insert(data: bytearray, insert_abs: int, mcnk_off: int, delta: int) -> None:
    for name, offset, size in _chunks(data):
        if name != "MCIN":
            continue
        for i in range(size // 16):
            ptr = offset + 8 + i * 16
            entry_off = struct.unpack_from("<I", data, ptr)[0]
            if entry_off == mcnk_off:
                entry_size = struct.unpack_from("<I", data, ptr + 4)[0]
                struct.pack_into("<I", data, ptr + 4, entry_size + delta)
            elif entry_off >= insert_abs:
                struct.pack_into("<I", data, ptr, entry_off + delta)
        return


def _fix_offsets_after_insert(
    data: bytearray,
    mcnk_offsets,
    mhdr_off: int | None,
    base: int,
    insert_abs: int,
    delta: int,
) -> None:
    for mcnk_off in mcnk_offsets:
        if mcnk_off >= insert_abs:
            continue
        for field in _MCNK_OFFSET_FIELDS:
            value = struct.unpack_from("<I", data, mcnk_off + 8 + field)[0]
            if value and mcnk_off + base + value >= insert_abs:
                struct.pack_into("<I", data, mcnk_off + 8 + field, value + delta)
    if mhdr_off is not None:
        for field in _MHDR_OFFSET_FIELDS:
            value = struct.unpack_from("<I", data, mhdr_off + 8 + field)[0]
            if value and mhdr_off + 8 + value >= insert_abs:
                struct.pack_into("<I", data, mhdr_off + 8 + field, value + delta)


def _mcrf_read(data: bytes, mcnk_off: int):
    """Return (mcrf_off, mcrf_size, n_doo, n_wmo, entries) or (None, 0, 0, 0, []) when
    the chunk has no MCRF; None sentinel for corrupt sizes is signalled via entries=None."""
    mcrf_off, mcrf_size = _find_subchunk(data, mcnk_off, "MCRF")
    n_doo = struct.unpack_from("<I", data, mcnk_off + 8 + _MCNK_N_DOODAD_REFS)[0]
    n_wmo = struct.unpack_from("<I", data, mcnk_off + 8 + _MCNK_N_WMO_REFS)[0]
    if mcrf_off is None:
        return None, 0, n_doo, n_wmo, []
    if mcrf_size % 4:
        return mcrf_off, mcrf_size, n_doo, n_wmo, None
    entries = list(struct.unpack_from(f"<{mcrf_size // 4}I", data, mcrf_off + 8))
    return mcrf_off, mcrf_size, n_doo, n_wmo, entries


def _mcrf_remove_ref(data: bytearray, mcnk_off: int, di: int, is_doodad: bool) -> bool | None:
    """Size-preserving removal: True = removed, False = not referenced here,
    None = corrupt layout (caller falls back)."""
    mcrf_off, mcrf_size, n_doo, n_wmo, entries = _mcrf_read(data, mcnk_off)
    if mcrf_off is None:
        return False
    if entries is None or len(entries) < n_doo + n_wmo:
        return None
    sec_start = 0 if is_doodad else n_doo
    sec_len = n_doo if is_doodad else n_wmo
    section = entries[sec_start:sec_start + sec_len]
    if di not in section:
        return False
    section.remove(di)
    entries = entries[:sec_start] + section + entries[sec_start + sec_len:]
    entries.append(di)
    struct.pack_into(f"<{len(entries)}I", data, mcrf_off + 8, *entries)
    if is_doodad:
        struct.pack_into("<I", data, mcnk_off + 8 + _MCNK_N_DOODAD_REFS, n_doo - 1)
    else:
        struct.pack_into("<I", data, mcnk_off + 8 + _MCNK_N_WMO_REFS, n_wmo - 1)
    return True


def _mcrf_add_ref(
    data: bytearray,
    mcnk_off: int,
    di: int,
    is_doodad: bool,
    base: int | None,
    mhdr_off: int | None,
    has_mcin: bool,
) -> bool:
    """Add a ref: junk-slot reuse (size-preserving) when possible, otherwise grow the
    MCRF payload and fix all dependent offsets (MCNK subchunk offsets, MHDR, MCIN).
    False = growth not safe (caller falls back)."""
    mcrf_off, mcrf_size, n_doo, n_wmo, entries = _mcrf_read(data, mcnk_off)
    if entries is None or (mcrf_off is not None and len(entries) < n_doo + n_wmo):
        return False
    pos = n_doo if is_doodad else n_doo + n_wmo
    junk = len(entries) - n_doo - n_wmo
    if di in entries[pos:pos + (n_doo if is_doodad else n_wmo)]:
        return True
    if junk > 0:
        entries.insert(pos, di)
        entries.pop()
        if is_doodad:
            n_doo += 1
        else:
            n_wmo += 1
        struct.pack_into(f"<{len(entries)}I", data, mcrf_off + 8, *entries)
        if is_doodad:
            struct.pack_into("<I", data, mcnk_off + 8 + _MCNK_N_DOODAD_REFS, n_doo)
        else:
            struct.pack_into("<I", data, mcnk_off + 8 + _MCNK_N_WMO_REFS, n_wmo)
        return True
    if base is None or not has_mcin:
        return False
    declared = struct.unpack_from("<I", data, mcnk_off + 4)[0]
    entries_write_off: int
    if mcrf_off is None:
        payload_end = _mcnk_payload_end(data, mcnk_off)
        if declared != payload_end - mcnk_off - 8:
            return False
        n_doo = 0
        n_wmo = 0
        insert_abs = payload_end
        delta = 12
        data[insert_abs:insert_abs] = b"FRCM" + struct.pack("<II", 4, di)
        struct.pack_into("<I", data, mcnk_off + 4, declared + delta)
        struct.pack_into("<I", data, mcnk_off + 8 + _MCNK_OFS_MCRF, insert_abs - mcnk_off - base)
        entries = [di]
        entries_write_off = insert_abs + 8
    else:
        entries_write_off = mcrf_off + 8
        insert_abs = mcrf_off + 8 + pos * 4
        delta = 4
        data[insert_abs:insert_abs] = struct.pack("<I", di)
        struct.pack_into("<I", data, mcrf_off + 4, mcrf_size + delta)
        struct.pack_into("<I", data, mcnk_off + 4, declared + delta)
        entries = entries[:pos] + [di] + entries[pos:]
    if is_doodad:
        n_doo += 1
        struct.pack_into("<I", data, mcnk_off + 8 + _MCNK_N_DOODAD_REFS, n_doo)
    else:
        n_wmo += 1
        struct.pack_into("<I", data, mcnk_off + 8 + _MCNK_N_WMO_REFS, n_wmo)
    struct.pack_into(f"<{len(entries)}I", data, entries_write_off, *entries)
    _fix_mcin_after_insert(data, insert_abs, mcnk_off, delta)
    mcnk_offsets = list(_mcnks(bytes(data)))
    _fix_offsets_after_insert(data, mcnk_offsets, mhdr_off, base, insert_abs, delta)
    return True


def _mcnk_layout_state(data: bytes):
    _tops, complete = _walk_chunks(data)
    keys = []
    for mcnk_off in _mcnks(data):
        index_x, index_y = struct.unpack_from("<II", data, mcnk_off + 8 + 4)
        keys.append((index_x, index_y))
    return len(keys), sorted(keys), complete


@agents.tool(model_access="direct")
async def adt_coord_audit(path: str) -> dict[str, object]:
    """Detect which coordinate-axis order THIS real ADT file uses (never guess from docs).
    Compares MDDF/MODF placement positions and bounds against the chunks that actually
    reference them via MCRF, and MCNK header positions against the tile grid. Run it ONCE
    per map before trusting object moves or world-coordinate edits; if the verdict is not
    'up_last', do not trust object/area tools on this map and report to the user."""
    target = _resolve(path)
    data = _load_adt(target)
    try:
        geom = _mcnk_geometry(data)
    except agents.ToolError as exc:
        raise agents.ToolError(f"cannot audit coordinates: {exc}")
    if not geom:
        raise agents.ToolError("no MCNK chunks - not an editable ADT")

    tile_match = None
    parts = target.stem.rsplit("_", 2)
    if len(parts) == 3 and parts[1].lstrip("-").isdigit() and parts[2].lstrip("-").isdigit():
        tile_match = (int(parts[1]), int(parts[2]))
    col_ok = row_ok = mcnk_checked = 0
    if tile_match is not None:
        row, col = tile_match
        for _mcnk_off, _ix, _iy, px, py in geom:
            mcnk_checked += 1
            if -TILE_SIZE - 0.5 < px - (32 - col) * TILE_SIZE <= 0.5:
                col_ok += 1
            if -TILE_SIZE - 0.5 < py - (32 - row) * TILE_SIZE <= 0.5:
                row_ok += 1

    refs_by_chunk: dict[tuple[int, int], set[int]] = {}
    for mcnk_off, ix, iy, _px, _py in geom:
        mcrf_off, mcrf_size, n_doo, _n_wmo, entries = _mcrf_read(data, mcnk_off)
        if mcrf_off is not None and entries is not None:
            refs_by_chunk[(ix, iy)] = set(entries[:n_doo])

    placements: list[tuple[int, tuple[float, float, float]]] = []
    for name, offset, size in _chunks(data):
        if name != "MDDF":
            continue
        for i in range(size // 36):
            base = offset + 8 + i * 36
            pos = struct.unpack_from("<fff", data, base + 8)
            placements.append((i, pos))

    hyp_names = {
        "up_last": "slots (0,1) horizontal, slot 2 = height (project convention)",
        "z_middle": "slots (0,2) horizontal, slot 1 = height",
        "up_last_chunk_swap": "up_last but MCNK pos axes swapped",
        "z_middle_chunk_swap": "z_middle but MCNK pos axes swapped",
    }
    scores = {k: 0 for k in hyp_names}
    scored = 0
    for di, pos in placements:
        ref_chunks = {key for key, refs in refs_by_chunk.items() if di in refs}
        if not ref_chunks:
            continue
        scored += 1
        candidates = {
            "up_last": {(g[1], g[2]) for g in geom if _chunk_contains(g[3], g[4], pos[0], pos[1])},
            "z_middle": {(g[1], g[2]) for g in geom if _chunk_contains(g[3], g[4], pos[0], pos[2])},
            "up_last_chunk_swap": {
                (g[2], g[1]) for g in geom if _chunk_contains(g[3], g[4], pos[0], pos[1])
            },
            "z_middle_chunk_swap": {
                (g[2], g[1]) for g in geom if _chunk_contains(g[3], g[4], pos[0], pos[2])
            },
        }
        for key, cand in candidates.items():
            if ref_chunks <= cand:
                scores[key] += 1

    best = max(scores, key=lambda k: scores[k])
    if scored == 0 or scores[best] == 0:
        verdict = "cannot determine: no MDDF placements with MCRF references in this tile"
        confident = False
    elif scores[best] < scored:
        verdict = (
            f"mixed evidence: best hypothesis '{best}' explains {scores[best]} of {scored} "
            "placements - no single axis order fits"
        )
        confident = False
    else:
        verdict = f"'{best}' fits all {scored} referenced placements"
        confident = True
        if best != "up_last":
            verdict += (
                " - DO NOT trust adt_edit_doodads/adt_edit_wmos axis semantics or "
                "world-coordinate edits on this map until the mapping is fixed"
            )

    return {
        "file": target.relative_to(WORKSPACE_DIR).as_posix(),
        "mcnk_axis_check": (
            {
                "pos_x_matches_tile_col": f"{col_ok}/{mcnk_checked}",
                "pos_y_matches_tile_row": f"{row_ok}/{mcnk_checked}",
            }
            if tile_match is not None and mcnk_checked
            else "file name has no _row_col suffix - skipped"
        ),
        "placements_checked": scored,
        "hypotheses": {hyp_names[k]: scores[k] for k in hyp_names if scored},
        "verdict": verdict,
        "confident": confident,
        "note": (
            "This decides the real axis order from the file itself. Run once per map "
            "(the order is the same for every tile of a map)."
        ),
    }


def _chunk_contains(px: float, py: float, x: float, y: float) -> bool:
    return px - _CHUNK_SIZE <= x < px and py - _CHUNK_SIZE <= y < py


def _update_object_chunk_refs(
    data: bytearray,
    chunk_name: str,
    unique_id: int,
    old_pos,
    new_pos,
) -> str:
    """Update per-chunk MCRF refs after an object move. MDDF refs live in the chunk
    containing the new position; MODF refs in every chunk intersecting the (moved)
    bounds. Works on a copy and commits only if the file layout stays consistent."""
    is_doodad = chunk_name == "MDDF"
    probe = bytearray(data)
    try:
        geom = _mcnk_geometry(probe)
    except agents.ToolError:
        return _MCRF_FALLBACK_NOTE
    if not geom:
        return _MCRF_FALLBACK_NOTE
    lo_x = min(g[3] for g in geom) - _CHUNK_SIZE
    hi_x = max(g[3] for g in geom)
    lo_y = min(g[4] for g in geom) - _CHUNK_SIZE
    hi_y = max(g[4] for g in geom)
    if is_doodad:
        inside = lo_x <= new_pos[0] <= hi_x and lo_y <= new_pos[1] <= hi_y
    else:
        b_lo_x, b_lo_y, b_hi_x, b_hi_y = new_pos
        inside = b_lo_x < hi_x and b_hi_x > lo_x and b_lo_y < hi_y and b_hi_y > lo_y
    if not inside:
        return (
            "MCRF not updated: the object moved outside this tile - cross-tile moves are "
            "not supported by adt_edit tools; the placement may not render."
        )
    if is_doodad:
        old_targets = _chunks_at_point(geom, old_pos[0], old_pos[1])
        new_targets = _chunks_at_point(geom, new_pos[0], new_pos[1])
    else:
        old_targets = _chunks_overlapping(geom, old_pos)
        new_targets = _chunks_overlapping(geom, new_pos)
    old_keys = {(g[1], g[2]) for g in old_targets}
    new_keys = {(g[1], g[2]) for g in new_targets}
    to_remove = sorted(old_keys - new_keys)
    to_add = sorted(new_keys - old_keys)
    if not to_remove and not to_add:
        return ""
    entry_size = 36 if is_doodad else 64
    di = _placement_index(probe, chunk_name, entry_size, unique_id)
    if di is None:
        return _MCRF_FALLBACK_NOTE
    state_before = _mcnk_layout_state(probe)
    base = _mcnk_offset_base(probe, [g[0] for g in geom])
    mhdr_off = next((off for name, off, _s in _chunks(probe) if name == "MHDR"), None)
    has_mcin = any(name == "MCIN" for name, _o, _s in _chunks(probe))
    changed: list[str] = []
    for index_x, index_y in to_remove:
        mcnk_off = _find_mcnk_by_index(probe, index_x, index_y)
        if mcnk_off is None:
            return _MCRF_FALLBACK_NOTE
        removed = _mcrf_remove_ref(probe, mcnk_off, di, is_doodad)
        if removed is None:
            return _MCRF_FALLBACK_NOTE
        if removed:
            changed.append(f"removed from chunk [{index_x},{index_y}]")
    for index_x, index_y in to_add:
        mcnk_off = _find_mcnk_by_index(probe, index_x, index_y)
        if mcnk_off is None:
            return _MCRF_FALLBACK_NOTE
        if not _mcrf_add_ref(probe, mcnk_off, di, is_doodad, base, mhdr_off, has_mcin):
            return _MCRF_FALLBACK_NOTE
        changed.append(f"added to chunk [{index_x},{index_y}]")
    if _mcnk_layout_state(probe) != state_before:
        return _MCRF_FALLBACK_NOTE
    data[:] = probe
    return "MCRF refs updated: " + ", ".join(changed) + "."


def _edit_objects(
    data: bytearray,
    chunk_name: str,
    entry_size: int,
    unique_id: int,
    delta_pos: tuple[float, float, float] | None,
    delta_rot: tuple[float, float, float] | None,
    new_scale: float | None,
) -> tuple[int, float, str]:
    found = 0
    first_pos = None
    first_base = None
    first_old = None
    for name, offset, size in _chunks(bytes(data)):
        if name != chunk_name or len(bytes(data[offset + 8:offset + 8 + size])) % entry_size:
            continue
        payload_start = offset + 8
        count = size // entry_size
        for i in range(count):
            base = payload_start + i * entry_size
            entry_unique_id = struct.unpack_from("<I", data, base + 4)[0]
            if entry_unique_id != unique_id:
                continue
            found += 1
            if first_pos is None:
                first_pos = struct.unpack_from("<fff", data, base + 8)
                first_base = base
                if delta_pos is not None:
                    if chunk_name == "MDDF":
                        first_old = tuple(first_pos)
                    else:
                        lo_x, lo_y, _lo_z = struct.unpack_from("<fff", data, base + 0x20)
                        hi_x, hi_y, _hi_z = struct.unpack_from("<fff", data, base + 0x2C)
                        first_old = (lo_x, lo_y, hi_x, hi_y)
            if delta_pos is not None:
                x, y, z = struct.unpack_from("<fff", data, base + 8)
                struct.pack_into(
                    "<fff", data, base + 8, x + delta_pos[0], y + delta_pos[1], z + delta_pos[2]
                )
                if chunk_name == "MODF":
                    for field_off in (0x20, 0x2C):
                        bx, by, bz = struct.unpack_from("<fff", data, base + field_off)
                        struct.pack_into(
                            "<fff", data, base + field_off,
                            bx + delta_pos[0], by + delta_pos[1], bz + delta_pos[2],
                        )
            if delta_rot is not None:
                a, b, c = struct.unpack_from("<fff", data, base + 20)
                struct.pack_into(
                    "<fff", data, base + 20, a + delta_rot[0], b + delta_rot[1], c + delta_rot[2]
                )
            if new_scale is not None and chunk_name == "MDDF":
                scale_raw = int(round(new_scale * 1024))
                if not 0 < scale_raw < 0x10000:
                    raise agents.ToolError("scale must be within (0, 64)")
                struct.pack_into("<H", data, base + 32, scale_raw)
    if found == 0:
        raise agents.ToolError(
            f"no {'M2 doodad' if chunk_name == 'MDDF' else 'WMO'} placement with unique_id="
            f"{unique_id}; run adt_info to list placements"
        )
    ref_note = ""
    if first_old is not None and first_base is not None:
        if chunk_name == "MDDF":
            new_pos = (
                first_old[0] + delta_pos[0],
                first_old[1] + delta_pos[1],
                first_old[2] + delta_pos[2],
            )
        else:
            new_pos = (
                first_old[0] + delta_pos[0],
                first_old[1] + delta_pos[1],
                first_old[2] + delta_pos[0],
                first_old[3] + delta_pos[1],
            )
        ref_note = _update_object_chunk_refs(data, chunk_name, unique_id, first_old, new_pos)
    return found, first_pos[0] if first_pos else 0.0, ref_note

@agents.tool(model_access="direct")
async def adt_edit_doodads(
    path: str,
    unique_id: int,
    move_x: float = 0.0,
    move_y: float = 0.0,
    move_z: float = 0.0,
    rotate_x: float = 0.0,
    rotate_y: float = 0.0,
    rotate_z: float = 0.0,
    scale: float | None = None,
    out: str | None = None,
) -> str:
    """Move/rotate/scale an existing M2 doodad placement in a WotLK 3.3.5 ADT by its
    unique_id (find ids with adt_info); rotations in RADIANS, not degrees (360 degrees =
    6.283 radians), scale 1.0 = normal.
    Edits the file in place (same name; previous version auto-backed up) unless 'out' is given."""
    _require_finite(move_x=move_x, move_y=move_y, move_z=move_z,
                    rotate_x=rotate_x, rotate_y=rotate_y, rotate_z=rotate_z, scale=scale)
    for name, value in (("rotate_x", rotate_x), ("rotate_y", rotate_y), ("rotate_z", rotate_z)):
        if abs(value) > 6.3:
            raise agents.ToolError(
                f"{name}={value} выглядит как градусы. Повороты задаются в РАДИАНАХ: "
                "360° = 6.283 rad, 90° = 1.571 rad, 45° = 0.785 rad. Пересчитай и повтори."
            )
    if scale is not None and (scale <= 0 or not math.isfinite(scale)):
        raise agents.ToolError("scale must be a positive finite number")
    target = _resolve(path)
    data = bytearray(_load_adt(target))
    found, _first_x, ref_note = _edit_objects(
        data, "MDDF", 36, unique_id,
        (move_x, move_y, move_z) if (move_x or move_y or move_z) else None,
        (rotate_x, rotate_y, rotate_z) if (rotate_x or rotate_y or rotate_z) else None,
        scale,
    )
    result = _edited_path(target, out)
    store_adt_bytes(result, data)
    what = []
    if move_x or move_y or move_z:
        what.append(f"moved by ({move_x}, {move_y}, {move_z})")
    if rotate_x or rotate_y or rotate_z:
        what.append(f"rotated by ({rotate_x}, {rotate_y}, {rotate_z}) rad")
    if scale is not None:
        what.append(f"scaled to {scale}")
    mcrf_note = ""
    if move_x or move_y or move_z:
        mcrf_note = f" {ref_note}" if ref_note else " MCRF references are up to date."
    return (
        f"Saved '{result.relative_to(WORKSPACE_DIR).as_posix()}': {found} M2 doodad "
        f"placement(s) with unique_id={unique_id} " + "; ".join(what) + ". "
        "The previous version was automatically backed up (restore via restore_backup). "
        f"Verify in the client.{mcrf_note}"
    )


@agents.tool(model_access="direct")
async def adt_edit_wmos(
    path: str,
    unique_id: int,
    move_x: float = 0.0,
    move_y: float = 0.0,
    move_z: float = 0.0,
    rotate_x: float = 0.0,
    rotate_y: float = 0.0,
    rotate_z: float = 0.0,
    out: str | None = None,
) -> str:
    """Move/rotate an existing WMO placement in a WotLK 3.3.5 ADT by its unique_id
    (find ids with adt_info); rotations in radians. Edits the file in place (same name;
    previous version auto-backed up) unless 'out' is given."""
    _require_finite(move_x=move_x, move_y=move_y, move_z=move_z,
                    rotate_x=rotate_x, rotate_y=rotate_y, rotate_z=rotate_z)
    target = _resolve(path)
    data = bytearray(_load_adt(target))
    found, _first_x, ref_note = _edit_objects(
        data, "MODF", 64, unique_id,
        (move_x, move_y, move_z) if (move_x or move_y or move_z) else None,
        (rotate_x, rotate_y, rotate_z) if (rotate_x or rotate_y or rotate_z) else None,
        None,
    )
    result = _edited_path(target, out)
    store_adt_bytes(result, data)
    what = []
    if move_x or move_y or move_z:
        what.append(f"moved by ({move_x}, {move_y}, {move_z})")
    if rotate_x or rotate_y or rotate_z:
        what.append(f"rotated by ({rotate_x}, {rotate_y}, {rotate_z}) rad")
    mcrf_note = ""
    if move_x or move_y or move_z:
        mcrf_note = f" {ref_note}" if ref_note else " MCRF references are up to date."
    return (
        f"Saved '{result.relative_to(WORKSPACE_DIR).as_posix()}': {found} WMO "
        f"placement(s) with unique_id={unique_id} " + "; ".join(what) + ". "
        "The previous version was automatically backed up (restore via restore_backup). "
        f"Verify in the client.{mcrf_note}"
    )


_FORMAT_FILES_DETAIL_CAP = 30


def _classify_adt(path: Path) -> dict[str, object]:
    entry: dict[str, object] = {"file": path.relative_to(WORKSPACE_DIR).as_posix()}
    try:
        data = path.read_bytes()
    except OSError as exc:
        entry["format"] = "unreadable"
        entry["detail"] = str(exc)
        return entry
    names = [name for name, _, _ in _chunks(data)]
    if "MVER" not in names:
        entry["format"] = "not_adt"
        return entry
    if "MCIN" in names and "MCNK" in names:
        entry["format"] = "unsplit_335"
        has_water = "MH2O" in names
        if not has_water:
            for mcnk_off in _mcnks(data):
                for sub, _, _ in _subchunks(data, mcnk_off):
                    if sub == "MCLQ":
                        has_water = True
                        break
                if has_water:
                    break
        entry["water"] = has_water
    elif _split_part_suffix(path):
        entry["format"] = "split_part"
        entry["water"] = "MH2O" in names
    elif "MCNK" in names:
        entry["format"] = "split_root"
        entry["water"] = "MH2O" in names
    else:
        entry["format"] = "split_root_empty"
        entry["water"] = "MH2O" in names
    return entry


@agents.tool(model_access="direct")
async def adt_detect_format(pattern: str = "*.adt") -> dict[str, object]:
    """Detect the ADT layout and what the editing tools can do with it: WotLK 3.3.5 unsplit
    (editable) and modern split ROOT files as saved natively by Noggit Red (terrain and water
    flags editable); _tex/_obj/_lod parts are NOT editable. Run FIRST on every map request
    and before any edit.
    """
    if not pattern:
        pattern = "*.adt"
    pattern = pattern.lower()
    found = [
        p for p in WORKSPACE_DIR.rglob("*")
        if p.is_file() and p.suffix.lower() == ".adt" and match_pattern(p, pattern)
    ]
    if not found and "unpacked/" in pattern:
        # The model keeps building patterns from the ZONE it was given
        # ("unpacked/icecrown/*.adt") even after copy_map_files resolved the
        # zone to its continent map; substitute the zone word in place.
        try:
            from paths_tools import resolve_zone_to_map

            def _sub_zone(m: "re.Match[str]") -> str:
                word = m.group(0)
                resolved, _note = resolve_zone_to_map(word)
                return resolved if resolved.lower() != word.lower() else word

            resolved = re.sub(r"[a-z]{4,}", _sub_zone, pattern)
        except Exception:
            resolved = pattern
        if resolved != pattern:
            found = [
                p for p in WORKSPACE_DIR.rglob("*")
                if p.is_file() and p.suffix.lower() == ".adt" and match_pattern(p, resolved)
            ]
    found.sort()
    if not found:
        all_adt = sorted(
            p for p in WORKSPACE_DIR.rglob("*")
            if p.is_file() and p.suffix.lower() == ".adt"
        )
        if all_adt:
            examples = ", ".join(
                p.relative_to(WORKSPACE_DIR).as_posix() for p in all_adt[:5]
            )
            more = "" if len(all_adt) <= 5 else f" (и ещё {len(all_adt) - 5})"
            raise agents.ToolError(
                f"Файлы .adt в workspace есть, но под паттерн '{pattern}' не попадает ни один. "
                f"Реальные файлы: {examples}{more}. "
                "Вызывай adt_detect_format с точным относительным путём из этого списка "
                "или с pattern='*.adt'. НЕ склеивай имя карты с шаблонным tile_name "
                "вида map<row>_<col> - такого файла в workspace нет."
            )
        raise agents.ToolError(
            f"No .adt files in the workspace matching '{pattern}'. "
            "If the map exists on disk: locate_map_files('<map>') then copy_map_files('<map>') "
            "brings the tiles into the workspace (unpacked/<map>). Otherwise ask the user to "
            "attach the map archive."
        )
    total = len(found)
    files_all = [_classify_adt(p) for p in found]

    counts = {
        "unsplit_335": 0, "split_root": 0, "split_root_empty": 0, "split_part": 0,
        "not_adt": 0, "unreadable": 0,
    }
    water_tiles = 0
    for f in files_all:
        fmt = str(f.get("format", "unreadable"))
        counts[fmt] = counts.get(fmt, 0) + 1
        if fmt in ("unsplit_335", "split_root", "split_root_empty", "split_part") and f.get("water"):
            water_tiles += 1
    editable = counts["unsplit_335"] + counts["split_root"]
    parts = counts["split_part"] + counts["split_root_empty"]

    if editable and parts:
        verdict = (
            f"СМЕШАННЫЙ набор: {editable} плиток редактируется (неконверченные 3.3.5 и/или "
            "root-файлы конверченной карты - родное сохранение Noggit Red), "
            f"{parts} файлов - текстуры/объекты (_tex/_obj), их НЕ редактируй и не проверяй."
        )
        state = "mixed"
    elif editable and counts["split_root"] and not counts["unsplit_335"]:
        verdict = (
            "КОНВЕРЧЕННАЯ карта (9.2.7) в родном формате Noggit Red: root-файлы содержат рельеф и воду. "
            "Рельеф, швы и флаги воды редактируются инструментами как обычно; правь root-файлы "
            "(без суффиксов _tex/_obj)."
        )
        state = "noggit_native"
    elif editable:
        verdict = (
            "НЕКОНВЕРЧЕННАЯ карта (WotLK 3.3.5). Можно свободно редактировать "
            "инструментами (adt_adjust_terrain, adt_edit_doodads/wmos, batch-инструменты)."
        )
        state = "unconverted"
    elif parts:
        verdict = (
            "Найдены только файлы текстур/объектов конверченной карты (9.2.7) без root-файлов: "
            "рельефа в них нет, редактировать нельзя. Запроси у пользователя root-файлы плиток "
            "(файлы без суффикса)."
        )
        state = "parts_only"
    else:
        verdict = (
            "ADT-файлы не распознаны ни как 3.3.5 unsplit, ни как split-ADT - уточни у "
            "пользователя, чем и когда карта конвертировалась."
        )
        state = "unknown"

    result = {
        "verdict": verdict,
        "state": state,
        "matched": total,
        "scanned": total,
        "complete": True,
        "counts": counts,
        "tiles_with_water": water_tiles,
        "files": files_all[:_FORMAT_FILES_DETAIL_CAP],
    }
    if len(files_all) > _FORMAT_FILES_DETAIL_CAP:
        result["files_truncated_note"] = (
            f"Listed only the first {_FORMAT_FILES_DETAIL_CAP} of {len(files_all)} files; "
            "counts above cover ALL files. DO NOT invent paths for tiles not shown here - "
            "re-run with a narrower pattern naming the exact tile, e.g. '*_17_34.adt'."
        )
    return result


# ---------------------------------------------------------------------------
# Water (MH2O). adt_add_water creates flat water instances for the given scope;
# MH2O water renders without MCNK water flags (verified on real northrend files).
# ---------------------------------------------------------------------------

_MH2O_DIR_ENTRY = 12
_MH2O_INSTANCE = 24


def _mh2o_chunk(data: bytes) -> tuple[int, int] | None:
    for name, offset, size in _chunks(data):
        if name == "MH2O":
            return offset, size
    return None


def _mh2o_new_slot(data: bytes) -> int:
    """Offset (relative to MH2O payload start) right after the last used instance."""
    mh2o = _mh2o_chunk(data)
    if mh2o is None:
        return 256 * _MH2O_DIR_ENTRY
    base = mh2o[0] + 8
    best = 256 * _MH2O_DIR_ENTRY
    for i in range(256):
        ofs_inst, count, _attr = struct.unpack_from("<III", data, base + i * _MH2O_DIR_ENTRY)
        if ofs_inst and count:
            best = max(best, ofs_inst + count * _MH2O_INSTANCE)
    return best


@agents.tool(model_access="direct")
async def adt_add_water(
    path: str,
    level: float,
    mode: str = "set",
    chunk_ix: int | None = None,
    chunk_iy: int | None = None,
    center_x: float | None = None,
    center_y: float | None = None,
    radius: float | None = None,
    liquid_type: int = 2,
    out: str | None = None,
    dry_run: bool = False,
) -> str:
    """Add flat water to an ADT (3.3.5 unsplit) via the MH2O chunk: 'set' fills the
    scope with a horizontal water plane at absolute Z=level; 'remove' deletes water
    instances from the scope. Scope: chunk_ix/chunk_iy (0-15), or center_x/center_y +
    radius (world coords), or neither = whole tile. liquid_type 2 = standard water
    (as on northrend coasts); other ids come from LiquidType.dbc. Water below terrain
    is hidden by the client - pick level above the terrain minimum (adt_info).
    dry_run=true predicts without writing."""
    target = _resolve(path)
    data = bytearray(_load_adt(target))
    _require_finite(level=level, center_x=center_x, center_y=center_y, radius=radius)
    _validate_chunk_scope(chunk_ix, chunk_iy)
    mode = mode.strip().lower()
    if mode not in ("set", "remove"):
        raise agents.ToolError(f"unknown mode '{mode}'; use 'set' or 'remove'")
    if mode == "set" and not -17066 < level < 17066:
        raise agents.ToolError(
            f"level={level} looks wrong: absolute water level must be within the map "
            "height range (check adt_info terrain_height_range)."
        )

    top_chunks, complete = _walk_chunks(data)
    mhdr_off = next((o for n, o, s in top_chunks if n == "MHDR"), None)

    def in_scope(ix: int, iy: int) -> bool:
        if chunk_ix is not None:
            return (ix, iy) == (chunk_ix, chunk_iy)
        if center_x is not None:
            mcnk_off = _find_mcnk_by_index(data, ix, iy)
            if mcnk_off is None:
                return False
            pos_x, pos_y, _ = struct.unpack_from("<fff", data, mcnk_off + 8 + 0x68)
            return _chunk_in_scope(pos_x, pos_y, center_x, center_y, radius)
        return True

    existing = _mh2o_chunk(bytes(data))
    scoped = [(ix, iy) for ix in range(16) for iy in range(16) if in_scope(ix, iy)]
    if not scoped:
        raise agents.ToolError(
            "Пустой scope: ни один чанк не подошёл (проверь chunk_ix/chunk_iy или "
            "center_x/center_y + radius)."
        )

    if existing is None:
        if mode == "remove":
            raise agents.ToolError(
                "В тайле нет чанка MH2O — удалять нечего (проверь adt_water_report)."
            )
        # Build a fresh MH2O: 256-entry directory + one 24-byte instance per scope chunk.
        payload = bytearray(256 * _MH2O_DIR_ENTRY)
        instances = bytearray()
        for ix, iy in scoped:
            index = iy * 16 + ix
            struct.pack_into(
                "<III", payload, index * _MH2O_DIR_ENTRY,
                256 * _MH2O_DIR_ENTRY + len(instances), 1, 0,
            )
            instances += struct.pack(
                "<HHff4BII",
                liquid_type, 0, float(level), float(level),
                0, 0, 8, 8, 0, 0,
            )
        payload += instances
        # Insert right after MHDR so every later absolute pointer shifts by len(chunk).
        insert_abs = mhdr_off + 8 + struct.unpack_from("<I", data, mhdr_off + 4)[0]
        chunk_bytes = b"O2HM" + struct.pack("<I", len(payload)) + bytes(payload)
        mcnk_offsets = list(_mcnks(bytes(data)))
        base = _mcnk_offset_base(data, mcnk_offsets) or 0
        has_mcin = any(n == "MCIN" for n, o, s in top_chunks)
        _replace_range(
            data, insert_abs, insert_abs, chunk_bytes,
            mcnk_offsets[0], mcnk_offsets, mhdr_off, base, has_mcin,
        )
        # Point MHDR.mh2o (field 0x28) at the new chunk. Like every MHDR offset
        # (verified on real northrend files), it points at the chunk MAGIC,
        # relative to the MHDR payload start.
        struct.pack_into("<I", data, mhdr_off + 8 + 0x28, insert_abs - (mhdr_off + 8))
        touched = len(scoped)
        if dry_run:
            return (
                f"DRY RUN (no files changed): would create MH2O in "
                f"'{target.relative_to(WORKSPACE_DIR).as_posix()}' with {touched} flat "
                f"water chunk(s) at level {level:.2f}."
            )
        result = _edited_path(target, out)
        store_adt_bytes(result, data)
        return (
            f"Saved '{result.relative_to(WORKSPACE_DIR).as_posix()}': MH2O создан, "
            f"{touched} чанк(ов) с плоской водой на уровне {level:.2f}. "
            "Вода ниже рельефа не видна — сверись с adt_info. "
            "The previous version was automatically backed up (restore via restore_backup)."
            + _post_edit_suffix(result, None)
        )

    # MH2O exists: rewrite instances for scope chunks in place (file size stays).
    mhdr_payload_off = existing[0] + 8
    changed = 0
    for ix, iy in scoped:
        index = iy * 16 + ix
        dir_ptr = mhdr_payload_off + index * _MH2O_DIR_ENTRY
        ofs_inst, count, _attr = struct.unpack_from("<III", data, dir_ptr)
        if mode == "remove":
            if ofs_inst == 0 or count == 0:
                continue
            struct.pack_into("<III", data, dir_ptr, 0, 0, 0)
            changed += 1
            continue
        if ofs_inst and count > 1:
            continue  # multi-layer water: leave to Noggit Red
        if not ofs_inst or count == 0:
            struct.pack_into("<III", data, dir_ptr, _mh2o_new_slot(bytes(data)), 1, 0)
        inst_ptr = mhdr_payload_off + struct.unpack_from("<I", data, dir_ptr)[0]
        if inst_ptr + _MH2O_INSTANCE > len(data):
            continue
        struct.pack_into(
            "<HHff4BII", data, inst_ptr,
            liquid_type, 0, float(level), float(level),
            0, 0, 8, 8, 0, 0,
        )
        changed += 1
    if changed == 0:
        raise agents.ToolError(
            "Ничего не изменено: в scope нет чанков с водой MH2O (или вода многослойная - "
            "её правь в Noggit Red). Сверься с adt_water_report."
        )
    if dry_run:
        return (
            f"DRY RUN (no files changed): would {mode} water on {changed} chunk(s) "
            f"in '{target.relative_to(WORKSPACE_DIR).as_posix()}' at level {level:.2f}."
        )
    result = _edited_path(target, out)
    store_adt_bytes(result, data)
    verb = "вода удалена" if mode == "remove" else f"уровень воды выставлен {level:.2f}"
    return (
        f"Saved '{result.relative_to(WORKSPACE_DIR).as_posix()}': {verb} "
        f"на {changed} чанк(ов) (MH2O отредактирован на месте). "
        "The previous version was automatically backed up (restore via restore_backup)."
        + _post_edit_suffix(result, None)
    )
