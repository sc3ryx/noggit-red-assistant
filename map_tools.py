"""Map-level ADT tools: seam detection/fix between adjacent tiles and PNG preview.

Seams: adjacent ADT tiles (and neighboring chunks inside one tile) store their shared
border vertices twice. When the copies drift apart the client shows terrain cracks.
Which edge column/row of a chunk touches its neighbor is derived from the chunk header
positions (world x = pos_x - col*unit, world y = pos_y - row*unit), so no file-name or
axis convention is assumed: the chunk with the larger pos_x always contributes its
column 8 against the neighbor's column 0 (same for rows along Y).
"""

import math
import re
import struct
from pathlib import Path

from PIL import Image, ImageDraw
from mistralai import agents

from adt_tools import TILE_SIZE, _find_subchunk, _load_adt, _mcnks, _resolve, adt_check
from workspace_tools import WORKSPACE_DIR, match_pattern, resolve_in_workspace

CHUNK_SIZE = TILE_SIZE / 16.0
UNIT = CHUNK_SIZE / 8.0
POS_TOL = 0.01

_TILE_RE = re.compile(r"^(?P<map>.+)_(?P<tx>\d{1,2})_(?P<ty>\d{1,2})(?:_edited\d*)?$", re.IGNORECASE)


def _tile_coords(path: Path):
    m = _TILE_RE.match(path.stem)
    if not m:
        return None
    return int(m.group("tx")), int(m.group("ty"))


def _workspace_adts(pattern: str) -> list[Path]:
    if not pattern:
        pattern = "*.adt"
    pattern = pattern.lower()
    default = pattern in ("", "*.adt")
    return sorted(
        p for p in WORKSPACE_DIR.rglob("*")
        if p.is_file() and p.suffix.lower() == ".adt"
        and match_pattern(p, pattern)
        and not (default and "_edited" in p.stem.lower())
    )


def _load_tiles(pattern: str, errors: list | None = None) -> dict:
    tiles = {}
    for path in _workspace_adts(pattern):
        coords = _tile_coords(path)
        if coords is None:
            continue
        try:
            data = _load_adt(path)
        except Exception as exc:
            if errors is not None:
                errors.append(f"{path.name}: {exc}")
            continue
        chunks = {}
        for mcnk_off in _mcnks(data):
            _flags, index_x, index_y, _n = struct.unpack_from("<IIII", data, mcnk_off + 8)
            pos_x, pos_y, pos_z = struct.unpack_from("<fff", data, mcnk_off + 8 + 0x68)
            cvt_off, _ = _find_subchunk(data, mcnk_off, "MCVT")
            if cvt_off is None:
                continue
            rel = struct.unpack_from("<145f", data, cvt_off + 8)
            grid = [[pos_z + rel[r * 17 + c] for c in range(9)] for r in range(9)]
            chunks[(index_x, index_y)] = (pos_x, pos_y, grid)
        tiles[(coords, path)] = chunks
    return tiles


def _edge_values(chunk, axis, high_side):
    """The 9 shared-edge absolute heights of `chunk`: column 8 vs 0 (axis 'x') or
    row 8 vs 0 (axis 'y'), chosen by which side is the high-coordinate one."""
    grid = chunk[2]
    if axis == "x":
        col = 8 if high_side else 0
        return [grid[r][col] for r in range(9)]
    row = 8 if high_side else 0
    return [grid[row][c] for c in range(9)]


def _seam_pairs(tiles):
    """Yield dicts: label, path_a, path_b, a_chunk, b_chunk, axis, deltas [(i, ha, hb)].
    path_a is the high-coordinate side along the seam axis."""
    by_coord = {coords: (path, chunks) for (coords, path), chunks in tiles.items()}

    def make(label, path_a, chunk_a, path_b, chunk_b):
        dx, dy = chunk_a[0] - chunk_b[0], chunk_a[1] - chunk_b[1]
        if abs(dy) < POS_TOL and abs(abs(dx) - CHUNK_SIZE) < POS_TOL:
            axis = "x"
        elif abs(dx) < POS_TOL and abs(abs(dy) - CHUNK_SIZE) < POS_TOL:
            axis = "y"
        else:
            return None
        high_a = (dx > 0) if axis == "x" else (dy > 0)
        ea = _edge_values(chunk_a, axis, high_a)
        eb = _edge_values(chunk_b, axis, not high_a)
        return {
            "label": label,
            "path_a": path_a,
            "path_b": path_b,
            "a_chunk": chunk_a,
            "b_chunk": chunk_b,
            "axis": axis,
            "deltas": [(i, ea[i], eb[i]) for i in range(9)],
        }

    for (coords, path), chunks in tiles.items():
        tx, ty = coords
        for ix in range(16):
            for iy in range(16):
                chunk = chunks.get((ix, iy))
                if chunk is None:
                    continue
                for nb in ((ix + 1, iy), (ix, iy + 1)):
                    other = chunks.get(nb)
                    if other is None:
                        continue
                    pair = make(path.name, path, chunk, path, other)
                    if pair:
                        yield pair

        for (ntx, nty) in ((tx + 1, ty), (tx, ty + 1)):
            neighbor = by_coord.get((ntx, nty))
            if not neighbor:
                continue
            npath, nchunks = neighbor
            for i in range(16):
                keys = ((15, i), (0, i)) if ntx != tx else ((i, 15), (i, 0))
                chunk = chunks.get(keys[0])
                other = nchunks.get(keys[1])
                if chunk is None or other is None:
                    continue
                pair = make(f"{path.name} <-> {npath.name}", path, chunk, npath, other)
                if pair:
                    yield pair


def _next_edited_path(target: Path) -> Path:
    stem, suffix = target.stem, target.suffix
    for n in range(1, 100):
        candidate = target.with_name(f"{stem}_edited{n if n > 1 else ''}{suffix}")
        if not candidate.exists():
            return candidate
    raise agents.ToolError(f"Не удалось подобрать имя для результата файла '{target.name}'.")


@agents.tool(model_access="direct")
async def adt_check_seams(pattern: str = "*.adt", tolerance: float = 0.5) -> dict[str, object]:
    """Find terrain seams (mismatched shared border heights) between adjacent tiles/chunks - visible as cracks or step
    cliffs at tile borders. pattern: "*.adt" checks every tile. Repair with adt_fix_seams.
    """
    tiles = _load_tiles(pattern)
    if not tiles:
        raise agents.ToolError(f"В рабочей папке нет .adt-файлов по шаблону '{pattern}'. Вызови list_workspace_files {{}} и возьми реальные пути из его ответа.")

    seams = []
    total_bad = 0
    worst = 0.0
    seen_pairs = set()
    for pair in _seam_pairs(tiles):
        key = (pair["path_a"].name, pair["path_b"].name, pair["a_chunk"][0],
               pair["a_chunk"][1], pair["b_chunk"][0], pair["b_chunk"][1])
        if key in seen_pairs:
            continue
        seen_pairs.add(key)
        bad = [(i, ha, hb) for i, ha, hb in pair["deltas"] if abs(ha - hb) > tolerance]
        if not bad:
            continue
        max_delta = max(abs(ha - hb) for _, ha, hb in bad)
        worst = max(worst, max_delta)
        total_bad += len(bad)
        seams.append({
            "tiles": pair["label"],
            "chunks": (f"pos=({round(pair['a_chunk'][0], 1)},{round(pair['a_chunk'][1], 1)}) + "
                       f"({round(pair['b_chunk'][0], 1)},{round(pair['b_chunk'][1], 1)})"),
            "axis": pair["axis"],
            "mismatched_vertices": len(bad),
            "max_gap": round(max_delta, 3),
            "worst": [
                {"edge_index": i, "a_height": round(ha, 2), "b_height": round(hb, 2)}
                for i, ha, hb in bad[:3]
            ],
        })

    return {
        "tiles_checked": len(tiles),
        "tolerance": tolerance,
        "seams_found": len(seams),
        "mismatched_vertices_total": total_bad,
        "max_gap": round(worst, 3),
        "details": seams[:40],
        "note": "Use adt_fix_seams to repair: it averages the mismatched border vertices "
                "and saves fixed copies as *_edited.adt.",
    }


def _patch_chunk_edge(data: bytes, chunk, axis, high_side, values: dict[int, float]) -> int:
    """Write absolute edge heights back into the matching MCNK's MCVT (in-place floats).
    Matches the chunk by its header position. `values` maps edge index -> new height.
    Returns the number of changed vertices."""
    pos_x, pos_y, _grid = chunk
    for mcnk_off in _mcnks(data):
        hx, hy, hz = struct.unpack_from("<fff", data, mcnk_off + 8 + 0x68)
        if abs(hx - pos_x) > POS_TOL or abs(hy - pos_y) > POS_TOL:
            continue
        cvt_off, _ = _find_subchunk(data, mcnk_off, "MCVT")
        if cvt_off is None:
            return 0
        changed = 0
        for i, value in values.items():
            if axis == "x":
                r, c = (i, 8) if high_side else (i, 0)
            else:
                r, c = (8, i) if high_side else (0, i)
            value_off = cvt_off + 8 + (r * 17 + c) * 4
            (rel,) = struct.unpack_from("<f", data, value_off)
            new_rel = value - hz
            if abs(new_rel - rel) > 1e-6:
                struct.pack_into("<f", data, value_off, new_rel)
                changed += 1
        return changed
    return 0


@agents.tool(model_access="direct")
async def adt_fix_seams(pattern: str = "*.adt", tolerance: float = 0.5) -> str:
    """Repair terrain seams: set every mismatched shared border vertex to the combined value from all touching seam
    pairs (corner vertices shared by several pairs get the average of their proposals, each chunk edge is patched
    exactly once; only where both sides are in the workspace). Saves <name>_edited.adt; verify with adt_check_seams.
    """
    tiles = _load_tiles(pattern)
    if not tiles:
        raise agents.ToolError(f"В рабочей папке нет .adt-файлов по шаблону '{pattern}'. Вызови list_workspace_files {{}} и возьми реальные пути из его ответа.")

    proposals: dict[tuple, dict[int, list[float]]] = {}
    seen_pairs = set()
    for pair in _seam_pairs(tiles):
        key = (pair["path_a"].name, pair["path_b"].name, pair["a_chunk"][0],
               pair["a_chunk"][1], pair["b_chunk"][0], pair["b_chunk"][1])
        if key in seen_pairs:
            continue
        seen_pairs.add(key)
        for i, ha, hb in pair["deltas"]:
            if abs(ha - hb) <= tolerance:
                continue
            value = (ha + hb) / 2.0
            for path, chunk, high in ((pair["path_a"], pair["a_chunk"], True),
                                      (pair["path_b"], pair["b_chunk"], False)):
                spot = (path, chunk[0], chunk[1], pair["axis"], high)
                proposals.setdefault(spot, {}).setdefault(i, []).append(value)

    if not proposals:
        return "Швов выше порога не найдено — чинить нечего, тайлы стыкуются ровно."

    pending: dict[Path, bytearray] = {}
    fixed_per_file: dict[str, int] = {}
    fixed_vertices = 0
    for (path, pos_x, pos_y, axis, high), index_values in proposals.items():
        chunk = (pos_x, pos_y, 0.0)
        patch = {i: sum(values) / len(values) for i, values in index_values.items()}
        if path not in pending:
            pending[path] = bytearray(_load_adt(path))
        changed = _patch_chunk_edge(pending[path], chunk, axis, high, patch)
        if changed:
            fixed_vertices += changed
            fixed_per_file[path.name] = fixed_per_file.get(path.name, 0) + changed

    written = []
    for path, buf in pending.items():
        out_path = _next_edited_path(path)
        out_path.write_bytes(bytes(buf))
        written.append(out_path.name)

    lines = [f"Устранено несовпадений вершин: {fixed_vertices}."]
    for name, count in sorted(fixed_per_file.items()):
        lines.append(f"- {name}: исправлено вершин {count}")
    lines.append("Сохранены новые файлы (оригиналы не тронуты): " + ", ".join(written))
    lines.append("Проверь результат: adt_check_seams по *_edited*.adt и тест в клиенте.")
    return "\n".join(lines)


@agents.tool(model_access="direct")
async def adt_validate_after_edit(path: str, tolerance: float = 0.5) -> str:
    """Validate an edited ADT in one call: adt_check on the file (corruption that crashes the client) plus
    adt_check_seams over all tiles in the same folder (border cracks). Use it after every terrain or water edit
    instead of calling both tools separately.
    """
    target = _resolve(path)
    check = await adt_check.invoke(path=path)
    warnings = check.get("warnings", [])
    clean = warnings == ["no problems detected"]

    parent = target.parent.relative_to(WORKSPACE_DIR).as_posix()
    pattern = "*.adt" if parent == "." else f"{parent}/*.adt"
    try:
        seams = await adt_check_seams.invoke(pattern=pattern, tolerance=tolerance)
        seam_line = (f"швы: {seams.get('mismatched_vertices_total', 0)} несовпадающих вершин "
                     f"в {seams.get('seams_found', 0)} парах чанков")
    except agents.ToolError as exc:
        seam_line = f"швы: проверить не удалось ({exc})"

    lines = [f"{check.get('file', target.name)}: " + ("структура в порядке" if clean
             else f"{len(warnings)} замечаний: " + "; ".join(str(w) for w in warnings[:5])),
             seam_line]
    if not clean:
        lines.append("Замечания выше могут привести к вылету клиента — разбери их перед установкой карты.")
    return "\n".join(lines)


def _top_level_chunks(data: bytes):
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


@agents.tool(model_access="direct")
async def map_preview(pattern: str = "*.adt", out: str | None = None) -> str:
    """Render a grayscale PNG preview of the map terrain (heights + M2/WMO dots) and attach it to the reply.
    Call ONLY when the user explicitly asks to see the map preview - never proactively after edits.
    pattern: "*.adt" previews every tile in the workspace.
    """
    skipped: list[str] = []
    tiles = _load_tiles(pattern, skipped)
    if not tiles:
        detail = ("; ".join(skipped[:3])) if skipped else "нет подходящих файлов"
        raise agents.ToolError(
            f"В рабочей папке нет .adt-файлов по шаблону '{pattern}', которые можно показать ({detail}). Вызови list_workspace_files {{}} и возьми реальные пути из его ответа."
        )

    txs = [tx for ((tx, _ty), _path) in tiles]
    tys = [ty for ((_tx, ty), _path) in tiles]
    min_tx, max_tx, min_ty, max_ty = min(txs), max(txs), min(tys), max(tys)
    span_x, span_y = max_tx - min_tx + 1, max_ty - min_ty + 1

    scale = 4
    while scale > 1 and (span_x * 128 * scale > 3600 or span_y * 128 * scale > 3600):
        scale //= 2
    width, height = span_x * 128 * scale, span_y * 128 * scale
    img = Image.new("L", (width, height), 30)
    draw = ImageDraw.Draw(img)

    h_min, h_max = math.inf, -math.inf
    points = []
    for (coords, path), chunks in tiles.items():
        tx, ty = coords
        del path
        base_x, base_y = (32 - tx) * TILE_SIZE, (32 - ty) * TILE_SIZE
        for _key, (pos_x, pos_y, grid) in chunks.items():
            for r in range(9):
                for c in range(9):
                    gx = int(round((base_x - (pos_x - c * UNIT)) / UNIT))
                    gy = int(round((base_y - (pos_y - r * UNIT)) / UNIT))
                    if 0 <= gx <= 128 and 0 <= gy <= 128:
                        h = grid[r][c]
                        h_min, h_max = min(h_min, h), max(h_max, h)
                        points.append(((tx - min_tx) * 128 * scale + gx * scale,
                                       (ty - min_ty) * 128 * scale + gy * scale, h))
    if h_min is math.inf or h_max is -math.inf:
        raise agents.ToolError("В выбранных тайлах не найдены данные рельефа.")
    span_h = (h_max - h_min) or 1.0
    for px, py, h in points:
        value = int(round(40 + 200 * (h - h_min) / span_h))
        if scale == 1:
            img.putpixel((min(px, width - 1), min(py, height - 1)), value)
        else:
            draw.rectangle([px, py, px + scale - 1, py + scale - 1], fill=value)

    placements = []
    for (_coords, path), _chunks in tiles.items():
        data = _load_adt(path)
        for name, offset, size in _top_level_chunks(data):
            payload = data[offset + 8:offset + 8 + size]
            if name == "MDDF" and len(payload) % 36 == 0:
                for i in range(len(payload) // 36):
                    placements.append(struct.unpack_from("<fff", payload, i * 36 + 8))
            elif name == "MODF" and len(payload) % 64 == 0:
                for i in range(len(payload) // 64):
                    placements.append(struct.unpack_from("<fff", payload, i * 64 + 8))
    object_count = len(placements)
    for wx, wy, _wz in placements:
        tx = int(math.floor(32.0 - wx / TILE_SIZE))
        ty = int(math.floor(32.0 - wy / TILE_SIZE))
        if not (min_tx <= tx <= max_tx and min_ty <= ty <= max_ty):
            continue
        gx = int(round(((32 - tx) * TILE_SIZE - wx) / UNIT))
        gy = int(round(((32 - ty) * TILE_SIZE - wy) / UNIT))
        if 0 <= gx <= 128 and 0 <= gy <= 128:
            px = (tx - min_tx) * 128 * scale + gx * scale
            py = (ty - min_ty) * 128 * scale + gy * scale
            draw.ellipse([px - scale * 2, py - scale * 2, px + scale * 2, py + scale * 2],
                         fill=210, outline=255)


    first_stem = next(iter(tiles))[1].stem.rsplit("_", 2)[0] or "map"
    name = out or f"{first_stem}_preview.png"
    out_path = resolve_in_workspace(name)
    if out_path.exists() and not out:
        n = 2
        while resolve_in_workspace(f"{first_stem}_preview_{n}.png").exists():
            n += 1
        out_path = resolve_in_workspace(f"{first_stem}_preview_{n}.png")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path)
    return (
        f"Превью сохранено: {out_path.name} ({img.width}x{img.height}, тайлов: {len(tiles)}, "
        f"объектов отмечено: {object_count}). Высоты: от {round(h_min, 1)} до {round(h_max, 1)}."
        + (f" Пропущено неподдерживаемых файлов: {len(skipped)} (например, {skipped[0]})." if skipped else "")
    )
