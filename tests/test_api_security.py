import tempfile
import unittest
from pathlib import Path
from unittest import mock

from starlette.testclient import TestClient

import app
import paths_tools
import workspace_tools


def make_client():
    return TestClient(app.app, base_url="http://127.0.0.1:8000")


class LocalGuardTest(unittest.TestCase):
    def setUp(self):
        # /api/workspace/clear really deletes the workspace contents; these tests
        # only assert the guard, so point it at a throwaway dir - a patchless run
        # here wiped the user's real workspace files.
        import tempfile

        self._ws = Path(tempfile.mkdtemp(prefix="noggit_guard_ws_"))
        patcher = mock.patch.object(app, "WORKSPACE_DIR", self._ws)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(lambda: __import__("shutil").rmtree(self._ws, ignore_errors=True))

    def test_localhost_get_allowed(self):
        r = make_client().get("/api/health")
        self.assertEqual(r.status_code, 200)

    def test_foreign_host_blocked(self):
        r = make_client().get("/api/health", headers={"Host": "evil.example.com"})
        self.assertEqual(r.status_code, 403)

    def test_rebinding_host_blocked_on_post(self):
        r = make_client().post(
            "/api/workspace/clear", json={}, headers={"Host": "evil.example.com"}
        )
        self.assertEqual(r.status_code, 403)

    def test_cross_origin_post_blocked(self):
        r = make_client().post(
            "/api/workspace/clear", json={}, headers={"Origin": "http://evil.example.com"}
        )
        self.assertEqual(r.status_code, 403)

    def test_cross_site_post_blocked(self):
        r = make_client().post(
            "/api/workspace/clear", json={}, headers={"Sec-Fetch-Site": "cross-site"}
        )
        self.assertEqual(r.status_code, 403)

    def test_same_origin_post_passes_guard(self):
        r = make_client().post(
            "/api/workspace/clear",
            json={},
            headers={"Origin": "http://127.0.0.1:8000", "Sec-Fetch-Site": "same-origin"},
        )
        self.assertNotEqual(r.status_code, 403)

    def test_post_without_browser_headers_passes_guard(self):
        r = make_client().post("/api/workspace/clear", json={})
        self.assertNotEqual(r.status_code, 403)


class ExportWhitelistTest(unittest.TestCase):
    def setUp(self):
        self._tmp = Path(tempfile.mkdtemp(prefix="noggit_export_tests_"))
        self.ws = self._tmp / "workspace"
        self.ws.mkdir()
        (self.ws / "note.txt").write_bytes(b"hello")
        self.delivery = self._tmp / "delivery"
        self.delivery.mkdir()
        for patch in (
            mock.patch.object(workspace_tools, "WORKSPACE_DIR", self.ws),
            mock.patch.object(paths_tools, "load_paths", return_value={"upconverter_output": str(self.delivery)}),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def test_export_into_delivery_allowed(self):
        r = make_client().post("/api/export", json={"dest": str(self.delivery), "files": ["note.txt"]})
        self.assertEqual(r.json(), {"copied": 1, "errors": []})
        self.assertTrue((self.delivery / "note.txt").is_file())

    def test_export_into_delivery_subfolder_allowed(self):
        sub = self.delivery / "sub"
        sub.mkdir()
        r = make_client().post("/api/export", json={"dest": str(sub), "files": ["note.txt"]})
        self.assertEqual(r.json(), {"copied": 1, "errors": []})

    def test_export_outside_delivery_blocked(self):
        outside = self._tmp / "elsewhere"
        outside.mkdir()
        r = make_client().post("/api/export", json={"dest": str(outside), "files": ["note.txt"]})
        self.assertEqual(r.status_code, 400)
        self.assertFalse((outside / "note.txt").exists())

    def test_export_without_delivery_folder_rejected(self):
        with mock.patch.object(paths_tools, "load_paths", return_value={"upconverter_output": ""}):
            r = make_client().post("/api/export", json={"dest": str(self.delivery), "files": ["note.txt"]})
        self.assertEqual(r.status_code, 400)


if __name__ == "__main__":
    unittest.main()
