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


class ChatSteerTest(unittest.TestCase):
    def _request(self, payload):
        import json as json_mod

        request = type("R", (), {})()

        async def json():
            return payload

        request.json = json
        return request, json_mod

    def _call(self, payload):
        import asyncio

        request, _ = self._request(payload)
        return asyncio.run(app.chat_steer(request))

    def test_steer_rejects_when_agent_not_running(self):
        from unittest import mock

        with mock.patch.object(app, "_agent_sessions", {}), mock.patch.object(app, "_ACTIVE_RUNS", set()):
            response = self._call({"chat_id": "c1", "message": "hello"})
        self.assertEqual(response.status_code, 409)

    def test_steer_injects_into_running_session(self):
        import json as json_mod
        from unittest import mock

        calls = []

        class FakeTurn:
            started = False

        class FakeSession:
            async def send_message(self, content):
                calls.append(content)
                return FakeTurn()

        saved = {}

        def fake_append(chat, role, text, atts):
            saved["role"] = role
            saved["text"] = text

        with mock.patch.object(app, "_agent_sessions", {"c1": FakeSession()}), \
                mock.patch.object(app, "_ACTIVE_RUNS", {"c1"}), \
                mock.patch.object(app.chat_store, "load_chat", lambda cid: {"id": cid}), \
                mock.patch.object(app.chat_store, "append_and_save", fake_append), \
                mock.patch.object(app, "_diag", lambda *a, **k: None):
            response = self._call({"chat_id": "c1", "message": "поднять рельеф"})
        self.assertEqual(json_mod.loads(response.body), {"ok": True})
        self.assertEqual(calls, ["поднять рельеф"])
        self.assertEqual(saved["role"], "user")

    def test_steer_cancels_when_session_started_new_turn(self):
        from unittest import mock

        class FakeTurn:
            started = True

        cancelled = []

        class FakeSession:
            async def send_message(self, content):
                return FakeTurn()

            async def cancel(self):
                cancelled.append(True)

        with mock.patch.object(app, "_agent_sessions", {"c1": FakeSession()}), \
                mock.patch.object(app, "_ACTIVE_RUNS", {"c1"}), \
                mock.patch.object(app, "_diag", lambda *a, **k: None):
            response = self._call({"chat_id": "c1", "message": "hi"})
        self.assertEqual(response.status_code, 409)
        self.assertEqual(cancelled, [True])
        self.assertEqual(app._agent_sessions, {})


class KbEndpointsTest(unittest.TestCase):
    def _call(self, handler, query=""):
        import asyncio

        request = type("R", (), {})()
        request.query_params = {"q": query, "name": query}
        return asyncio.run(handler(request))

    def test_kb_search_empty_query(self):
        response = self._call(app.kb_search, "")
        self.assertEqual(response.status_code, 200)

    def test_kb_search_finds_water(self):

        response = self._call(app.kb_search, "вода в клиенте 9.2.7")
        self.assertEqual(response.status_code, 200)

    def test_kb_doc_unknown_returns_404(self):
        response = self._call(app.kb_doc, "no_such_doc_xyz")
        self.assertEqual(response.status_code, 404)


class SelfCheckNoteTest(unittest.TestCase):
    def test_tool_errors_produce_warning(self):
        note = app._self_check_note(["a.adt"], 2, ["list_workspace_files", "show_paths"], True)
        # Human tone: no "Самопроверка" jargon, no tool-name lecture.
        self.assertNotIn("Самопроверка", note)
        self.assertIn("2 попыток", note)
        self.assertNotIn("list_workspace_files", note)

    def test_action_without_changes_warns(self):
        note = app._self_check_note([], 0, [], True)
        self.assertIn("не изменились", note)
        self.assertNotIn("locate_map_files", note)

    def test_successful_edit_is_silent(self):
        self.assertEqual(app._self_check_note(["a.adt"], 0, [], True), "")

    def test_non_action_without_changes_is_silent(self):
        self.assertEqual(app._self_check_note([], 0, [], False), "")


class ToolTimingTest(unittest.TestCase):
    def test_finish_matches_pending_by_name(self):
        pending = [("show_paths", 100.0), ("adt_check", 102.0)]
        spent = app._tool_timing_finish(pending, {}, "adt_check", 104.5)
        self.assertAlmostEqual(spent, 2.5)
        self.assertEqual(pending, [("show_paths", 100.0)])

    def test_finish_accumulates_per_name(self):
        pending: list = []
        app._tool_timing_start(pending, "adt_check", 10.0)
        app._tool_timing_start(pending, "adt_check", 20.0)
        by_name: dict = {}
        self.assertAlmostEqual(app._tool_timing_finish(pending, by_name, "adt_check", 13.0), 3.0)
        self.assertAlmostEqual(app._tool_timing_finish(pending, by_name, "adt_check", 21.5), 1.5)
        self.assertAlmostEqual(by_name["adt_check"], 4.5)
        self.assertEqual(pending, [])

    def test_finish_without_start_returns_none(self):
        self.assertIsNone(app._tool_timing_finish([], {}, "show_paths", 5.0))

    def test_finish_falls_back_to_first_pending(self):
        pending = [("mystery", 1.0)]
        spent = app._tool_timing_finish(pending, {}, "adt_check", 2.0)
        self.assertAlmostEqual(spent, 1.0)
        self.assertEqual(pending, [])


class ChatExportTest(unittest.TestCase):
    _CHAT = {
        "id": "abcdef123456",
        "title": "\u0422\u0435\u0441\u0442\u043e\u0432\u044b\u0439 \u0447\u0430\u0442",
        "created": 1700000000.0,
        "updated": 1700000000.0,
        "messages": [
            {"role": "user", "text": "\u043f\u043e\u0434\u043d\u0438\u043c\u0438 \u0440\u0435\u043b\u044c\u0435\u0444",
             "attachments": ["map.adt"], "ts": 1700000001.0},
            {"role": "assistant", "text": "\u0413\u043e\u0442\u043e\u0432\u043e.", "attachments": [], "ts": 1700000002.0},
        ],
    }

    def test_export_markdown(self):
        from unittest import mock

        from starlette.testclient import TestClient

        chat = dict(self._CHAT, messages=list(self._CHAT["messages"]))
        with mock.patch.object(app.chat_store, "load_chat", lambda cid: chat if cid == "abcdef123456" else None):
            r = TestClient(app.app, base_url="http://127.0.0.1:8000").get("/api/chats/abcdef123456/export")
        self.assertEqual(r.status_code, 200)
        self.assertIn("text/markdown", r.headers["content-type"])
        self.assertIn("attachment", r.headers["content-disposition"])
        self.assertIn("# \u0422\u0435\u0441\u0442\u043e\u0432\u044b\u0439 \u0447\u0430\u0442", r.text)
        self.assertIn("\u043f\u043e\u0434\u043d\u0438\u043c\u0438 \u0440\u0435\u043b\u044c\u0435\u0444", r.text)
        self.assertIn("map.adt", r.text)

    def test_export_404_for_unknown_chat(self):
        from unittest import mock

        from starlette.testclient import TestClient

        with mock.patch.object(app.chat_store, "load_chat", lambda cid: None):
            r = TestClient(app.app, base_url="http://127.0.0.1:8000").get("/api/chats/zzzzzz999999/export")
        self.assertEqual(r.status_code, 404)

    def test_export_strips_html_markup(self):
        from unittest import mock

        from starlette.testclient import TestClient

        chat = {
            "id": "abcdef123456",
            "title": "t",
            "created": 0.0,
            "updated": 0.0,
            "messages": [
                {"role": "assistant", "text": '<div class="welcome"><b>Hi</b> there</div>',
                 "attachments": [], "ts": 0.0},
            ],
        }
        with mock.patch.object(app.chat_store, "load_chat", lambda cid: chat):
            r = TestClient(app.app, base_url="http://127.0.0.1:8000").get("/api/chats/abcdef123456/export")
        self.assertNotIn("<div", r.text)
        self.assertIn("Hi there", r.text)


class FeedbackEndpointTest(unittest.TestCase):
    def test_feedback_writes_jsonl(self):
        import json as json_mod
        import tempfile
        from pathlib import Path
        from unittest import mock

        from starlette.testclient import TestClient

        with tempfile.TemporaryDirectory() as tmp:
            fb = Path(tmp) / "feedback.jsonl"
            with mock.patch.object(app, "FEEDBACK_PATH", fb):
                r = TestClient(app.app, base_url="http://127.0.0.1:8000").post(
                    "/api/feedback",
                    json={"chat_id": "abcdef123456", "rating": "up", "message": "ok"},
                )
            self.assertEqual(r.status_code, 200, r.text)
            self.assertTrue(r.json()["ok"])
            record = json_mod.loads(fb.read_text(encoding="utf-8").strip())
            self.assertEqual(record["rating"], "up")
            self.assertEqual(record["message"], "ok")
            self.assertEqual(record["chat_id"], "abcdef123456")

    def test_feedback_rejects_bad_rating(self):
        import tempfile
        from pathlib import Path
        from unittest import mock

        from starlette.testclient import TestClient

        with tempfile.TemporaryDirectory() as tmp:
            fb = Path(tmp) / "feedback.jsonl"
            with mock.patch.object(app, "FEEDBACK_PATH", fb):
                r = TestClient(app.app, base_url="http://127.0.0.1:8000").post("/api/feedback", json={"rating": "meh"})
            self.assertEqual(r.status_code, 400)
            self.assertFalse(fb.exists())
