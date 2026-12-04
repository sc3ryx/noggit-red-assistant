import asyncio

import adt_tools
import map_batch_tools

from _base import WorkspaceTestCase
from _synth import CHUNK_SIZE, build_adt, mcnk_offsets_by_index, mcvt_values


def run(coro):
    return asyncio.run(coro)


class BatchTerrainTests(WorkspaceTestCase):
    def make_tiles(self, count, height=10.0):
        for i in range(count):
            self.write(
                f"map/tile_{i:02d}.adt",
                build_adt(height=height, chunk_pos=lambda ix, iy: (ix * CHUNK_SIZE, iy * CHUNK_SIZE, 0.0)),
            )

    def test_processes_more_than_64_files(self):
        self.make_tiles(70)
        result = run(map_batch_tools.adt_batch_terrain("map/*.adt", "shift", 2.0, confirm=True))
        self.assertEqual(result["files_found"], 70)
        self.assertEqual(result["processed"], 70)
        self.assertEqual(result["files_saved"], 70)
        self.assertEqual(result["files_skipped"], 0)
        self.assertEqual(result["files_with_errors"], 0)
        self.assertTrue(result["complete"])
        self.assertNotIn("results_truncated_note", result)

    def test_dry_run_reports_plan_without_touching_files(self):
        self.make_tiles(2)
        before = {i: (self.ws / f"map/tile_{i:02d}.adt").read_bytes() for i in range(2)}
        result = run(map_batch_tools.adt_batch_terrain("map/*.adt", "shift", 2.0, dry_run=True))
        self.assertTrue(result["dry_run"])
        self.assertIn("DRY RUN", result["note"])
        self.assertEqual(result["files_saved"], 0)
        self.assertEqual(result["processed"], 2)
        for entry in result["results"]:
            self.assertEqual(entry["would_update_chunks"], 256)
            self.assertGreater(entry["would_update_vertices"], 0)
        for i in range(2):
            self.assertEqual((self.ws / f"map/tile_{i:02d}.adt").read_bytes(), before[i])

    def test_cancel_flag_stops_batch_between_tiles(self):
        self.make_tiles(3)
        before = {i: (self.ws / f"map/tile_{i:02d}.adt").read_bytes() for i in range(3)}
        map_batch_tools.BATCH_CANCEL = True
        try:
            result = run(map_batch_tools.adt_batch_terrain("map/*.adt", "shift", 2.0))
        finally:
            map_batch_tools.BATCH_CANCEL = False
        self.assertTrue(result["cancelled"])
        self.assertEqual(result["files_saved"], 0)
        self.assertIn("Stopped by the user", result["note"])
        for i in range(3):
            self.assertEqual((self.ws / f"map/tile_{i:02d}.adt").read_bytes(), before[i])

    def test_batch_shift_values_are_exact(self):
        self.make_tiles(2)
        run(map_batch_tools.adt_batch_terrain("map/*.adt", "shift", -4.0))
        for i in range(2):
            edited = (self.ws / f"map/tile_{i:02d}.adt").read_bytes()
            for off in mcnk_offsets_by_index(edited).values():
                for value in mcvt_values(edited, off):
                    self.assertAlmostEqual(value, 6.0, places=3)

    def test_summary_counts_skips_and_errors(self):
        self.make_tiles(3)
        (self.ws / "map/tile_01.adt").write_bytes(b"garbage")
        result = run(map_batch_tools.adt_batch_terrain("map/*.adt", "shift", 1.0))
        self.assertEqual(result["files_found"], 3)
        self.assertEqual(result["files_saved"], 2)
        self.assertEqual(result["files_with_errors"], 1)
        self.assertTrue(result["complete"])

    def test_result_detail_cap(self):
        result = map_batch_tools._batch_summary(
            map_batch_tools._RESULT_DETAIL_CAP + 5,
            [{"saved_as": f"f{i}"} for i in range(map_batch_tools._RESULT_DETAIL_CAP + 5)],
        )
        self.assertTrue(result["complete"])
        self.assertEqual(result["files_saved"], map_batch_tools._RESULT_DETAIL_CAP + 5)
        self.assertEqual(len(result["results"]), map_batch_tools._RESULT_DETAIL_CAP)
        self.assertIn("results_truncated_note", result)

    def test_rejects_bad_params_before_touching_files(self):
        self.make_tiles(2)
        with self.assertRaises(map_batch_tools.agents.ToolError):
            run(map_batch_tools.adt_batch_terrain("map/*.adt", "dome", 5.0, center_x=0.0, center_y=0.0, radius=0.0))
        with self.assertRaises(map_batch_tools.agents.ToolError):
            run(map_batch_tools.adt_batch_terrain("map/*.adt", "shift", float("nan")))
        with self.assertRaises(map_batch_tools.agents.ToolError):
            run(map_batch_tools.adt_batch_terrain("map/*.adt", "mountain", 1.0))
        saved = list(self.ws.rglob("*_edited*.adt"))
        self.assertEqual(saved, [])

    def test_batch_dome_matches_single_tile_edit(self):
        self.make_tiles(1)
        run(map_batch_tools.adt_batch_terrain(
            "map/*.adt", "dome", 12.0, center_x=0.0, center_y=0.0, radius=150.0
        ))
        batched = (self.ws / "map/tile_00.adt").read_bytes()
        self.write(
            "map/tile_00_fresh.adt",
            build_adt(height=10.0, chunk_pos=lambda ix, iy: (ix * CHUNK_SIZE, iy * CHUNK_SIZE, 0.0)),
        )
        run(adt_tools.adt_adjust_terrain(
            "map/tile_00_fresh.adt", "dome", 12.0, center_x=0.0, center_y=0.0, radius=150.0,
            out="map/tile_00_single.adt",
        ))
        single = (self.ws / "map/tile_00_single.adt").read_bytes()
        self.assertEqual(batched, single)


class BatchObjectTests(WorkspaceTestCase):
    def test_rejects_bad_scale_and_non_finite(self):
        self.write("map/tile_00.adt", build_adt())
        with self.assertRaises(map_batch_tools.agents.ToolError):
            run(map_batch_tools.adt_batch_objects(
                "map/*.adt", "doodads", 7, scale=-1.0
            ))
        with self.assertRaises(map_batch_tools.agents.ToolError):
            run(map_batch_tools.adt_batch_objects(
                "map/*.adt", "doodads", 7, move_x=float("inf")
            ))
        with self.assertRaises(map_batch_tools.agents.ToolError):
            run(map_batch_tools.adt_batch_objects("map/*.adt", "trees", 7))

    def test_reports_missing_object_as_skipped(self):
        self.write("map/tile_00.adt", build_adt())
        result = run(map_batch_tools.adt_batch_objects("map/*.adt", "doodads", 424242, move_x=1.0))
        self.assertEqual(result["files_found"], 1)
        self.assertEqual(result["processed"], 1)
        self.assertEqual(result["files_saved"], 0)
        self.assertEqual(result["files_skipped"], 1)
        self.assertIn("unique_id=424242", result["results"][0]["skipped"])


class BatchAbsoluteModesTest(WorkspaceTestCase):
    """raise_to/lower_to in the batch tool + comma-separated tile patterns."""

    def setUp(self):
        super().setUp()
        import main as main_module

        main_module.reset_tool_loop_guard()
        self.addCleanup(main_module.reset_tool_loop_guard)

    def make_named_tiles(self, names, height=10.0):
        for name in names:
            self.write(
                f"map/{name}",
                build_adt(height=height, chunk_pos=lambda ix, iy: (ix * CHUNK_SIZE, iy * CHUNK_SIZE, 0.0)),
            )

    def heights(self, name):
        data = (self.ws / f"map/{name}").read_bytes()
        return [v for off in mcnk_offsets_by_index(data).values() for v in mcvt_values(data, off)]

    def test_comma_separated_pattern_selects_named_tiles(self):
        self.make_named_tiles(["northrend_28_21.adt", "northrend_28_22.adt", "northrend_29_21.adt"])
        self.write("map/northrend_28_20.adt", b"garbage")  # must stay untouched
        result = run(map_batch_tools.adt_batch_terrain(
            "northrend_28_21.adt,northrend_28_22.adt,northrend_29_21.adt", "shift", 5.0,
        ))
        self.assertEqual(result["files_found"], 3)
        self.assertEqual(result["files_saved"], 3)
        for name in ("northrend_28_21.adt", "northrend_28_22.adt", "northrend_29_21.adt"):
            for value in self.heights(name):
                self.assertAlmostEqual(value, 15.0, places=3)

    def test_batch_raise_to_keeps_higher_terrain(self):
        self.make_named_tiles(["a.adt"], height=10.0)
        run(map_batch_tools.adt_batch_terrain("a.adt", "raise_to", 25.0))
        for value in self.heights("a.adt"):
            self.assertAlmostEqual(value, 25.0, places=3)

        self.make_named_tiles(["b.adt"], height=40.0)
        run(map_batch_tools.adt_batch_terrain("b.adt", "raise_to", 25.0))
        for value in self.heights("b.adt"):
            self.assertAlmostEqual(value, 40.0, places=3)

    def test_batch_lower_to_caps_tall_terrain(self):
        self.make_named_tiles(["c.adt"], height=40.0)
        run(map_batch_tools.adt_batch_terrain("c.adt", "lower_to", 25.0))
        for value in self.heights("c.adt"):
            self.assertAlmostEqual(value, 25.0, places=3)

    def test_huge_absolute_delta_without_dry_run_is_refused(self):
        self.make_named_tiles(["d.adt"], height=10.0)
        with self.assertRaises(map_batch_tools.agents.ToolError) as ctx:
            run(map_batch_tools.adt_batch_terrain("d.adt", "flatten_to", 400.0))
        self.assertIn("dry_run", str(ctx.exception))
        for value in self.heights("d.adt"):
            self.assertAlmostEqual(value, 10.0, places=3)
