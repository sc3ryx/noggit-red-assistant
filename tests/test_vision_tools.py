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
        vision_tools._DESCRIBE_CACHE.clear()
        patcher = mock.patch.object(workspace_tools, "WORKSPACE_DIR", self.ws)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_generate_keeps_vision_model_loaded(self):
        captured = {}

        def fake_urlopen(request, timeout=None):
            captured["payload"] = json.loads(request.data.decode("utf-8"))
            return io.BytesIO(json.dumps({"response": "Снежная гора"}).encode("utf-8"))

        with mock.patch.object(vision_tools.urllib.request, "urlopen", fake_urlopen):
            result = asyncio.run(
                vision_tools.describe_screenshot(image="shot.png", question="что тут?")
            )
        self.assertEqual(captured["payload"]["keep_alive"], "30m")
        self.assertEqual(captured["payload"]["model"], "qwen2.5vl:7b")
        self.assertEqual(result["description"], "Снежная гора")

    def test_content_omitted_arg_falls_back_to_newest_image(self):
        (self.ws / "paste_abc123.png").write_bytes(b"\x89PNG fake")
        (self.ws / "paste_abc123.png").touch()

        def fake_urlopen(request, timeout=None):
            captured["payload"] = json.loads(request.data.decode("utf-8"))
            return io.BytesIO(json.dumps({"response": "Нордскол"}).encode("utf-8"))

        captured = {}
        with mock.patch.object(vision_tools.urllib.request, "urlopen", fake_urlopen):
            result = asyncio.run(
                vision_tools.describe_screenshot(
                    image="paste_7ec4[CONTENT OMITTED FOR SIZE: 58 MORE CHARACTERS]t?",
                    question="What is the location [CONTENT OMITTED FOR SIZE: 3 MORE CHARACTERS]?",
                )
            )
        self.assertEqual(
            captured["payload"]["prompt"],
            vision_tools._VISION_CANONICAL_PROMPT + "\nВопрос агента (как подсказка, что искать): What is the location ?",
        )
        self.assertEqual(result["image"], "paste_abc123.png")
        self.assertIn("повреждено сжатием", result["note"])

    def test_missing_file_falls_back_to_newest_image(self):
        (self.ws / "paste_latest.png").write_bytes(b"\x89PNG fake")

        def fake_urlopen(request, timeout=None):
            return io.BytesIO(json.dumps({"response": "ок"}).encode("utf-8"))

        with mock.patch.object(vision_tools.urllib.request, "urlopen", fake_urlopen):
            result = asyncio.run(
                vision_tools.describe_screenshot(
                    image="paste_missing_630998754380093.png", question="что тут?"
                )
            )
        self.assertEqual(result["image"], "paste_latest.png")

    def test_repeated_call_returns_cached_description(self):
        calls = {"n": 0}

        def fake_urlopen(request, timeout=None):
            calls["n"] += 1
            return io.BytesIO(json.dumps({"response": "Снежная гора"}).encode("utf-8"))

        with mock.patch.object(vision_tools.urllib.request, "urlopen", fake_urlopen):
            first = asyncio.run(
                vision_tools.describe_screenshot(image="shot.png", question="что тут?")
            )
            # Rephrased question must NOT trigger a new vision run.
            second = asyncio.run(
                vision_tools.describe_screenshot(image="shot.png", question="how tall?")
            )
        self.assertEqual(calls["n"], 1)
        self.assertEqual(second["description"], first["description"])
        self.assertIn("заблокирован", second["note"])

    def test_no_images_anywhere_raises_hint(self):
        (self.ws / "shot.png").unlink()
        with self.assertRaises(Exception) as ctx:
            asyncio.run(
                vision_tools.describe_screenshot(image="shot.png", question="что тут?")
            )
        self.assertIn("прикрепить скриншот", str(ctx.exception))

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
