import asyncio
import math
import struct
from unittest import mock

import adt_tools
import map_tools
import workspace_tools
from adt_tools import TILE_SIZE, _MCVT_OFFSETS

from _base import WorkspaceTestCase
from _synth import (
    CHUNK_SIZE,
    build_adt,
    build_split_root,
    chunk as _synth_chunk,
    mcnk_flags,
    mcnk_offsets_by_index,
    mcvt_values,
)


def run(coro):
    return asyncio.run(coro)


class PlacementRefTests(WorkspaceTestCase):
    def test_check_flags_bad_mddf_nameid(self):
        data = build_adt(
            mmdx_names=("world/doodads/tree.m2",),
            mddf_entries=[(5, 1, (0, 0, 0), (0, 0, 0), 0, 0)],
        )
        self.write("plain.adt", data)
        report = run(adt_tools.adt_check("plain.adt"))
        self.assertTrue(any("MDDF" in w for w in report["warnings"]), report["warnings"])

    def test_check_clean_with_valid_refs(self):
        data = build_adt(
            mmdx_names=("world/doodads/tree.m2",),
            mddf_entries=[(0, 1, (0, 0, 0), (0, 0, 0), 0, 0)],
        )
        self.write("plain.adt", data)
        report = run(adt_tools.adt_check("plain.adt"))
        self.assertEqual(report["warnings"], ["no problems detected"])


class VerifyEditTests(WorkspaceTestCase):
    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(workspace_tools, "BACKUPS_DIR", self._tmp / "backups")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_verify_after_shift_reports_only_mcvt(self):
        self.write("plain.adt", build_adt(height=10.0))
        run(adt_tools.adt_adjust_terrain("plain.adt", "shift", 2.0))
        report = run(adt_tools.adt_verify_edit("plain.adt"))
        self.assertTrue(report["verdict"].startswith("OK"), report)
        self.assertIn("MCVT", report["changed_subchunks"])
        self.assertEqual(report["warnings"], [])

    def test_verify_detects_unknown_chunk_corruption(self):
        data = build_adt(height=10.0) + _synth_chunk("XXXX", b"\x01" * 16)
        self.write("plain.adt", data)
        run(adt_tools.adt_adjust_terrain("plain.adt", "shift", 2.0))
        target = self.ws / "plain.adt"
        corrupted = bytearray(target.read_bytes())
        unknown_magic = corrupted.find(b"XXXX")
        self.assertGreater(unknown_magic, 0)
        corrupted[unknown_magic + 8] ^= 0xFF
        target.write_bytes(bytes(corrupted))
        report = run(adt_tools.adt_verify_edit("plain.adt"))
        self.assertTrue(report["verdict"].startswith("ЗАМЕЧАНИЯ"), report)
        self.assertTrue(any("XXXX" in w for w in report["warnings"]), report)

    def test_verify_requires_backup(self):
        self.write("fresh.adt", build_adt())
        with self.assertRaises(adt_tools.agents.ToolError):
            run(adt_tools.adt_verify_edit("fresh.adt"))


class AdtReadingTests(WorkspaceTestCase):
    def test_read_valid_adt(self):
        self.write("plain.adt", build_adt())
        info = run(adt_tools.adt_info("plain.adt"))
        self.assertEqual(info["chunks_mcnk"], 256)
        self.assertEqual(info["chunks_without_height_data"], 0)
        self.assertEqual(info["terrain_height_range"], [50.0, 50.0])

    def test_check_valid_adt_clean(self):
        self.write("plain.adt", build_adt())
        report = run(adt_tools.adt_check("plain.adt"))
        self.assertEqual(report["warnings"], ["no problems detected"])

    def test_audit_batch_summarizes_many_tiles(self):
        for i in range(3):
            self.write(f"map/tile_{i}.adt", build_adt())
        full = build_adt()
        self.write("map/broken.adt", full[: len(full) - 900])
        self.write("other/extra.adt", build_adt())
        summary = run(adt_tools.adt_audit_batch("map/*.adt"))
        self.assertEqual(summary["files_found"], 4)
        self.assertEqual(summary["files_clean"], 3)
        self.assertEqual(summary["files_with_errors"], 1)
        self.assertEqual(summary["files_with_problems"], 1)
        self.assertIn("error", summary["problems"][0])

    def test_audit_batch_all_clean_and_empty(self):
        self.write("map/tile_0.adt", build_adt())
        summary = run(adt_tools.adt_audit_batch("map/*.adt"))
        self.assertEqual(summary["files_with_problems"], 0)
        self.assertEqual(summary["note"], "all checked tiles are clean")
        with self.assertRaises(adt_tools.agents.ToolError):
            run(adt_tools.adt_audit_batch("missing/*.adt"))

    def test_cache_serves_same_bytes_and_invalidates_after_edit(self):
        self.write("plain.adt", build_adt(height=10.0))
        first = adt_tools._load_adt(self.ws / "plain.adt")
        second = adt_tools._load_adt(self.ws / "plain.adt")
        self.assertIs(first, second)
        run(adt_tools.adt_adjust_terrain("plain.adt", "shift", 5.0))
        fresh = adt_tools._load_adt(self.ws / "plain.adt")
        self.assertIsNot(fresh, first)
        heights = run(adt_tools.adt_info("plain.adt"))
        self.assertEqual(heights["terrain_height_range"], [15.0, 15.0])

    def test_reject_truncated_adt(self):
        full = build_adt()
        self.write("broken.adt", full[: len(full) - 900])
        with self.assertRaises(adt_tools.agents.ToolError) as ctx:
            run(adt_tools.adt_info("broken.adt"))
        self.assertIn("усечён", str(ctx.exception))

    def test_reject_wrong_mcin_size(self):
        data = bytearray(build_adt())
        mcin_start = data.index(b"NICM")
        struct.pack_into("<I", data, mcin_start + 4, 255 * 16)
        self.write("broken.adt", bytes(data))
        with self.assertRaises(adt_tools.agents.ToolError):
            run(adt_tools.adt_info("broken.adt"))

    def test_reject_non_adt(self):
        self.write("notes.adt", b"not a wow file at all")
        with self.assertRaises(adt_tools.agents.ToolError):
            run(adt_tools.adt_info("notes.adt"))


class TerrainEditTests(WorkspaceTestCase):
    def test_shift_updates_all_vertices_in_place(self):
        self.write("plain.adt", build_adt(height=10.0))
        run(adt_tools.adt_adjust_terrain("plain.adt", "shift", 3.5))
        edited = (self.ws / "plain.adt").read_bytes()
        for off in mcnk_offsets_by_index(edited).values():
            for value in mcvt_values(edited, off):
                self.assertAlmostEqual(value, 13.5, places=3)

    def test_flatten_to_sets_absolute_height(self):
        self.write("plain.adt", build_adt(height=10.0))
        run(adt_tools.adt_adjust_terrain("plain.adt", "flatten_to", -25.0))
        edited = (self.ws / "plain.adt").read_bytes()
        for off in mcnk_offsets_by_index(edited).values():
            pos_z = struct.unpack_from("<fff", edited, off + 8 + 0x68)[2]
            self.assertAlmostEqual(pos_z + mcvt_values(edited, off)[0], -25.0, places=3)
            for value in mcvt_values(edited, off):
                self.assertAlmostEqual(value, -25.0 - pos_z, places=3)

    def test_dry_run_reports_change_without_touching_file(self):
        self.write("plain.adt", build_adt(height=10.0))
        before = (self.ws / "plain.adt").read_bytes()
        result = run(adt_tools.adt_adjust_terrain("plain.adt", "shift", 3.5, dry_run=True))
        self.assertIn("DRY RUN", result)
        self.assertIn("3.50", result)
        self.assertIn("Re-run with dry_run=false", result)
        self.assertEqual((self.ws / "plain.adt").read_bytes(), before)

    def test_chunk_scope_edits_only_selected_chunk(self):
        self.write("plain.adt", build_adt(height=10.0))
        run(adt_tools.adt_adjust_terrain("plain.adt", "shift", 5.0, chunk_ix=3, chunk_iy=7))
        edited = (self.ws / "plain.adt").read_bytes()
        offsets = mcnk_offsets_by_index(edited)
        self.assertTrue(all(v > 10.0 for v in mcvt_values(edited, offsets[(3, 7)])))
        self.assertTrue(all(v == 10.0 for v in mcvt_values(edited, offsets[(3, 6)])))
        self.assertTrue(all(v == 10.0 for v in mcvt_values(edited, offsets[(4, 7)])))

    def test_chunk_scope_rejects_half_pair_and_out_of_range(self):
        self.write("plain.adt", build_adt())
        for kwargs in (
            {"chunk_ix": 3},
            {"chunk_iy": 3},
            {"chunk_ix": 16, "chunk_iy": 0},
            {"chunk_ix": 0, "chunk_iy": -1},
        ):
            with self.assertRaises(adt_tools.agents.ToolError):
                run(adt_tools.adt_adjust_terrain("plain.adt", "shift", 1.0, **kwargs))

    def test_rejects_unknown_mode_and_non_finite(self):
        self.write("plain.adt", build_adt())
        with self.assertRaises(adt_tools.agents.ToolError):
            run(adt_tools.adt_adjust_terrain("plain.adt", "mountain", 1.0))
        for bad in (float("nan"), float("inf")):
            with self.assertRaises(adt_tools.agents.ToolError):
                run(adt_tools.adt_adjust_terrain("plain.adt", "shift", bad))
        with self.assertRaises(adt_tools.agents.ToolError):
            run(adt_tools.adt_adjust_terrain(
                "plain.adt", "dome", 10.0, center_x=0.0, center_y=0.0, radius=0.0
            ))

    def test_dome_peak_and_falloff(self):
        self.write("plain.adt", build_adt(height=10.0))
        amount, radius = 30.0, 100.0
        run(adt_tools.adt_adjust_terrain(
            "plain.adt", "dome", amount, center_x=0.0, center_y=0.0, radius=radius
        ))
        edited = (self.ws / "plain.adt").read_bytes()
        values = mcvt_values(edited, mcnk_offsets_by_index(edited)[(0, 0)])
        self.assertAlmostEqual(values[0] - 10.0, amount, places=2)
        for value in values:
            self.assertGreaterEqual(value, 10.0 - 1e-6)
            self.assertLessEqual(value, 10.0 + amount + 1e-6)

    def test_dome_world_coords_falloff_per_vertex(self):
        def positions(ix, iy):
            return (ix * CHUNK_SIZE, iy * CHUNK_SIZE, 0.0)

        self.write("plain.adt", build_adt(height=0.0, chunk_pos=positions))
        amount, radius = 20.0, TILE_SIZE / 2
        run(adt_tools.adt_adjust_terrain(
            "plain.adt", "dome", amount, center_x=0.0, center_y=0.0, radius=radius
        ))
        edited = (self.ws / "plain.adt").read_bytes()
        for (ix, iy), off in mcnk_offsets_by_index(edited).items():
            pos_x, pos_y, _ = struct.unpack_from("<fff", edited, off + 8 + 0x68)
            values = mcvt_values(edited, off)
            for i, value in enumerate(values):
                off_a, off_b = _MCVT_OFFSETS[i]
                dist = math.hypot(pos_x + off_a, pos_y + off_b)
                factor = max(0.0, 1.0 - dist / radius)
                self.assertAlmostEqual(value, amount * factor, places=2, msg=(ix, iy, i))

    def test_dome_is_continuous_across_chunk_border(self):
        # Real-ADT chunk layout (verified on stock northrend tiles): pos_x decreases
        # with index_y, pos_y with index_x. The X-neighbour of chunk (ix, iy) is
        # (ix, iy+1); their shared edge is row 8 vs row 0 at the same MCVT column.
        def positions(ix, iy):
            return ((15 - iy) * CHUNK_SIZE, (15 - ix) * CHUNK_SIZE, 0.0)

        self.write("plain.adt", build_adt(height=0.0, chunk_pos=positions))
        run(adt_tools.adt_adjust_terrain(
            "plain.adt", "dome", 25.0,
            center_x=7 * CHUNK_SIZE, center_y=7.5 * CHUNK_SIZE, radius=TILE_SIZE,
        ))
        edited = (self.ws / "plain.adt").read_bytes()
        offsets = mcnk_offsets_by_index(edited)
        left = mcvt_values(edited, offsets[(7, 7)])
        right = mcvt_values(edited, offsets[(7, 8)])
        # MCVT flat index i = row*17 + col; rows run along world X (off_x=-row),
        # so the shared X-edge is row 8 of the +X chunk vs row 0 of the -X chunk.
        for c in range(9):
            self.assertAlmostEqual(left[8 * 17 + c], right[0 * 17 + c], places=2, msg=c)

    def test_bowl_lowers_center_and_keeps_far_chunks(self):
        def positions(ix, iy):
            return (ix * CHUNK_SIZE, iy * CHUNK_SIZE, 0.0)

        self.write("plain.adt", build_adt(height=10.0, chunk_pos=positions))
        run(adt_tools.adt_adjust_terrain(
            "plain.adt", "bowl", 15.0, center_x=0.0, center_y=0.0, radius=200.0
        ))
        edited = (self.ws / "plain.adt").read_bytes()
        offsets = mcnk_offsets_by_index(edited)
        near = mcvt_values(edited, offsets[(0, 0)])
        self.assertAlmostEqual(near[0], 10.0 - 15.0, places=2)
        far = mcvt_values(edited, offsets[(15, 15)])
        self.assertTrue(all(v == 10.0 for v in far))

    def test_out_of_scope_edit_raises(self):
        self.write("plain.adt", build_adt(chunk_pos=lambda ix, iy: (ix * CHUNK_SIZE, iy * CHUNK_SIZE, 0.0)))
        with self.assertRaises(adt_tools.agents.ToolError):
            run(adt_tools.adt_adjust_terrain(
                "plain.adt", "dome", 10.0, center_x=1e6, center_y=1e6, radius=10.0
            ))


class FormatDetectionTests(WorkspaceTestCase):
    def test_detect_unsplit_split_and_garbage(self):
        self.write("map/plain.adt", build_adt())
        self.write("conv/my_map_obj.adt", build_split_root(with_maid=True))
        self.write("conv/my_root.adt", build_split_root())
        self.write("junk/notes.adt", b"garbage")
        result = run(adt_tools.adt_detect_format("**/*.adt"))
        self.assertTrue(result["complete"])
        self.assertEqual(result["scanned"], result["matched"])
        self.assertEqual(result["counts"]["unsplit_335"], 1)
        self.assertEqual(result["counts"]["split_part"], 1)
        self.assertEqual(result["counts"]["split_root"], 1)
        self.assertEqual(result["counts"]["not_adt"], 1)
        self.assertEqual(result["state"], "mixed")

    def test_detect_noggit_native_root_only(self):
        self.write("map/northrend_16_12.adt", build_split_root())
        result = run(adt_tools.adt_detect_format("map/*.adt"))
        self.assertEqual(result["state"], "noggit_native")
        self.assertIn("КОНВЕРЧЕННАЯ карта (9.2.7)", result["verdict"])

    def test_detect_parts_only(self):
        self.write("map/my_tile_tex.adt", build_split_root())
        self.write("map/my_tile_obj.adt", build_split_root())
        result = run(adt_tools.adt_detect_format("map/*.adt"))
        self.assertEqual(result["state"], "parts_only")
        self.assertIn("root-файлы", result["verdict"])

    def test_counts_cover_all_files_beyond_detail_cap(self):
        total = adt_tools._FORMAT_FILES_DETAIL_CAP + 7
        for i in range(total):
            self.write(f"many/tile_{i:04d}.adt", build_adt())
        result = run(adt_tools.adt_detect_format("many/*.adt"))
        self.assertTrue(result["complete"])
        self.assertEqual(result["matched"], total)
        self.assertEqual(result["scanned"], total)
        self.assertEqual(result["counts"]["unsplit_335"], total)
        self.assertEqual(len(result["files"]), adt_tools._FORMAT_FILES_DETAIL_CAP)
        self.assertIn("files_truncated_note", result)


class WaterFlagTests(WorkspaceTestCase):
    def test_fix_water_flags_and_preserve_original(self):
        self.write(
            "plain.adt",
            build_adt(
                mclq_chunks={(3, 3): (98.0, 100.0), (5, 5): (97.0, 99.0)},
                flag_chunks={(4, 4), (5, 5)},
            ),
        )
        run(adt_tools.adt_fix_water_flags("plain.adt"))
        edited = (self.ws / "plain.adt").read_bytes()
        self.assertNotEqual(edited, build_adt(
            mclq_chunks={(3, 3): (98.0, 100.0), (5, 5): (97.0, 99.0)},
            flag_chunks={(4, 4), (5, 5)},
        ))
        offsets = mcnk_offsets_by_index(edited)
        self.assertTrue(mcnk_flags(edited, offsets[(3, 3)]) & 0x4)
        self.assertFalse(mcnk_flags(edited, offsets[(4, 4)]) & 0x4)
        self.assertTrue(mcnk_flags(edited, offsets[(5, 5)]) & 0x4)

    def test_no_op_raises(self):
        self.write("plain.adt", build_adt())
        with self.assertRaises(adt_tools.agents.ToolError):
            run(adt_tools.adt_fix_water_flags("plain.adt"))
        self.assertEqual((self.ws / "plain.adt").read_bytes(), build_adt())


class SplitRootTests(WorkspaceTestCase):
    def _chunk_pos(self, tx, ty):
        base_x, base_y = (32 - ty) * TILE_SIZE, (32 - tx) * TILE_SIZE
        return lambda ix, iy: (base_x - ix * CHUNK_SIZE, base_y - iy * CHUNK_SIZE, 100.0)

    def test_split_root_info_and_check(self):
        self.write("map/northrend_16_12.adt", build_split_root(chunk_pos=self._chunk_pos(16, 12)))
        info = run(adt_tools.adt_info("map/northrend_16_12.adt"))
        self.assertEqual(info["chunks_mcnk"], 256)
        self.assertEqual(info["chunks_without_height_data"], 0)
        self.assertEqual(info["terrain_height_range"], [50.0, 50.0])
        self.assertIn("конверченная карта (9.2.7)", info["format"])
        report = run(adt_tools.adt_check("map/northrend_16_12.adt"))
        self.assertEqual(report["warnings"], ["no problems detected"])

    def test_split_root_terrain_edit_and_validate(self):
        self.write("map/northrend_16_12.adt", build_split_root(chunk_pos=self._chunk_pos(16, 12)))
        center = self._chunk_pos(16, 12)(7, 7)
        run(adt_tools.adt_adjust_terrain(
            "map/northrend_16_12.adt", "dome", 10.0,
            center_x=center[0], center_y=center[1], radius=200.0
        ))
        edited_name = "map/northrend_16_12.adt"
        edited = (self.ws / edited_name).read_bytes()
        offsets = mcnk_offsets_by_index(edited)
        center = mcvt_values(edited, offsets[(7, 7)])
        self.assertNotEqual(center[0], 50.0)
        edge = mcvt_values(edited, offsets[(0, 0)])
        self.assertEqual(edge[0], 50.0)
        report = run(adt_tools.adt_check(edited_name))
        self.assertEqual(report["warnings"], ["no problems detected"])

    def test_split_root_rejects_tex_and_obj_parts(self):
        self.write("map/northrend_16_12_tex.adt", build_split_root())
        self.write("map/northrend_16_12_obj.adt", build_split_root())
        for name in ("map/northrend_16_12_tex.adt", "map/northrend_16_12_obj.adt"):
            with self.assertRaises(adt_tools.agents.ToolError) as ctx:
                run(adt_tools.adt_adjust_terrain(name, "dome", 5.0, center_x=0.0, center_y=0.0, radius=100.0))
            self.assertIn("root-файл", str(ctx.exception))

    def test_split_root_water_report_runs(self):
        self.write("map/northrend_16_12.adt", build_split_root(chunk_pos=self._chunk_pos(16, 12)))
        report = run(adt_tools.adt_water_report("map/northrend_16_12.adt"))
        self.assertEqual(report["water_chunks"], 0)
        self.assertFalse(report["mh2o_present"])

    def test_split_root_mh2o_no_op_error_mentions_mh2o(self):
        base = build_split_root(chunk_pos=self._chunk_pos(16, 12))
        data = base + _synth_chunk("MH2O", b"\x00" * 64)
        self.write("map/northrend_16_12.adt", data)
        with self.assertRaises(adt_tools.agents.ToolError) as ctx:
            run(adt_tools.adt_fix_water_flags("map/northrend_16_12.adt"))
        self.assertIn("MH2O", str(ctx.exception))
        self.assertEqual((self.ws / "map/northrend_16_12.adt").read_bytes(), data)


class Mh2oReportTests(WorkspaceTestCase):
    def _chunk_pos(self, tx, ty):
        base_x, base_y = (32 - ty) * TILE_SIZE, (32 - tx) * TILE_SIZE
        return lambda ix, iy: (base_x - ix * CHUNK_SIZE, base_y - iy * CHUNK_SIZE, 100.0)

    def test_water_report_parses_mh2o(self):
        from _synth import build_mh2o

        adt = build_split_root(chunk_pos=self._chunk_pos(16, 12)) + build_mh2o({
            (3, 3): [{"liquid_type": 13, "min": 88.0, "max": 88.5}],
            (4, 4): [
                {"liquid_type": 2, "min": 70.0, "max": 71.0, "x": 1, "y": 2, "w": 4, "h": 3,
                 "exists": 0x00FF},
                {"liquid_type": 13, "min": 80.0, "max": 80.0},
            ],
        })
        self.write("map/northrend_16_12.adt", adt)
        report = run(adt_tools.adt_water_report("map/northrend_16_12.adt"))
        self.assertTrue(report["mh2o_present"])
        mh2o = report["mh2o"]
        self.assertEqual(mh2o["layers_total"], 3)
        self.assertEqual(mh2o["water_cells_total"], 64 + 8 + 64)
        by_chunk = {tuple(e["chunk"]): e for e in mh2o["layers"]}
        self.assertEqual(by_chunk[(3, 3)]["liquid_type"], 13)
        self.assertEqual(by_chunk[(3, 3)]["level_min"], 88.0)
        layers_44 = [e for e in mh2o["layers"] if tuple(e["chunk"]) == (4, 4)]
        self.assertEqual(len(layers_44), 2)
        self.assertEqual(layers_44[0]["water_cells"], 8)
        self.assertIn("править нельзя", report["water_note"])

    def test_fix_water_flags_mh2o_terminal_error(self):
        from _synth import build_mh2o

        adt = build_split_root(chunk_pos=self._chunk_pos(16, 12)) + build_mh2o({
            (3, 3): [{"liquid_type": 13, "min": 88.0, "max": 88.5}],
        })
        self.write("map/northrend_16_12.adt", adt)
        with self.assertRaises(adt_tools.agents.ToolError) as ctx:
            run(adt_tools.adt_fix_water_flags("map/northrend_16_12.adt"))
        message = str(ctx.exception)
        self.assertIn("MH2O", message)
        self.assertIn("Do NOT run more", message)
        self.assertEqual((self.ws / "map/northrend_16_12.adt").read_bytes(), adt)


class TerrainAnalysisTests(WorkspaceTestCase):
    def test_teleport_coords_custom_map(self):
        # Custom map tile 32_32, real-ADT layout (like build_testmap): chunk (0,0)
        # at the tile max corner (0,0), pos decreasing with chunk index. The tool
        # must return verified world coords without any existing-map KB.
        def positions(ix, iy):
            return (-iy * 33.33333, -ix * 33.33333, 100.0)

        self.write("mymap_32_32.adt", build_adt(height=50.0, chunk_pos=positions))
        report = run(map_tools.teleport_coords("mymap_32_32.adt"))
        self.assertEqual(report["map"], "mymap")
        self.assertEqual(report["tile"], "32_32")
        self.assertAlmostEqual(report["x"], -266.67, places=1)
        self.assertAlmostEqual(report["y"], -266.67, places=1)
        self.assertAlmostEqual(report["z"], 150.0, places=1)
        self.assertIn("кастомн", report["note"])

    def test_teleport_coords_at_point(self):
        # Heights vary across MCVT columns j of chunk (0,0): grid[k][j] = 10*j
        # (rel), pos_z 100 -> absolute 100 + 10j. Columns run along world Y.
        def heights(ix, iy):
            if (ix, iy) == (0, 0):
                # MCVT interleave: 9 outer (10*j), then 8 inner (10*(j+0.5)) per row.
                return [
                    v
                    for k in range(9)
                    for v in (
                        [float(10 * j) for j in range(9)]
                        + ([10.0 * (j + 0.5) for j in range(8)] if k < 8 else [])
                    )
                ]
            return [100.0] * 145

        # Real-ADT layout (like build_testmap): chunk (0,0) at the tile max
        # corner (0,0), pos decreasing with chunk index.
        def positions(ix, iy):
            return (-iy * 33.33333, -ix * 33.33333, 100.0)

        self.write("mymap_32_32.adt", build_adt(height=50.0, chunk_pos=positions, chunk_heights=heights))
        # Point strictly inside chunk (0,0) (pos 0,0; X in [-33.33, 0]):
        # X = -8.33 (row k=2), Y = -16.67 (col j=4) -> z = 100 + 10*4 = 140.
        report = run(map_tools.teleport_coords("mymap_32_32.adt", x=-8.33, y=-16.67))
        self.assertAlmostEqual(report["x"], -8.33, places=1)
        self.assertAlmostEqual(report["y"], -16.67, places=1)
        self.assertAlmostEqual(report["z"], 140.0, places=1)

    def test_terrain_report_heights_and_slopes(self):
        def heights(ix, iy):
            if (ix, iy) == (0, 0):
                return (
                    [20.0 * j for k in range(9) for j in range(9)]
                    + [20.0 * (j + 0.5) for k in range(8) for j in range(8)]
                )
            return [50.0] * 145

        self.write("plain.adt", build_adt(chunk_heights=heights))
        report = run(adt_tools.adt_terrain_report("plain.adt"))
        self.assertEqual(report["chunks_in_scope"], 256)
        self.assertEqual(report["height_min"], 100.0)
        self.assertEqual(report["height_max"], 260.0)
        self.assertGreater(report["max_slope_deg"], 70)
        self.assertEqual(report["steepest_chunk"], [0, 0])
        self.assertGreater(report["slope_distribution_percent"]["cliff"], 0)

    def test_terrain_report_scope_by_chunk_and_radius(self):
        def pos(ix, iy):
            return (1000.0 - iy * 33.33333, 2000.0 - ix * 33.33333, 50.0)
        self.write("plain.adt", build_adt(chunk_pos=pos))
        by_chunk = run(adt_tools.adt_terrain_report("plain.adt", chunk_ix=2, chunk_iy=5))
        self.assertEqual(by_chunk["chunks_in_scope"], 1)
        by_radius = run(
            adt_tools.adt_terrain_report("plain.adt", center_x=1000.0, center_y=2000.0, radius=35.0)
        )
        self.assertEqual(by_radius["chunks_in_scope"], 3)

    def test_terrain_report_textures_and_objects(self):
        self.write("plain.adt", build_adt(
            mtex=("tileset/grass.blp", "tileset/rock.blp"),
            mcly_chunks={(0, 0): (0, 1), (1, 1): (0,)},
            mddf_entries=((0, 101, (100.0, 200.0, 50.0), (0.0, 0.0, 0.0), 1024, 0),),
            mmdx_names=("world/foo.m2",),
        ))
        report = run(adt_tools.adt_terrain_report("plain.adt", chunk_ix=0, chunk_iy=0))
        layers = report["texture_layers"]
        self.assertEqual(len(layers), 2)
        self.assertEqual(layers[0]["texture"], "tileset/grass.blp")
        self.assertEqual(layers[0]["chunks_using"], 1)
        self.assertEqual(layers[1]["chunks_using"], 1)
        self.assertEqual(report["m2_in_scope_total"], 1)
        self.assertEqual(report["m2_objects_in_scope"][0]["model"], "world/foo.m2")

    def test_terrain_qa_detects_spike(self):
        def heights(ix, iy):
            values = [50.0] * 145
            if (ix, iy) == (3, 4):
                values[4 * 9 + 4] = 120.0
            return values

        self.write("plain.adt", build_adt(chunk_heights=heights))
        qa = run(adt_tools.adt_terrain_qa("plain.adt"))
        self.assertEqual(qa["spikes_total"], 1)
        self.assertEqual(qa["spikes"][0]["chunk"], [3, 4])
        self.assertGreater(qa["spikes"][0]["delta"], 60)
        self.assertIn("fix", qa["verdict"])

    def test_terrain_qa_clean_on_flat_tile(self):
        self.write("plain.adt", build_adt())
        qa = run(adt_tools.adt_terrain_qa("plain.adt"))
        self.assertEqual(qa["verdict"], "ok")
        self.assertEqual(qa["spikes_total"], 0)
        self.assertEqual(qa["cliff_edges"], 0)

    def test_terrain_report_radius_requires_center(self):
        self.write("plain.adt", build_adt())
        with self.assertRaises(adt_tools.agents.ToolError):
            run(adt_tools.adt_terrain_report("plain.adt", radius=10.0))


class TerrainGenerationTests(WorkspaceTestCase):
    def _all_heights(self, name: str) -> list[float]:
        data = (self.ws / name).read_bytes()
        return [
            v
            for off in mcnk_offsets_by_index(data).values()
            for v in mcvt_values(data, off)
        ]

    def test_shape_peak_adds_height_with_falloff(self):
        self.write("plain.adt", build_adt(height=50.0))
        result = run(adt_tools.adt_shape_terrain(
            "plain.adt", preset="peak", center_x=0.0, center_y=0.0,
            radius=60.0, height=40.0, noise=0.0,
        ))
        self.assertIn("Saved", result)
        heights = self._all_heights("plain.adt")
        self.assertGreater(max(heights), 75.0)
        self.assertGreaterEqual(min(heights), 50.0)
        self.assertLess(min(heights), 56.0)

    def test_shape_without_center_defaults_to_tile_center(self):
        self.write("plain.adt", build_adt(height=50.0))
        result = run(adt_tools.adt_shape_terrain(
            "plain.adt", preset="peak", radius=60.0, height=40.0, noise=0.0,
        ))
        self.assertIn("Saved", result)
        heights = self._all_heights("plain.adt")
        # Synthetic flat tile at z=100 with all heights 50: the default center
        # (tile middle) must still raise the middle of the map.
        self.assertGreater(max(heights), 75.0)

    def test_shape_dry_run_reports_change_without_touching_file(self):
        self.write("plain.adt", build_adt(height=50.0))
        before = (self.ws / "plain.adt").read_bytes()
        result = run(adt_tools.adt_shape_terrain(
            "plain.adt", preset="peak", center_x=0.0, center_y=0.0,
            radius=60.0, height=40.0, noise=0.0, dry_run=True,
        ))
        self.assertIn("DRY RUN", result)
        self.assertIn("Re-run with dry_run=false", result)
        self.assertEqual((self.ws / "plain.adt").read_bytes(), before)

    def test_shape_terrain_validates_args(self):
        self.write("plain.adt", build_adt())
        with self.assertRaises(adt_tools.agents.ToolError):
            run(adt_tools.adt_shape_terrain(
                "plain.adt", preset="volcano", center_x=0.0, center_y=0.0,
                radius=50.0, height=30.0,
            ))
        with self.assertRaises(adt_tools.agents.ToolError):
            run(adt_tools.adt_shape_terrain(
                "plain.adt", preset="peak", center_x=0.0, center_y=0.0,
                radius=50.0, height=30.0, terrace=25,
            ))
        with self.assertRaises(adt_tools.agents.ToolError):
            run(adt_tools.adt_shape_terrain(
                "plain.adt", preset="peak", center_x=0.0, center_y=0.0,
                radius=0.0, height=30.0,
            ))

    def test_erode_reduces_spike_and_rejects_flat(self):
        def heights(ix, iy):
            values = [50.0] * 145
            if (ix, iy) == (3, 4):
                values[4 * 9 + 4] = 90.0
            return values

        self.write("plain.adt", build_adt(chunk_heights=heights))
        run(adt_tools.adt_erode("plain.adt", passes=10, droplets=100))
        heights_after = self._all_heights("plain.adt")
        self.assertLess(max(heights_after), 88.0)
        self.write("flat.adt", build_adt(height=50.0))
        with self.assertRaises(adt_tools.agents.ToolError):
            run(adt_tools.adt_erode("flat.adt"))

    def test_erode_dry_run_reports_change_without_touching_file(self):
        def heights(ix, iy):
            values = [50.0] * 145
            if (ix, iy) == (3, 4):
                values[4 * 9 + 4] = 90.0
            return values

        self.write("plain.adt", build_adt(chunk_heights=heights))
        before = (self.ws / "plain.adt").read_bytes()
        result = run(adt_tools.adt_erode("plain.adt", passes=10, droplets=100, dry_run=True))
        self.assertIn("DRY RUN", result)
        self.assertIn("Re-run with dry_run=false", result)
        self.assertEqual((self.ws / "plain.adt").read_bytes(), before)

    def test_erode_profile_overrides_params_and_rejects_unknown(self):
        def heights(ix, iy):
            values = [50.0] * 145
            if (ix, iy) == (3, 4):
                values[4 * 9 + 4] = 90.0
            return values

        self.write("plain.adt", build_adt(chunk_heights=heights))
        run(adt_tools.adt_erode("plain.adt", profile="hills"))
        heights_after = self._all_heights("plain.adt")
        self.assertLess(max(heights_after), 88.0)
        self.write("flat.adt", build_adt(height=50.0))
        with self.assertRaises(adt_tools.agents.ToolError) as ctx:
            run(adt_tools.adt_erode("flat.adt", profile="lava"))
        self.assertIn("mountain", str(ctx.exception))
