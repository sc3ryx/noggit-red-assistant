import struct
import unittest
from unittest import mock

import adt_tools
import map_batch_tools
import map_tools
import workspace_tools

from _base import WorkspaceTestCase
from _synth import TILE_SIZE, build_adt, chunk as _synth_chunk

import asyncio


def run(coro):
    return asyncio.run(coro)


def _chunk_pos(tx, ty):
    base_x, base_y = (32 - tx) * TILE_SIZE, (32 - ty) * TILE_SIZE
    return lambda ix, iy: (base_x - ix * (TILE_SIZE / 16), base_y - iy * (TILE_SIZE / 16), 100.0)


def _mddf_entry(unique_id, name_id=0, pos=(0.0, 0.0, 0.0), rot=(0.0, 0.0, 0.0)):
    return (name_id, unique_id, pos, rot, 0, 2048)


class DoodadEditTests(WorkspaceTestCase):
    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(workspace_tools, "BACKUPS_DIR", self._tmp / "backups")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_move_and_scale_updates_mddf_entry(self):
        data = build_adt(
            mmdx_names=("world/doodads/tree.m2",),
            mddf_entries=[_mddf_entry(42, pos=(1.0, 2.0, 3.0))],
        )
        self.write("plain.adt", data)
        result = run(adt_tools.adt_edit_doodads("plain.adt", 42, move_x=5.0, scale=2.0))
        self.assertIn("unique_id=42", result)
        new = (self.ws / "plain.adt").read_bytes()
        name, off, size = next(c for c in _walk_top(new) if c[0] == "MDDF")
        entry = struct.unpack_from("<II6fHH", new, off + 8)
        self.assertAlmostEqual(entry[2], 6.0)
        self.assertAlmostEqual(entry[3], 2.0)
        self.assertAlmostEqual(entry[4], 3.0)
        self.assertAlmostEqual(entry[9] / 1024.0, 2.0, places=2)

    def test_unknown_unique_id_raises(self):
        self.write("plain.adt", build_adt())
        with self.assertRaises(adt_tools.agents.ToolError):
            run(adt_tools.adt_edit_doodads("plain.adt", 999, move_x=1.0))

    def test_rejects_bad_scale(self):
        self.write("plain.adt", build_adt())
        with self.assertRaises(adt_tools.agents.ToolError):
            run(adt_tools.adt_edit_doodads("plain.adt", 1, scale=0.0))


class WmoEditTests(WorkspaceTestCase):
    def test_move_updates_bounds_too(self):
        wmo_entry = struct.pack(
            "<II6fHH", 0, 7, 10.0, 20.0, 30.0, 0.0, 0.0, 0.0, 0, 0
        ) + b"\x00" * 28
        data = build_adt() + _synth_chunk("MODF", wmo_entry)
        self.write("plain.adt", data)
        result = run(adt_tools.adt_edit_wmos("plain.adt", 7, move_x=3.0, move_z=1.0))
        self.assertIn("1 WMO", result)
        new = (self.ws / "plain.adt").read_bytes()
        name, off, size = next(c for c in _walk_top(new) if c[0] == "MODF")
        pos = struct.unpack_from("<fff", new, off + 8 + 8)
        self.assertAlmostEqual(pos[0], 13.0)
        self.assertAlmostEqual(pos[2], 31.0)
        bmin = struct.unpack_from("<fff", new, off + 8 + 0x20)
        bmax = struct.unpack_from("<fff", new, off + 8 + 0x2C)
        self.assertAlmostEqual(bmin[0], 3.0)
        self.assertAlmostEqual(bmax[2], 1.0)

    def test_unknown_unique_id_raises(self):
        self.write("plain.adt", build_adt())
        with self.assertRaises(adt_tools.agents.ToolError):
            run(adt_tools.adt_edit_wmos("plain.adt", 999, move_x=1.0))


def _walk_top(data: bytes):
    offset = 0
    while offset + 8 <= len(data):
        name = data[offset:offset + 4][::-1].decode("ascii", "replace")
        size = struct.unpack_from("<I", data, offset + 4)[0]
        yield name, offset, size
        offset += 8 + size


class TileMathTests(unittest.TestCase):
    def test_origin_tile_and_chunk(self):
        from main import tile_from_world_coords

        info = run(tile_from_world_coords(0.0, 0.0))
        self.assertEqual(info["tile_col_0based"], 32)
        self.assertEqual(info["tile_row_0based"], 32)
        self.assertNotIn("tile_name", info)
        self.assertIn("northrend_32_32.adt", info["note"])
        self.assertEqual(info["chunk_x_0based"], 0)
        self.assertEqual(info["chunk_y_0based"], 0)

    def test_negative_coords_reach_edge_tiles(self):
        from main import tile_from_world_coords

        info = run(tile_from_world_coords(-17000.0, 0.0))
        self.assertEqual(info["tile_col_0based"], 63)

    def test_out_of_bounds_coords_rejected(self):
        from main import tile_from_world_coords

        with self.assertRaises(adt_tools.agents.ToolError):
            run(tile_from_world_coords(999999.0, 0.0))
        with self.assertRaises(adt_tools.agents.ToolError):
            run(tile_from_world_coords(0.0, -999999.0))

    def test_bbox_spans_two_tiles(self):
        from main import tiles_in_bbox

        result = run(tiles_in_bbox(-600.0, -100.0, 0.0, 0.0))
        self.assertEqual(result["tile_count"], 2)
        names = {t["name"] for t in result["tiles"]}
        self.assertEqual(names, {"map32_32.adt", "map32_33.adt"})

    def test_hotkey_alias_and_unknown_topic(self):
        from main import get_hotkey

        self.assertIn("Ctrl", run(get_hotkey("save"))["save_changed_tiles"])
        self.assertIn("raise_terrain", run(get_hotkey("raise")))
        self.assertIn("error", run(get_hotkey("nonsense")))


class BackupRoundtripTests(WorkspaceTestCase):
    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(workspace_tools, "BACKUPS_DIR", self._tmp / "backups")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_write_backup_list_restore_cycle(self):
        run(workspace_tools.write_workspace_file("notes/readme.txt", "first"))
        run(workspace_tools.write_workspace_file("notes/readme.txt", "second"))
        backups = run(workspace_tools.list_backups())
        self.assertEqual(len(backups), 1)
        name = backups[0]["name"]
        self.assertTrue(name.endswith(".bak"))
        result = run(workspace_tools.restore_backup(name))
        self.assertIn("notes/readme.txt", result)
        self.assertEqual((self.ws / "notes/readme.txt").read_text(), "first")

    def test_restore_rejects_escape_and_missing(self):
        with self.assertRaises(workspace_tools.agents.ToolError):
            run(workspace_tools.restore_backup("../evil.bak"))
        with self.assertRaises(workspace_tools.agents.ToolError):
            run(workspace_tools.restore_backup("plain.20260101-000000.adt.bak"))

    def test_restore_current_version_is_backed_up(self):
        run(workspace_tools.write_workspace_file("a.txt", "first"))
        run(workspace_tools.write_workspace_file("a.txt", "second"))
        backups = run(workspace_tools.list_backups())
        before = len(backups)
        run(workspace_tools.restore_backup(backups[0]["name"]))
        after = run(workspace_tools.list_backups())
        self.assertEqual(len(after), before + 1)


class MapPreviewTests(WorkspaceTestCase):
    def setUp(self):
        super().setUp()
        patch = mock.patch.object(map_tools, "WORKSPACE_DIR", self.ws)
        patch.start()
        self.addCleanup(patch.stop)

    def test_preview_renders_tile_with_object(self):
        data = build_adt(
            height=50.0,
            chunk_pos=_chunk_pos(10, 10),
            mddf_entries=[_mddf_entry(1, pos=_chunk_pos(10, 10)(0, 0))],
        )
        self.write("testmap_10_10.adt", data)
        result = run(map_tools.map_preview("testmap_10_10.adt"))
        self.assertIn("Превью сохранено", result)
        self.assertIn("testmap_preview.png", result)
        preview = self.ws / "testmap_preview.png"
        self.assertTrue(preview.is_file())
        self.assertEqual(preview.read_bytes()[:8], b"\x89PNG\r\n\x1a\n")

    def test_preview_without_adts_raises(self):
        with self.assertRaises(map_tools.agents.ToolError):
            run(map_tools.map_preview("*.adt"))


class AuditMapTests(WorkspaceTestCase):
    def _write_wdt(self, tiles=((32, 32),)):
        main_payload = bytearray(4096 * 8)
        for row, col in tiles:
            i = row * 64 + col
            struct.pack_into("<I", main_payload, i * 8, 0x1)
        return _synth_chunk("MVER", struct.pack("<I", 18)) + _synth_chunk("MAIN", bytes(main_payload))

    def test_audit_reports_tile_health(self):
        self.write("mymap.wdt", self._write_wdt())
        self.write(
            "mymap_32_32.adt",
            build_adt(height=50.0, chunk_pos=_chunk_pos(32, 32)),
        )
        report = run(map_batch_tools.adt_audit_map("mymap"))
        self.assertEqual(report["tiles_declared_in_wdt"], 1)
        self.assertEqual(report["tiles_found_on_disk"], 1)
        self.assertEqual(report["total_problems"], 0)
        tile = report["tiles"][0]
        self.assertEqual(tile["chunks_mcnk"], 256)

    def test_audit_flags_missing_tile(self):
        self.write("mymap.wdt", self._write_wdt(tiles=((32, 32), (33, 32))))
        self.write(
            "mymap_32_32.adt",
            build_adt(height=50.0, chunk_pos=_chunk_pos(32, 32)),
        )
        report = run(map_batch_tools.adt_audit_map("mymap"))
        self.assertEqual(report["tiles_declared_in_wdt"], 2)
        self.assertEqual(report["tiles_found_on_disk"], 1)

    def test_audit_without_wdt_raises(self):
        with self.assertRaises(map_batch_tools.agents.ToolError):
            run(map_batch_tools.adt_audit_map())
