import struct
import unittest
from unittest import mock

import paths_tools
import workspace_tools

import _synth
from _base import WorkspaceTestCase

import asyncio


def run(coro):
    return asyncio.run(coro)


def _adt_tile():
    return _synth.build_adt()[:64]


class DiscoverRootsTest(unittest.TestCase):
    def test_finds_nested_world_maps_below_data(self):
        import tempfile
        from pathlib import Path

        tmp = Path(tempfile.mkdtemp(prefix="noggit_discover_"))
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp, ignore_errors=True))
        maps = tmp / "Games" / "Noggit" / "Circlel" / "Data" / "Mappa" / "world" / "maps" / "northrend"
        maps.mkdir(parents=True)
        (maps / "northrend_10_10.adt").write_bytes(_adt_tile())
        roots = paths_tools._discover_map_roots([tmp / "Games"])
        self.assertEqual(len(roots), 1)
        self.assertEqual(roots[0], tmp / "Games" / "Noggit" / "Circlel" / "Data" / "Mappa")
        self.assertEqual(paths_tools._maps_weight(roots[0]), 1)

    def test_prefers_root_with_more_maps(self):
        import tempfile
        from pathlib import Path

        tmp = Path(tempfile.mkdtemp(prefix="noggit_discover_"))
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp, ignore_errors=True))
        thin = tmp / "a" / "world" / "maps" / "azeroth"
        rich = tmp / "b" / "world" / "maps"
        thin.mkdir(parents=True)
        for name in ("eastern", "kalimdor", "northrend"):
            (rich / name).mkdir(parents=True)
        roots = paths_tools._discover_map_roots([tmp])
        self.assertEqual(roots[0], tmp / "b")


class LocateAutoDetectTest(WorkspaceTestCase):
    def setUp(self):
        super().setUp()
        import tempfile
        from pathlib import Path

        self._root = Path(tempfile.mkdtemp(prefix="noggit_locate_"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self._root, ignore_errors=True))
        self._paths_file = self._root / "paths.json"
        patchers = [
            mock.patch.object(paths_tools, "_PATHS_FILE", self._paths_file),
            mock.patch.object(
                paths_tools, "_discover_bases", return_value=[self._root]
            ),
        ]
        for p in patchers:
            p.start()
            self.addCleanup(p.stop)

    def test_locate_autodetects_and_saves_path(self):
        maps = (
            self._root / "Games" / "Noggit" / "Circlel" / "Data" / "Mappa"
            / "world" / "maps" / "northrend"
        )
        maps.mkdir(parents=True)
        (maps / "northrend_10_10.adt").write_bytes(_adt_tile())
        (maps / "northrend.wdt").write_bytes(b"\x00" * 16)
        result = run(paths_tools.locate_map_files("northrend"))
        self.assertTrue(any(loc["counts"]["root"] == 1 for loc in result["locations"]))
        self.assertIn("автоматически", result["note"])
        saved = paths_tools.load_paths()
        self.assertEqual(
            saved["client_wotlk"],
            str(self._root / "Games" / "Noggit" / "Circlel" / "Data" / "Mappa"),
        )

    def test_locate_saved_path_finds_data_nested_maps(self):
        root = self._root / "Circlel"
        maps = root / "Data" / "Mappa" / "world" / "maps" / "northrend"
        maps.mkdir(parents=True)
        (maps / "northrend_10_10.adt").write_bytes(_adt_tile())
        paths_tools.save_paths({"client_wotlk": str(root)})
        result = run(paths_tools.locate_map_files("northrend"))
        self.assertEqual(result["locations"][0]["counts"]["root"], 1)
        self.assertNotIn("автоматически", result["note"])

    def test_locate_without_any_candidate_raises(self):
        with self.assertRaises(paths_tools.agents.ToolError):
            run(paths_tools.locate_map_files("northrend"))


class EmptyWorkspaceHintTest(WorkspaceTestCase):
    def test_error_points_to_full_chain(self):
        with self.assertRaises(workspace_tools.agents.ToolError) as ctx:
            run(workspace_tools.list_workspace_files())
        message = str(ctx.exception)
        self.assertIn("locate_map_files", message)
        self.assertIn("copy_map_files", message)
        self.assertIn("Не спрашивай пользователя путь", message)
