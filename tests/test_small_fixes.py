import shutil
import subprocess
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import quote

import py7zr
from starlette.testclient import TestClient

import adt_tools
import app
import workspace_tools

from _base import WorkspaceTestCase
from _synth import build_adt


def make_client():
    return TestClient(app.app, base_url="http://127.0.0.1:8000")


class UploadNameValidationTest(unittest.TestCase):
    def setUp(self):
        self._tmp = Path(__import__("tempfile").mkdtemp(prefix="noggit_upload_tests_"))
        self.ws = self._tmp / "workspace"
        self.ws.mkdir()
        patch = mock.patch.object(app, "WORKSPACE_DIR", self.ws)
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(lambda: shutil.rmtree(self._tmp, ignore_errors=True))
        self.client = make_client()

    def test_dotdot_name_rejected(self):
        r = self.client.post(
            "/api/upload",
            files={"file": ("..", b"data")},
            headers={"Sec-Fetch-Site": "same-origin"},
        )
        self.assertEqual(r.status_code, 400)

    def test_dot_name_rejected(self):
        r = self.client.post(
            "/api/upload",
            files={"file": (".", b"data")},
            headers={"Sec-Fetch-Site": "same-origin"},
        )
        self.assertEqual(r.status_code, 400)

    def test_invalid_chars_rejected(self):
        r = self.client.post(
            "/api/upload",
            files={"file": ("bad:name*.adt", b"data")},
            headers={"Sec-Fetch-Site": "same-origin"},
        )
        self.assertEqual(r.status_code, 400)

    def test_valid_name_saved(self):
        r = self.client.post(
            "/api/upload",
            files={"file": ("note.txt", b"hello")},
            headers={"Sec-Fetch-Site": "same-origin"},
        )
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["saved"], "note.txt")
        self.assertTrue((self.ws / "note.txt").is_file())


class PreviewSevenZipTest(unittest.TestCase):
    def setUp(self):
        self._tmp = Path(__import__("tempfile").mkdtemp(prefix="noggit_7z_tests_"))
        self.ws = self._tmp / "workspace"
        self.ws.mkdir()
        patches = [
            mock.patch.object(app, "WORKSPACE_DIR", self.ws),
            mock.patch.object(workspace_tools, "WORKSPACE_DIR", self.ws),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(lambda: shutil.rmtree(self._tmp, ignore_errors=True))

    def test_7z_preview_shows_entries(self):
        archive_path = self.ws / "tiles.7z"
        with py7zr.SevenZipFile(archive_path, "w") as zf:
            zf.writestr(b"x" * 10, "inner.txt")
        r = make_client().get("/api/preview/" + quote("tiles.7z"))
        self.assertEqual(r.status_code, 200)
        data = r.json()
        self.assertEqual(data["kind"], "archive")
        self.assertEqual(data["entries"][0]["name"], "inner.txt")


class PackChangedSeparatorTest(WorkspaceTestCase):
    def test_rar_command_uses_double_dash(self):
        self.write("-weird.adt", build_adt())
        captured = {}

        def fake_run(cmd, **kwargs):
            captured["cmd"] = cmd
            Path(cmd[3]).write_bytes(b"rar")
            return subprocess.CompletedProcess(cmd, 0)

        with (
            mock.patch.object(app, "_find_rar", return_value=r"C:\fake\Rar.exe"),
            mock.patch.object(app.subprocess, "run", side_effect=fake_run),
        ):
            result = app._pack_changed(["-weird.adt"])
        self.assertIsNotNone(result)
        self.assertTrue(result.endswith(".rar"))
        self.assertIn("--", captured["cmd"])
        self.assertLess(captured["cmd"].index("--"), captured["cmd"].index("-weird.adt"))


class FuzzyAmbiguityTest(WorkspaceTestCase):
    def test_two_same_name_files_raise_tool_error(self):
        self.write("unpacked/northrend/northrend_16_12.adt", build_adt())
        self.write("unpacked/azjol/northrend_16_12.adt", build_adt())
        with self.assertRaises(workspace_tools.agents.ToolError) as ctx:
            workspace_tools.resolve_file_fuzzy("northrend_16_12.adt")
        message = str(ctx.exception)
        self.assertIn("неоднозначно", message)
        self.assertIn("northrend_16_12.adt", message)

    def test_single_same_name_file_resolves(self):
        written = self.write("unpacked/azjol/northrend_16_12.adt", build_adt())
        resolved = workspace_tools.resolve_file_fuzzy("northrend_16_12.adt")
        self.assertEqual(resolved, written)


class DetectFormatSmartErrorTest(WorkspaceTestCase):
    def test_existing_adt_with_wrong_pattern_lists_real_files(self):
        self.write("unpacked/northrend/northrend_16_12.adt", build_adt())
        with self.assertRaises(adt_tools.agents.ToolError) as ctx:
            __import__("asyncio").run(
                adt_tools.adt_detect_format(pattern="azjol_*.adt")
            )
        message = str(ctx.exception)
        self.assertIn("unpacked/northrend/northrend_16_12.adt", message)
        self.assertIn("*.adt", message)

    def test_no_adt_at_all_keeps_locate_hint(self):
        self.write("notes.txt", b"x")
        with self.assertRaises(adt_tools.agents.ToolError) as ctx:
            __import__("asyncio").run(
                adt_tools.adt_detect_format(pattern="*.adt")
            )
        message = str(ctx.exception)
        self.assertIn("locate_map_files", message)
