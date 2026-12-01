import asyncio
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import vision_tools
import workspace_tools


class DescribeScreenshotTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.ws = Path(self._tmp.name)
        (self.ws / "shot.png").write_bytes(b"\x89PNG fake")
        patcher = mock.patch.object(workspace_tools, "WORKSPACE_DIR", self.ws)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_generate_uses_keep_alive_zero(self):
        captured = {}

        def fake_urlopen(request, timeout=None):
            captured["payload"] = json.loads(request.data.decode("utf-8"))
            return io.BytesIO(json.dumps({"response": "Снежная гора"}).encode("utf-8"))

        with mock.patch.object(vision_tools.urllib.request, "urlopen", fake_urlopen):
            result = asyncio.run(
                vision_tools.describe_screenshot(image="shot.png", question="что тут?")
            )
        self.assertEqual(captured["payload"]["keep_alive"], 0)
        self.assertEqual(captured["payload"]["model"], "qwen2.5vl:7b")
        self.assertEqual(result["description"], "Снежная гора")

    def test_serializes_concurrent_vision_calls(self):
        order = []

        class _Slow:
            def __enter__(self):
                order.append("enter")
                return self

            def __exit__(self, *exc):
                return False

        def fake_urlopen(request, timeout=None):
            return io.BytesIO(json.dumps({"response": "ok"}).encode("utf-8"))

        with mock.patch.object(vision_tools.urllib.request, "urlopen", fake_urlopen):
            self.assertTrue(hasattr(vision_tools, "_VISION_LOCK"))
            async def _both():
                await asyncio.gather(
                    vision_tools.describe_screenshot(image="shot.png", question="a"),
                    vision_tools.describe_screenshot(image="shot.png", question="b"),
                )
            asyncio.run(_both())
        self.assertEqual(vision_tools._VISION_LOCK.locked(), False)


if __name__ == "__main__":
    unittest.main()
