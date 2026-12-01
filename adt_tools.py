"""Binary ADT (WotLK 3.3.5 unsplit) inspection and editing tools.

All edits only modify float/int fields in place (chunk sizes never change), so every
offset in the file stays valid. Output is always written to a new file - the original
is never overwritten. Two ADT layouts are supported: WotLK 3.3.5 unsplit (MCIN + 256
MCNK) and modern split ROOT files as saved natively by Noggit Red (256 top-level MCNK
chunks with real size fields, no MCIN - terrain and water flags live in the root).
_tex/_obj/_lod part files hold textures/placements and are rejected with a clear error.
"""

import math
import random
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
    """Write ADT bytes and drop the stale cache entry for that path."""
    path.write_bytes(bytes(data))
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


_MCNK_SUBCHUNKS = {"MCVT", "MCNR", "MCLY", "MCRF", "MCAL", "MCSH", "MCSE", "MCLQ", "MTFX"}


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
        offset += 8 + size


def _find_subchunk(data: bytes, mcnk_off: int, wanted: str):
    for name, offset, size in _subchunks(data, mcnk_off):
        if name == wanted:
            return offset, size
    return None, 0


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
    if water_chunks_mclq and "MH2O" in [n for n, _, _ in _chunks(data)]:
        warnings.append(
            "both MH2O and MCLQ water present; MCLQ flag mismatch can crash the client"
        )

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
    return [heights[k * 9:(k + 1) * 9] for k in range(9)]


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
    """Quality-check the terrain geometry of an ADT tile WITHOUT editing it: single-vertex
    spikes (needles), unnaturally steep cliff walls, and slope distribution (3.3.5 unsplit
    or split root). Run it after terrain edits (adt_adjust_terrain / adt_batch_terrain /
    adt_fix_seams) BEFORE answering the user; fix reported issues with adt_adjust_terrain
    (shift / flatten_to) and re-run this check until clean."""
    target = _resolve(path)
    data = _load_adt(target)

    spikes: list[dict[str, object]] = []
    spikes_total = 0
    cliff_edges = 0
    worst_cliffs: list[dict[str, object]] = []
    total_edges = 0

    for mcnk_off in _mcnks(data):
        index_x, index_y = struct.unpack_from("<II", data, mcnk_off + 8 + 4)
        grid = _mcvt_outer_grid(data, mcnk_off)
        if grid is None:
            continue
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
    ok = spikes_total == 0 and cliff_share < 5.0
    return {
        "file": target.relative_to(WORKSPACE_DIR).as_posix(),
        "verdict": "ok" if ok else "issues found - fix them with adt_adjust_terrain",
        "spikes_total": spikes_total,
        "spikes": spikes,
        "cliff_edges": cliff_edges,
        "cliff_edge_share_percent": cliff_share,
        "worst_cliffs": worst_cliffs,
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


@agents.tool(model_access="direct")
async def adt_shape_terrain(
    path: str,
    preset: str,
    center_x: float,
    center_y: float,
    radius: float,
    height: float,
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
    center_x/center_y/radius: area in world yards (same convention as adt_adjust_terrain):
    1 chunk = 33.33 yards, 1 tile = 533.33 yards, so radius=100 covers ~3 chunks around the center.
    noise: 0..1 amount of natural unevenness (0 = perfectly smooth). terrace: 0 or 2..10 -
    quantize the shape into N stylized steps (Warcraft plateaus/canyons). seed: any int,
    different seeds give different natural variations.
    Typical workflow: adt_terrain_report first, shape here, then adt_terrain_qa,
    adt_erode for weathering, adt_check; run wdl_sync_from_adt after big height changes."""
    target = _resolve(path)
    data = bytearray(_load_adt(target))
    _require_finite(center_x=center_x, center_y=center_y, radius=radius, height=height, noise=noise)
    if radius <= 0:
        raise agents.ToolError("radius must be > 0")
    if not 0 <= noise <= 1:
        raise agents.ToolError("noise must be within 0..1")
    preset = preset.strip().lower()
    if preset not in ("peak", "hill", "plateau", "canyon"):
        raise agents.ToolError(f"unknown preset '{preset}'; use peak, hill, plateau or canyon")
    if terrace and not 2 <= terrace <= 10:
        raise agents.ToolError("terrace must be 0 (off) or within 2..10")

    def profile(dist: float) -> float:
        falloff = max(0.0, 1.0 - dist / radius)
        if falloff <= 0:
            return 0.0
        nx, ny = center_x / 50.0 + seed * 0.13, center_y / 50.0 - seed * 0.31
        if preset == "peak":
            ridge = _ridged_noise(nx + dist * 0.05, ny + dist * 0.05, seed)
            value = height * pow(falloff, 1.4) * (1.0 - noise * (1.0 - ridge))
        elif preset == "hill":
            wobble = 1.0 + noise * (2.0 * _value_noise(nx + dist * 0.08, ny, seed) - 1.0)
            value = height * falloff * falloff * wobble
        elif preset == "plateau":
            value = height * _smoothstep(falloff * 2.2)
        else:
            value = -height * _smoothstep(falloff * 1.6)
        if terrace:
            step = height / terrace
            value = round(value / step) * step
        return value

    def transform(value: float, pos_x: float, pos_y: float, pos_z: float) -> float:
        dist = math.dist((pos_x, pos_y), (center_x, center_y))
        if dist >= radius:
            return value
        w = _smoothstep(max(0.0, 1.0 - dist / radius)) ** 0.5
        return value + profile(dist) * w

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
            "nothing changed: the shape area has no vertices (check center_x/center_y/radius)"
        )
    if dry_run:
        return (
            f"DRY RUN (no files changed): '{target.relative_to(WORKSPACE_DIR).as_posix()}' "
            f"would be updated: {changed_chunks} chunks, {changed_vertices} vertices, "
            f"height delta range [{dry_stats['delta_min']:.2f} .. {dry_stats['delta_max']:.2f}] yards. "
            "Re-run with dry_run=false to apply (the file will be auto-backed up)."
        )
    result = _edited_path(target, out)
    store_adt_bytes(result, data)
    return (
        f"Saved '{result.relative_to(WORKSPACE_DIR).as_posix()}' "
        f"(preset={preset}, height={height}, noise={noise}, terrace={terrace}; "
        f"{changed_chunks} chunks, {changed_vertices} vertices updated). "
        "The previous version was automatically backed up. Next steps: adt_terrain_qa {\"path\": "
        f"\"{result.relative_to(WORKSPACE_DIR).as_posix()}\"}}, then adt_check {{\"path\": "
        f"\"{result.relative_to(WORKSPACE_DIR).as_posix()}\"}}."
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
    result = _edited_path(target, out)
    store_adt_bytes(result, data)
    return (
        f"Saved '{result.relative_to(WORKSPACE_DIR).as_posix()}' "
        f"({changed_vertices} vertices weathered, {seams_before} border mismatches averaged). "
        "The previous version was automatically backed up. Next steps: adt_terrain_qa {\"path\": "
        f"\"{result.relative_to(WORKSPACE_DIR).as_posix()}\"}}, then adt_check {{\"path\": "
        f"\"{result.relative_to(WORKSPACE_DIR).as_posix()}\"}}; if heights changed a lot, "
        "run wdl_sync_from_adt."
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
                "Вода в этом файле хранится в новом формате (MH2O): ничего чинить не нужно. Уровни и "
                "форму воды моими инструментами править нельзя - меняй их в Noggit Red (Water tool) "
                "на плитке '" + target.name + "'. "
                "Do NOT run more water diagnostics on other tiles - write the final answer now."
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
for _k in range(9):
    for _col in range(9):
        _MCVT_OFFSETS.append((-_col * _MCVT_UNIT, -_k * _MCVT_UNIT))
    if _k < 8:
        for _col in range(8):
            _MCVT_OFFSETS.append(((-_col - 0.5) * _MCVT_UNIT, (-_k - 0.5) * _MCVT_UNIT))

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
    Scope: center_x/center_y + radius (world coords), or chunk_ix/chunk_iy (0-15), or neither = whole tile.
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
        raise agents.ToolError("nothing changed: no matching chunks with height data in scope")
    if dry_run:
        return (
            f"DRY RUN (no files changed): '{target.relative_to(WORKSPACE_DIR).as_posix()}' "
            f"would be updated: {changed_chunks} chunks, {changed_vertices} vertices, "
            f"height delta range [{dry_stats['delta_min']:.2f} .. {dry_stats['delta_max']:.2f}] yards. "
            "Re-run with dry_run=false to apply (the file will be auto-backed up)."
        )
    result = _edited_path(target, out)
    store_adt_bytes(result, data)
    return (
        f"Saved '{result.relative_to(WORKSPACE_DIR).as_posix()}' "
        f"({changed_chunks} chunks, {changed_vertices} vertices updated). "
        "The previous version was automatically backed up (restore via restore_backup). "
        "Next steps: adt_validate_after_edit {\"path\": "
        f"\"{result.relative_to(WORKSPACE_DIR).as_posix()}\"}}; then test in the client."
    )


def _edit_objects(
    data: bytearray,
    chunk_name: str,
    entry_size: int,
    unique_id: int,
    delta_pos: tuple[float, float, float] | None,
    delta_rot: tuple[float, float, float] | None,
    new_scale: float | None,
) -> tuple[int, float]:
    found = 0
    first_pos = None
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
    return found, first_pos[0] if first_pos else 0.0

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
    found, _ = _edit_objects(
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
    mcrf_note = (
        " WARNING: MCRF is not recalculated - if the object crossed a chunk/tile border it "
        "may not render; check with adt_verify_edit or adt_check."
        if (move_x or move_y or move_z) else ""
    )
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
    found, _ = _edit_objects(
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
    mcrf_note = (
        " WARNING: MCRF is not recalculated - if the object crossed a chunk/tile border it "
        "may not render; check with adt_verify_edit or adt_check."
        if (move_x or move_y or move_z) else ""
    )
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
