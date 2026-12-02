import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import paths_tools
import workspace_tools


def run(coro):
    return asyncio.run(coro)


class PathsToolsTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name)
        self.pf = base / "paths.json"
        patcher = mock.patch.object(paths_tools, "_PATHS_FILE", self.pf)
        patcher.start()
        self.addCleanup(patcher.stop)

        self.client = base / "client"
        (self.client / "World" / "Maps" / "northrend").mkdir(parents=True)
        for name in ("northrend_16_12.adt", "northrend_16_12_tex.adt", "northrend.wdt", "northrend.wdl"):
            (self.client / "World" / "Maps" / "northrend" / name).write_bytes(b"x")
        self.noggit = base / "noggit"
        (self.noggit / "World" / "Maps" / "northrend").mkdir(parents=True)
        (self.noggit / "World" / "Maps" / "northrend" / "northrend_16_13.adt").write_bytes(b"y")

    def test_set_show_and_validation(self):
        with self.assertRaises(paths_tools.agents.ToolError):
            run(paths_tools.set_paths(client_wotlk=str(self.client / "missing")))
        state = run(paths_tools.set_paths(client_wotlk=str(self.client), noggit_red=str(self.noggit)))
        self.assertTrue(state["client_wotlk"]["exists"])
        self.assertTrue(state["noggit_red"]["exists"])
        self.assertFalse(state["upconverter"]["exists"])
        saved = paths_tools.load_paths()
        self.assertEqual(saved["client_wotlk"], str(self.client))
        self.assertEqual(saved["noggit_red"], str(self.noggit))

    def test_locate_map_files(self):
        run(paths_tools.set_paths(client_wotlk=str(self.client), noggit_red=str(self.noggit)))
        report = run(paths_tools.locate_map_files("northrend"))
        by_key = {loc["key"]: loc for loc in report["locations"]}
        self.assertEqual(by_key["client_wotlk"]["counts"]["root"], 1)
        self.assertEqual(by_key["client_wotlk"]["counts"]["tex"], 1)
        self.assertEqual(by_key["client_wotlk"]["counts"]["wdt"], 1)
        self.assertEqual(by_key["client_wotlk"]["counts"]["wdl"], 1)
        self.assertEqual(by_key["noggit_red"]["counts"]["root"], 1)
        self.assertIn("Полный набор", report["note"])

    def test_locate_requires_paths(self):
        # No saved paths AND no map folders anywhere on the disk -> the agent
        # must ask the user instead of guessing. Auto-detection is mocked away:
        # on a dev machine it would legitimately find real map folders.
        with mock.patch.object(paths_tools, "_discover_map_roots", return_value=[]):
            with self.assertRaises(paths_tools.agents.ToolError):
                run(paths_tools.locate_map_files("northrend"))

    def test_copy_map_files_defaults_to_workspace(self):
        ws = Path(self._tmp.name) / "workspace"
        unpacked = ws / "unpacked"
        unpacked.mkdir(parents=True)
        run(paths_tools.set_paths(client_wotlk=str(self.client), noggit_red=str(self.noggit)))
        with mock.patch.object(workspace_tools, "UNPACKED_DIR", unpacked), mock.patch.object(
            workspace_tools, "WORKSPACE_DIR", ws
        ):
            result = run(paths_tools.copy_map_files("northrend"))
        self.assertEqual(result["destination"], str(unpacked / "northrend"))
        self.assertEqual(result["copied_count"], 4)
        self.assertEqual(result["already_in_place"], 0)
        self.assertIn("northrend_16_12.adt", result["copied"])
        self.assertIn("northrend_16_13.adt", result["copied"])
        self.assertIn("northrend.wdt", result["copied"])
        self.assertNotIn("northrend_16_12_tex.adt", result["copied"])
        self.assertTrue((unpacked / "northrend" / "northrend_16_12.adt").is_file())
        self.assertTrue((unpacked / "northrend" / "northrend.wdt").is_file())

    def test_copy_map_files_never_writes_to_sources(self):
        ws = Path(self._tmp.name) / "workspace"
        unpacked = ws / "unpacked"
        unpacked.mkdir(parents=True)
        run(paths_tools.set_paths(client_wotlk=str(self.client), noggit_red=str(self.noggit)))
        client_files = {
            p.name: p.read_bytes() for p in (self.client / "World" / "Maps" / "northrend").iterdir()
        }
        noggit_files = {
            p.name: p.read_bytes() for p in (self.noggit / "World" / "Maps" / "northrend").iterdir()
        }
        with mock.patch.object(workspace_tools, "UNPACKED_DIR", unpacked), mock.patch.object(
            workspace_tools, "WORKSPACE_DIR", ws
        ):
            run(paths_tools.copy_map_files("northrend"))
        self.assertEqual(
            {p.name: p.read_bytes() for p in (self.client / "World" / "Maps" / "northrend").iterdir()},
            client_files,
        )
        self.assertEqual(
            {p.name: p.read_bytes() for p in (self.noggit / "World" / "Maps" / "northrend").iterdir()},
            noggit_files,
        )

    def test_copy_map_files_rejects_protected_destination(self):
        run(paths_tools.set_paths(client_wotlk=str(self.client), noggit_red=str(self.noggit)))
        for dest in (str(self.noggit), str(self.noggit / "sub"), str(self.client / "World")):
            with self.assertRaises(paths_tools.agents.ToolError):
                run(paths_tools.copy_map_files("northrend", destination=dest))

    def test_install_map_rejects_non_client_folder(self):
        import client_tools

        fake = Path(self._tmp.name) / "notclient"
        (fake / "Data").mkdir(parents=True)
        with self.assertRaises(client_tools.agents.ToolError):
            run(client_tools.install_map_to_client(client_path=str(fake)))

    def test_copy_map_files_explicit_destination_and_kinds(self):
        run(paths_tools.set_paths(noggit_red=str(self.noggit)))
        out = Path(self._tmp.name) / "out"
        result = run(paths_tools.copy_map_files("northrend", destination=str(out), kinds="root,tex"))
        self.assertEqual(result["copied_count"], 1)
        self.assertTrue((out / "northrend_16_13.adt").is_file())

    def test_copy_nothing_found(self):
        run(paths_tools.set_paths(client_wotlk=str(self.client)))
        with self.assertRaises(paths_tools.agents.ToolError):
            run(paths_tools.copy_map_files("kalimdor"))

    def test_map_kind_classification(self):
        kind = paths_tools._map_kind
        self.assertEqual(kind("northrend_16_12", ".adt", "northrend"), "root")
        self.assertEqual(kind("northrend_16_12_tex", ".adt", "northrend"), "tex")
        self.assertEqual(kind("northrend_16_12_obj", ".adt", "northrend"), "obj")
        self.assertEqual(kind("northrend_16_12_lod", ".adt", "northrend"), "lod")
        self.assertEqual(kind("northrend_16_12_edited", ".adt", "northrend"), "root")
        self.assertEqual(kind("northrend", ".wdt", "northrend"), "wdt")
        self.assertEqual(kind("northrend", ".wdl", "northrend"), "wdl")
        self.assertIsNone(kind("othermap_16_12", ".adt", "northrend"))
        self.assertIsNone(kind("northrend_16_12", ".adt_", "northrend"))


class ExportEditedFilesTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name)
        patcher = mock.patch.object(paths_tools, "_PATHS_FILE", base / "paths.json")
        patcher.start()
        self.addCleanup(patcher.stop)

        import workspace_tools

        self.ws = base / "ws"
        (self.ws / "unpacked" / "northrend").mkdir(parents=True)
        (self.ws / "unpacked" / "northrend" / "northrend_16_12_edited.adt").write_bytes(b"z")
        (self.ws / "unpacked" / "northrend" / "northrend_16_12.adt").write_bytes(b"z")
        (self.ws / "report.txt").write_text("x", encoding="utf-8")
        self.out = base / "delivery"
        self.out.mkdir()
        self._ws_patcher = mock.patch.object(workspace_tools, "WORKSPACE_DIR", self.ws)
        self._ws_patcher.start()
        self.addCleanup(self._ws_patcher.stop)

    def test_export_requires_delivery_folder(self):
        with self.assertRaises(paths_tools.agents.ToolError):
            run(paths_tools.export_edited_files())

    def test_export_copies_latest_edited_archive(self):
        run(paths_tools.set_paths(upconverter_output=str(self.out)))
        (self.ws / "edited_20260101-000000.rar").write_bytes(b"old")
        (self.ws / "edited_20260102-000000.zip").write_bytes(b"new")
        result = run(paths_tools.export_edited_files())
        self.assertEqual(result["destination"], str(self.out))
        self.assertEqual(result["copied"], ["edited_20260102-000000.zip"])
        self.assertTrue((self.out / "edited_20260102-000000.zip").is_file())

    def test_export_no_archive_errors(self):
        run(paths_tools.set_paths(upconverter_output=str(self.out)))
        with self.assertRaises(paths_tools.agents.ToolError):
            run(paths_tools.export_edited_files())

    def test_export_mask_mode_keeps_structure(self):
        run(paths_tools.set_paths(upconverter_output=str(self.out)))
        result = run(paths_tools.export_edited_files(pattern="*_edited*"))
        self.assertEqual(result["copied"], ["unpacked/northrend/northrend_16_12_edited.adt"])
        self.assertTrue((self.out / "unpacked" / "northrend" / "northrend_16_12_edited.adt").is_file())
        self.assertFalse((self.out / "unpacked" / "northrend" / "northrend_16_12.adt").exists())

    def test_export_nothing_matches(self):
        run(paths_tools.set_paths(upconverter_output=str(self.out)))
        with self.assertRaises(paths_tools.agents.ToolError):
            run(paths_tools.export_edited_files(pattern="*.wdl"))


if __name__ == "__main__":
    unittest.main()


class LocateDeepMapFilesTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name)
        patcher = mock.patch.object(paths_tools, "_PATHS_FILE", base / "paths.json")
        patcher.start()
        self.addCleanup(patcher.stop)

        self.root = base / "Circlel"
        (self.root / "Data").mkdir(parents=True)
        (self.root / "Data" / "patch-4.MPQ").write_bytes(b"x")
        deep = self.root / "server" / "client" / "World" / "Maps" / "northrend"
        deep.mkdir(parents=True)
        for name in ("northrend_00_00.adt", "northrend.wdt", "northrend.wdl"):
            (deep / name).write_bytes(b"x")

    def test_locate_finds_maps_deeper_than_root_world_maps(self):
        run(paths_tools.set_paths(client_wotlk=str(self.root)))
        report = run(paths_tools.locate_map_files("northrend"))
        by_key = {loc["key"]: loc for loc in report["locations"]}
        self.assertEqual(by_key["client_wotlk"]["counts"]["root"], 1)
        self.assertEqual(by_key["client_wotlk"]["counts"]["wdt"], 1)
        self.assertEqual(by_key["client_wotlk"]["counts"]["wdl"], 1)

    def test_locate_ignores_data_folder_and_missing_maps(self):
        data_map = self.root / "Data" / "World" / "Maps" / "northrend"
        data_map.mkdir(parents=True)
        (data_map / "northrend_01_01.adt").write_bytes(b"x")
        run(paths_tools.set_paths(client_wotlk=str(self.root)))
        report = run(paths_tools.locate_map_files("kalimdor"))
        by_key = {loc["key"]: loc for loc in report["locations"]}
        self.assertEqual(by_key["client_wotlk"]["files_found"], 0)
