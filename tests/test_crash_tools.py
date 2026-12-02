import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import crash_tools
import workspace_tools


class CrashLogTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.ws = Path(self._tmp.name)
        patcher = mock.patch.object(workspace_tools, "WORKSPACE_DIR", self.ws)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _write(self, name: str, text: str) -> Path:
        p = self.ws / name
        p.write_text(text, encoding="utf-8")
        return p

    def test_dmp_falls_back_to_sibling_txt(self):
        self._write(
            "2026-01-22 Crash - 1.dmp",
            "MDMP binary garbage \x00\x01",
        )
        txt = self._write(
            "2026-01-22 Crash - 1.txt",
            "Exception code: 0xC0000005\r\nFaulting module: Wow.exe\r\n"
            "Stack: wow.exe+0x123",
        )

        def _fake_resolve(path: str):
            return self.ws / path

        with mock.patch.object(crash_tools, "resolve_file_fuzzy", _fake_resolve):
            result = asyncio.run(
                crash_tools.analyze_crash_log(path="2026-01-22 Crash - 1.dmp")
            )
        self.assertEqual(result["file"], txt.name)
        self.assertIn("0xC0000005", str(result["exception"]))
        self.assertIn("текстовый отчёт", result["note"])

    def test_dmp_without_txt_gives_actionable_error(self):
        self._write("orphan.dmp", "MDMP binary garbage")

        def _fake_resolve(path: str):
            return self.ws / path

        with mock.patch.object(crash_tools, "resolve_file_fuzzy", _fake_resolve):
            with self.assertRaises(Exception) as ctx:
                asyncio.run(crash_tools.analyze_crash_log(path="orphan.dmp"))
        self.assertIn("текстовый отчёт", str(ctx.exception))

    def test_extract_exception_and_hints(self):
        self._write(
            "crash.txt",
            "Exception code: 0xC0000005\r\nFaulting module: Wow.exe\r\n"
            "world/maps/northrend/northrend_29_21.adt referenced",
        )

        def _fake_resolve(path: str):
            return self.ws / path

        with mock.patch.object(crash_tools, "resolve_file_fuzzy", _fake_resolve):
            result = asyncio.run(crash_tools.analyze_crash_log(path="crash.txt"))
        self.assertIn("0xC0000005", str(result["exception"]))
        self.assertTrue(any("adt" in h.lower() for h in result["hints"]))


if __name__ == "__main__":
    unittest.main()
