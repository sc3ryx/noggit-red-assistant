import re
import unittest

import app
import chat_store


class ServiceNoteStrippingTest(unittest.TestCase):
    def test_history_block_strips_self_check_note(self):
        messages = [
            {"role": "user", "text": "подними рельеф на 15 ярдов в центре Ледяной Короны"},
            {
                "role": "assistant",
                "text": "Файлы карты Icecrown не найдены.\n\n⚠️ Самопроверка: во время работы было 2 неудачных вызовов инструментов (adt_detect_format, copy_map_files). Результат может быть неполным — сверь список изменённых файлов ниже и скажи, что осталось сделать.",
            },
        ]
        block = chat_store.history_block(messages)
        self.assertIn("Ледяной Короны", block)
        self.assertNotIn("Самопроверка", block)

    def test_history_block_strips_timeout_and_autocheck_notes(self):
        messages = [
            {"role": "assistant", "text": "Готово.\n\n⏱ Я сделал слишком много шагов.\n\n🔍 **Автопроверка изменённых карт:**\n- `a.adt` — всё в порядке ✅"},
        ]
        block = chat_store.history_block(messages)
        self.assertNotIn("⏱", block)
        self.assertNotIn("Автопроверка", block)
        self.assertIn("Готово.", block)


class SmalltalkRegexTest(unittest.TestCase):
    def test_capability_questions_match(self):
        for text in (
            "что ты умеешь?",
            "а что ты вообще умеешь?",
            "привет",
            "Привет! Кто ты?",
            "какие у тебя возможности?",
            "спасибо большое",
        ):
            self.assertTrue(app._SMALLTALK_RE.search(text), text)

    def test_task_requests_do_not_match(self):
        for text in (
            "подними рельеф на 15 ярдов в центре Ледяной Короны",
            "помоги исправить шов на тайле 17_24",
            "привет, подними рельеф у Ледяной Короны",
            "спасибо, а теперь опусти воду на 5 ярдов",
        ):
            self.assertFalse(app._SMALLTALK_RE.search(text), text)


if __name__ == "__main__":
    unittest.main()
