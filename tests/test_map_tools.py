import asyncio
import io
import unittest
import zipfile
from unittest import mock

import adt_tools
import map_tools
import workspace_tools

import _synth
from _base import WorkspaceTestCase

TILE_SIZE = _synth.TILE_SIZE
CHUNK_SIZE = TILE_SIZE / 16


def _chunk_pos(tx, ty):
    base_x, base_y = (32 - tx) * TILE_SIZE, (32 - ty) * TILE_SIZE
    return lambda ix, iy: (base_x - ix * CHUNK_SIZE, base_y - iy * CHUNK_SIZE, 100.0)


class MapToolsTest(WorkspaceTestCase):
    def setUp(self):
        super().setUp()
        patch = mock.patch.object(map_tools, "WORKSPACE_DIR", self.ws)
        patch.start()
        self.addCleanup(patch.stop)

    def test_preview_renders_mclq_water_blue(self):
        self.write("wmap_10_10.adt", _synth.build_adt(
            height=50.0, chunk_pos=_chunk_pos(10, 10),
            mclq_chunks={(0, 0): (190.0, 195.0)},
        ))

        from PIL import Image

        report = asyncio.run(map_tools.map_preview.invoke(pattern="wmap_10_10.adt"))
        self.assertIn("\u0432\u043e\u0434\u0430", report)

        out = self.ws / "wmap_preview.png"
        self.assertTrue(out.exists())
        img = Image.open(out)
        self.assertEqual(img.mode, "RGB")
        r, g, b = img.getpixel((2, 2))
        self.assertGreater(b, r)
        self.assertGreater(b, g)

    def test_preview_texture_layers_from_neighbor_tex_file(self):
        self.write("ptex_3_3.adt", _synth.build_split_root(height=50.0, chunk_pos=_chunk_pos(3, 3)))

        mcly = _synth.chunk("MCLY", _synth.struct.pack("<IIII", 0, 0, 0, 0)
                            + _synth.struct.pack("<IIII", 1, 0, 0, 4096))
        mcal = _synth.chunk("MCAL", b"\xff" * 4096)
        tex_mcnks = bytearray()
        for i in range(256):
            ix, iy = i % 16, i // 16
            header = bytearray(0x80)
            _synth.struct.pack_into("<I", header, 0, 0x40)
            _synth.struct.pack_into("<II", header, 4, ix, iy)
            pos = _chunk_pos(3, 3)(ix, iy)
            _synth.struct.pack_into("<fff", header, 0x68, *pos)
            tex_mcnks += _synth.chunk("MCNK", bytes(header) + mcly + mcal)
        tex = _synth.chunk("MVER", _synth.struct.pack("<I", 18)) \
            + _synth.chunk("MHDR", bytes(64)) \
            + _synth.chunk("MTEX", b"tex/rock\x00") \
            + bytes(tex_mcnks)
        self.write("ptex_3_3_tex.adt", tex)

        report = asyncio.run(map_tools.map_preview.invoke(pattern="ptex_3_3.adt"))
        self.assertIn("\u0422\u0435\u043a\u0441\u0442\u0443\u0440\u043d\u044b\u0435 \u0441\u043b\u043e\u0438 "
                      "\u043f\u043e\u043a\u0430\u0437\u0430\u043d\u044b \u0434\u043b\u044f 1 \u0442\u0430\u0439\u043b\u043e\u0432", report)
        self.assertTrue((self.ws / "ptex_preview.png").exists())

    def test_fix_seams_makes_borders_match(self):
        self.write("map_10_10.adt", _synth.build_adt(height=50.0, chunk_pos=_chunk_pos(10, 10)))

        def heights_b(ix, iy):
            values = [50.0] * 145
            if iy == 0:
                for c in range(9):
                    values[c] = 60.0
            return values

        self.write("map_10_11.adt", _synth.build_adt(height=50.0, chunk_pos=_chunk_pos(10, 11),
                                                     chunk_heights=heights_b))

        before = asyncio.run(map_tools.adt_check_seams.invoke(pattern="map_1*.adt"))
        self.assertGreater(before["mismatched_vertices_total"], 0)

        report = asyncio.run(map_tools.adt_fix_seams.invoke(pattern="map_1*.adt"))
        self.assertIn("map_10_10.adt", report)
        self.assertIn("map_10_11.adt", report)
        self.assertFalse((self.ws / "map_10_10_edited.adt").exists())

        after = asyncio.run(map_tools.adt_check_seams.invoke(pattern="map_1*.adt"))
        self.assertEqual(after["mismatched_vertices_total"], 0)

    def test_fix_seams_split_root_tiles(self):
        self.write("smap_10_10.adt", _synth.build_split_root(height=50.0, chunk_pos=_chunk_pos(10, 10)))

        def heights_b(ix, iy):
            values = [50.0] * 145
            if iy == 0:
                for c in range(9):
                    values[c] = 60.0
            return values

        self.write("smap_10_11.adt", _synth.build_split_root(height=50.0, chunk_pos=_chunk_pos(10, 11),
                                                             chunk_heights=heights_b))

        before = asyncio.run(map_tools.adt_check_seams.invoke(pattern="smap_1*.adt"))
        self.assertGreater(before["mismatched_vertices_total"], 0)

        report = asyncio.run(map_tools.adt_fix_seams.invoke(pattern="smap_1*.adt"))
        self.assertIn("Изменения сохранены прямо в файлах", report)

        after = asyncio.run(map_tools.adt_check_seams.invoke(pattern="smap_1*.adt"))
        self.assertEqual(after["mismatched_vertices_total"], 0)

    def test_fix_seams_no_seams_returns_message(self):
        self.write("map_10_10.adt", _synth.build_adt(height=50.0, chunk_pos=_chunk_pos(10, 10)))
        report = asyncio.run(map_tools.adt_fix_seams.invoke(pattern="map_10_*.adt"))
        self.assertIn("чинить нечего", report)

    def test_validate_after_edit_reports_check_and_seams(self):
        self.write("map_20_20.adt", _synth.build_adt(height=50.0, chunk_pos=_chunk_pos(20, 20)))
        report = asyncio.run(map_tools.adt_validate_after_edit.invoke(path="map_20_20.adt"))
        self.assertIn("структура в порядке", report)
        self.assertIn("швы:", report)

    def test_validate_after_edit_flags_corrupt_file(self):
        data = bytearray(_synth.build_adt(height=50.0, chunk_pos=_chunk_pos(20, 21)))
        data[len(data) - 4:] = b"\xff\xff\xff\xff"
        self.write("map_20_21.adt", bytes(data))
        report = asyncio.run(map_tools.adt_validate_after_edit.invoke(path="map_20_21.adt"))
        self.assertIn("замечаний", report)


class DiffPreviewTest(WorkspaceTestCase):
    def setUp(self):
        super().setUp()
        self.backups = workspace_tools.BACKUPS_DIR
        patches = [
            mock.patch.object(map_tools, "WORKSPACE_DIR", self.ws),
            mock.patch.object(map_tools, "BACKUPS_DIR", self.backups),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def _edited_tile(self, name="plain.adt"):
        self.write(name, _synth.build_adt(height=50.0))
        return asyncio.run(adt_tools.adt_adjust_terrain(name, "shift", 10.0))

    def test_diff_preview_renders_png_after_edit(self):
        self._edited_tile()
        result = asyncio.run(map_tools.adt_diff_preview.invoke(path="plain.adt"))
        self.assertIn("plain_diff.png", result)
        self.assertIn("красным", result)
        out = self.ws / "plain_diff.png"
        self.assertTrue(out.is_file())
        self.assertGreater(out.stat().st_size, 0)

    def test_diff_preview_explicit_backup_name(self):
        self._edited_tile()
        backup = sorted(self.backups.glob("plain.*.adt.bak"))[-1].name
        result = asyncio.run(map_tools.adt_diff_preview.invoke(path="plain.adt", backup=backup))
        self.assertIn(backup, result)

    def test_diff_preview_rejects_path_in_backup(self):
        self._edited_tile()
        with self.assertRaises(map_tools.agents.ToolError):
            asyncio.run(map_tools.adt_diff_preview.invoke(path="plain.adt", backup="../x.bak"))

    def test_diff_preview_without_backup_fails(self):
        self.write("fresh.adt", _synth.build_adt(height=50.0))
        with self.assertRaises(map_tools.agents.ToolError):
            asyncio.run(map_tools.adt_diff_preview.invoke(path="fresh.adt"))

    def test_diff_preview_identical_heights_fails(self):
        self.write("same.adt", _synth.build_adt(height=50.0))
        workspace_tools.backup_file(self.ws / "same.adt")
        with self.assertRaises(map_tools.agents.ToolError):
            asyncio.run(map_tools.adt_diff_preview.invoke(path="same.adt"))


class ArchiveListTest(WorkspaceTestCase):
    def _zip(self, entries):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            for name in entries:
                z.writestr(name, "x")
        return buf.getvalue()

    def test_small_archive_full_list(self):
        self.write("small.zip", self._zip([f"f{i}.txt" for i in range(5)]))
        result = asyncio.run(workspace_tools.list_archive_contents.invoke(path="small.zip"))
        self.assertEqual(len(result), 5)
        self.assertFalse(any("truncated" in e for e in result))

    def test_huge_archive_is_capped_by_char_budget(self):
        self.write("big.zip", self._zip([f"f{i:05d}.txt" for i in range(2050)]))
        result = asyncio.run(workspace_tools.list_archive_contents.invoke(path="big.zip"))
        self.assertLess(len(result), 500)
        self.assertTrue(result[-1]["truncated"])
        self.assertEqual(result[-1]["total_entries"], 2050)
        self.assertIn("extract_archive", result[-1]["note"])

    def test_extract_archive_with_pattern(self):
        self.write("map.zip", self._zip(["northrend_17_24.adt", "northrend_17_25.adt", "readme.txt"]))
        result = asyncio.run(workspace_tools.extract_archive.invoke(path="map.zip", pattern="*17_24*"))
        self.assertIn("1", result)
        self.assertIn("17_24", result)
        self.assertTrue((self.ws / "unpacked/map/northrend_17_24.adt").is_file())
        self.assertFalse((self.ws / "unpacked/map/northrend_17_25.adt").exists())

    def test_extract_archive_pattern_without_matches(self):
        self.write("map.zip", self._zip(["a.txt"]))
        with self.assertRaises(workspace_tools.agents.ToolError):
            asyncio.run(workspace_tools.extract_archive.invoke(path="map.zip", pattern="*17_24*"))

    def test_workspace_files_folder_filter(self):
        for name in ("unpacked/northrend/northrend/northrend_16_12.adt",
                     "unpacked/northrend/northrend/northrend_16_13.adt",
                     "notes.txt"):
            self.write(name, b"x")
        result = asyncio.run(
            workspace_tools.list_workspace_files.invoke(folder="unpacked/northrend/northrend")
        )
        names = [f["name"] for f in result]
        self.assertEqual(names, ["unpacked/northrend/northrend/northrend_16_12.adt",
                                 "unpacked/northrend/northrend/northrend_16_13.adt"])

    def test_workspace_files_unknown_folder_lists_top_level(self):
        self.write("notes.txt", b"x")
        with self.assertRaises(Exception) as ctx:
            asyncio.run(workspace_tools.list_workspace_files.invoke(folder="nope"))
        self.assertIn("notes.txt", str(ctx.exception))

    def test_workspace_files_truncation_suggests_folder(self):
        for i in range(700):
            self.write(f"unpacked/map/tile_{i:04d}.adt", b"x")
        result = asyncio.run(workspace_tools.list_workspace_files.invoke())
        self.assertLess(len(result), 700)
        self.assertIn("folder=", result[-1]["name"])


if __name__ == "__main__":
    unittest.main()
