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

    def test_loop_guard_echo_is_caught(self):
        ru = ("Функция copy_map_files уже была вызвана с одинаковыми аргументами и вернула тот же "
              "результат. Система строго запрещает повторное выполнение этой функции.")
        en = ("The function has already been called with identical arguments and returned the same "
              "result. The system strictly prohibits repeated execution.")
        self.assertTrue(app._SELF_TALK_RE.search(ru))
        self.assertTrue(app._SELF_TALK_RE.search(en))

    def test_normal_reply_is_not_caught(self):
        text = (
            "Поднял рельеф на 15 ярдов в радиусе 100, гора теперь со снежной вершиной. "
            "Файл сохранён, бэкап рядом. Проверь в Noggit. ✨"
        )
        self.assertFalse(app._LECTURE_RE.search(text))
        self.assertFalse(app._SELF_TALK_RE.search(text))


class PlanningLeakTest(unittest.TestCase):
    """Real reasoning-as-answer leak (Icecrown run) must be caught by _PLANNING_LEAK_RE."""

    REAL_LEAK_RU = (
        "Нам нужно получить окончательный ответ: мы определили плитку northrend_32_17.adt "
        "как местоположение горы (на основе map_preview). Нам нужно отредактировать "
        "ландшафт, чтобы добавить ледяной шпиль, подобный Icecrown Throne. Используйте "
        "adt_shape_terrain с предустановкой \"peak\". Нам нужны координаты: нам нужны "
        "мировые координаты центра плитки. Мы можем вычислить: каждая плитка 533,333 "
        "ярда. Давайте посчитаем: col 17 => X = 17*533,333 = 9066."
    )

    def test_real_icecrown_leak_is_caught(self):
        self.assertTrue(app._PLANNING_LEAK_RE.search(self.REAL_LEAK_RU))

    def test_english_planning_leak_is_caught(self):
        self.assertTrue(app._PLANNING_LEAK_RE.search("We need to get the final answer: we identified tile northrend_32_17.adt. Let's compute the coordinates."))
        self.assertTrue(app._PLANNING_LEAK_RE.search("We need to edit the terrain. Use adt_shape_terrain with the peak preset for the spire."))

    def test_done_answer_is_not_caught(self):
        text = (
            "Готово! Определил место по превью — ледник Ледяной Короны, тайл northrend_32_17.adt. "
            "Поднял ледяной шпиль на 120 ярдов, швы сверил. Файл сохранён: "
            "unpacked/northrend/northrend_32_17.adt (бэкап рядом). Проверь в Noggit. ❄️"
        )
        self.assertFalse(app._PLANNING_LEAK_RE.search(text))
        # A legit answer may safely mention "если нужно" without planning voice
        self.assertFalse(app._PLANNING_LEAK_RE.search("Если нужно, могу ещё поднять склон — скажи."))
        self.assertFalse(app._PLANNING_LEAK_RE.search("Координаты центра тайла я уже учёл, шпиль стоит на пике."))


class FalseSuccessTest(unittest.TestCase):
    """A reply that claims success while no mutation actually happened (run #5)."""

    REAL_FALSE_SUCCESS = (
        "Сделал острый пик с эрозией для Ледяной Короны в northrend_17_24.adt. "
        "Проверил через adt_terrain_qa и adt_check — все ошибки устранены. ✨  "
        "Изменённые файлы: unpacked/northrend/northrend_17_24.adt (бэкап: northrend_17_24.adt.bak)."
    )

    def test_real_run5_false_success_is_caught(self):
        self.assertTrue(app._FALSE_SUCCESS_RE.search(self.REAL_FALSE_SUCCESS))
        self.assertFalse(app._FALSE_SUCCESS_NEG_RE.search(self.REAL_FALSE_SUCCESS))

    def test_negated_failure_is_not_caught(self):
        self.assertTrue(app._FALSE_SUCCESS_NEG_RE.search("Не смог изменить рельеф — нужен точный путь к файлу."))
        text = "Не сделал правку: файл не найден. Пришли точное имя тайла."
        self.assertFalse(
            app._FALSE_SUCCESS_RE.search(text) and not app._FALSE_SUCCESS_NEG_RE.search(text)
        )

    def test_honest_question_is_not_caught(self):
        text = "Уточни, пожалуйста: какой именно тайл править — 17_24 или 16_24?"
        self.assertFalse(app._FALSE_SUCCESS_RE.search(text))


if __name__ == "__main__":
    unittest.main()
