"""Install edited WotLK 3.3.5 maps into a game client and regenerate the M-key world map.

The 3.3.5a client reads map data from MPQ archives in Data/. This tool packs the
edited ADT/WDT/WDL files into a custom patch MPQ (patch-4.MPQ or the next free
number) and renders minimap textures (World\\Maps\\<map>\\map<x>_<y>.blp) straight
from the edited terrain heights and MCLQ water, so the world map (M key) matches
what the edited files actually contain.

MPQ files are written in store mode (no compression) - the client reads them fine,
and the format stays simple enough to generate reliably. Ownership of patch files
written by this tool is tracked with a small JSON sidecar next to the archive, so
foreign patches are never overwritten.

Modern (CASC) clients cannot be written to directly - the tool returns the exact
MapUpconverter install steps instead.
"""

import fnmatch
import json
import re
import struct
from datetime import datetime
from pathlib import Path

from PIL import Image
from mistralai import agents

from adt_tools import _find_subchunk, _mcnks
from workspace_tools import WORKSPACE_DIR, match_pattern

_CLIENT_FILE = Path(__file__).resolve().parent / "client.txt"
_UPCONVERTER_FILE = Path(__file__).resolve().parent / "upconverter_dir.txt"
_TILE_RE_STEM = re.compile(r"^(?P<map>.+)_(?P<tx>\d{1,2})_(?P<ty>\d{1,2})$", re.IGNORECASE)
_PATCH_NUMBERS = range(4, 10)

_MPQ_FILE_EXISTS = 0x80000000
_MPQ_SINGLE_UNIT = 0x01000000


def _crypt_table() -> list[int]:
    table = [0] * 0x500
    seed = 0x00100001
    for index1 in range(0x100):
        index2 = index1
        for _ in range(5):
            seed = (seed * 125 + 3) % 0x2AAAAB
            t1 = (seed & 0xFFFF) << 16
            seed = (seed * 125 + 3) % 0x2AAAAB
            table[index2] = t1 | (seed & 0xFFFF)
            index2 += 0x100
    return table


_CRYPT = _crypt_table()


def _mpq_hash(string: str, seed_type: int) -> int:
    seed1 = 0x7FED7FED
    seed2 = 0xEEEEEEEE
    for ch in string.upper():
        value = ord(ch)
        seed1 = (_CRYPT[(seed_type << 8) + value] ^ (seed1 + seed2)) & 0xFFFFFFFF
        seed2 = (value + seed1 + seed2 + (seed2 << 5) + 3) & 0xFFFFFFFF
    return seed1


def _crypt_block(data: bytearray, key: int) -> None:
    seed = 0xEEEEEEEE
    for i in range(0, len(data), 4):
        seed = (seed + _CRYPT[0x400 + (key & 0xFF)]) & 0xFFFFFFFF
        value = int.from_bytes(data[i:i + 4], "little")
        ch = value ^ ((key + seed) & 0xFFFFFFFF)
        data[i:i + 4] = ch.to_bytes(4, "little")
        key = ((((~key) << 0x15) + 0x11111111) | (key >> 0x0B)) & 0xFFFFFFFF
        seed = (ch + seed + (seed << 5) + 3) & 0xFFFFFFFF


def _encrypt_block(data: bytearray, key: int) -> None:
    seed = 0xEEEEEEEE
    for i in range(0, len(data), 4):
        seed = (seed + _CRYPT[0x400 + (key & 0xFF)]) & 0xFFFFFFFF
        value = int.from_bytes(data[i:i + 4], "little")
        ch = value ^ ((key + seed) & 0xFFFFFFFF)
        data[i:i + 4] = ch.to_bytes(4, "little")
        key = ((((~key) << 0x15) + 0x11111111) | (key >> 0x0B)) & 0xFFFFFFFF
        seed = (value + seed + (seed << 5) + 3) & 0xFFFFFFFF


def write_mpq(dest: Path, files: dict[str, bytes]) -> None:
    names = list(files) + ["(listfile)"]
    hash_size = 4
    while hash_size < 2 * len(names):
        hash_size *= 2

    free = b"\xff" * 16
    hash_raw = bytearray(free * hash_size)
    occupied: set[int] = set()
    for index, name in enumerate(names):
        slot = _mpq_hash(name, 0) % hash_size
        while slot in occupied:
            slot = (slot + 1) % hash_size
        occupied.add(slot)
        struct.pack_into(
            "<IIHHI", hash_raw, slot * 16,
            _mpq_hash(name, 1), _mpq_hash(name, 2), 0, 0, index,
        )

    blocks: list[tuple[int, int, int, int]] = []
    payload = bytearray()
    offset = 0x200
    for name in names:
        content = files.get(name)
        if content is None:
            content = "\r\n".join(names).encode("ascii", "replace")
        blocks.append((offset, len(content), len(content), _MPQ_FILE_EXISTS | _MPQ_SINGLE_UNIT))
        payload += content
        offset += len(content)

    _encrypt_block(hash_raw, _mpq_hash("(hash table)", 3))

    block_raw = bytearray()
    for block in blocks:
        block_raw += struct.pack("<IIII", *block)
    _encrypt_block(block_raw, _mpq_hash("(block table)", 3))

    hash_offset = 0x200 + len(payload)
    block_offset = hash_offset + len(hash_raw)
    archive_size = block_offset + len(block_raw)
    header = struct.pack(
        "<4sIIHHIIII", b"MPQ\x1a", 0x20, archive_size, 0, 3,
        hash_offset, block_offset, hash_size, len(blocks),
    )

    dest.parent.mkdir(parents=True, exist_ok=True)
    with open(dest, "wb") as handle:
        handle.write(header)
        handle.write(b"\x00" * (0x200 - len(header)))
        handle.write(payload)
        handle.write(hash_raw)
        handle.write(block_raw)


def _blp_bytes(img: Image.Image) -> bytes:
    img = img.convert("RGBA")
    width, height = img.size
    offsets = [0] * 16
    sizes = [0] * 16
    pixels = img.tobytes("raw", "BGRA")
    offsets[0] = 148
    sizes[0] = len(pixels)
    header = struct.pack(
        "<4sIBBBBII16I16I",
        b"BLP2", 1, 3, 8, 8, 1, width, height, *offsets, *sizes,
    )
    return header + pixels


_HEIGHT_STOPS = [
    (0.00, (52, 96, 48)),
    (0.22, (78, 122, 56)),
    (0.42, (132, 124, 68)),
    (0.62, (140, 126, 108)),
    (0.82, (152, 148, 142)),
    (1.00, (238, 241, 246)),
]
_WATER_COLORS = [(28, 46, 96), (30, 68, 132), (48, 100, 170)]


def _terrain_color(frac: float) -> tuple[int, int, int]:
    for (fa, ca), (fb, cb) in zip(_HEIGHT_STOPS, _HEIGHT_STOPS[1:]):
        if frac <= fb:
            t = (frac - fa) / ((fb - fa) or 1.0)
            return tuple(round(a + (b - a) * t) for a, b in zip(ca, cb))
    return _HEIGHT_STOPS[-1][1]


def _water_color(depth: float) -> tuple[int, int, int]:
    frac = max(0.0, min(1.0, depth / 20.0))
    index = min(int(frac * len(_WATER_COLORS)), len(_WATER_COLORS) - 1)
    return _WATER_COLORS[index]


def _render_tile(data: bytes) -> Image.Image:
    heights: list[list[float | None]] = [[None] * 129 for _ in range(129)]
    water: dict[tuple[int, int], float] = {}
    for mcnk_off in _mcnks(data):
        _flags, index_x, index_y, _n = struct.unpack_from("<IIII", data, mcnk_off + 8)
        pos_x, pos_y, pos_z = struct.unpack_from("<fff", data, mcnk_off + 8 + 0x68)
        del pos_x, pos_y
        cvt_off, _ = _find_subchunk(data, mcnk_off, "MCVT")
        if cvt_off is None:
            continue
        rel = struct.unpack_from("<145f", data, cvt_off + 8)
        for r in range(9):
            for c in range(9):
                gx, gy = index_x * 8 + c, index_y * 8 + r
                if 0 <= gx < 129 and 0 <= gy < 129:
                    heights[gy][gx] = pos_z + rel[r * 17 + c]
        clq_off, clq_size = _find_subchunk(data, mcnk_off, "MCLQ")
        if clq_off is None or clq_size < 8 + 81 * 8 + 64:
            continue
        base = clq_off + 8
        levels = [struct.unpack_from("<f", data, base + 8 + k * 8)[0] for k in range(81)]
        for r in range(8):
            for c in range(8):
                flag = data[base + 8 + 648 + r * 8 + c]
                if flag == 0x0F:
                    continue
                corners = [heights[index_y * 8 + r + dr][index_x * 8 + c + dc] for dr in (0, 1) for dc in (0, 1)]
                ground = min(v for v in corners if v is not None)
                level = min(levels[r * 9 + c], levels[r * 9 + c + 1], levels[(r + 1) * 9 + c], levels[(r + 1) * 9 + c + 1])
                if level <= ground:
                    water[(index_x * 8 + c, index_y * 8 + r)] = max(0.0, ground - level)

    values = [v for row in heights for v in row if v is not None]
    if not values:
        raise agents.ToolError("В тайле нет данных высот (MCVT) — миникарту построить нельзя.")
    h_min, h_max = min(values), max(values)
    span = (h_max - h_min) or 1.0

    img = Image.new("RGB", (129, 129), (24, 28, 34))
    pixels = img.load()
    for gy in range(129):
        for gx in range(129):
            h = heights[gy][gx]
            if h is None:
                continue
            cell = (min(gx, 127), min(gy, 127))
            if cell in water:
                color = _water_color(water[cell])
            else:
                color = _terrain_color((h - h_min) / span)
            left = heights[gy][max(gx - 1, 0)] or h
            right = heights[gy][min(gx + 1, 128)] or h
            up = heights[max(gy - 1, 0)][gx] or h
            down = heights[min(gy + 1, 128)][gx] or h
            slope = (abs(right - left) + abs(down - up)) / 8.0
            shade = max(0.55, 1.0 - slope * 0.35 + (up - down) * 0.012)
            pixels[gx, gy] = tuple(min(255, round(v * shade)) for v in color)

    return img.resize((256, 256), Image.LANCZOS)


def _collect_map_files(pattern: str) -> tuple[list[tuple[Path, bytes, int, int]], list[Path], list[str]]:
    if not pattern:
        pattern = "*.adt"
    adts: dict[tuple[str, int, int], tuple[bool, Path, bytes]] = {}
    wdts: list[Path] = []
    skipped: list[str] = []
    for path in sorted(WORKSPACE_DIR.rglob("*")):
        if not path.is_file():
            continue
        suffix = path.suffix.lower()
        name = path.name.lower()
        if suffix == ".wdt":
            wdts.append(path)
        if suffix != ".adt" or not (fnmatch.fnmatch(name, pattern.lower()) or match_pattern(path, pattern.lower())):
            continue
        match = _TILE_RE_STEM.match(path.stem)
        if match is None:
            skipped.append(f"{path.name} (имя не похоже на <карта>_<x>_<y>)")
            continue
        try:
            data = path.read_bytes()
        except OSError as exc:
            skipped.append(f"{path.name}: {exc}")
            continue
        if data[:4] != b"REVM":
            skipped.append(f"{path.name} (split-ADT 9.2.7 — не подходит для клиента 3.3.5)")
            continue
        key = (match.group("map").lower(), int(match.group("tx")), int(match.group("ty")))
        edited = "_edited" in path.stem.lower()
        current = adts.get(key)
        if current is None or (edited and not current[0]):
            adts[key] = (edited, path, data)
    tiles = []
    for (_map_key, tx, ty), (edited, path, data) in sorted(adts.items()):
        tiles.append((path, data, tx, ty))
    return tiles, wdts, skipped


def _preview_sheet(tiles: list[tuple[Path, bytes, int, int]], map_name: str) -> tuple[Image.Image, str]:
    min_x = min(t[2] for t in tiles)
    max_x = max(t[2] for t in tiles)
    min_y = min(t[3] for t in tiles)
    max_y = max(t[3] for t in tiles)
    sheet = Image.new("RGB", ((max_x - min_x + 1) * 256, (max_y - min_y + 1) * 256), (12, 14, 18))
    rendered = 0
    for _path, data, tx, ty in tiles:
        try:
            tile_img = _render_tile(data)
        except Exception:
            continue
        sheet.paste(tile_img, ((tx - min_x) * 256, (ty - min_y) * 256))
        rendered += 1
    if rendered == 0:
        raise agents.ToolError(
            "\u041d\u0438 \u043e\u0434\u0438\u043d \u0442\u0430\u0439\u043b \u043d\u0435 \u0443\u0434\u0430\u043b\u043e\u0441\u044c \u043e\u0442\u0440\u0435\u043d\u0434\u0435\u0440\u0438\u0442\u044c \u0434\u043b\u044f \u043a\u0430\u0440\u0442\u044b M "
            "(\u0432 \u0444\u0430\u0439\u043b\u0430\u0445 \u043d\u0435\u0442 \u0434\u0430\u043d\u043d\u044b\u0445 \u0432\u044b\u0441\u043e\u0442 MCVT)."
        )
    preview_name = f"{map_name}_worldmap.png"
    sheet.save(WORKSPACE_DIR / preview_name)
    return sheet, preview_name


def _prepare_modern(
    tiles: list[tuple[Path, bytes, int, int]], map_name: str, upconverter_dir: str
) -> tuple[Path, int]:
    if upconverter_dir:
        base = Path(upconverter_dir)
        if not base.is_dir():
            raise agents.ToolError(f"\u041f\u0430\u043f\u043a\u0430 inputDir MapUpconverter \u043d\u0435 \u043d\u0430\u0439\u0434\u0435\u043d\u0430: {upconverter_dir}")
    else:
        base = WORKSPACE_DIR / "upconverter_input"
    tex_dir = base / "textures" / "maptextures"
    mini_dir = base / "textures" / "minimap"
    tex_dir.mkdir(parents=True, exist_ok=True)
    mini_dir.mkdir(parents=True, exist_ok=True)
    count = 0
    for _path, data, tx, ty in tiles:
        try:
            tile_img = _render_tile(data)
        except Exception:
            continue
        name = f"{map_name}_{tx}_{ty}.blp"
        (tex_dir / name).write_bytes(_blp_bytes(tile_img))
        (mini_dir / name).write_bytes(_blp_bytes(tile_img))
        count += 1
    if count == 0:
        raise agents.ToolError(
            "\u041d\u0438 \u043e\u0434\u0438\u043d \u0442\u0430\u0439\u043b \u043d\u0435 \u0443\u0434\u0430\u043b\u043e\u0441\u044c \u043e\u0442\u0440\u0435\u043d\u0434\u0435\u0440\u0438\u0442\u044c "
            "(\u0432 \u0444\u0430\u0439\u043b\u0430\u0445 \u043d\u0435\u0442 \u0434\u0430\u043d\u043d\u044b\u0445 \u0432\u044b\u0441\u043e\u0442 MCVT)."
        )
    return base, count


def _detect_client(root: Path) -> str:
    if (root / ".build.info").is_file() or any((root / d).is_dir() for d in ("_retail_", "_classic_", "_classic_era_", "_ptr_")):
        return "modern"
    data = root / "Data"
    if data.is_dir():
        return "wotlk"
    return "unknown"


@agents.tool(model_access="direct")
async def install_map_to_client(
    client_path: str = "", pattern: str = "*.adt", upconverter_dir: str = ""
) -> str:
    """Deliver the edited map and regenerated M-key world map textures to the game client.
    For a 9.2.7 (CASC) client: renders colored M-map and minimap BLPs from the edited terrain into
    the MapUpconverter input layout (textures/maptextures + textures/minimap), ready for the usual
    MapUpconverter Epsilon/Arctium patch run - no server database touched. upconverter_dir: the
    converter's inputDir, remembered and reused. For a 3.3.5 client: packs ADT/WDT/WDL plus the
    M-map BLPs into Data/patch-N.MPQ (custom patch, foreign patches untouched). Both variants save
    a colored <map>_worldmap.png preview to the workspace. client_path: game client folder,
    saved and reused next time.
    """
    client_path = (client_path or "").strip().strip('"')
    if client_path:
        _CLIENT_FILE.write_text(client_path, encoding="utf-8")
    else:
        client_path = _CLIENT_FILE.read_text(encoding="utf-8", errors="replace").strip() if _CLIENT_FILE.is_file() else ""

    upconverter_dir = (upconverter_dir or "").strip().strip('"')
    if upconverter_dir:
        _UPCONVERTER_FILE.write_text(upconverter_dir, encoding="utf-8")
    elif _UPCONVERTER_FILE.is_file():
        upconverter_dir = _UPCONVERTER_FILE.read_text(encoding="utf-8", errors="replace").strip()

    root = Path(client_path) if client_path else None
    if root is not None and not root.is_dir():
        raise agents.ToolError(f"Папка клиента не найдена: {client_path}")
    kind = _detect_client(root) if root is not None else "modern"
    if kind == "wotlk" and root is not None:
        data_dir = root / "Data"
        looks_like_client = any((root / exe).is_file() for exe in ("Wow.exe", "Wow-64.exe")) or any(
            (data_dir / mpq).is_file() for mpq in ("common.MPQ", "expansion.MPQ", "lichking.MPQ")
        )
        if not looks_like_client:
            raise agents.ToolError(
                f"В '{root}' нет Wow.exe/Wow-64.exe и в Data/ нет common/expansion/lichking.MPQ - "
                "это не похоже на папку игрового клиента 3.3.5. Укажи корневую папку клиента."
            )

    tiles, wdts, skipped = _collect_map_files(pattern)
    if not tiles:
        detail = "; ".join(skipped[:3]) if skipped else "нет файлов по шаблону"
        raise agents.ToolError(
            f"В рабочей папке нет WotLK 3.3.5 .adt-файлов по шаблону '{pattern}' ({detail})."
        )
    map_name = wdts[0].stem if wdts else Path(tiles[0][0].stem.replace("_edited", "")).stem

    if kind != "wotlk":
        base, count = _prepare_modern(tiles, map_name, upconverter_dir)
        _preview_sheet(tiles, map_name)
        return (
            f"Карта «{map_name}» подготовлена для 9.2.7-клиента: {count} тайлов — текстуры карты M "
            f"(world/maptextures) и круглой миникарты (world/minimaps) записаны в {base}/textures/. "
            f"Превью карты M сохранено и прикреплено к ответу. "
            "Дальше как обычно: запусти Map Converter GUI (MapUpconverter) с этим inputDir — он перекодирует "
            "текстуры в DXT5/DXT1, пропишет FDID в WDT и добавит их в патч Epsilon/Arctium автоматически. "
            "База данных сервера не нужна."
            + ("" if upconverter_dir else " Назови путь к inputDir MapUpconverter — запишу текстуры сразу туда (запомню его).")
        )

    if root is None:
        raise agents.ToolError(
            "Не указан путь к папке игрового клиента 3.3.5. Попроси пользователя назвать путь к папке клиента "
            "(например C:/Games/WoW 3.3.5) и вызови install_map_to_client ещё раз с client_path."
        )

    files: dict[str, bytes] = {}
    installed_adts: list[str] = []
    for path, data, tx, ty in tiles:
        match = _TILE_RE_STEM.match(path.stem)
        base = match.group("map") if match else map_name
        files[f"World\\Maps\\{map_name}\\{map_name}_{tx}_{ty}.adt"] = data
        installed_adts.append(f"{map_name}_{tx}_{ty}.adt")

    wdl_name = f"{map_name}_edited.wdl"
    wdl = next((p for p in sorted(WORKSPACE_DIR.rglob("*.wdl")) if p.name.lower() == wdl_name.lower()), None)
    wdl = wdl or next((p for p in sorted(WORKSPACE_DIR.rglob("*.wdl")) if p.stem.lower() == map_name.lower()), None)
    if wdl is not None:
        files[f"World\\Maps\\{map_name}\\{map_name}.wdl"] = wdl.read_bytes()

    for wdt in wdts:
        files[f"World\\Maps\\{map_name}\\{map_name}.wdt"] = wdt.read_bytes()
        break

    minimaps = 0
    for path, data, tx, ty in tiles:
        try:
            tile_img = _render_tile(data)
        except Exception:
            continue
        files[f"World\\Maps\\{map_name}\\map{tx}_{ty}.blp"] = _blp_bytes(tile_img)
        minimaps += 1

    data_dir = root / "Data"
    target: Path | None = None
    sidecar: Path | None = None
    for n in _PATCH_NUMBERS:
        candidate = data_dir / f"patch-{n}.MPQ"
        marker = data_dir / f"noggit-assistant-patch-{n}.json"
        if not candidate.exists():
            target, sidecar = candidate, marker
            break
        if marker.exists():
            target, sidecar = candidate, marker
            break
    if target is None or sidecar is None:
        # patch-4..9 are all taken by foreign patches: fall back to a free LETTER
        # slot. The 3.3.5a client loads letter patches after the numbered ones
        # (patch-A..patch-Z), so the highest free letter overrides every existing
        # custom patch - exactly what delivering an edited map needs. Existing
        # letters in this client (S, U, Y, ...) confirm letter patches load fine.
        for letter in "ZYXWVUTSRQPONMLKJIHGFEDCBA":
            candidate = data_dir / f"patch-{letter}.MPQ"
            taken = any(
                p.name.lower() == f"patch-{letter}.mpq" for p in data_dir.iterdir() if p.is_file()
            )
            if not taken:
                target, sidecar = candidate, data_dir / f"noggit-assistant-patch-{letter}.json"
                break
    if target is None or sidecar is None:
        raise agents.ToolError(
            "В Data/ заняты все номера patch-4..patch-9 и все буквенные слоты patch-A..patch-Z, "
            "и ни один из них не создан ассистентом. Освободи слот или удали старый патч "
            "ассистента (рядом с ним лежит noggit-assistant-patch-N.json)."
        )
    overwritten = target.exists()
    write_mpq(target, files)
    sidecar.write_text(
        json.dumps({"map": map_name, "files": sorted(files), "updated": datetime.now().isoformat(timespec="seconds")}, ensure_ascii=False),
        encoding="utf-8",
    )

    _sheet, preview_name = _preview_sheet(tiles, map_name)

    summary = (
        f"Карта «{map_name}» установлена в клиент ({'обновлён' if overwritten else 'создан'} {target.name}): "
        f"тайлов ADT: {len(installed_adts)}, WDT: {'да' if wdts else 'нет'}, WDL: {'да' if wdl else 'нет'}, "
        f"миникарт для карты (M): {minimaps}."
        + (f" Пропущено: {'; '.join(skipped[:3])}." if skipped else "")
        + f" Превью карты M сохранено: {preview_name}."
        + " Перезапусти клиент — изменения рельефа и карта на клавише M будут совпадать с правками."
        + " Если играешь на сервере — не забудь прогнать map extractor ядра по новой карте."
    )
    return summary
