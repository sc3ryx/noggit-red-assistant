import unittest

import app


class XmlLeakTest(unittest.TestCase):
    def setUp(self):
        self._saved = dict(app._TOOL_OBJECTS)
        app._TOOL_OBJECTS["adt_water_report"] = type("T", (), {"name": "adt_water_report"})()

    def tearDown(self):
        app._TOOL_OBJECTS.clear()
        app._TOOL_OBJECTS.update(self._saved)

    def test_parse_xml_tool_call(self):
        text = (
            "Понимаю, что ты имеешь в виду воду на карте. Проверю один из тайлов.\n"
            "<function=adt_water_report>\n<parameter=path>\n"
            "unpacked/northrend/northrend/northrend_17_24.adt\n</parameter>\n</function>"
        )
        leak = app._parse_xml_tool_call(text)
        self.assertIsNotNone(leak)
        name, args = leak
        self.assertEqual(name, "adt_water_report")
        self.assertEqual(args["path"], "unpacked/northrend/northrend/northrend_17_24.adt")

    def test_parse_xml_tool_call_unknown_tool(self):
        self.assertIsNone(app._parse_xml_tool_call("<function=nope><parameter=x>1</parameter></function>"))

    def test_parse_xml_tool_call_no_args(self):
        app._TOOL_OBJECTS["list_workspace_files"] = type("T", (), {"name": "list_workspace_files"})()
        leak = app._parse_xml_tool_call("План: <function=list_workspace_files></function>")
        self.assertEqual(leak[0], "list_workspace_files")
        self.assertEqual(leak[1], {})

    def test_parse_json_tool_call_still_works(self):
        app._TOOL_OBJECTS["adt_info"] = type("T", (), {"name": "adt_info"})()
        leak = app._parse_leaked_tool_call('Пробую. {"name": "adt_info", "arguments": {"path": "a.adt"}}')
        self.assertEqual(leak, ("adt_info", {"path": "a.adt"}))

    def test_strip_leaked_markup(self):
        text = "Ответ готов.\n<function=adt_water_report>\n<parameter=path>x</parameter>\n</function>\n"
        cleaned = app._strip_leaked_markup(text)
        self.assertEqual(cleaned, "Ответ готов.")
        self.assertNotIn("<function=", cleaned)

    def test_intent_reply_detection(self):
        self.assertIsNotNone(app._INTENT_REPLY_RE.search("Проверю один из тайлов с водой"))
        self.assertIsNotNone(app._INTENT_REPLY_RE.search("Сейчас посмотрю файл"))
        self.assertIsNone(app._INTENT_REPLY_RE.search("Готово: исправил 3 файла, вода включена"))
        self.assertIsNotNone(app._ACTION_REQUEST_RE.search("исправь воду на карте"))


class WorkspaceListingTest(unittest.TestCase):
    def test_short_listing_is_full(self):
        files = ["a.adt", "b.adt"]
        self.assertEqual(app._workspace_listing(files), "a.adt, b.adt")

    def test_long_listing_is_capped_with_hint(self):
        files = [f"unpacked/map/tile_{i:04d}.adt" for i in range(1000)]
        out = app._workspace_listing(files)
        self.assertEqual(out.count("unpacked/map/"), 120)
        self.assertIn("(+880 more files", out)
        self.assertIn('folder="<subfolder>"', out)


if __name__ == "__main__":
    unittest.main()


class WorkspaceClearTest(unittest.TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path
        from unittest import mock

        self._tmp = Path(tempfile.mkdtemp(prefix="noggit_clear_tests_"))
        self._patch = mock.patch.object(app, "WORKSPACE_DIR", self._tmp)
        self._patch.start()
        self.addCleanup(self._patch.stop)
        self.addCleanup(lambda: __import__("shutil").rmtree(self._tmp, ignore_errors=True))

    def _call(self):
        import asyncio

        request = type("R", (), {})()

        async def json():
            return {}

        request.json = json
        return asyncio.run(app.workspace_clear(request))

    def test_clear_removes_all_content_and_keeps_dir(self):
        (self._tmp / "northrend.rar").write_bytes(b"rar")
        sub = self._tmp / "unpacked" / "map"
        sub.mkdir(parents=True)
        (sub / "tile.adt").write_bytes(b"adt")
        response = self._call()
        import json as json_mod

        data = json_mod.loads(response.body)
        self.assertEqual(data["deleted"], 2)
        self.assertTrue(self._tmp.exists())
        self.assertEqual(list(self._tmp.iterdir()), [])

    def test_clear_empty_workspace(self):
        import json as json_mod

        data = json_mod.loads(self._call().body)
        self.assertEqual(data["deleted"], 0)


class SniffImageExtTest(unittest.TestCase):
    def test_png_jpeg_gif_webp_bmp_and_unknown(self):
        self.assertEqual(app._sniff_image_ext(b"\x89PNG\r\n\x1a\n" + b"0" * 8), ".png")
        self.assertEqual(app._sniff_image_ext(b"\xff\xd8\xff\xe0" + b"0" * 8), ".jpg")
        self.assertEqual(app._sniff_image_ext(b"GIF89a" + b"0" * 8), ".gif")
        self.assertEqual(app._sniff_image_ext(b"RIFF" + b"0" * 4 + b"WEBP"), ".webp")
        self.assertEqual(app._sniff_image_ext(b"BM" + b"0" * 10), ".bmp")
        self.assertEqual(app._sniff_image_ext(b"PK\x03\x04" + b"0" * 8), "")
