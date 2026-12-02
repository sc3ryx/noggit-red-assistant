"""Zone style profiles: learn the real artistic style of a WoW zone from its original
3.3.5 ADT files (read-only) - texture usage by height/slope, height ranges, typical
terrain forms. Used before artistic terrain edits so the agent matches the Blizzard
style of the zone instead of inventing it. Never writes anything."""

import math
import struct
from pathlib import Path

from mistralai import agents

from adt_tools import _MCVT_UNIT, _chunks, _find_subchunk, _mcnks
from paths_tools import find_map_files, load_paths, map_file_kind

_MAX_SAMPLE = 48


def _slope_angle(dh: float) -> float:
    return math.degrees(math.atan2(abs(dh), _MCVT_UNIT))


def _profile_tile(path: Path) -> dict[str, object] | None:
    try:
        data = path.read_bytes()
    except OSError:
        return None
    textures: list[str] = []
    for name, offset, size in _chunks(data):
        if name == "MTEX":
            textures = [
                s.decode("utf-8", "replace")
                for s in data[offset + 8:offset + 8 + size].split(b"\x00")
                if s
            ]
    heights: list[float] = []
    edges = {"flat": 0, "moderate": 0, "steep": 0, "cliff": 0}
    layer_stats: dict[int, dict[str, float]] = {}

    def entry(tex_id: int) -> dict[str, float]:
        return layer_stats.setdefault(tex_id, {"chunks": 0.0, "slope": 0.0, "height": 0.0})

    chunks_used = 0
    for mcnk_off in _mcnks(data):
        cvt_off, cvt_size = _find_subchunk(data, mcnk_off, "MCVT")
        if cvt_off is None or cvt_size < 145 * 4:
            continue
        chunks_used += 1
        values = struct.unpack_from("<145f", data, cvt_off + 8)
        outer = [values[k * 9:(k + 1) * 9] for k in range(9)]
        for row in outer:
            heights.extend(row)
        max_slope = 0.0
        for k in range(9):
            for j in range(9):
                if j < 8:
                    max_slope = max(max_slope, _slope_angle(outer[k][j + 1] - outer[k][j]))
                if k < 8:
                    max_slope = max(max_slope, _slope_angle(outer[k + 1][j] - outer[k][j]))
        bucket = (
            "flat" if max_slope < 12 else
            "moderate" if max_slope < 35 else
            "steep" if max_slope < 60 else
            "cliff"
        )
        edges[bucket] += 1
        mcly_off, mcly_size = _find_subchunk(data, mcnk_off, "MCLY")
        if mcly_off is not None:
            for i in range(mcly_size // 16):
                (tex_id,) = struct.unpack_from("<I", data, mcly_off + 8 + i * 16)
                stat = entry(tex_id)
                stat["chunks"] += 1
                stat["slope"] += max_slope
                stat["height"] += sum(heights[-81:]) / 81.0
    if not chunks_used:
        return None
    return {
        "textures": textures,
        "height_min": min(heights),
        "height_max": max(heights),
        "edges": edges,
        "layer_stats": layer_stats,
        "chunks_used": chunks_used,
    }


@agents.tool(model_access="direct")
async def zone_style_profile(map_name: str, sample: int = 24) -> dict[str, object]:
    """Build an artistic style profile of a zone from its ORIGINAL 3.3.5 ADT files (READ-ONLY,
    nothing is edited). Source: the user's maps folder (client_wotlk); if it is not set or has
    no such map, the unpacked copy in the workspace (unpacked/) is used. map_name without
    extension, e.g. 'northrend'. Returns: height range, slope distribution, and per-texture
    statistics - on which heights and slopes the zone uses each texture (rocks on cliffs,
    grass on flats, snow on tops, ...). Use it BEFORE artistic terrain edits ("make the
    mountain fit the zone style") to copy the real Blizzard style of this zone, and pass the
    key facts to the user in plain language."""
    map_name = map_name.strip().lower()
    if not map_name:
        raise agents.ToolError("Укажи имя карты, например 'northrend'.")

    from workspace_tools import WORKSPACE_DIR, list_files

    # Workspace unpacked copy FIRST: the user's client_wotlk path often points
    # at a Noggit project with custom map cuts (measured: Circlel's northrend
    # has 24 tiles, max height 207.8 - the real map is 64x64 with the 1499-yd
    # citadel spire), and the style must match the map being edited anyway.
    root_files: list[Path] = [
        WORKSPACE_DIR / entry_path
        for entry_path in (
            Path(entry["name"]) for entry in list_files(include_unpacked=True)
        )
        if entry_path.suffix.lower() == ".adt"
        and map_file_kind(entry_path.stem, entry_path.suffix, map_name) == "root"
    ]
    source_label = "рабочая папка (распакованная карта)"
    if not root_files:
        source = load_paths()["client_wotlk"]
        if source:
            root_files = [
                p for p in find_map_files(Path(source), map_name)
                if map_file_kind(p.stem, p.suffix, map_name) == "root"
            ]
        source_label = str(source) if source else ""
    if not root_files:
        raise agents.ToolError(
            f"Плиток карты '{map_name}' не нашлось ни в папке карт 3.3.5, ни в рабочей папке. "
            "Проверь имя через locate_map_files; если папка карт 3.3.5 не задана — "
            "попроси пользователя задать её через set_paths (client_wotlk) или приложить архив карты."
        )
    root_files.sort(key=lambda p: p.stem)
    step = max(1, len(root_files) // max(1, min(sample, _MAX_SAMPLE)))
    picked = root_files[::step][:max(1, min(sample, _MAX_SAMPLE))]

    profiles = [p for p in (_profile_tile(path) for path in picked) if p]
    if not profiles:
        raise agents.ToolError(
            f"Плитки карты '{map_name}' нашлись, но в них нет данных рельефа (MCVT)."
        )

    edges = {"flat": 0, "moderate": 0, "steep": 0, "cliff": 0}
    for p in profiles:
        for key, value in p["edges"].items():
            edges[key] += value
    total_edges = sum(edges.values()) or 1
    h_min = min(p["height_min"] for p in profiles)
    h_max = max(p["height_max"] for p in profiles)

    texture_rows: list[dict[str, object]] = []
    merged: dict[str, dict[str, float]] = {}
    for p in profiles:
        for tex_id, stat in p["layer_stats"].items():
            textures = p["textures"]
            name = textures[tex_id] if 0 <= tex_id < len(textures) else f"MTEX#{tex_id}"
            row = merged.setdefault(name, {"chunks": 0.0, "slope": 0.0, "height": 0.0})
            for key, value in stat.items():
                row[key] += value
    for name, stat in merged.items():
        chunks = stat["chunks"] or 1.0
        avg_slope = stat["slope"] / chunks
        avg_height = stat["height"] / chunks
        share = (h_max - h_min) or 1.0
        band = (
            "низины" if avg_height < h_min + share * 0.33 else
            "средние высоты" if avg_height < h_min + share * 0.66 else
            "вершины"
        )
        texture_rows.append({
            "texture": name,
            "chunks_using": int(chunks),
            "avg_slope_deg": round(avg_slope, 1),
            "height_band": band,
            "typical_use": (
                "крутые склоны и скалы" if avg_slope >= 35 else
                "ровные участки" if avg_slope < 12 else
                "склоны и переходы"
            ),
        })
    texture_rows.sort(key=lambda row: -int(row["chunks_using"]))
    return {
        "map": map_name,
        "source": source_label or "рабочая папка (распакованная карта)",
        "tiles_sampled": len(profiles),
        "height_range": [round(h_min, 1), round(h_max, 1)],
        "guidance": (
            "height_range - диапазон высот выборки тайлов, это НЕ целевая и НЕ рекомендуемая "
            "высота: НИКОГДА не сплющивай и не выравнивай рельеф под max/min этого диапазона. "
            "Стиль зоны копируется ФОРМАМИ: распределением уклонов (slope_distribution_percent) "
            "и связкой текстур с уклонами. Целевые высоты конкретного тайла бери из "
            "adt_terrain_report этого тайла и задачи пользователя (например, острый пик = "
            "пик выше окрестных вершин, а не выравнивание)."
        ),
        "slope_distribution_percent": {
            key: round(value / total_edges * 100, 1) for key, value in edges.items()
        },
        "textures": texture_rows[:16],
        "note": "профиль построен по оригинальным тайлам зоны - источник только читается",
    }
