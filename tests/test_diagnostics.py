import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import app


class DiagnosticsTest(unittest.TestCase):
    def setUp(self):
        self._tmp = Path(tempfile.mkdtemp(prefix="noggit_diag_tests_"))
        self._patch = mock.patch.object(app, "DIAG_PATH", self._tmp / "diagnostics.log")
        self._patch.start()
        self.addCleanup(self._patch.stop)

    def tearDown(self):
        import shutil
        shutil.rmtree(self._tmp, ignore_errors=True)

    def test_diag_log_rotates_before_growing_unbounded(self):
        big = "x" * 1000
        for i in range(1600):
            app._diag("TEST", f"{i} {big}")
        self.assertLessEqual(app.DIAG_PATH.stat().st_size, app._DIAG_MAX_BYTES + 1100)
        app._diag("TEST", "последняя строка")
        self.assertIn("последняя строка", app.DIAG_PATH.read_text(encoding="utf-8"))

    def test_diagnostics_endpoint_returns_tail_only(self):
        app.DIAG_PATH.write_text(
            "\n".join(f"line {i}" for i in range(5000)) + "\n", encoding="utf-8"
        )
        response = asyncio.run(app.diagnostics(None))
        payload = json.loads(response.body)
        self.assertLessEqual(len(payload["lines"]), 300)
        self.assertEqual(payload["lines"][-1], "line 4999")

    def test_diagnostics_endpoint_empty_log(self):
        response = asyncio.run(app.diagnostics(None))
        payload = json.loads(response.body)
        self.assertEqual(payload["lines"], [])


if __name__ == "__main__":
    unittest.main()
