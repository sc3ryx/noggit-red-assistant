import asyncio
import zipfile

import app
import workspace_tools

from _base import WorkspaceTestCase
from _synth import build_adt


def run(coro):
    return asyncio.run(coro)


class ResolveFileFuzzyTests(WorkspaceTestCase):
    def test_tile_path_with_space_resolves_to_underscore_name(self):
        self.write("unpacked/northrend/Northrend_17_34.adt", build_adt())
        resolved = workspace_tools.resolve_file_fuzzy("unpacked/northrend/17 34.adt")
        self.assertTrue(resolved.is_file())
        self.assertEqual(resolved.name, "Northrend_17_34.adt")
    def test_wildcard_path_is_not_expanded(self):
        self.write("unpacked/northrend/northrend_16_12.adt", build_adt())
        self.write("unpacked/azjol/azjol_16_12.adt", build_adt())
        resolved = workspace_tools.resolve_file_fuzzy("*.adt")
        self.assertFalse(resolved.is_file())


class ListFolderHintTests(WorkspaceTestCase):
    def test_missing_nested_folder_points_to_existing_one(self):
        self.write("unpacked/northrend/northrend_16_12.adt", build_adt())
        with self.assertRaises(workspace_tools.agents.ToolError) as ctx:
            run(workspace_tools.list_workspace_files(folder="unpacked/northrend/northrend"))
        message = str(ctx.exception)
        self.assertIn("Файлы есть в 'unpacked/northrend'", message)

    def test_missing_folder_without_similar_has_no_location_hint(self):
        self.write("notes.txt", b"x")
        with self.assertRaises(workspace_tools.agents.ToolError) as ctx:
            run(workspace_tools.list_workspace_files(folder="unpacked/azjol"))
        self.assertNotIn("Файлы есть в", str(ctx.exception))


class SearchWorkspaceFilesTests(WorkspaceTestCase):
    def setUp(self):
        super().setUp()
        self.write("unpacked/northrend/northrend/northrend_16_12.adt", build_adt())
        self.write("unpacked/northrend/northrend/northrend_17_24.adt", build_adt())
        self.write("unpacked/northrend/northrend/northrend.wdt", b"wdt")
        self.write("notes.txt", b"hello")

    def test_search_finds_files_in_all_subfolders(self):
        result = run(workspace_tools.search_workspace_files("*.adt"))
        self.assertEqual(result["matched_count"], 2)
        names = {m["name"] for m in result["matches"]}
        self.assertIn("unpacked/northrend/northrend/northrend_16_12.adt", names)

    def test_search_matches_by_name_fragment(self):
        result = run(workspace_tools.search_workspace_files("*17_24*"))
        self.assertEqual(result["matched_count"], 1)
        self.assertEqual(result["matches"][0]["name"], "unpacked/northrend/northrend/northrend_17_24.adt")

    def test_search_inside_folder(self):
        result = run(workspace_tools.search_workspace_files("*.adt", folder="unpacked/northrend/northrend"))
        self.assertEqual(result["matched_count"], 2)

    def test_search_bad_folder_errors(self):
        with self.assertRaises(workspace_tools.agents.ToolError):
            run(workspace_tools.search_workspace_files("*", folder="nope"))

    def test_search_requires_pattern(self):
        with self.assertRaises(workspace_tools.agents.ToolError):
            run(workspace_tools.search_workspace_files(""))

    def test_search_empty_result_explains_next_action(self):
        result = run(workspace_tools.search_workspace_files("*41_41*"))
        self.assertEqual(result["matched_count"], 0)
        self.assertEqual(result["matches"], [])
        hint = result["next_action"]
        self.assertIn("НЕ повторяй", hint)
        self.assertIn("northrend_16_12.adt", hint)

    def test_search_empty_result_prefers_same_extension(self):
        result = run(workspace_tools.search_workspace_files("*77_77.adt"))
        self.assertEqual(result["matched_count"], 0)
        self.assertIn("northrend_16_12.adt", result["next_action"])
        self.assertNotIn("notes.txt", result["next_action"])

    def test_search_empty_result_falls_back_to_all_files(self):
        result = run(workspace_tools.search_workspace_files("*.mpq"))
        self.assertEqual(result["matched_count"], 0)
        self.assertIn("notes.txt", result["next_action"])


class AutoUnpackMergeTests(WorkspaceTestCase):
    def make_zip(self, name: str, files: dict[str, bytes]) -> None:
        with zipfile.ZipFile(self.ws / name, "w") as zf:
            for filename, data in files.items():
                zf.writestr(filename, data)

    def test_reextract_merges_without_deleting_user_files(self):
        self.make_zip("mymap.zip", {"a.adt": b"version 1", "b.adt": b"object data"})
        folder, count = workspace_tools.auto_unpack(self.ws / "mymap.zip")
        self.assertEqual(folder, "unpacked/mymap")
        self.assertEqual(count, 2)

        user_file = self.ws / "unpacked/mymap/a_edited.adt"
        user_file.write_bytes(b"user edit")

        self.make_zip("mymap.zip", {"a.adt": b"version 2", "c.adt": b"new tile"})
        folder, count = workspace_tools.auto_unpack(self.ws / "mymap.zip", "mymap")
        self.assertEqual(count, 2)

        target = self.ws / "unpacked/mymap"
        self.assertEqual((target / "a.adt").read_bytes(), b"version 2")
        self.assertTrue((target / "b.adt").is_file())
        self.assertTrue((target / "c.adt").is_file())
        self.assertEqual(user_file.read_bytes(), b"user edit")

    def test_rejects_bad_folder_name(self):
        self.make_zip("mymap.zip", {"a.adt": b"x"})
        with self.assertRaises(workspace_tools.agents.ToolError):
            workspace_tools.auto_unpack(self.ws / "mymap.zip", "../escape")

    def test_preexisting_symlink_replaced_not_written_through(self):
        outside = self._tmp / "outside.txt"
        outside.write_bytes(b"outside")
        (self.ws / "unpacked/mymap").mkdir(parents=True, exist_ok=True)
        link = self.ws / "unpacked/mymap/link.adt"
        try:
            link.symlink_to(outside)
        except OSError:
            self.skipTest("symlinks unavailable")
        self.make_zip("mymap.zip", {"link.adt": b"from archive"})
        folder, count = workspace_tools.auto_unpack(self.ws / "mymap.zip")
        self.assertEqual(count, 1)
        self.assertFalse(link.is_symlink())
        self.assertEqual(link.read_bytes(), b"from archive")
        self.assertEqual(outside.read_bytes(), b"outside")


class AutoCheckChangedTests(WorkspaceTestCase):
    def test_reports_ok_and_broken_files(self):
        self.write("plain.adt", build_adt())
        self.write("broken.adt", b"garbage data")
        report = run(app._auto_check_changed(["plain.adt", "broken.adt"]))
        self.assertIn("`plain.adt` — всё в порядке", report)
        self.assertIn("`broken.adt`", report)
        self.assertIn("не удалось проверить", report)

    def test_collapses_many_ok_files_into_one_line(self):
        for i in range(35):
            self.write(f"tile_{i:02d}.adt", build_adt())
        report = run(app._auto_check_changed([f"tile_{i:02d}.adt" for i in range(35)]))
        self.assertIn("35 файлов — всё в порядке", report)
        self.assertNotIn("tile_30", report)
