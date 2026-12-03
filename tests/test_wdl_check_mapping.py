"""Regression: WDL <-> ADT grid mapping.

One WDL outer point per chunk corner: WDL outer (r, c) = ADT grid point
(r*8, c*8); WDL inner (r, c) = center of chunk (r, c) = grid point
(r*8 + 4, c*8 + 4). Verified against real Blizzard data (northrend 28_21:
0 mismatches with this mapping, ~80 with the older r*16 one).
"""

import asyncio
import struct

from _base import WorkspaceTestCase
from _synth import build_adt

import wdl_tools

TOLERANCE = 1.0


def build_wdl_var(tiles: dict[tuple[int, int], tuple[list[int], list[int]]]) -> bytes:
    """Minimal 3.3.5 WDL with per-point outer/inner heights."""

    def _chunk(name: str, payload: bytes) -> bytes:
        return name.encode()[::-1] + struct.pack("<I", len(payload)) + payload

    maof_size = 4096 * 4
    base = 8 + 4 + 8 + maof_size
    entries = bytearray(maof_size)
    mare_payload = b""
    for (tx, ty), (outer, inner) in sorted(tiles.items()):
        body = struct.pack("<289h", *outer) + struct.pack("<256h", *inner)
        index = ty * 64 + tx
        struct.pack_into("<I", entries, index * 4, base + len(mare_payload))
        mare_payload += _chunk("MARE", body)
    return _chunk("MVER", struct.pack("<I", 18)) + _chunk("MAOF", bytes(entries)) + mare_payload


class WdlCheckMappingTests(WorkspaceTestCase):
    def test_check_ok_with_chunk_corner_mapping(self):
        # Flat per chunk: chunk (ix, iy) has absolute height 100 + 50 + ix*10 + iy*3.
        adt = self.write(
            "wtlmap_28_21.adt",
            build_adt(chunk_heights=lambda ix, iy: [50.0 + ix * 10 + iy * 3] * 145),
        )

        def grid_height(r: int, c: int) -> int:
            iy = 15 if r >= 128 else r // 8
            ix = 15 if c >= 128 else c // 8
            return 150 + ix * 10 + iy * 3

        outer = [grid_height(r * 8, c * 8) for r in range(17) for c in range(17)]
        inner = [150 + r * 10 + c * 3 for r in range(16) for c in range(16)]
        self.write("wtlmap.wdl", build_wdl_var({(28, 21): (outer, inner)}))

        res = asyncio.run(
            wdl_tools.wdl_check_against_adt(
                "wtlmap.wdl", [str(adt.relative_to(self.ws))]
            )
        )
        self.assertEqual(res["tiles_stale"], 0)
        self.assertEqual(res["tiles"][0]["verdict"], "ok")

    def test_check_detects_edited_terrain(self):
        # Flat-per-chunk WDL built for the unedited terrain...
        def grid_height(r: int, c: int) -> int:
            iy = 15 if r >= 128 else r // 8
            ix = 15 if c >= 128 else c // 8
            return 150 + ix * 10 + iy * 3

        outer = [grid_height(r * 8, c * 8) for r in range(17) for c in range(17)]
        inner = [150 + r * 10 + c * 3 for r in range(16) for c in range(16)]
        # ...then terrain edit: raise one chunk by 40 yards -> WDL must go stale.
        adt = self.write(
            "wtlmap_28_21.adt",
            build_adt(
                chunk_heights=lambda ix, iy: [
                    (90.0 if (ix, iy) == (5, 5) else 50.0) + ix * 10 + iy * 3
                ]
                * 145,
            ),
        )
        self.write("wtlmap.wdl", build_wdl_var({(28, 21): (outer, inner)}))

        res = asyncio.run(
            wdl_tools.wdl_check_against_adt(
                "wtlmap.wdl", [str(adt.relative_to(self.ws))]
            )
        )
        self.assertEqual(res["tiles_stale"], 1)
        self.assertGreaterEqual(res["tiles"][0]["mismatches"], 1)
