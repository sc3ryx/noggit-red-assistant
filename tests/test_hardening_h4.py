import asyncio
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import py7zr

import paths_tools
import web_tools
import workspace_tools

from _base import WorkspaceTestCase


def run(coro):
    return asyncio.run(coro)


class MemberPathSafeTest(unittest.TestCase):
    def test_safe_names(self):
        for name in ("northrend_17_24.adt", "dir/file.adt", "a\\b\\c.adt", "x"):
            self.assertTrue(workspace_tools._member_path_safe(name), name)

    def test_unsafe_names(self):
        for name in ("", "../evil.txt", "..\\evil.txt", "/abs/path", "C:\\Windows\\evil", "dir/../../evil"):
            self.assertFalse(workspace_tools._member_path_safe(name), name)


class BulkSevenZipExtractTest(WorkspaceTestCase):
    def _make_7z(self, archive_path: Path, src_dir: Path) -> None:
        with py7zr.SevenZipFile(archive_path, "w") as z:
            for path in sorted(src_dir.rglob("*")):
                if path.is_file():
                    z.write(path, arcname=path.relative_to(src_dir).as_posix())

    def test_bulk_extract_counts_and_files(self):
        src = self._tmp / "src"
        (src / "map").mkdir(parents=True)
        (src / "map" / "a.txt").write_bytes(b"A" * 100)
        (src / "map" / "b.txt").write_bytes(b"B" * 50)
        archive = self.write("pack.7z", b"")
        self._make_7z(archive, src)
        folder, count = workspace_tools.auto_unpack(archive)
        self.assertEqual(count, 2)
        base = self.ws / folder
        self.assertEqual((base / "map" / "a.txt").read_bytes(), b"A" * 100)
        self.assertEqual((base / "map" / "b.txt").read_bytes(), b"B" * 50)

    def test_bulk_rerun_merges_and_counts_only_new(self):
        src = self._tmp / "src2"
        (src / "map").mkdir(parents=True)
        (src / "map" / "a.txt").write_bytes(b"A")
        archive = self.write("pack2.7z", b"")
        self._make_7z(archive, src)
        folder, count1 = workspace_tools.auto_unpack(archive)
        self.assertEqual(count1, 1)
        (self.ws / folder / "map" / "keep.txt").write_bytes(b"K")
        folder2, count2 = workspace_tools.auto_unpack(archive, folder="pack2")
        self.assertEqual(folder2, folder)
        self.assertEqual(count2, 1)
        self.assertEqual((self.ws / folder / "map" / "keep.txt").read_bytes(), b"K")
        self.assertEqual((self.ws / folder / "map" / "a.txt").read_bytes(), b"A")

    def test_pattern_still_uses_selective_path(self):
        src = self._tmp / "src3"
        (src / "map").mkdir(parents=True)
        (src / "map" / "a.txt").write_bytes(b"A")
        (src / "map" / "b.txt").write_bytes(b"B")
        archive = self.write("pack3.7z", b"")
        self._make_7z(archive, src)
        with mock.patch.object(workspace_tools._SevenZipArchive, "extract_to") as bulk:
            folder, count = workspace_tools.auto_unpack(archive, pattern="*a.txt")
            bulk.assert_not_called()
        self.assertEqual(count, 1)
        self.assertTrue((self.ws / folder / "map" / "a.txt").is_file())
        self.assertFalse((self.ws / folder / "map" / "b.txt").exists())

    def test_unsafe_member_names_fall_back_to_per_file(self):
        archive = self.write("evil.7z", b"")
        entry = workspace_tools._SevenZipInfo("../evil.txt", 4, False)
        with mock.patch.object(workspace_tools, "_open_archive") as opener, \
                mock.patch.object(workspace_tools._SevenZipArchive, "extract_to") as bulk:
            fake = mock.MagicMock(spec=workspace_tools._SevenZipArchive)
            fake.infolist.return_value = [entry]
            fake.__enter__ = mock.Mock(return_value=fake)
            fake.__exit__ = mock.Mock(return_value=False)
            opener.return_value = fake
            folder, count = workspace_tools.auto_unpack(archive)
            bulk.assert_not_called()
        self.assertEqual(count, 0)
        self.assertFalse((self.ws / "evil.txt").exists())


class RarToolCacheTest(unittest.TestCase):
    def test_stale_cached_tool_rescanned(self):
        missing = Path(tempfile.gettempdir()) / "definitely-missing-unrar-xyz"
        workspace_tools._RAR_TOOL.clear()
        workspace_tools._RAR_TOOL.append((str(missing), "unrar"))
        try:
            with mock.patch.object(workspace_tools.shutil, "which", return_value=None), \
                 mock.patch.dict(
                     "os.environ",
                     {
                         "ProgramFiles": tempfile.gettempdir(),
                         "ProgramFiles(x86)": tempfile.gettempdir(),
                         "LOCALAPPDATA": tempfile.gettempdir(),
                     },
                 ):
                # which=None alone is not enough: _find_rar_tool also probes
                # hardcoded WinRAR/7-Zip paths under Program Files.
                result = workspace_tools._find_rar_tool()
            self.assertEqual(workspace_tools._RAR_TOOL, [])
            self.assertEqual(result, "")
        finally:
            workspace_tools._RAR_TOOL.clear()


class RestoreBackupNameTest(WorkspaceTestCase):
    def test_extensionless_backup_restores(self):
        target = self.write("README", b"readme")
        backup = workspace_tools.backup_file(target)
        self.assertIsNotNone(backup)
        result = run(workspace_tools.restore_backup(backup.name))
        self.assertIn("README", result)

    def test_bare_timestamp_backup_maps_to_full_name(self):
        (self.ws / "20260101-120000.adt").write_bytes(b"orig")
        workspace_tools.BACKUPS_DIR.mkdir(parents=True, exist_ok=True)
        (workspace_tools.BACKUPS_DIR / "20260101-120000.adt.bak").write_bytes(b"bak")
        result = run(workspace_tools.restore_backup("20260101-120000.adt.bak"))
        self.assertIn("20260101-120000.adt", result)

    def test_normal_backup_still_restores(self):
        target = self.write("plain.adt", b"old")
        backup = workspace_tools.backup_file(target)
        self.assertIsNotNone(backup)
        target.write_bytes(b"new")
        result = run(workspace_tools.restore_backup(backup.name))
        self.assertIn("plain.adt", result)
        self.assertEqual(target.read_bytes(), b"old")


class ExportSymlinkGuardTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name)
        patcher = mock.patch.object(paths_tools, "_PATHS_FILE", base / "paths.json")
        patcher.start()
        self.addCleanup(patcher.stop)

        self.ws = base / "ws"
        (self.ws / "unpacked" / "m").mkdir(parents=True)
        (self.ws / "unpacked" / "m" / "real.adt").write_bytes(b"real")
        try:
            (self.ws / "unpacked" / "m" / "link.adt").symlink_to(base / "outside.adt")
        except OSError:
            self.skipTest("symlink creation requires admin/developer mode on this Windows")
        (base / "outside.adt").write_bytes(b"SECRET")
        self.out = base / "delivery"
        self.out.mkdir()
        run(paths_tools.set_paths(upconverter_output=str(self.out)))
        self._ws_patcher = mock.patch.object(workspace_tools, "WORKSPACE_DIR", self.ws)
        self._ws_patcher.start()
        self.addCleanup(self._ws_patcher.stop)

    def test_symlinked_file_not_copied(self):
        result = run(paths_tools.export_edited_files(pattern="*.adt"))
        self.assertEqual(result["copied"], ["unpacked/m/real.adt"])
        delivered = self.out / "unpacked" / "m"
        self.assertTrue((delivered / "real.adt").is_file())
        self.assertFalse((delivered / "link.adt").exists())
        self.assertFalse((self.ws / "unpacked" / "m" / "link.adt").exists())


class CopyMapSameFileTest(WorkspaceTestCase):
    def setUp(self):
        super().setUp()
        self._tmp2 = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp2.cleanup)
        base = Path(self._tmp2.name)
        patcher = mock.patch.object(paths_tools, "_PATHS_FILE", base / "paths.json")
        patcher.start()
        self.addCleanup(patcher.stop)

        self.client = base / "client"
        maps = self.client / "World" / "Maps" / "northrend"
        maps.mkdir(parents=True)
        for name in ("northrend_16_12.adt", "northrend.wdt", "northrend.wdl"):
            (maps / name).write_bytes(b"x")
        run(paths_tools.set_paths(client_wotlk=str(self.client)))

    def test_samefile_error_counts_as_in_place(self):
        with mock.patch.object(
            paths_tools.shutil, "copy2", side_effect=shutil.SameFileError
        ):
            result = run(paths_tools.copy_map_files("northrend"))
        self.assertEqual(result["copied_count"], 0)
        self.assertEqual(result["already_in_place"], 3)


class WebSearchCacheTest(unittest.TestCase):
    def setUp(self):
        web_tools._SEARCH_CACHE.clear()

    def tearDown(self):
        web_tools._SEARCH_CACHE.clear()

    def test_second_identical_search_served_from_cache(self):
        page = (
            '<a class="result__a" href="https://example.com/x">Title</a>'
            '<a class="result__snippet" href="#">Snippet text</a>'
        )
        with mock.patch.object(web_tools, "_fetch", return_value=page) as fetch:
            r1 = run(web_tools.web_search("noggit red"))
            r2 = run(web_tools.web_search("noggit red"))
            self.assertEqual(fetch.call_count, 1)
        self.assertEqual(r1["results"], r2["results"])

    def test_different_query_hits_network(self):
        page = ""
        with mock.patch.object(web_tools, "_fetch", return_value=page) as fetch:
            run(web_tools.web_search("query one"))
            run(web_tools.web_search("query two"))
            self.assertEqual(fetch.call_count, 2)


if __name__ == "__main__":
    unittest.main()
