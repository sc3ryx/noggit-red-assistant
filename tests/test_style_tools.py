import asyncio
import unittest
import tempfile
from pathlib import Path
from unittest import mock

import style_tools
import workspace_tools
from _synth import build_adt



def run(coro):
    return asyncio.run(coro)


class ZoneStyleProfileTests(unittest.TestCase):
    def setUp(self):
        self._tmp = Path(tempfile.mkdtemp(prefix="noggit_style_tests_"))
        self.source = self._tmp / "maps" / "World" / "Maps" / "northrend"
        self.source.mkdir(parents=True)
        for i, (col, row) in enumerate([(16, 12), (17, 12), (16, 13), (17, 13)]):
            heights = [30.0 + i * 10.0] * 145
            (self.source / f"northrend_{col}_{row}.adt").write_bytes(
                build_adt(
                    chunk_heights=lambda ix, iy, h=heights: list(h),
                    mtex=("tileset/snow.blp", "tileset/rock.blp"),
                    mcly_chunks={(0, 0): (0,), (1, 1): (1,)},
                )
            )
        empty_ws = self._tmp / "workspace"
        empty_ws.mkdir()
        self._patch = mock.patch.object(
            style_tools, "load_paths", return_value={"client_wotlk": str(self._tmp / "maps")}
        )
        self._patch.start()
        self.addCleanup(self._patch.stop)
        self._ws_patch = mock.patch.object(workspace_tools, "WORKSPACE_DIR", empty_ws)
        self._ws_patch.start()
        self.addCleanup(self._ws_patch.stop)
        self._saved = Path(style_tools.__file__).parent / "paths.json"

    def tearDown(self):
        import shutil

        shutil.rmtree(self._tmp, ignore_errors=True)

    def test_profile_aggregates_textures_and_heights(self):
        profile = run(style_tools.zone_style_profile("northrend"))
        self.assertEqual(profile["map"], "northrend")
        self.assertEqual(profile["tiles_sampled"], 4)
        self.assertEqual(profile["height_range"], [30.0, 60.0])
        names = [t["texture"] for t in profile["textures"]]
        self.assertIn("tileset/snow.blp", names)
        self.assertIn("tileset/rock.blp", names)

    def test_unknown_map_errors(self):
        with self.assertRaises(style_tools.agents.ToolError) as ctx:
            run(style_tools.zone_style_profile("azeroth"))
        self.assertIn("не нашлось", str(ctx.exception))

    def test_missing_source_path_errors(self):
        with mock.patch.object(style_tools, "load_paths", return_value={"client_wotlk": ""}):
            with self.assertRaises(style_tools.agents.ToolError) as ctx:
                run(style_tools.zone_style_profile("northrend"))
        self.assertIn("set_paths", str(ctx.exception))

    def test_workspace_fallback_when_no_source(self):
        ws_map = self._tmp / "ws" / "unpacked" / "northrend" / "northrend"
        ws_map.mkdir(parents=True)
        (ws_map / "northrend_16_12.adt").write_bytes(
            build_adt(
                chunk_heights=lambda ix, iy: [45.0] * 145,
                mtex=("tileset/snow.blp",),
                mcly_chunks={(0, 0): (0,)},
            )
        )
        with mock.patch.object(style_tools, "load_paths", return_value={"client_wotlk": ""}):
            with mock.patch.object(workspace_tools, "WORKSPACE_DIR", self._tmp / "ws"):
                profile = run(style_tools.zone_style_profile("northrend"))
        self.assertEqual(profile["tiles_sampled"], 1)
        self.assertIn("рабочая папка", profile["source"])
        self.assertEqual(profile["textures"][0]["texture"], "tileset/snow.blp")
