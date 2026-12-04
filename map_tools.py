"""Map-level ADT tools: seam detection/fix between adjacent tiles and PNG preview.

Seams: adjacent ADT tiles (and neighboring chunks inside one tile) store their shared
border vertices twice. When the copies drift apart the client shows terrain cracks.
Which edge column/row of a chunk touches its neighbor is derived from the chunk
index grid: column 8 of chunk (ix, iy) against column 0 of (ix+1, iy), row 8 of
(ix, iy) against row 0 of (ix, iy+1), and the matching border columns/rows
across tile boundaries. MCNK header positions are NOT used for pairing: WoW
stores them transposed relative to the chunk index grid (pos_y changes with
index_x), so position-based pairing compares non-adjacent edges.
"""

import colorsys
import math
import re
import struct
from pathlib import Path

from PIL import Image, ImageDraw
from mistralai import agents

from adt_tools import (
    TILE_SIZE,
    _find_subchunk,
    _global_height_grid,
    _load_adt,
    _mcnks,
    _mh2o_summary,
    _recalc_mcnr,
    _resolve,
    adt_check,
    store_adt_bytes,
)
from workspace_tools import (
    BACKUPS_DIR,
    WORKSPACE_DIR,
    backup_file,
    match_pattern,
    resolve_in_workspace,
)

CHUNK_SIZE = TILE_SIZE / 16.0
UNIT = CHUNK_SIZE / 8.0
POS_TOL = 0.01

_TILE_RE = re.compile(r"^(?P<map>.+)_(?P<tx>\d{1,2})_(?P<ty>\d{1,2})$", re.IGNORECASE)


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
    path_a always contributes its high edge (column 8 / row 8). Pairs are formed by
    chunk indices, never by header positions (those are transposed in MCNK headers)."""
    by_coord = {coords: (path, chunks) for (coords, path), chunks in tiles.items()}

    def make(label, path_a, chunk_a, path_b, chunk_b, axis):
        ea = _edge_values(chunk_a, axis, True)
        eb = _edge_values(chunk_b, axis, False)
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
                east = chunks.get((ix + 1, iy))
                if east is not None:
                    yield make(path.name, path, chunk, path, east, "x")
                south = chunks.get((ix, iy + 1))
                if south is not None:
                    yield make(path.name, path, chunk, path, south, "y")

        for (ntx, nty) in ((tx + 1, ty), (tx, ty + 1)):
            neighbor = by_coord.get((ntx, nty))
            if not neighbor:
                continue
            npath, nchunks = neighbor
            axis = "x" if ntx != tx else "y"
            for i in range(16):
                keys = ((15, i), (0, i)) if ntx != tx else ((i, 15), (i, 0))
                chunk = chunks.get(keys[0])
                other = nchunks.get(keys[1])
                if chunk is None or other is None:
                    continue
                yield make(f"{path.name} <-> {npath.name}", path, chunk, npath, other, axis)


def _pattern_miss_hint(pattern: str) -> str:
    """Explain why a pattern matched no ADTs. Agents keep writing fnmatch char-class
    ranges like '[20-22]' for tile numbers - that class matches exactly ONE character,
    never '_20', so the tool returns nothing and the agent starts guessing wrong tiles.
    Name the mistake and show the tiles of the named map that DO exist."""
    base = pattern.replace("\\", "/").rsplit("/", 1)[-1]
    hint = ""
    for a, b in re.findall(r"\[(\d+)-(\d+)\]", base):
        if len(a) > 1 or len(b) > 1:
            map_prefix = re.match(r"^[A-Za-z][A-Za-z0-9]*", base)
            prefix = map_prefix.group(0) if map_prefix else "<карта>"
            hint = (
                f" ВАЖНО: '[{a}-{b}]' — это СИМВОЛЬНЫЙ класс fnmatch, он матчит ровно ОДИН символ "
                f"и НЕ поймает '_{a}'/'_{b}'. Не выдумывай диапазоны из двухзначных номеров — "
                f"либо бери '?' на месте одной цифры (например '{prefix}_2?_2?.adt'), "
                "либо перечисляй тайлы по одному, либо возьми точные имена из списка ниже."
            )
            break
    map_prefix = re.match(r"^([A-Za-z][A-Za-z0-9]*)", base)
    if map_prefix:
        prefix = map_prefix.group(1)
        nums = {int(n) for n in re.findall(r"\d+", base)}
        existing = []
        for p in (WORKSPACE_DIR / "unpacked" / prefix).glob(f"{prefix}_*.adt"):
            coords = _tile_coords(p)
            score = (coords[0] in nums) + (coords[1] in nums) if coords else 0
            existing.append((-score, p.name))
        existing.sort()
        if existing:
            shown = ", ".join(name for _, name in existing[:6])
            more = f" … (всего {len(existing)})" if len(existing) > 6 else ""
            hint += f" Существующие тайлы: {shown}{more}."
    return hint


def _next_edited_path(target: Path) -> Path:
    backup_file(target)
    return target


@agents.tool(model_access="direct")
async def adt_check_seams(pattern: str = "*.adt", tolerance: float = 0.5) -> dict[str, object]:
    """Find terrain seams (mismatched shared border heights) between adjacent tiles/chunks - visible as cracks or step
    cliffs at tile borders. pattern: "*.adt" checks every tile. Repair with adt_fix_seams.
    """
    tiles = _load_tiles(pattern)
    if not tiles:
        raise agents.ToolError(f"В рабочей папке нет .adt-файлов по шаблону '{pattern}' — превью нечего рисовать. Если карта ещё не скопирована, сначала вызови locate_map_files('<карта>'), затем copy_map_files('<карта>', kinds='root'), и повтори map_preview уже по скопированным файлам (например pattern 'unpacked/<карта>/<карта>_*.adt')." + _pattern_miss_hint(pattern))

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
                "and fixes the tiles in place (previous versions auto-backed up).",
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
    exactly once; only where both sides are in the workspace). Fixes tiles in place (previous versions
    auto-backed up); verify with adt_check_seams.
    """
    tiles = _load_tiles(pattern)
    if not tiles:
        raise agents.ToolError(f"В рабочей папке нет .adt-файлов по шаблону '{pattern}' — превью нечего рисовать. Если карта ещё не скопирована, сначала вызови locate_map_files('<карта>'), затем copy_map_files('<карта>', kinds='root'), и повтори map_preview уже по скопированным файлам (например pattern 'unpacked/<карта>/<карта>_*.adt')." + _pattern_miss_hint(pattern))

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
        _recalc_mcnr(buf)
        out_path = _next_edited_path(path)
        store_adt_bytes(out_path, buf)
        written.append(out_path.name)

    lines = [f"Устранено несовпадений вершин: {fixed_vertices}."]
    for name, count in sorted(fixed_per_file.items()):
        lines.append(f"- {name}: исправлено вершин {count}")
    lines.append("Изменения сохранены прямо в файлах (прежние версии в бэкапах: list_backups/restore_backup): " + ", ".join(written))
    lines.append("Проверь результат: adt_check_seams по изменённым тайлам и тест в клиенте.")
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


def _terrain_color(t: float) -> tuple[int, int, int]:
    stops = (
        (0.0, (52, 96, 58)),
        (0.35, (110, 138, 70)),
        (0.6, (152, 128, 88)),
        (0.82, (138, 132, 126)),
        (1.0, (244, 244, 244)),
    )
    t = max(0.0, min(1.0, t))
    for (t0, c0), (t1, c1) in zip(stops, stops[1:]):
        if t <= t1:
            k = (t - t0) / (t1 - t0) if t1 > t0 else 0.0
            return tuple(int(a + (b - a) * k) for a, b in zip(c0, c1))
    return stops[-1][1]


def _fnv1a(text: str) -> int:
    h = 2166136261
    for byte in text.encode("utf-8"):
        h = ((h ^ byte) * 16777619) & 0xFFFFFFFF
    return h


def _texture_palette(textures: list[str]) -> list[tuple[int, int, int]]:
    palette = []
    for name in textures:
        hue = (_fnv1a(name.lower()) % 360) / 360.0
        r, g, b = colorsys.hsv_to_rgb(hue, 0.45, 0.92)
        palette.append((int(r * 255), int(g * 255), int(b * 255)))
    return palette


def _tex_names(data: bytes) -> list[str]:
    for name, offset, size in _top_level_chunks(data):
        if name == "MTEX" and size:
            payload = data[offset + 8:offset + 8 + size]
            return [part.decode("utf-8", "replace") for part in payload.split(b"\x00") if part]
        if name == "MHDR":
            break
    return []


def _tile_overlays(path: Path, data: bytes) -> tuple[dict, dict]:
    water: dict[tuple[int, int], list[tuple[float, tuple | None]]] = {}
    for mcnk_off in _mcnks(data):
        _flags, index_x, index_y, _n = struct.unpack_from("<IIII", data, mcnk_off + 8)
        mclq_off, mclq_size = _find_subchunk(data, mcnk_off, "MCLQ")
        if mclq_off is not None and mclq_size >= 12:
            level = struct.unpack_from("<ff", data, mclq_off + 8)[1]
            water.setdefault((index_x, index_y), []).append((level, None))
    summary = _mh2o_summary(data)
    if summary and not summary.get("error"):
        for entry in summary.get("layers", []):
            ix, iy = entry["chunk"]
            rect = entry.get("rect")
            if rect and rect[2] and rect[3]:
                rect = tuple(rect)
            else:
                rect = None
            water.setdefault((ix, iy), []).append((float(entry.get("level_max", 0.0)), rect))

    tex_layers: dict[tuple[int, int], list[tuple[tuple[int, int, int], bytes | None]]] = {}
    mtex = _tex_names(data)
    buffers = [data]
    neighbor = path.with_name(path.stem + "_tex.adt")
    if not mtex and neighbor.exists():
        try:
            tex_bytes = neighbor.read_bytes()
        except OSError:
            tex_bytes = b""
        if tex_bytes:
            buffers.append(tex_bytes)
            mtex = _tex_names(tex_bytes)
    palette = _texture_palette(mtex)
    for buf in buffers:
        found = False
        for mcnk_off in _mcnks(buf):
            _flags, index_x, index_y, _n = struct.unpack_from("<IIII", buf, mcnk_off + 8)
            mcly_off, mcly_size = _find_subchunk(buf, mcnk_off, "MCLY")
            if mcly_off is None or mcly_size < 16:
                continue
            found = True
            mcal_off, mcal_size = _find_subchunk(buf, mcnk_off, "MCAL")
            mcnr_off, _mcnr_size = _find_subchunk(buf, mcnk_off, "MCNR")
            stride = 20 if mcly_size % 20 == 0 else 16
            layers = []
            for i in range(mcly_size // stride):
                texture_id, layer_flags, offset_in_mcal, _size = struct.unpack_from(
                    "<IIII", buf, mcly_off + 8 + i * stride
                )
                rgb = palette[texture_id] if 0 <= texture_id < len(palette) else (128, 128, 128)
                alpha = None
                if i > 0 and not (layer_flags & 0x200) and mcal_off is not None:
                    bases = [(mcal_off + 8, mcal_off + 8 + mcal_size)]
                    if mcnr_off is not None:
                        bases.append((mcnr_off + 8, len(buf)))
                    for base, end in bases:
                        pos = base + offset_in_mcal
                        if base <= pos and pos + 4096 <= end:
                            alpha = buf[pos:pos + 4096]
                            break
                layers.append((rgb, alpha))
            if layers:
                tex_layers[(index_x, index_y)] = layers
        if found:
            break
    return tex_layers, water


@agents.tool(model_access="direct")
async def map_preview(pattern: str = "*.adt", out: str | None = None) -> str:
    """Render a colored PNG preview of the map terrain and attach it to the reply: relief with
    hillshading, schematic texture-layer colors (from _tex part files or unsplit MTEX/MCLY/MCAL;
    colors are derived from texture file names, not real BLPs), blue water areas, M2/WMO dots.
    Use it when the user asks to see the map AND for place localization (compare a screenshot
    with the terrain, confirm the spot). pattern: "*.adt" previews every tile in the workspace.
    """
    skipped: list[str] = []
    tiles = _load_tiles(pattern, skipped)
    if not tiles:
        detail = ("; ".join(skipped[:3])) if skipped else "\u043d\u0435\u0442 \u043f\u043e\u0434\u0445\u043e\u0434\u044f\u0449\u0438\u0445 \u0444\u0430\u0439\u043b\u043e\u0432"
        raise agents.ToolError(
            f"\u0412 \u0440\u0430\u0431\u043e\u0447\u0435\u0439 \u043f\u0430\u043f\u043a\u0435 \u043d\u0435\u0442 .adt-\u0444\u0430\u0439\u043b\u043e\u0432 \u043f\u043e \u0448\u0430\u0431\u043b\u043e\u043d\u0443 '{pattern}', \u043a\u043e\u0442\u043e\u0440\u044b\u0435 \u043c\u043e\u0436\u043d\u043e \u043f\u043e\u043a\u0430\u0437\u0430\u0442\u044c ({detail}). \u0412\u044b\u0437\u043e\u0432\u0438 list_workspace_files {{}} \u0438 \u0432\u043e\u0437\u044c\u043c\u0438 \u0440\u0435\u0430\u043b\u044c\u043d\u044b\u0435 \u043f\u0443\u0442\u0438 \u0438\u0437 \u0435\u0433\u043e \u043e\u0442\u0432\u0435\u0442\u0430."
        )

    txs = [tx for ((tx, _ty), _path) in tiles]
    tys = [ty for ((_tx, ty), _path) in tiles]
    min_tx, max_tx, min_ty, max_ty = min(txs), max(txs), min(tys), max(tys)

    # Place chunks by the world coordinates in their own headers, not by the
    # file-name convention: clients disagree on which name index the X axis
    # follows, and a wrong guess renders the whole map squeezed into one
    # corner of the canvas. gx0/gy0 are chunk origins on the global vertex
    # grid; MCVT columns run along pos_x, rows along pos_y.
    origins: dict[tuple, dict[tuple, tuple[int, int]]] = {}
    min_gx = min_gy = 10 ** 9
    max_gx = max_gy = -10 ** 9
    for key, chunks in tiles.items():
        og: dict[tuple, tuple[int, int]] = {}
        for (ix, iy), (pos_x, pos_y, _grid) in chunks.items():
            # +0.002: chunk origins sit exactly on tile boundaries and float
            # dust (9600/533.333 = 18.000011) would floor into the neighbor.
            xt = int(math.floor(32 - pos_x / TILE_SIZE + 0.002))
            yt = int(math.floor(32 - pos_y / TILE_SIZE + 0.002))
            if not (0 <= xt <= 63 and 0 <= yt <= 63):
                continue
            # within-tile chunk offset (0..120 in vertex cells) + the tile's
            # global offset -> one continuous grid regardless of axis naming
            gx = xt * 128 + int(round(((32 - xt) * TILE_SIZE - pos_x) / UNIT))
            gy = yt * 128 + int(round(((32 - yt) * TILE_SIZE - pos_y) / UNIT))
            og[(ix, iy)] = (gx, gy)
            min_gx, max_gx = min(min_gx, gx), max(max_gx, gx)
            min_gy, max_gy = min(min_gy, gy), max(max_gy, gy)
        origins[key] = og
    if max_gx < 0:
        raise agents.ToolError("Не удалось определить координаты чанков по заголовкам файлов.")

    grid_w = max_gx - min_gx + 9
    grid_h = max_gy - min_gy + 9

    scale = 4
    while scale > 1 and (grid_w * scale > 3600 or grid_h * scale > 3600):
        scale //= 2

    heights: dict[int, float] = {}
    water_level: dict[int, float] = {}
    layer_color: dict[int, tuple[int, int, int]] = {}
    flat_texture_chunks = 0
    textured_tiles = 0
    for (coords, path), chunks in tiles.items():
        try:
            data = _load_adt(path)
        except Exception:
            data = b""
        tex_layers, water = _tile_overlays(path, data)
        if tex_layers:
            textured_tiles += 1
        tile_origins = origins.get((coords, path), {})
        for (ix, iy), (pos_x, pos_y, grid) in chunks.items():
            origin = tile_origins.get((ix, iy))
            if origin is None:
                continue
            gx0, gy0 = origin
            # origins are global vertex-grid coords; shift into canvas space
            gx0 -= min_gx
            gy0 -= min_gy
            layers = tex_layers.get((ix, iy)) or []
            for r in range(9):
                for c in range(9):
                    # MCVT rows run along world X, columns along world Y (verified
                    # against header positions: row 8 touches the -X neighbor,
                    # column 8 the -Y neighbor); canvas x is the world X axis.
                    gx = gx0 + r
                    gy = gy0 + c
                    if not (0 <= gx < grid_w and 0 <= gy < grid_h):
                        continue
                    cell = gy * grid_w + gx
                    h = grid[r][c]
                    heights[cell] = h
                    for level, rect in water.get((ix, iy), ()):
                        if rect is not None:
                            xo, yo, w, hh = rect
                            if not (xo <= r < xo + w and yo <= c < yo + hh):
                                continue
                        if h < level:
                            prev = water_level.get(cell)
                            if prev is None or level > prev:
                                water_level[cell] = level
                    if layers:
                        color = layers[0][0]
                        for tex_rgb, alpha in layers[1:]:
                            if alpha is not None:
                                a = alpha[min(r * 8, 63) * 64 + min(c * 8, 63)] / 255.0
                            else:
                                a = 0.35
                                flat_texture_chunks += 1
                            if a <= 0:
                                continue
                            if a >= 1:
                                color = tex_rgb
                            else:
                                color = tuple(int(pc + (tc - pc) * a) for pc, tc in zip(color, tex_rgb))
                        layer_color[cell] = color

    if not heights:
        raise agents.ToolError("\u0412 \u0432\u044b\u0431\u0440\u0430\u043d\u043d\u044b\u0445 \u0442\u0430\u0439\u043b\u0430\u0445 \u043d\u0435 \u043d\u0430\u0439\u0434\u0435\u043d\u044b \u0434\u0430\u043d\u043d\u044b\u0435 \u0440\u0435\u043b\u044c\u0444\u0430.")
    h_min, h_max = min(heights.values()), max(heights.values())
    span_h = (h_max - h_min) or 1.0

    width, height = grid_w * scale, grid_h * scale
    img = Image.new("RGB", (width, height), (18, 22, 28))
    draw = ImageDraw.Draw(img)
    shade_denom = span_h / 200.0 + 0.25

    for cell, h in heights.items():
        gy, gx = divmod(cell, grid_w)
        t = (h - h_min) / span_h
        color = _terrain_color(t)
        hl = heights.get(cell - 1, h)
        hr = heights.get(cell + 1, h)
        hu = heights.get(cell - grid_w, h)
        hd = heights.get(cell + grid_w, h)
        slope = ((hl - hr) + (hu - hd)) / (4.0 * UNIT)
        shade = 0.55 + 0.45 * math.tanh(slope / shade_denom)
        rgb = tuple(int(c * shade) for c in color)
        tex = layer_color.get(cell)
        if tex is not None:
            rgb = tuple(int(pc + (tc - pc) * 0.6) for pc, tc in zip(rgb, tex))
        level = water_level.get(cell)
        if level is not None:
            depth = min(level - h, 60.0)
            a = 0.5 + depth / 120.0
            rgb = tuple(int(pc + (wc - pc) * a) for pc, wc in zip(rgb, (36, 92, 158)))
        px, py = gx * scale, gy * scale
        if scale == 1:
            img.putpixel((min(px, width - 1), min(py, height - 1)), rgb)
        else:
            draw.rectangle([px, py, px + scale - 1, py + scale - 1], fill=rgb)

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
        xt = int(math.floor(32.0 - wx / TILE_SIZE + 0.002))
        yt = int(math.floor(32.0 - wy / TILE_SIZE + 0.002))
        gx = int(round(((32 - xt) * TILE_SIZE - wx) / UNIT))
        gy = int(round(((32 - yt) * TILE_SIZE - wy) / UNIT))
        if not (0 <= gx <= 128 and 0 <= gy <= 128):
            continue
        px = (xt * 128 + gx - min_gx) * scale
        py = (yt * 128 + gy - min_gy) * scale
        if 0 <= px < width and 0 <= py < height:
            draw.ellipse([px - scale * 2, py - scale * 2, px + scale * 2, py + scale * 2],
                         fill=(255, 82, 82), outline=(120, 10, 10))

    first_stem = next(iter(tiles))[1].stem.rsplit("_", 2)[0] or "map"
    # One stable file per map, overwritten each time: the preview is the
    # agent's working view, not an artifact to accumulate in the workspace.
    name = out or f"{first_stem}_preview.png"
    out_path = resolve_in_workspace(name)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path)
    lines = [
        f"\u041f\u0440\u0435\u0432\u044c\u044e \u0441\u043e\u0445\u0440\u0430\u043d\u0435\u043d\u043e: {out_path.name} ({img.width}x{img.height}, \u0442\u0430\u0439\u043b\u043e\u0432: {len(tiles)}, "
        f"\u043e\u0431\u044a\u0435\u043a\u0442\u043e\u0432 \u043e\u0442\u043c\u0435\u0447\u0435\u043d\u043e: {object_count}). \u0412\u044b\u0441\u043e\u0442\u044b: \u043e\u0442 {round(h_min, 1)} \u0434\u043e {round(h_max, 1)}.",
        f"\u0421\u0443\u0449\u0435\u0441\u0442\u0432\u0443\u044e\u0449\u0438\u0435 \u0442\u0430\u0439\u043b\u044b: \u0441\u0442\u0440\u043e\u043a\u0438 {min_tx}-{max_tx}, \u0441\u0442\u043e\u043b\u0431\u0446\u044b {min_ty}-{max_ty} "
        f"(\u043d\u0430\u043f\u0440\u0438\u043c\u0435\u0440, {next(iter(tiles))[1].name}). \u0420\u0430\u0431\u043e\u0442\u0430\u0439 \u0422\u041e\u041b\u042c\u041a\u041e \u0441 \u044d\u0442\u0438\u043c\u0438 \u0442\u0430\u0439\u043b\u0430\u043c\u0438 - "
        "\u0434\u0440\u0443\u0433\u0438\u0445 \u043d\u043e\u043c\u0435\u0440\u043e\u0432 \u043d\u0430 \u043a\u0430\u0440\u0442\u0435 \u043d\u0435\u0442, \u0432\u044b\u0434\u0443\u043c\u044b\u0432\u0430\u0442\u044c \u0438\u0445 \u043d\u0435\u043b\u044c\u0437\u044f.",
        "\u0426\u0432\u0435\u0442\u043d\u043e\u0439 \u0440\u0435\u043d\u0434\u0435\u0440: \u0440\u0435\u043b\u044c\u0435\u0444 \u0441 \u043e\u0441\u0432\u0435\u0449\u0435\u043d\u0438\u0435\u043c, \u0441\u0438\u043d\u0438\u043c \u043e\u0442\u043c\u0435\u0447\u0435\u043d\u0430 \u0432\u043e\u0434\u0430, \u043a\u0440\u0430\u0441\u043d\u044b\u043c\u0438 \u0442\u043e\u0447\u043a\u0430\u043c\u0438 - \u043e\u0431\u044a\u0435\u043a\u0442\u044b M2/WMO."
        + (f" \u0422\u0435\u043a\u0441\u0442\u0443\u0440\u043d\u044b\u0435 \u0441\u043b\u043e\u0438 \u043f\u043e\u043a\u0430\u0437\u0430\u043d\u044b \u0434\u043b\u044f {textured_tiles} \u0442\u0430\u0439\u043b\u043e\u0432; \u0446\u0432\u0435\u0442\u0430 \u0442\u0435\u043a\u0441\u0442\u0443\u0440 \u0441\u0445\u0435\u043c\u0430\u0442\u0438\u0447\u0435\u0441\u043a\u0438\u0435 (\u043f\u043e \u0438\u043c\u0435\u043d\u0438 \u0444\u0430\u0439\u043b\u0430), \u043d\u0435 \u0440\u0435\u0430\u043b\u044c\u043d\u044b\u0435." if textured_tiles else ""),
    ]
    if flat_texture_chunks:
        lines.append(f"\u0421\u043b\u043e\u0451\u043c \u0431\u0435\u0437 \u0430\u043b\u044c\u0444\u044b (\u0441\u0436\u0430\u0442\u044b\u0439 MCAL) \u0437\u0430\u043b\u0438\u0442\u0438 \u0447\u0430\u043d\u043a \u0440\u043e\u0432\u043d\u043e: {flat_texture_chunks} - \u0433\u0440\u0430\u043d\u0438\u0446\u044b \u0442\u0430\u043a\u0438\u0445 \u0441\u043b\u043e\u0451\u0432 \u043f\u0440\u0438\u0431\u043b\u0438\u0437\u0438\u0442\u0435\u043b\u044c\u043d\u044b.")
    if skipped:
        lines.append(f"\u041f\u0440\u043e\u043f\u0443\u0449\u0435\u043d\u043e \u043d\u0435\u043f\u043e\u0434\u0434\u0435\u0440\u0436\u0438\u0432\u0430\u0435\u043c\u044b\u0445 \u0444\u0430\u0439\u043b\u043e\u0432: {len(skipped)} (\u043d\u0430\u043f\u0440\u0438\u043c\u0435\u0440, {skipped[0]}).")
    return "\n".join(lines)


@agents.tool(model_access="direct")
async def adt_diff_preview(path: str, backup: str = "") -> str:
    """Render a PNG showing height differences between an edited ADT tile and its pre-edit
    backup: red = raised, blue = lowered, gray = unchanged. Attach the file to the reply
    after terrain edits so the user sees what changed. backup: optional file name from
    list_backups (default: the newest backup of this tile)."""
    target = _resolve(path)
    rel = target.relative_to(WORKSPACE_DIR)
    backup_dir = BACKUPS_DIR / rel.parent
    if backup:
        if "/" in backup or "\\" in backup or ".." in backup:
            raise agents.ToolError("backup must be a file name from list_backups, not a path")
        backup_path = backup_dir / backup
        if not backup_path.is_file():
            raise agents.ToolError(
                f"бэкап '{backup}' не найден для '{rel.as_posix()}' - возьми точное имя из list_backups"
            )
    else:
        candidates = sorted(
            backup_dir.glob(f"{rel.stem}.*{rel.suffix}.bak"),
            key=lambda p: p.stat().st_mtime,
        )
        if not candidates:
            raise agents.ToolError(
                f"для '{rel.as_posix()}' нет бэкапа - сравнивать не с чем (файл не редактировался в приложении)"
            )
        backup_path = candidates[-1]
    before, _ = _global_height_grid(backup_path.read_bytes())
    after, _ = _global_height_grid(_load_adt(target))
    deltas: list[tuple[int, int, float]] = []
    max_abs = 0.0
    for gy in range(129):
        for gx in range(129):
            b, a = before[gy][gx], after[gy][gx]
            if b is None or a is None:
                continue
            d = a - b
            if abs(d) > 1e-4:
                deltas.append((gy, gx, d))
                max_abs = max(max_abs, abs(d))
    if not deltas:
        raise agents.ToolError(
            f"высоты '{rel.as_posix()}' и бэкапа '{backup_path.name}' совпадают - правок рельефа нет"
        )
    img = Image.new("RGB", (129, 129), (40, 40, 48))
    px = img.load()
    for gy, gx, d in deltas:
        intensity = abs(d) / max_abs
        v = int(70 + 185 * intensity)
        px[gx, gy] = (v, 60, 60) if d > 0 else (60, 60, v)
    img = img.resize((516, 516), Image.NEAREST)
    out_rel = rel.with_name(f"{rel.stem}_diff.png")
    img.save(WORKSPACE_DIR / out_rel)
    up = max(d for _, _, d in deltas)
    down = min(d for _, _, d in deltas)
    return (
        f"Diff preview saved: '{out_rel.as_posix()}' - красным поднято до +{up:.1f} ярдов, "
        f"синим опущено до {down:.1f} ярдов (сравнение с бэкапом '{backup_path.name}'). "
        "Приложи этот файл к ответу пользователю."
    )


@agents.tool(model_access="direct")
async def teleport_coords(
    path: str,
    x: float | None = None,
    y: float | None = None,
) -> dict[str, object]:
    """Verified teleport point for a tile of ANY map, custom maps included (never
    invent teleport numbers - always end a map-task reply with the numbers from
    this tool). path: an ADT file in the workspace, e.g.
    'unpacked/mymap/mymap_32_32.adt' or 'testmap_32_32.adt'. x/y: optional world
    coords of the exact point (default: tile center). Returns map name, tile
    row/col, exact X, Y and Z (terrain height at the point, bilinear over MCVT)
    plus a GM-teleport hint; for a custom map the numbers work once the user has
    installed the map and teleports by its map id/name."""
    import math as _math

    from coords import TILE_SIZE, tile_bounds

    target = _resolve(path)
    if target.suffix.lower() != ".adt":
        raise agents.ToolError(f"'{path}' - это не .adt файл")
    m = re.match(r"(.+)_(\d+)_(\d+)\.adt$", target.name, re.IGNORECASE)
    if not m:
        raise agents.ToolError(
            f"не смог разобрать имя тайла '{target.name}' (ожидалось <карта>_<row>_<col>.adt)"
        )
    map_name, row, col = m.group(1), int(m.group(2)), int(m.group(3))
    min_x, max_x, min_y, max_y = tile_bounds(row, col)
    if x is None:
        x = (min_x + max_x) / 2.0
    if y is None:
        y = (min_y + max_y) / 2.0
    if not (min_x - 1.0 <= x <= max_x + 1.0 and min_y - 1.0 <= y <= max_y + 1.0):
        raise agents.ToolError(
            f"точка ({x:.1f}, {y:.1f}) вне тайла {map_name}_{row}_{col} "
            f"(X {min_x:.0f}..{max_x:.0f}, Y {min_y:.0f}..{max_y:.0f}); подбери тайл через "
            "coords-правило: col = floor(32 - X/533.33), row = floor(32 - Y/533.33)"
        )
    tiles = _load_tiles(target.name)
    data = None
    for key, chunks in tiles.items():
        (tx_, ty_), tile_path = key
        if (tx_, ty_) == (row, col) and tile_path == target:
            data = chunks
            break
    if data is None:
        # exact path may differ in case; fall back to any tile with these coords
        for key, chunks in tiles.items():
            (tx_, ty_), _p = key
            if (tx_, ty_) == (row, col):
                data = chunks
                break
    if not data:
        raise agents.ToolError(f"не смог прочитать чанки тайла '{target.name}'")

    unit = TILE_SIZE / 16.0 / 8.0  # MCVT vertex step, 4.1666 yd
    best = None
    for (_ix, _iy), (pos_x, pos_y, grid) in data.items():
        # Within a chunk, MCVT rows run along world X (X = pos_x - k*unit) and
        # columns along world Y (Y = pos_y - j*unit) - the verified convention.
        fk = (pos_x - x) / unit
        fj = (pos_y - y) / unit
        if -1e-6 <= fk <= 8 + 1e-6 and -1e-6 <= fj <= 8 + 1e-6:
            best = (max(0.0, min(8.0, fk)), max(0.0, min(8.0, fj)), grid)
            break
    if best is None:
        raise agents.ToolError(
            f"точка ({x:.1f}, {y:.1f}) не попала ни в один чанк тайла (позиции чанков "
            "в файле нестандартные) - проверь файл через adt_info"
        )
    fk, fj, grid = best
    k0, j0 = min(7, int(fk)), min(7, int(fj))
    tk, tj = fk - k0, fj - j0
    z = (
        grid[k0][j0] * (1 - tk) * (1 - tj)
        + grid[k0 + 1][j0] * tk * (1 - tj)
        + grid[k0][j0 + 1] * (1 - tk) * tj
        + grid[k0 + 1][j0 + 1] * tk * tj
    )
    return {
        "map": map_name,
        "tile": f"{row}_{col}",
        "row": row,
        "col": col,
        "x": round(x, 2),
        "y": round(y, 2),
        "z": round(z, 2),
        "tile_bounds": {
            "min_x": round(min_x, 1), "max_x": round(max_x, 1),
            "min_y": round(min_y, 1), "max_y": round(max_y, 1),
        },
        "note": (
            f"Телепорт: карта '{map_name}' (тайл {row}_{col}), точка X={x:.1f}, Y={y:.1f}, "
            f"Z={z:.1f} (высота рельефа под точкой). Для кастомной карты числа действуют "
            "после установки карты в клиент: телепортруйся GM-командой с ID/именем карты "
            "из Map.db2 (его назначает установка), затем координаты X Y Z. В ответе "
            "пользователю приводи именно эти числа и не пересчитывай их."
        ),
    }
