"""Binary ADT (WotLK 3.3.5 unsplit) inspection and editing tools.

All edits only modify float/int fields in place (chunk sizes never change), so every
offset in the file stays valid. Output is always written to a new file - the original
is never overwritten. Two ADT layouts are supported: WotLK 3.3.5 unsplit (MCIN + 256
MCNK) and modern split ROOT files as saved natively by Noggit Red (256 top-level MCNK
chunks with real size fields, no MCIN - terrain and water flags live in the root).
_tex/_obj/_lod part files hold textures/placements and are rejected with a clear error.
"""

import math
import struct
from pathlib import Path

from mistralai import agents

from workspace_tools import (
    WORKSPACE_DIR,
    backup_file,
    match_pattern,
    resolve_file_fuzzy,
    resolve_in_workspace,
)

TILE_SIZE = 533.33333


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
        if size == 0:
            return
        offset += 8 + size


def _split_part_suffix(path: Path) -> str | None:
    stem = path.stem.lower()
    for suffix in ("_tex", "_obj", "_lod"):
        if stem.endswith(suffix):
            return suffix
    return None


def _load_adt(path: Path) -> bytes:
    part = _split_part_suffix(path)
    if part:
        raise agents.ToolError(
            f"'{path.name}' — это файл текстур или объектов конверченной карты (9.2.7), рельефа и воды "
            "в нём нет. Правь root-файл этого тайла — файл с тем же именем, но без суффикса."
        )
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
            f"(в большой рабочей папке вызывай list_workspace_files с folder=\"<папка>\", например folder=\"unpacked/northrend/northrend\"; "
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


@agents.tool(model_access="direct")
async def adt_check(path: str) -> dict[str, object]:
    """Sanity-check an ADT (3.3.5 unsplit or split root) for common corruption that crashes
    the client: chunk count, missing height data, header position vs tile coordinates, layer
    counts, water type flags. Run it on any ADT that crashes Noggit or the game."""
    target = _resolve(path)
    data = _load_adt(target)
    has_mcin = any(name == "MCIN" for name, _, _ in _chunks(data))

    warnings: list[str] = []
    mcnk_count = 0
    water_chunks_mh2o = 0
    water_chunks_mclq = 0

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
        del pos_y, pos_z
        cvt_off, _ = _find_subchunk(data, mcnk_off, "MCVT")
        if cvt_off is None:
            warnings.append(f"chunk [{index_x},{index_y}]: no MCVT height data")
        if has_mcin and n_layers > 4:
            warnings.append(f"chunk [{index_x},{index_y}]: {n_layers} texture layers (3.3.5 supports max 4)")
        if flags & 0x4:
            water_chunks_mclq += 1
        if tile_match is not None and abs(pos_x - (32 - tile_match[1]) * TILE_SIZE) > TILE_SIZE:
            warnings.append(
                f"chunk [{index_x},{index_y}]: header position X={pos_x:.1f} does not match "
                f"tile {tile_match[0]}_{tile_match[1]} coordinates (client crash risk)"
            )

    if mcnk_count != 256:
        warnings.append(f"expected 256 MCNK chunks, found {mcnk_count}")
    if water_chunks_mclq and "MH2O" in [n for n, _, _ in _chunks(data)]:
        warnings.append(
            "both MH2O and MCLQ water present; MCLQ flag mismatch can crash the client"
        )

    return {
        "file": target.relative_to(WORKSPACE_DIR).as_posix(),
        "chunks_mcnk": mcnk_count,
        "water_mclq_flagged_chunks": water_chunks_mclq,
        "warnings": warnings if warnings else ["no problems detected"],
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
    result.write_bytes(bytes(data))
    return (
        f"Saved '{result.relative_to(WORKSPACE_DIR).as_posix()}' "
        f"(water flag set on {flag_added} chunks, cleared on {flag_cleared}; "
        f"chunks: {touched_chunks[:64]}). "
        "The previous version was automatically backed up (restore via restore_backup). Verify with adt_check and test in the client."
    )


_MCVT_UNIT = TILE_SIZE / 16 / 8
_MCVT_OFFSETS: list[tuple[float, float]] = []
for _k in range(9):
    for _col in range(9):
        _MCVT_OFFSETS.append((-_col * _MCVT_UNIT, -_k * _MCVT_UNIT))
    if _k < 8:
        for _col in range(8):
            _MCVT_OFFSETS.append(((-_col - 0.5) * _MCVT_UNIT, (-_k - 0.5) * _MCVT_UNIT))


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
) -> int:
    cvt_off, cvt_size = _find_subchunk(data, mcnk_off, "MCVT")
    if cvt_off is None:
        return 0
    if cvt_size < 145 * 4:
        raise agents.ToolError(
            f"MCVT subchunk is too small ({cvt_size} bytes, expected {145 * 4}) - file is corrupt"
        )
    pos_x, pos_y, _pos_z = struct.unpack_from("<fff", data, mcnk_off + 8 + 0x68)
    changed = 0
    for i in range(145):
        value_off = cvt_off + 8 + i * 4
        (value,) = struct.unpack_from("<f", data, value_off)
        off_a, off_b = _MCVT_OFFSETS[i]
        new_value = transform(value, pos_x + off_a, pos_y + off_b)
        if new_value != value:
            struct.pack_into("<f", data, value_off, new_value)
            changed += 1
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
) -> str:
    """Edit terrain heights of a WotLK 3.3.5 ADT; edits the file in place (same name; the previous version is auto-backed up and restorable via restore_backup) unless 'out' is given.
    mode: "shift" (amount<0 lowers), "dome" (raise toward center fading to 0 at radius), "bowl" (lower), "flatten_to" (set absolute Z=amount).
    Scope: center_x/center_y + radius (world coords), or chunk_ix/chunk_iy (0-15), or neither = whole tile.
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

    def transform(value: float, pos_x: float, pos_y: float) -> float:
        if mode == "shift":
            return value + amount
        if mode == "flatten_to":
            return amount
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
    for mcnk_off in _mcnks(data):
        if chunk_ix is not None and chunk_iy is not None:
            chunk_index_x, chunk_index_y = struct.unpack_from("<II", data, mcnk_off + 8 + 4)
            if chunk_index_x != chunk_ix or chunk_index_y != chunk_iy:
                continue
        pos_x, pos_y, _ = struct.unpack_from("<fff", data, mcnk_off + 8 + 0x68)
        changed = _edit_mcnk_heights(data, mcnk_off, transform)
        if changed:
            changed_chunks += 1
            changed_vertices += changed

    if changed_vertices == 0:
        raise agents.ToolError("nothing changed: no matching chunks with height data in scope")
    result = _edited_path(target, out)
    result.write_bytes(bytes(data))
    return (
        f"Saved '{result.relative_to(WORKSPACE_DIR).as_posix()}' "
        f"({changed_chunks} chunks, {changed_vertices} vertices updated). "
        "The previous version was automatically backed up (restore via restore_backup). Verify with adt_check and test in the client."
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
    unique_id (find ids with adt_info); rotations in radians, scale 1.0 = normal.
    Edits the file in place (same name; previous version auto-backed up) unless 'out' is given."""
    _require_finite(move_x=move_x, move_y=move_y, move_z=move_z,
                    rotate_x=rotate_x, rotate_y=rotate_y, rotate_z=rotate_z, scale=scale)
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
    result.write_bytes(bytes(data))
    what = []
    if move_x or move_y or move_z:
        what.append(f"moved by ({move_x}, {move_y}, {move_z})")
    if rotate_x or rotate_y or rotate_z:
        what.append(f"rotated by ({rotate_x}, {rotate_y}, {rotate_z}) rad")
    if scale is not None:
        what.append(f"scaled to {scale}")
    return (
        f"Saved '{result.relative_to(WORKSPACE_DIR).as_posix()}': {found} M2 doodad "
        f"placement(s) with unique_id={unique_id} " + "; ".join(what) + ". "
        "The previous version was automatically backed up (restore via restore_backup). Verify in the client."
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
    result.write_bytes(bytes(data))
    what = []
    if move_x or move_y or move_z:
        what.append(f"moved by ({move_x}, {move_y}, {move_z})")
    if rotate_x or rotate_y or rotate_z:
        what.append(f"rotated by ({rotate_x}, {rotate_y}, {rotate_z}) rad")
    return (
        f"Saved '{result.relative_to(WORKSPACE_DIR).as_posix()}': {found} WMO "
        f"placement(s) with unique_id={unique_id} " + "; ".join(what) + ". "
        "The previous version was automatically backed up (restore via restore_backup). Verify in the client."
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
        raise agents.ToolError(
            f"No .adt files in the workspace matching '{pattern}'. "
            "Attach the map archive first (list_workspace_files shows what is there)."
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
