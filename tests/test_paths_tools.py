import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import paths_tools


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
        with self.assertRaises(paths_tools.agents.ToolError):
            run(paths_tools.locate_map_files("northrend"))

    def test_copy_map_files_to_client(self):
        run(paths_tools.set_paths(client_wotlk=str(self.client), noggit_red=str(self.noggit)))
        result = run(paths_tools.copy_map_files("northrend"))
        self.assertEqual(result["destination"], str(self.client / "World" / "Maps" / "northrend"))
        self.assertEqual(result["copied_count"], 1)
        self.assertEqual(result["already_in_place"], 3)
        self.assertIn("northrend_16_12.adt", result["copied"])
        self.assertIn("northrend.wdt", result["copied"])
        self.assertNotIn("northrend_16_12_tex.adt", result["copied"])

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


if __name__ == "__main__":
    unittest.main()
