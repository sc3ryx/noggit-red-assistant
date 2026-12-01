import asyncio
import math
import random
import struct
import unittest

from mistralai import agents

import adt_tools
import map_batch_tools
import workspace_tools
from coords import (
    CHUNK_SIZE,
    MAP_TILES,
    TILE_SIZE,
    tile_bounds,
    tile_name,
    tiles_in_bbox_coords,
    world_to_tile,
)
from tests._base import WorkspaceTestCase
from tests.test_hardening_h8 import _mcnk_off, build_refs_adt

TILE = TILE_SIZE
CHUNK = CHUNK_SIZE
UNIT = TILE / 16 / 8


def run(coro):
    return asyncio.run(coro)


def _height_grid(data: bytes) -> dict[tuple[float, float], float]:
    """All MCVT vertices of a tile as {(world_x, world_y): height}.
    Keys are snapped to 2 decimals: MCNK positions are float32, so the same
    border vertex in two adjacent tiles differs by ~1e-3 yards."""
    out: dict[tuple[float, float], float] = {}
    for mcnk_off in adt_tools._mcnks(data):
        pos_x, pos_y, _ = struct.unpack_from("<fff", data, mcnk_off + 8 + 0x68)
        cvt_off, _size = adt_tools._find_subchunk(data, mcnk_off, "MCVT")
        values = struct.unpack_from("<145f", data, cvt_off + 8)
        for i, (off_a, off_b) in enumerate(adt_tools._MCVT_OFFSETS):
            key = (round(pos_x + off_a, 2), round(pos_y + off_b, 2))
            out[key] = values[i]
    return out


class CoordsTests(unittest.TestCase):
    def test_world_to_tile_reference_point(self):
        self.assertEqual(world_to_tile(-8913.0, 554.0), (30, 48))

    def test_tile_bounds_round_trip(self):
        for row, col in [(0, 0), (30, 48), (63, 63), (17, 5)]:
            min_x, max_x, min_y, max_y = tile_bounds(row, col)
            cx = (min_x + max_x) / 2
            cy = (min_y + max_y) / 2
            self.assertEqual(world_to_tile(cx, cy), (row, col))
            self.assertEqual(world_to_tile(min_x + 1.0, min_y + 1.0), (row, col))
            self.assertEqual(world_to_tile(max_x, max_y), (row, col))
            self.assertEqual(min_x < max_x and min_y < max_y, True)

    def test_tiles_in_bbox_single_tile(self):
        min_x, max_x, min_y, max_y = tile_bounds(30, 48)
        inner = (
            min_x + 10.0,
            max_x - 10.0,
            min_y + 10.0,
            max_y - 10.0,
        )
        self.assertEqual(tiles_in_bbox_coords(*inner), [(30, 48)])

    def test_tiles_in_bbox_cross_border(self):
        _ax, max_x47, _ay, _ = tile_bounds(30, 47)
        min_x48, _bx, _by, _ = tile_bounds(30, 48)
        mid = (max_x47 + min_x48) / 2
        _ , max_y30, _, _ = tile_bounds(30, 30)
        _, _, min_y31, _ = tile_bounds(31, 30)
        ymid = (max_y30 + min_y31) / 2
        tiles = tiles_in_bbox_coords(mid - 1.0, mid + 1.0, ymid - 1.0, ymid + 1.0)
        self.assertEqual(set(tiles), {(30, 47), (30, 48), (31, 47), (31, 48)})

    def test_world_to_tile_clamps_to_map(self):
        row, col = world_to_tile(999999.0, -999999.0)
        self.assertEqual((row, col), (MAP_TILES - 1, 0))
        row, col = world_to_tile(-999999.0, 999999.0)
        self.assertEqual((row, col), (0, MAP_TILES - 1))

    def test_tile_name_format(self):
        self.assertEqual(tile_name("northrend", 30, 48), "northrend_30_48.adt")


class CoordAuditTests(WorkspaceTestCase):
    def test_up_last_confident(self):
        self.write(
            "t.adt",
            build_refs_adt(
                mddf_entries=[(0, 1, (50.0, 110.0, 20.0), (0.0, 0.0, 0.0), 1024, 0)],
                mcrf_doo={(1, 3): [0]},
            ),
        )
        result = run(adt_tools.adt_coord_audit("t.adt"))
        self.assertEqual(result["placements_checked"], 1)
        self.assertTrue(result["confident"])
        self.assertTrue(result["verdict"].startswith("'up_last' fits all 1"))
        self.assertNotIn("DO NOT trust", result["verdict"])
        self.assertEqual(result["mcnk_axis_check"], "file name has no _row_col suffix - skipped")

    def test_z_middle_confident_warns(self):
        self.write(
            "t.adt",
            build_refs_adt(
                mddf_entries=[(0, 1, (50.0, 20.0, 110.0), (0.0, 0.0, 0.0), 1024, 0)],
                mcrf_doo={(1, 3): [0]},
            ),
        )
        result = run(adt_tools.adt_coord_audit("t.adt"))
        self.assertEqual(result["placements_checked"], 1)
        self.assertTrue(result["confident"])
        self.assertTrue(result["verdict"].startswith("'z_middle' fits all 1"))
        self.assertIn("DO NOT trust", result["verdict"])

    def test_no_references_cannot_determine(self):
        self.write(
            "t.adt",
            build_refs_adt(
                mddf_entries=[(0, 1, (50.0, 110.0, 20.0), (0.0, 0.0, 0.0), 1024, 0)],
            ),
        )
        result = run(adt_tools.adt_coord_audit("t.adt"))
        self.assertFalse(result["confident"])
        self.assertTrue(result["verdict"].startswith("cannot determine"))
        self.assertEqual(result["placements_checked"], 0)


class BatchShapeTests(WorkspaceTestCase):
    CENTER_X = 31 * TILE
    CENTER_Y = 31 * TILE + CHUNK / 2
    RADIUS = CHUNK

    def _make_pair(self):
        self.write(
            "m_0_0.adt", build_refs_adt(origin=(31 * TILE, 31 * TILE))
        )
        self.write(
            "m_0_1.adt", build_refs_adt(origin=(30 * TILE, 31 * TILE))
        )

    def test_dry_run_writes_nothing(self):
        self._make_pair()
        before = {
            name: (self.ws / name).read_bytes() for name in ("m_0_0.adt", "m_0_1.adt")
        }
        summary = run(
            map_batch_tools.adt_batch_shape(
                preset="peak",
                center_x=self.CENTER_X,
                center_y=self.CENTER_Y,
                radius=self.RADIUS,
                height=40.0,
                noise=0.0,
                dry_run=True,
            )
        )
        self.assertTrue(summary["dry_run"])
        self.assertIn("DRY RUN", summary["note"])
        self.assertEqual(summary["files_saved"], 0)
        self.assertEqual(summary["files_found"], 2)
        for entry in summary["results"]:
            self.assertIn("would_update_vertices", entry)
            self.assertGreater(entry["would_update_vertices"], 0)
        lo, hi = summary["height_delta_range"]
        self.assertAlmostEqual(hi, 40.0, places=3)
        self.assertGreaterEqual(lo, 0.0)
        self.assertLess(lo, hi)
        for name, data in before.items():
            self.assertEqual((self.ws / name).read_bytes(), data)

    def test_apply_saves_both_and_preserves_seam(self):
        self._make_pair()
        self.write("m.wdl", b"WDL")
        summary = run(
            map_batch_tools.adt_batch_shape(
                preset="peak",
                center_x=self.CENTER_X,
                center_y=self.CENTER_Y,
                radius=self.RADIUS,
                height=40.0,
                noise=0.0,
            )
        )
        self.assertEqual(summary["files_saved"], 2)
        self.assertEqual(summary["files_skipped"], 0)
        for entry in summary["results"]:
            self.assertEqual(entry["saved_as"], entry["file"])
        self.assertIn("height_delta_range", summary)
        self.assertIn("wdl_note", summary)
        self.assertTrue(list(workspace_tools.BACKUPS_DIR.iterdir()))

        grid_a = _height_grid((self.ws / "m_0_0.adt").read_bytes())
        grid_b = _height_grid((self.ws / "m_0_1.adt").read_bytes())
        border_a = {k: v for k, v in grid_a.items() if abs(k[0] - 31 * TILE) < 0.05}
        border_b = {k: v for k, v in grid_b.items() if abs(k[0] - 31 * TILE) < 0.05}
        shared = set(border_a) & set(border_b)
        self.assertGreaterEqual(len(shared), 9)
        changed = 0
        for key in shared:
            self.assertAlmostEqual(border_a[key], border_b[key], delta=0.05)
            if abs(border_a[key] - 50.0) > 1e-6:
                changed += 1
        self.assertGreater(changed, 0)

    def test_area_missing_tiles_reports_skipped(self):
        self.write("m_0_0.adt", build_refs_adt(origin=(31 * TILE, 31 * TILE)))
        self.write("m_0_1.adt", build_refs_adt(origin=(30 * TILE, 31 * TILE)))
        self.write("m_1_0.adt", build_refs_adt(origin=(31 * TILE, 30 * TILE)))
        self.write("m_1_1.adt", build_refs_adt(origin=(30 * TILE, 30 * TILE)))
        summary = run(
            map_batch_tools.adt_batch_shape(
                preset="peak",
                center_x=31 * TILE + 5.0,
                center_y=31 * TILE + 5.0,
                radius=7.0,
                height=10.0,
                noise=0.0,
            )
        )
        self.assertEqual(summary["files_found"], 4)
        self.assertEqual(summary["files_saved"], 3)
        self.assertEqual(summary["files_skipped"], 1)
        skipped = [e for e in summary["results"] if "skipped" in e]
        self.assertEqual([e["file"] for e in skipped], ["m_1_1.adt"])

    def test_large_area_requires_confirm(self):
        tiles = [
            (row, col) for row in range(29, 36) for col in range(29, 36)
        ]
        for row, col in tiles[:33]:
            self.write(f"m_{row}_{col}.adt", b"junk")
        with self.assertRaises(agents.ToolError) as ctx:
            run(
                map_batch_tools.adt_batch_shape(
                    preset="hill",
                    center_x=0.0,
                    center_y=0.0,
                    radius=1600.0,
                    height=10.0,
                )
            )
        self.assertIn("массовая правка", str(ctx.exception))
        summary = run(
            map_batch_tools.adt_batch_shape(
                preset="hill",
                center_x=0.0,
                center_y=0.0,
                radius=1600.0,
                height=10.0,
                confirm=True,
            )
        )
        self.assertEqual(summary["files_with_errors"], 33)
        self.assertEqual(summary["files_saved"], 0)


class PropertyTests(WorkspaceTestCase):
    def test_flatten_is_idempotent(self):
        self.write("t.adt", build_refs_adt())
        first = run(adt_tools.adt_adjust_terrain(path="t.adt", mode="flatten_to", amount=10.0))
        self.assertIn("Applied height delta range", first)
        saved = (self.ws / "t.adt").read_bytes()
        with self.assertRaises(agents.ToolError) as ctx:
            run(adt_tools.adt_adjust_terrain(path="t.adt", mode="flatten_to", amount=10.0))
        self.assertIn("nothing changed", str(ctx.exception))
        self.assertEqual((self.ws / "t.adt").read_bytes(), saved)

    def test_recalc_mcnr_normalizes_random_heights(self):
        rng = random.Random(7)
        heights = [rng.uniform(-500.0, 800.0) for _ in range(145)]
        data = bytearray(build_refs_adt(chunk_heights=lambda ix, iy: list(heights)))
        self.assertEqual(adt_tools._recalc_mcnr(data), 256)
        snapshot = bytes(data)
        for ix, iy in [(0, 0), (5, 7), (15, 15)]:
            mcnk = _mcnk_off(bytes(data), ix, iy)
            cnr_off, cnr_size = adt_tools._find_subchunk(bytes(data), mcnk, "MCNR")
            self.assertEqual(cnr_size, 435)
            normals = struct.unpack_from("<435b", data, cnr_off + 8)
            for k in range(145):
                nx, ny, nz = normals[k * 3 : k * 3 + 3]
                length = math.sqrt(nx * nx + ny * ny + nz * nz)
                self.assertAlmostEqual(length, 127.0, delta=1.0)
        self.assertEqual(adt_tools._recalc_mcnr(data), 256)
        self.assertEqual(bytes(data), snapshot)


if __name__ == "__main__":
    unittest.main()
