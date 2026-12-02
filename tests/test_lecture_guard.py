# -*- coding: utf-8 -*-
import unittest

import app


class LectureGuardTest(unittest.TestCase):
    """Real drift replies the user received must be caught by _LECTURE_RE."""

    def test_thrashing_meta_report_is_caught(self):
        text = (
            "Ни одна из предоставленных функций не может быть использована для прямого "
            "решения проблемы \"агентов, находящихся в состоянии thrashing\". "
            "Финальный ответ пользователю: я выявил, что агент в состоянии thrashing."
        )
        self.assertTrue(app._LECTURE_RE.search(text))

    def test_function_inventory_is_caught(self):
        self.assertTrue(app._LECTURE_RE.search("они не предоставляют механизмов для остановки или оценки поведения агентов"))
        self.assertTrue(app._LECTURE_RE.search("ни одна из доступных функций"))
        self.assertTrue(app._LECTURE_RE.search("не могу сгенерировать никаких вызовов функций на основе предоставленного списка"))

    def test_normal_reply_is_not_caught(self):
        text = (
            "Поднял рельеф на 15 ярдов в радиусе 100, гора теперь со снежной вершиной. "
            "Файл сохранён, бэкап рядом. Проверь в Noggit. ✨"
        )
        self.assertFalse(app._LECTURE_RE.search(text))
        self.assertFalse(app._SELF_TALK_RE.search(text))


if __name__ == "__main__":
    unittest.main()
