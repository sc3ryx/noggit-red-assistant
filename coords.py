"""Single source of truth for coordinate conventions used across the project.

Three coordinate spaces exist in ADT work and mixing them is the classic source of
"moved the object the wrong way" bugs:

1. WORLD (game) coordinates - what tile_from_world_coords and in-game /yy/ commands use.
   64x64 tile grid, each tile 533.33333 yards. Tile indices grow as world coords shrink:
   tile_col = floor(32 - x / 533.33333), tile_row = floor(32 - y / 533.33333).
   File naming: <mapname>_<row>_<col>.adt (row, col - 0-based).

2. FILE coordinates - raw float slots inside the ADT file. Two slot orders for the
   position triple exist in the wild:
   - "up_last":  slots (0, 1) horizontal, slot 2 = height (the order this project's
     readers assume: MCNK 0x68, MDDF/MODF position, bounds).
   - "z_middle": slots (0, 2) horizontal, slot 1 = height (per 1.12 client analysis
     of doodad/WMO placements).
   Which one a given file actually uses is decided by adt_coord_audit, never assumed.

3. CHUNK coordinates - 16x16 chunks per tile, 33.33333 yards each, 0-based (chunk_ix,
   chunk_iy). Chunk header position (0x68) is the chunk's max corner in the same
   horizontal convention as the world axes above.
"""

import math

TILE_SIZE = 533.33333
CHUNKS_PER_TILE = 16
CHUNK_SIZE = TILE_SIZE / CHUNKS_PER_TILE
MAP_TILES = 64
MAP_HALF = (MAP_TILES / 2) * TILE_SIZE

UP_LAST = "up_last"
Z_MIDDLE = "z_middle"


def world_to_tile(x: float, y: float) -> tuple[int, int]:
    """World coords -> (row, col), 0-based, clamped to the 64x64 grid."""
    row = max(0, min(MAP_TILES - 1, math.floor(32.0 - y / TILE_SIZE)))
    col = max(0, min(MAP_TILES - 1, math.floor(32.0 - x / TILE_SIZE)))
    return row, col


def tile_bounds(row: int, col: int) -> tuple[float, float, float, float]:
    """(row, col) -> world bbox (min_x, max_x, min_y, max_y) covered by the tile."""
    max_x = (32.0 - col) * TILE_SIZE
    min_x = max_x - TILE_SIZE
    max_y = (32.0 - row) * TILE_SIZE
    min_y = max_y - TILE_SIZE
    return min_x, max_x, min_y, max_y


def tiles_in_bbox_coords(
    min_x: float, max_x: float, min_y: float, max_y: float
) -> list[tuple[int, int]]:
    """All (row, col) tiles intersecting a world-coordinate bbox."""
    r0 = max(0, min(MAP_TILES - 1, math.floor(32.0 - max_y / TILE_SIZE)))
    r1 = max(0, min(MAP_TILES - 1, math.floor(32.0 - min_y / TILE_SIZE)))
    c0 = max(0, min(MAP_TILES - 1, math.floor(32.0 - max_x / TILE_SIZE)))
    c1 = max(0, min(MAP_TILES - 1, math.floor(32.0 - min_x / TILE_SIZE)))
    return [
        (row, col)
        for row in range(r0, r1 + 1)
        for col in range(c0, c1 + 1)
    ]


def tile_name(map_name: str, row: int, col: int) -> str:
    """Canonical workspace file name for a tile: <map>_<row>_<col>.adt."""
    return f"{map_name}_{row}_{col}.adt"
