"""Batch processing of whole maps (many ADT tiles) and WDT-based map audit.

Reuses the low-level ADT internals from adt_tools. All edits write NEW files
(<stem>_edited.adt), originals are never modified.
"""

import fnmatch
import struct
from pathlib import Path

from mistralai import agents

from adt_tools import (
    TILE_SIZE,
    _chunks,
    _edit_mcnk_heights,
    _edit_objects,
    _find_subchunk,
    _load_adt,
    _mcnks,
)
from workspace_tools import WORKSPACE_DIR, resolve_in_workspace

MAX_BATCH_FILES = 64


def _workspace_adts(pattern: str) -> list[Path]:
    if not pattern:
        pattern = "*.adt"
    pattern = pattern.lower()
    found = [
        p for p in WORKSPACE_DIR.rglob("*")
        if p.is_file() and p.suffix.lower() == ".adt" and fnmatch.fnmatch(p.name.lower(), pattern)
    ]
    found.sort()
    if not found:
        raise agents.ToolError(
            f"No .adt files in the workspace matching '{pattern}'. "
            "Attach the map archive first."
        )
    if len(found) > MAX_BATCH_FILES:
        found = found[:MAX_BATCH_FILES]
    return found


def _batch_edited_path(target: Path) -> Path:
    result = target.with_name(target.stem + "_edited" + target.suffix)
    counter = 2
    while result.exists():
        result = target.with_name(f"{target.stem}_edited_{counter}{target.suffix}")
        counter += 1
    return result


def _rel(path: Path) -> str:
    return path.relative_to(WORKSPACE_DIR).as_posix()


@agents.tool(model_access="direct")
async def adt_batch_terrain(
    pattern: str,
    mode: str,
    amount: float,
    center_x: float | None = None,
    center_y: float | None = None,
    radius: float | None = None,
) -> dict[str, object]:
    """Apply one terrain edit to MANY ADT tiles of the same map at once (batch).

    pattern: filename wildcard, e.g. "*.adt" for all tiles or "my_map_*.adt".
    mode: "shift" (amount<0 lowers terrain), "dome", "bowl" (need center_x/center_y/radius,
    world coords work across tile borders), "flatten_to" (set heights to Z=amount).
    Returns a per-file result list. Originals are never modified - look for *_edited.adt.
    """
    if mode not in ("shift", "dome", "bowl", "flatten_to"):
        raise agents.ToolError(f"unknown mode '{mode}'; use shift, dome, bowl or flatten_to")
    if mode in ("dome", "bowl") and (center_x is None or center_y is None or radius is None):
        raise agents.ToolError("modes 'dome'/'bowl' need center_x, center_y and radius")

    def transform(value: float, pos_x: float, pos_y: float) -> float:
        if mode == "shift":
            return value + amount
        if mode == "flatten_to":
            return amount
        dist = ((pos_x - center_x) ** 2 + (pos_y - center_y) ** 2) ** 0.5
        factor = max(0.0, 1.0 - dist / radius)
        return value + amount * factor if mode == "dome" else value - amount * factor

    results: list[dict[str, object]] = []
    for target in _workspace_adts(pattern):
        try:
            data = bytearray(_load_adt(target))
            changed_chunks = 0
            changed_vertices = 0
            for mcnk_off in _mcnks(data):
                pos_x, pos_y, _ = struct.unpack_from("<fff", data, mcnk_off + 8 + 0x68)
                changed = _edit_mcnk_heights(data, mcnk_off, transform)
                if changed:
                    changed_chunks += 1
                    changed_vertices += changed
            if changed_vertices == 0:
                results.append({"file": _rel(target), "skipped": "nothing in scope"})
                continue
            out = _batch_edited_path(target)
            out.write_bytes(bytes(data))
            results.append({
                "file": _rel(target),
                "saved_as": _rel(out),
                "chunks_updated": changed_chunks,
                "vertices_updated": changed_vertices,
            })
        except agents.ToolError as exc:
            results.append({"file": _rel(target), "error": str(exc)})
        except Exception as exc:
            results.append({"file": _rel(target), "error": f"unreadable: {exc}"})

    saved = sum(1 for r in results if "saved_as" in r)
    return {"processed": len(results), "files_saved": saved, "results": results}


@agents.tool(model_access="direct")
async def adt_batch_objects(
    pattern: str,
    kind: str,
    unique_id: int,
    move_x: float = 0.0,
    move_y: float = 0.0,
    move_z: float = 0.0,
    rotate_x: float = 0.0,
    rotate_y: float = 0.0,
    rotate_z: float = 0.0,
    scale: float | None = None,
) -> dict[str, object]:
    """Move/rotate/scale ONE object placement (same unique_id) across MANY ADT tiles.

    Use when an object sits on a tile border and is placed in several tiles.
    pattern: filename wildcard ("*.adt"). kind: "doodads" (M2) or "wmos".
    Find the unique_id with adt_info. Saves *_edited.adt files, originals untouched.
    """
    if kind not in ("doodads", "wmos"):
        raise agents.ToolError("kind must be 'doodads' or 'wmos'")
    chunk_name = "MDDF" if kind == "doodads" else "MODF"
    entry_size = 36 if chunk_name == "MDDF" else 64
    delta_pos = (move_x, move_y, move_z) if (move_x or move_y or move_z) else None
    delta_rot = (rotate_x, rotate_y, rotate_z) if (rotate_x or rotate_y or rotate_z) else None

    results: list[dict[str, object]] = []
    for target in _workspace_adts(pattern):
        try:
            data = bytearray(_load_adt(target))
            found, _ = _edit_objects(data, chunk_name, entry_size, unique_id, delta_pos, delta_rot, scale)
            out = _batch_edited_path(target)
            out.write_bytes(bytes(data))
            results.append({"file": _rel(target), "saved_as": _rel(out), "placements_updated": found})
        except agents.ToolError as exc:
            results.append({"file": _rel(target), "skipped": str(exc)})
        except Exception as exc:
            results.append({"file": _rel(target), "error": f"unreadable: {exc}"})

    saved = sum(1 for r in results if "saved_as" in r)
    return {"processed": len(results), "files_saved": saved, "results": results}


def _wdt_tile_list(wdt: Path) -> list[tuple[int, int]]:
    data = wdt.read_bytes()
    tiles: list[tuple[int, int]] = []
    for name, offset, size in _chunks(data):
        if name == "MAIN" and size >= 4096 * 8:
            for i in range(4096):
                flags = struct.unpack_from("<I", data, offset + 8 + i * 8)[0]
                if flags & 0x1:
                    tiles.append((i // 64, i % 64))
            break
    return tiles


def _map_prefix(adts: list[Path]) -> str | None:
    for p in adts:
        parts = p.stem.rsplit("_", 2)
        if len(parts) == 3 and parts[1].lstrip("-").isdigit() and parts[2].lstrip("-").isdigit():
            return parts[0]
    return None


@agents.tool(model_access="direct")
async def adt_audit_map(map_name: str | None = None) -> dict[str, object]:
    """Audit a whole map: read the WDT (which tiles exist, flags), then quickly
    check every ADT tile (chunk count, missing heights, object placement counts).
    Use before/after big edits or when the client crashes somewhere on the map.
    Pass map_name (e.g. "my_map") to audit only that map, otherwise the single
    WDT in the workspace is used."""
    wdts = [p for p in WORKSPACE_DIR.rglob("*") if p.is_file() and p.suffix.lower() == ".wdt"]
    if map_name:
        wdts = [p for p in wdts if map_name.lower() in p.stem.lower()]
    if not wdts:
        raise agents.ToolError(
            "No .wdt file found in the workspace. Attach the map archive (it must contain the WDT)."
        )
    wdt = wdts[0]

    wdt_data = wdt.read_bytes()
    mphd_flags = None
    wmo_names: list[str] = []
    for name, offset, size in _chunks(wdt_data):
        if name == "MPHD" and size >= 4:
            mphd_flags = struct.unpack_from("<I", wdt_data, offset + 8)[0]
        elif name in ("MWMO", "MODN"):
            payload = wdt_data[offset + 8:offset + 8 + size]
            wmo_names.extend(s.decode("utf-8", "replace") for s in payload.split(b"\x00") if s)

    all_adts = [
        p for p in WORKSPACE_DIR.rglob("*")
        if p.is_file() and p.suffix.lower() == ".adt"
    ]
    prefix = map_name or _map_prefix(all_adts) or wdt.stem

    def _is_map_tile(p: Path) -> bool:
        parts = p.stem.rsplit("_", 2)
        return (
            len(parts) == 3 and parts[0] == prefix
            and parts[1].lstrip("-").isdigit() and parts[2].lstrip("-").isdigit()
        )

    tiles_on_disk = sorted(p for p in all_adts if _is_map_tile(p))

    declared = _wdt_tile_list(wdt)
    tile_reports: list[dict[str, object]] = []
    total_problems = 0
    for target in tiles_on_disk[:MAX_BATCH_FILES]:
        report: dict[str, object] = {"file": _rel(target)}
        problems: list[str] = []
        try:
            data = _load_adt(target)
            mcnk_offsets = list(_mcnks(data))
            report["chunks_mcnk"] = len(mcnk_offsets)
            if len(mcnk_offsets) != 256:
                problems.append(f"{len(mcnk_offsets)} MCNK chunks (expected 256)")
            no_height = 0
            height_min = None
            height_max = None
            for mcnk_off in mcnk_offsets:
                cvt_off, _ = _find_subchunk(data, mcnk_off, "MCVT")
                if cvt_off is None:
                    no_height += 1
                    continue
                heights = struct.unpack_from("<145f", data, cvt_off + 8)
                lo, hi = min(heights), max(heights)
                height_min = lo if height_min is None else min(height_min, lo)
                height_max = hi if height_max is None else max(height_max, hi)
            report["height_range"] = (
                None if height_min is None else [round(height_min, 2), round(height_max, 2)]
            )
            if no_height:
                problems.append(f"{no_height} chunks without height data")
            for name, offset, size in _chunks(data):
                if name == "MDDF":
                    report["m2_placements"] = size // 36
                elif name == "MODF":
                    report["wmo_placements"] = size // 64
            report.setdefault("m2_placements", 0)
            report.setdefault("wmo_placements", 0)
        except agents.ToolError as exc:
            problems.append(str(exc))
        except Exception as exc:
            problems.append(f"unreadable: {exc}")
        report["problems"] = problems if problems else []
        total_problems += len(problems)
        tile_reports.append(report)

    expected_tiles = declared if declared else None
    missing: list[list[int]] = []
    if expected_tiles is not None:
        have = set()
        for p in tiles_on_disk:
            parts = p.stem.rsplit("_", 2)
            if len(parts) == 3:
                have.add((int(parts[1]), int(parts[2])))
        missing = [[r, c] for r, c in expected_tiles if (r, c) not in have]

    return {
        "map": prefix,
        "wdt": _rel(wdt),
        "wdt_flags": mphd_flags,
        "wmo_global_objects": wmo_names[:20],
        "tiles_declared_in_wdt": len(declared),
        "tiles_found_on_disk": len(tiles_on_disk),
        "tiles_missing_on_disk": missing[:32],
        "tiles_audited": len(tile_reports),
        "total_problems": total_problems,
        "tiles": tile_reports,
    }
