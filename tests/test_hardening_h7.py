import asyncio
import os
import struct
import unittest

import adt_tools
import map_batch_tools
import workspace_tools

from _base import WorkspaceTestCase
from _synth import TILE_SIZE, build_adt, chunk as _synth_chunk


def run(coro):
    return asyncio.run(coro)


def _chunk_pos(tx, ty):
    base_x, base_y = (32 - tx) * TILE_SIZE, (32 - ty) * TILE_SIZE
    return lambda ix, iy: (base_x - ix * (TILE_SIZE / 16), base_y - iy * (TILE_SIZE / 16), 100.0)


def _write_wdt(tiles=((32, 32),)):
    main_payload = bytearray(4096 * 8)
    for row, col in tiles:
        i = row * 64 + col
        struct.pack_into("<I", main_payload, i * 8, 0x1)
    return _synth_chunk("MVER", struct.pack("<I", 18)) + _synth_chunk("MAIN", bytes(main_payload))


class SemanticCheckTests(WorkspaceTestCase):
    def test_flat_map_is_clean(self):
        self.write("mymap_32_32.adt", build_adt(height=50.0, chunk_pos=_chunk_pos(32, 32)))
        report = adt_tools._adt_check_report(self.ws / "mymap_32_32.adt")
        self.assertEqual(report["warnings"], ["no problems detected"])

    def test_near_vertical_wall_warning(self):
        def heights(ix, iy):
            if (ix, iy) == (5, 7):
                return [500.0] + [0.0] * 144
            return [0.0] * 145

        self.write("mymap_32_32.adt", build_adt(height=0.0, chunk_pos=_chunk_pos(32, 32), chunk_heights=heights))
        report = adt_tools._adt_check_report(self.ws / "mymap_32_32.adt")
        self.assertTrue(any("near-vertical wall" in w for w in report["warnings"]))
        self.assertTrue(any("[5,7]" in w for w in report["warnings"]))

    def test_height_range_warning(self):
        self.write("mymap_32_32.adt", build_adt(height=12000.0, chunk_pos=_chunk_pos(32, 32)))
        report = adt_tools._adt_check_report(self.ws / "mymap_32_32.adt")
        self.assertTrue(any("sane range" in w for w in report["warnings"]))

    def test_water_far_above_terrain_warning(self):
        self.write(
            "mymap_32_32.adt",
            build_adt(
                height=50.0,
                chunk_pos=_chunk_pos(32, 32),
                flag_chunks={(5, 7)},
                mclq_chunks={(5, 7): (0.0, 1000.0)},
            ),
        )
        report = adt_tools._adt_check_report(self.ws / "mymap_32_32.adt")
        self.assertTrue(any("inverted or flooded water" in w for w in report["warnings"]))


class AuditSeverityTests(WorkspaceTestCase):
    def test_severity_sort_and_problem_groups(self):
        self.write("mymap.wdt", _write_wdt(tiles=((32, 32), (33, 32))))
        self.write("mymap_32_32.adt", build_adt(height=50.0, chunk_pos=_chunk_pos(32, 32)))
        self.write("mymap_33_32.adt", b"garbage")
        report = run(map_batch_tools.adt_audit_map("mymap", sort_by="severity"))
        self.assertEqual(report["tiles_with_problems"], 1)
        self.assertEqual(report["tiles"][0]["file"], "mymap_33_32.adt")
        self.assertGreater(len(report["problem_groups"]), 0)
        group = report["problem_groups"][0]
        self.assertEqual(group["tiles_total"], 1)
        self.assertIn("mymap_33_32.adt", group["tiles"])

    def test_default_sort_keeps_file_order(self):
        self.write("mymap.wdt", _write_wdt(tiles=((32, 32), (33, 32))))
        self.write("mymap_32_32.adt", build_adt(height=50.0, chunk_pos=_chunk_pos(32, 32)))
        self.write("mymap_33_32.adt", build_adt(height=50.0, chunk_pos=_chunk_pos(33, 32)))
        report = run(map_batch_tools.adt_audit_map("mymap"))
        self.assertEqual(report["problem_groups"], [])
        self.assertEqual(report["tiles"][0]["file"], "mymap_32_32.adt")

    def test_rejects_unknown_sort_by(self):
        self.write("mymap.wdt", _write_wdt())
        with self.assertRaises(map_batch_tools.agents.ToolError):
            run(map_batch_tools.adt_audit_map("mymap", sort_by="bad"))


class BatchConfirmGuardTests(WorkspaceTestCase):
    def make_tiles(self, count, height=10.0):
        for i in range(count):
            self.write(
                f"map/tile_{i:02d}.adt",
                build_adt(height=height, chunk_pos=lambda ix, iy: (ix * 266.66, iy * 266.66, 0.0)),
            )

    def test_terrain_requires_confirm_over_threshold(self):
        self.make_tiles(40)
        with self.assertRaises(map_batch_tools.agents.ToolError) as ctx:
            run(map_batch_tools.adt_batch_terrain("map/*.adt", "shift", 2.0))
        self.assertIn("confirm", str(ctx.exception))

    def test_terrain_dry_run_without_confirm_is_allowed(self):
        self.make_tiles(40)
        result = run(map_batch_tools.adt_batch_terrain("map/*.adt", "shift", 2.0, dry_run=True))
        self.assertEqual(result["processed"], 40)
        self.assertEqual(result["files_saved"], 0)

    def test_terrain_confirm_applies(self):
        self.make_tiles(40)
        result = run(map_batch_tools.adt_batch_terrain("map/*.adt", "shift", 2.0, confirm=True))
        self.assertEqual(result["files_saved"], 40)

    def test_objects_requires_confirm_over_threshold(self):
        self.make_tiles(40)
        with self.assertRaises(map_batch_tools.agents.ToolError) as ctx:
            run(map_batch_tools.adt_batch_objects("map/*.adt", "doodads", 424242, move_x=1.0))
        self.assertIn("confirm", str(ctx.exception))

    def test_objects_under_threshold_runs(self):
        self.make_tiles(3)
        result = run(map_batch_tools.adt_batch_objects("map/*.adt", "doodads", 424242, move_x=1.0))
        self.assertEqual(result["files_found"], 3)
        self.assertEqual(result["files_saved"], 0)


class MapStateTests(WorkspaceTestCase):
    def test_roundtrip(self):
        self.assertEqual(workspace_tools.read_map_state(), [])
        (self.ws / "map").mkdir()
        (self.ws / "map/tile.adt").write_bytes(b"x")
        (self.ws / "map/other.adt").write_bytes(b"x")
        workspace_tools.note_map_change("adt_adjust_terrain", "map/tile.adt")
        workspace_tools.note_map_change("adt_fix_seams", "map/other.adt")
        entries = workspace_tools.read_map_state(limit=8)
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0]["tool"], "adt_adjust_terrain")
        self.assertEqual(entries[1]["file"], "map/other.adt")
        self.assertTrue(entries[0]["ts"])

    def test_stale_entries_are_filtered(self):
        (self.ws / "map").mkdir()
        (self.ws / "map/tile.adt").write_bytes(b"x")
        workspace_tools.note_map_change("edit", "map/tile.adt")
        workspace_tools.note_map_change("edit", "map/deleted.adt")
        entries = workspace_tools.read_map_state(limit=8)
        self.assertEqual([e["file"] for e in entries], ["map/tile.adt"])

    def test_corrupt_state_file_is_ignored(self):
        (self.ws / ".map_state.json").write_bytes(b"not json")
        self.assertEqual(workspace_tools.read_map_state(), [])
        (self.ws / "f.adt").write_bytes(b"x")
        workspace_tools.note_map_change("tool", "f.adt")
        self.assertEqual(len(workspace_tools.read_map_state()), 1)

    def test_store_adt_bytes_notes_change(self):
        (self.ws / "map").mkdir()
        token = workspace_tools._active_tool_name.set("adt_adjust_terrain")
        try:
            adt_tools.store_adt_bytes(self.ws / "map/tile.adt", build_adt())
        finally:
            workspace_tools._active_tool_name.reset(token)
        entries = workspace_tools.read_map_state()
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["tool"], "adt_adjust_terrain")
        self.assertEqual(entries[0]["file"], "map/tile.adt")

    def test_store_adt_bytes_without_tool_defaults_to_edit(self):
        (self.ws / "map").mkdir()
        adt_tools.store_adt_bytes(self.ws / "map/tile.adt", build_adt())
        entries = workspace_tools.read_map_state()
        self.assertEqual(entries[0]["tool"], "edit")


class DiagnoseRegressionTests(WorkspaceTestCase):
    def setUp(self):
        super().setUp()
        self.target = self.write("map/tile.adt", build_adt(height=50.0))

    def _backup(self):
        return workspace_tools.backup_file(self.target)

    def _age_backups(self, *paths, start=1_000_000.0):
        for i, path in enumerate(paths):
            stamp = start + i * 100.0
            os.utime(path, (stamp, stamp))

    def test_no_backups(self):
        result = run(workspace_tools.diagnose_regression("map/tile.adt"))
        self.assertEqual(result["backups_found"], 0)
        self.assertIn("бэкапов", result["verdict"])

    def test_current_matches_all_backups(self):
        self._backup()
        result = run(workspace_tools.diagnose_regression("map/tile.adt"))
        self.assertEqual(result["backups_found"], 1)
        self.assertTrue(result["current_matches_newest_backup"])
        self.assertIn("байт-в-байт", result["verdict"])

    def test_names_first_differing_backup(self):
        first = self._backup()
        self.target.write_bytes(build_adt(height=60.0))
        second = self._backup()
        self._age_backups(first, second)
        self.target.write_bytes(b"totally different bytes")
        result = run(workspace_tools.diagnose_regression("map/tile.adt"))
        self.assertEqual(result["backups_found"], 2)
        self.assertFalse(result["current_matches_newest_backup"])
        self.assertEqual(result["first_differing_backup"]["name"], second.relative_to(workspace_tools.BACKUPS_DIR).as_posix())
        self.assertIn("restore_backup", result["verdict"])

    def test_adt_regression_blames_recent_edit(self):
        clean = build_adt(height=50.0, chunk_pos=_chunk_pos(32, 32))
        target = self.write("mymap_32_32.adt", clean)
        workspace_tools.backup_file(target)
        broken = build_adt(height=12000.0, chunk_pos=_chunk_pos(32, 32))
        target.write_bytes(broken)
        result = run(workspace_tools.diagnose_regression("mymap_32_32.adt"))
        self.assertEqual(result["backups_found"], 1)
        self.assertFalse(result["current_matches_newest_backup"])
        self.assertIn("повредила одна из последних правок", result["verdict"])
        self.assertIn("restore_backup", result["verdict"])

    def test_missing_file_raises(self):
        with self.assertRaises(workspace_tools.agents.ToolError):
            run(workspace_tools.diagnose_regression("map/nope.adt"))


class RestoreBackupMapStateTests(WorkspaceTestCase):
    def test_restore_notes_map_change(self):
        target = self.write("map/tile.adt", b"v1")
        backup = workspace_tools.backup_file(target)
        self.assertIsNotNone(backup)
        target.write_bytes(b"v2")
        run(workspace_tools.restore_backup(backup.relative_to(workspace_tools.BACKUPS_DIR).as_posix()))
        entries = workspace_tools.read_map_state()
        self.assertTrue(any(e["tool"] == "restore_backup" and e["file"] == "map/tile.adt" for e in entries))


if __name__ == "__main__":
    unittest.main()
