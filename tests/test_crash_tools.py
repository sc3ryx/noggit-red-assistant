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

    def test_parse_minidump_synthetic(self):
        import struct

        # Build a minimal MDMP: header (dir at 32), one ExceptionStream (type 6)
        # with code 0xC0000005 at address 0x1000, one module covering that address.
        name = "C:\\Games\\AvianaRP\\_retail_\\Wow.exe"
        name_bytes = name.encode("utf-16-le")
        dir_rva = 32
        exc_rva = dir_rva + 2 * 12
        mod_rva = exc_rva + 200
        name_rva = mod_rva + 4 + 108
        buf = bytearray(name_rva + 4 + len(name_bytes))
        buf[0:4] = b"MDMP"
        buf[8:16] = struct.pack("<II", 2, dir_rva)  # 2 streams, dir at 32
        # directory: exception stream, module list stream
        buf[dir_rva:dir_rva+12] = struct.pack("<III", 6, 200, exc_rva)
        buf[dir_rva+12:dir_rva+24] = struct.pack("<III", 4, 4 + 108, mod_rva)
        # exception stream: ThreadId(4) align(4) ExceptionCode(4) flags(4) rec(8)
        # address(8) nparams(4) align(4) info[15]*8, then thread context loc(8)
        exc = bytearray(200)
        struct.pack_into("<I", exc, 8, 0xC0000005)
        struct.pack_into("<Q", exc, 24, 0x1000)
        struct.pack_into("<I", exc, 32, 1)
        struct.pack_into("<Q", exc, 40, 8)  # execute violation
        buf[exc_rva:exc_rva+200] = exc
        # module list: count=1, one MINIDUMP_MODULE covering 0x0..0x100000
        mod = bytearray(108)
        struct.pack_into("<QI", mod, 0, 0x0, 0x100000)
        struct.pack_into("<I", mod, 16, name_rva)
        buf[mod_rva:mod_rva+4] = struct.pack("<I", 1)
        buf[mod_rva+4:mod_rva+112] = mod
        buf[name_rva:name_rva+4] = struct.pack("<I", len(name_bytes))
        buf[name_rva+4:name_rva+4+len(name_bytes)] = name_bytes

        dmp = self.ws / "synthetic.dmp"
        dmp.write_bytes(bytes(buf))
        info = crash_tools.parse_minidump(dmp)
        self.assertIn("ACCESS_VIOLATION", str(info.get("exception")))
        self.assertEqual(info.get("faulting_module"), name)
        self.assertEqual(info.get("modules"), [name])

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


class CrashFallbackReplyTest(unittest.TestCase):
    """_crash_fallback_reply: rich verdict from the classification fields."""

    def test_full_verdict_reply(self):
        import json

        from app import _crash_fallback_reply

        result = json.dumps(
            {
                "file": "2026-10-15 18.44.21 Error - 15444.txt",
                "exception": "ERROR #134 Duplicate unique key 730022 in table Mount",
                "crash_class": "db_cache_duplicate",
                "verdict": "битый DB-кэш клиента, карты ни при чём",
                "fail_address": "",
                "modules": ["DBCache"],
                "addons_loaded": ["AIO_Client", "AvianaInteraction"],
                "versions": ["3.3.5a 12340"],
                "steps": ["Останови игру", "Удали папку Cache", "Запусти снова"],
            },
            ensure_ascii=False,
        )
        reply = _crash_fallback_reply(result)
        self.assertIn("Разобрал крашлог", reply)
        self.assertIn("ERROR #134", reply)
        self.assertIn("db_cache_duplicate", reply)
        self.assertIn("карты ни при чём", reply)
        self.assertIn("AIO_Client", reply)
        self.assertIn("Удали папку Cache", reply)
        self.assertIn("ни при чём — править их не нужно", reply)

    def test_legacy_hints_reply(self):
        import json

        from app import _crash_fallback_reply

        result = json.dumps({"file": "x.txt", "exception": "boom", "hints": ["hint1", "hint2"]})
        reply = _crash_fallback_reply(result)
        self.assertIn("boom", reply)
        self.assertIn("hint1", reply)

    def test_empty_and_garbage(self):
        from app import _crash_fallback_reply

        self.assertEqual(_crash_fallback_reply(None), "")
        self.assertEqual(_crash_fallback_reply(""), "")
        self.assertEqual(_crash_fallback_reply("not json"), "")


class CrashReplyConflictsTest(unittest.TestCase):
    """_crash_reply_conflicts: model reply contradicting the crash verdict."""

    RESULT = (
        '{"crash_class": "dep_execute", "fail_address": "0x21767fb0032", '
        '"verdict": "DEP-краш: инструкция исполнила страницу ДАННЫХ. Файлы карты '
        '(.adt) тут ни при чём - чинить карту бессмысленно."}'
    )

    def test_other_address_conflicts(self):
        from app import _crash_reply_conflicts

        reply = "Адрес ошибки: 0x00007FF7C0F2F4A0 в dwmapi.pdb. Карта повреждена."
        self.assertTrue(_crash_reply_conflicts(self.RESULT, reply))

    def test_matching_address_ok(self):
        from app import _crash_reply_conflicts

        reply = "Краш по адресу 0x21767fb0032 — исполнение данных (DEP), карты ни при чём."
        self.assertFalse(_crash_reply_conflicts(self.RESULT, reply))

    def test_map_blame_conflicts(self):
        from app import _crash_reply_conflicts

        result = (
            '{"crash_class": "dep_execute", "fail_address": "0x21767fb0032", '
            '"verdict": "Файлы карты (.adt) тут ни при чём."}'
        )
        reply = "Причина: повреждённый ADT-файл, тайл в Ледяной Короне где вы недавно правили рельеф."
        self.assertTrue(_crash_reply_conflicts(result, reply))

    def test_verdict_following_reply_ok(self):
        from app import _crash_reply_conflicts

        result = (
            '{"crash_class": "db_cache_duplicate", "fail_address": "", '
            '"verdict": "битый DB-кэш, файлы данных не повреждены"}'
        )
        reply = "Виноват кэш клиента: удали папку Cache и запусти игру снова."
        self.assertFalse(_crash_reply_conflicts(result, reply))

    def test_no_result_or_garbage(self):
        from app import _crash_reply_conflicts

        self.assertFalse(_crash_reply_conflicts(None, "что угодно"))
        self.assertFalse(_crash_reply_conflicts("not json", "что угодно"))
        self.assertFalse(_crash_reply_conflicts('{"foo": 1}', "адрес 0x123456"))


class CrashReplyModuleBlameTest(unittest.TestCase):
    """Reply blaming a .pdb/.dll/.exe module while omitting the real fail
    address counts as a conflict too (the .dmp run invented dwmapi.pdb)."""

    RESULT = (
        '{"crash_class": "dep_execute", "fail_address": "0x21767fb0032", '
        '"verdict": "DEP-краш: Файлы карты тут ни при чём."}'
    )

    def test_module_blame_without_address_conflicts(self):
        from app import _crash_reply_conflicts

        reply = "Ошибка возникла в dwmapi.pdb — системный компонент Windows."
        self.assertTrue(_crash_reply_conflicts(self.RESULT, reply))

    def test_module_with_matching_address_ok(self):
        from app import _crash_reply_conflicts

        reply = "Краш по адресу 0x21767fb0032, модуль dwmapi.dll при этом ни при чём."
        self.assertFalse(_crash_reply_conflicts(self.RESULT, reply))


class CrashReplyClassTokensTest(unittest.TestCase):
    """A reply that never conveys the crash class conflicts with the verdict."""

    def test_stack_overflow_unnamed_conflicts(self):
        from app import _crash_reply_conflicts

        result = (
            '{"crash_class": "stack_overflow", "fail_address": "", '
            '"verdict": "Бесконечная рекурсия: один и тот же кадр в стеке. Это код/Lua, а не карта."}'
        )
        reply = "Краш вызван конфликтом с аддоном AvianaInteractio версии 9.2.7. Отключите его."
        self.assertTrue(_crash_reply_conflicts(result, reply))

    def test_stack_overflow_recursion_named_ok(self):
        from app import _crash_reply_conflicts

        result = (
            '{"crash_class": "stack_overflow", "fail_address": "", '
            '"verdict": "Бесконечная рекурсия: один и тот же кадр в стеке. Это код/Lua, а не карта."}'
        )
        reply = "Это бесконечная рекурсия — стек переполнен. Отключай аддоны по одному, начиная с Aviana."
        self.assertFalse(_crash_reply_conflicts(result, reply))

    def test_dep_class_named_ok(self):
        from app import _crash_reply_conflicts

        result = (
            '{"crash_class": "dep_execute", "fail_address": "", '
            '"verdict": "DEP-краш: исполнение страницы данных. Карта ни при чём."}'
        )
        reply = "Ошибка типа dep_execute: клиент исполнил страницу данных. Проверьте целостность клиента."
        self.assertFalse(_crash_reply_conflicts(result, reply))


class RunTaskKindTest(unittest.TestCase):
    """_run_task_kind_for: map vs crash/other classification for the TASK GATE."""

    def test_water_flag_fix_is_map(self):
        from app import _run_task_kind_for

        msg = ("Проверь воду в testmap_32_32.adt: дай отчёт. Если найдёшь ошибки "
               "в флагах — исправь их прямо в файле. Мне нужен изменённый файл.")
        self.assertEqual(_run_task_kind_for(msg), "map")

    def test_seam_errors_are_map(self):
        from app import _run_task_kind_for

        msg = "Найди швы между тайлами и устрани ошибки высот, потом перепроверь."
        self.assertEqual(_run_task_kind_for(msg), "map")

    def test_crash_word_is_other(self):
        from app import _run_task_kind_for

        for msg in (
            "Приложил свежий лог краша WoW. Разберись, что вызывает краш.",
            "Игра вылетает с вот таким отчётом. Найди причину.",
            "Вот бинарный дамп краша игры (.dmp). Разбери его.",
            "WoW падает с этим логом, стек забит одним и тем же адресом.",
        ):
            self.assertEqual(_run_task_kind_for(msg), "other", msg)

    def test_plain_question_is_other(self):
        from app import _run_task_kind_for

        self.assertEqual(_run_task_kind_for("Привет, что ты умеешь?"), "other")


class MapChangedTest(unittest.TestCase):
    """_map_changed: previews and the change log are not map edits."""

    def test_preview_and_state_ignored(self):
        from app import _map_changed

        self.assertEqual(_map_changed(["testmap_preview.png", ".map_state.json"]), [])

    def test_map_artifacts_kept(self):
        from app import _map_changed

        names = ["unpacked/northrend/northrend_16_12.adt", "backup.wdl", "export.rar", "note.txt"]
        self.assertEqual(
            _map_changed(names),
            ["unpacked/northrend/northrend_16_12.adt", "backup.wdl", "export.rar"],
        )

    def test_self_check_note_requires_map_change(self):
        from app import _self_check_note

        note = _self_check_note([], 0, [], True)
        self.assertIn("не изменились", note)
        self.assertEqual(_self_check_note(["x.png"], 0, [], True), "")


class WaterTruthReplyTest(unittest.TestCase):
    """_water_truth_reply: claims of fixing water while the tool said
    "nothing to fix" get a deterministic honest reply."""

    REPORT = '{"file": "testmap_32_32.adt", "mh2o_present": false, "water_chunks": 0, "data_without_flag": 0}'
    FIX = "nothing to fix: no flag/data mismatches found (run adt_water_report for details)"

    def test_false_fix_replaced(self):
        from app import _water_truth_reply

        reply = "Исправил флаги воды: 3 чанка получили River-флаги, вода видна в клиенте."
        out = _water_truth_reply(self.FIX, self.REPORT, reply)
        self.assertIsNotNone(out)
        self.assertIn("воды нет", out)
        self.assertIn("водных чанков: 0", out)
        self.assertIn("не менял", out)

    def test_honest_no_water_answer_kept(self):
        from app import _water_truth_reply

        reply = "В этом тайле воды нет вовсе — исправлять нечего, файлы не менял."
        self.assertIsNone(_water_truth_reply(self.FIX, self.REPORT, reply))

    def test_fix_worked_kept(self):
        from app import _water_truth_reply

        reply = "Исправил флаги воды в 3 чанках, отчёт после правки чистый."
        self.assertIsNone(_water_truth_reply(None, self.REPORT, reply))


class TeleportNoteTest(unittest.IsolatedAsyncioTestCase):
    """_teleport_note: a map-edit answer without a coordinate block gets a
    deterministic teleport block computed by the teleport_coords tool; an
    answer that already carries X/Y coordinates is left alone."""

    async def test_appends_verified_block(self):
        from app import _teleport_note

        out = await _teleport_note(["testmap_32_32.adt"], "Поднял холм до 220 ярдов, швы проверил.")
        self.assertIn("Координаты телепорта", out)
        self.assertIn("testmap", out)
        self.assertIn("32_32", out)

    async def test_existing_coords_skipped(self):
        from app import _teleport_note

        reply = "Готово.\nX: -266.7, Y: -266.7, Z: 220.0"
        out = await _teleport_note(["testmap_32_32.adt"], reply)
        self.assertEqual(out, "")

    async def test_non_adt_changes_skipped(self):
        from app import _teleport_note

        out = await _teleport_note(["preview.png", "notes.txt"], "Сделал превью.")
        self.assertEqual(out, "")
