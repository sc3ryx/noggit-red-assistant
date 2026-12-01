import json
import pathlib
import unittest
from unittest import mock

import chat_store
import main


class ApplyBackendRebuildTest(unittest.TestCase):
    def test_apply_backend_rebuilds_agent(self):
        with (
            mock.patch.object(main, "save_backend", lambda *_: None),
            mock.patch.object(main, "save_model", lambda *_: None),
        ):
            old_agent = main.agent
            main.apply_backend("groq")
            try:
                self.assertIsNot(main.agent, old_agent)
                self.assertEqual(main.MODEL, main._DEFAULT_MODELS["groq"])
            finally:
                main.apply_backend("ollama")
            self.assertIsNot(main.agent, old_agent)
            self.assertEqual(main.MODEL, main._DEFAULT_MODELS["ollama"])


class SaveChatRetryTest(unittest.TestCase):
    def test_save_chat_retries_on_transient_oserror(self):
        import tempfile
        import shutil

        tmp = pathlib.Path(tempfile.mkdtemp(prefix="noggit_chat_retry_"))
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        with mock.patch.object(chat_store, "CHATS_DIR", tmp):
            chat = chat_store.ensure_chat(None)
            chat_store.append_message(chat, "user", "привет")
            calls = {"n": 0}
            orig = pathlib.Path.replace

            def flaky(self, other):
                calls["n"] += 1
                if calls["n"] < 3:
                    raise PermissionError(13, "temporarily busy")
                return orig(self, other)

            with mock.patch.object(pathlib.Path, "replace", flaky):
                chat_store.save_chat(chat)
            self.assertEqual(calls["n"], 3)
            self.assertFalse(any(tmp.glob("*.json.tmp")))
            loaded = chat_store.load_chat(chat["id"])
            self.assertIsNotNone(loaded)
            self.assertEqual(loaded["id"], chat["id"])

    def test_save_chat_raises_after_persistent_failure(self):
        import tempfile
        import shutil

        tmp = pathlib.Path(tempfile.mkdtemp(prefix="noggit_chat_retry_"))
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        with mock.patch.object(chat_store, "CHATS_DIR", tmp):
            chat = chat_store.ensure_chat(None)
            with mock.patch.object(
                pathlib.Path, "replace", lambda self, other: (_ for _ in ()).throw(PermissionError(13, "locked"))
            ):
                with self.assertRaises(PermissionError):
                    chat_store.save_chat(chat)
            self.assertFalse(any(tmp.glob("*.json.tmp")))


class ListChatsMismatchTest(unittest.TestCase):
    def test_list_chats_skips_id_mismatch(self):
        import tempfile
        import shutil

        tmp = pathlib.Path(tempfile.mkdtemp(prefix="noggit_chat_list_"))
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        with mock.patch.object(chat_store, "CHATS_DIR", tmp):
            chat = chat_store.ensure_chat(None)
            chat_store.append_message(chat, "user", "тест")
            chat_store.save_chat(chat)

            mismatched = {
                "id": "zzzzzzzzzz",
                "title": "битый",
                "created": 0.0,
                "updated": 1.0,
                "messages": [],
            }
            (tmp / "aaaaaaaa.json").write_text(
                json.dumps(mismatched, ensure_ascii=False), encoding="utf-8"
            )

            ids = [c["id"] for c in chat_store.list_chats()]
            self.assertIn(chat["id"], ids)
            self.assertNotIn("zzzzzzzzzz", ids)
            self.assertNotIn("aaaaaaaa", ids)


if __name__ == "__main__":
    unittest.main()
