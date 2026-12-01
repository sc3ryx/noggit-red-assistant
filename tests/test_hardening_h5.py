import asyncio
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from starlette.testclient import TestClient

import adt_synth
import adt_tools
import app
import main
import paths_tools
import web_tools
import workspace_tools

from _base import WorkspaceTestCase


def make_client():
    return TestClient(app.app, base_url="http://127.0.0.1:8000")


def run(coro):
    return asyncio.run(coro)


class ReportStageTest(unittest.TestCase):
    def test_sink_receives_messages(self):
        got: list[str] = []
        token = workspace_tools._stage_sink.set(got.append)
        try:
            workspace_tools.report_stage("шаг 1")
            workspace_tools.report_stage("шаг 2")
        finally:
            workspace_tools._stage_sink.reset(token)
        self.assertEqual(got, ["шаг 1", "шаг 2"])

    def test_no_sink_is_noop(self):
        token = workspace_tools._stage_sink.set(None)
        try:
            workspace_tools.report_stage("тишина")
        finally:
            workspace_tools._stage_sink.reset(token)

    def test_sink_exception_swallowed(self):
        def boom(_text):
            raise RuntimeError("boom")

        token = workspace_tools._stage_sink.set(boom)
        try:
            workspace_tools.report_stage("x")
        finally:
            workspace_tools._stage_sink.reset(token)


class _AppWorkspaceTestCase(WorkspaceTestCase):
    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(app, "WORKSPACE_DIR", self.ws)
        patcher.start()
        self.addCleanup(patcher.stop)


class ListWorkspaceTruncatedTest(WorkspaceTestCase):
    def test_truncated_flag_present(self):
        for i in range(100):
            name = f"{i:03d}_" + "a" * 36 + ".txt"
            (self.ws / name).write_bytes(b"x")
        out = run(workspace_tools.list_workspace_files())
        self.assertLess(len(out), 100)
        last = out[-1]
        self.assertTrue(last.get("truncated"))
        self.assertEqual(last["total_files"], 100)
        self.assertEqual(last["shown"], len(out) - 1)
        for entry in out[:-1]:
            self.assertNotIn("truncated", entry)

    def test_no_truncation_below_budget(self):
        (self.ws / "map.adt").write_bytes(b"MVER")
        out = run(workspace_tools.list_workspace_files())
        self.assertEqual(len(out), 1)
        self.assertNotIn("truncated", out[0])


class DiscoverCacheTest(unittest.TestCase):
    def setUp(self):
        paths_tools._DISCOVER_CACHE = None
        self.addCleanup(setattr, paths_tools, "_DISCOVER_CACHE", None)

    def test_cache_hit_skips_scan(self):
        cached = [Path("/fake/maps_root")]
        paths_tools._DISCOVER_CACHE = (time.monotonic(), list(cached))
        with mock.patch.object(
            paths_tools, "_discover_bases", side_effect=AssertionError("must not scan")
        ):
            self.assertEqual(paths_tools._discover_map_roots(), cached)

    def test_stale_cache_rescans(self):
        paths_tools._DISCOVER_CACHE = (
            time.monotonic() - paths_tools._DISCOVER_CACHE_TTL - 1,
            [Path("/stale")],
        )
        with mock.patch.object(paths_tools, "_discover_bases", return_value=[]):
            self.assertEqual(paths_tools._discover_map_roots(), [])
        self.assertIsNotNone(paths_tools._DISCOVER_CACHE)

    def test_save_paths_resets_cache(self):
        paths_tools._DISCOVER_CACHE = (time.monotonic(), [Path("/fake")])
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(paths_tools, "_PATHS_FILE", Path(tmp) / "paths.json"):
                paths_tools.save_paths({"client_wotlk": "C:/Games/WoW"})
        self.assertIsNone(paths_tools._DISCOVER_CACHE)


class _FakeHeaders:
    def __init__(self, ctype: str):
        self._ctype = ctype

    def get_content_type(self):
        return self._ctype.split(";")[0].strip().lower()

    def get_content_charset(self):
        return "utf-8"

    def get(self, name, default=None):
        return default


class _FakeResponse:
    def __init__(self, ctype: str, body: bytes = b"hello"):
        self.headers = _FakeHeaders(ctype)
        self._body = body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def geturl(self):
        return "http://example.com/x"

    def read(self, n=-1):
        if n is None or n < 0:
            return self._body
        return self._body[:n]


class ContentTypeGuardTest(unittest.TestCase):
    def _fetch_with(self, ctype: str) -> str:
        response = _FakeResponse(ctype)
        opener = mock.Mock()
        opener.open.return_value = response
        with mock.patch.object(web_tools, "_OPENER", opener):
            return web_tools._fetch("http://example.com/x")

    def test_html_allowed(self):
        self.assertEqual(self._fetch_with("text/html; charset=utf-8"), "hello")

    def test_json_allowed(self):
        self.assertEqual(self._fetch_with("application/json"), "hello")

    def test_binary_blocked(self):
        with self.assertRaises(ValueError):
            self._fetch_with("application/octet-stream")

    def test_archive_blocked(self):
        with self.assertRaises(ValueError):
            self._fetch_with("application/zip")


class MaskSecretsTest(unittest.TestCase):
    def test_main_masks_groq_and_gemini_keys(self):
        out = main._mask_secrets("open failed for key gsk_ABCDEFGH12345678 and AIzaSyABCDEF12345")
        self.assertNotIn("gsk_ABCDEFGH12345678", out)
        self.assertNotIn("AIzaSyABCDEF12345", out)
        self.assertIn("***", out)

    def test_app_masks_bearer(self):
        out = app._mask_secrets("Authorization: Bearer abcdef1234567890 done")
        self.assertNotIn("abcdef1234567890", out)

    def test_plain_text_untouched(self):
        self.assertEqual(app._mask_secrets("просто текст, ничего секретного"), "просто текст, ничего секретного")

    def test_diag_masks_detail(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(app, "DIAG_PATH", Path(tmp) / "diag.log"):
                app._diag("TEST_EVENT", "token gsk_ABCDEFGH12345678 leaked")
            text = (Path(tmp) / "diag.log").read_text(encoding="utf-8")
        self.assertNotIn("gsk_ABCDEFGH12345678", text)
        self.assertIn("***", text)


class TestmapEndpointTest(_AppWorkspaceTestCase):
    def test_testmap_creates_valid_adt(self):
        r = make_client().post("/api/testmap")
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual(body["file"], "testmap_32_32.adt")
        self.assertGreater(body["bytes"], 0)
        target = self.ws / "testmap_32_32.adt"
        self.assertTrue(target.is_file())
        data = adt_tools._load_adt(target)
        self.assertGreater(len(data), 0)

    def test_testmap_passes_adt_check(self):
        make_client().post("/api/testmap")
        report = run(adt_tools.adt_check("testmap_32_32.adt"))
        self.assertEqual(report["warnings"], ["no problems detected"])

    def test_testmap_matches_synth_reference(self):
        make_client().post("/api/testmap")
        produced = (self.ws / "testmap_32_32.adt").read_bytes()
        self.assertEqual(produced, adt_synth.build_testmap())


class SvgDownloadHeadersTest(_AppWorkspaceTestCase):
    def test_svg_gets_nosniff_and_sandbox(self):
        self.write("pic.svg", b"<svg xmlns='http://www.w3.org/2000/svg'></svg>")
        r = make_client().get("/api/download/pic.svg")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers.get("x-content-type-options"), "nosniff")
        self.assertIn("sandbox", r.headers.get("content-security-policy", ""))

    def test_non_svg_no_sandbox_header(self):
        self.write("map.adt", b"MVER\x00\x00\x00\x04")
        r = make_client().get("/api/download/map.adt")
        self.assertEqual(r.status_code, 200)
        self.assertNotIn("sandbox", r.headers.get("content-security-policy", ""))
        self.assertIsNone(r.headers.get("x-content-type-options"))


class ChatToolLogCapTest(unittest.TestCase):
    def test_log_capped_at_30(self):
        log = app._CHAT_TOOL_LOG.setdefault("testcid12345", [])
        try:
            for i in range(40):
                log.append(f"tool_{i}(...)")
                del log[:-30]
            self.assertEqual(len(log), 30)
            self.assertEqual(log[-1], "tool_39(...)")
        finally:
            app._CHAT_TOOL_LOG.pop("testcid12345", None)


if __name__ == "__main__":
    unittest.main()
