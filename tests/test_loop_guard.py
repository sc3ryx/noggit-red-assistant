import asyncio
import unittest

from mistralai import agents

import main


class _ToolDef:
    def __init__(self, name):
        self.name = name


class _FakeTool:
    def __init__(self, name):
        self.tool_definition = _ToolDef(name)
        self.calls = 0
        self.handler = self._run

    def _run(self, **kwargs):
        self.calls += 1
        return "ok"


class _ArgsWithExtra:
    def __init__(self, extra):
        self.model_extra = extra


class LoopGuardTest(unittest.TestCase):
    def setUp(self):
        main.reset_tool_loop_guard()

    def tearDown(self):
        main.reset_tool_loop_guard()

    def _call(self, tool, **kwargs):
        guarded = tool.__dict__["handler"]
        guarded(**kwargs)

    def test_blocks_third_identical_call(self):
        tool = _FakeTool("list_workspace_files")
        main._guard_tool(tool)
        self._call(tool, args={"path": "x"})
        self._call(tool, args={"path": "x"})
        with self.assertRaises(agents.ToolError):
            self._call(tool, args={"path": "x"})

    def test_unknown_args_error_shows_example_then_terminal(self):
        tool = _FakeTool("list_workspace_files")
        main._guard_tool(tool)
        with self.assertRaises(agents.ToolError) as ctx:
            self._call(tool, args=_ArgsWithExtra({"bogus": 1}))
        self.assertIn("UNKNOWN ARGUMENTS", str(ctx.exception))
        self.assertIn("list_workspace_files(", str(ctx.exception))
        with self.assertRaises(agents.ToolError) as ctx2:
            self._call(tool, args=_ArgsWithExtra({"bogus": 1}))
        self.assertIn("TERMINAL", str(ctx2.exception))
        self.assertNotIn("UNKNOWN ARGUMENTS", str(ctx2.exception))

    def test_unknown_args_counter_resets_between_requests(self):
        tool = _FakeTool("list_workspace_files")
        main._guard_tool(tool)
        with self.assertRaises(agents.ToolError):
            self._call(tool, args=_ArgsWithExtra({"bogus": 1}))
        main.reset_tool_loop_guard()
        main._guard_tool(tool)
        with self.assertRaises(agents.ToolError) as ctx:
            self._call(tool, args=_ArgsWithExtra({"bogus": 1}))
        self.assertIn("UNKNOWN ARGUMENTS", str(ctx.exception))

    def test_blocked_calls_excluded_from_terminal_counts(self):
        tool = _FakeTool("list_workspace_files")
        main._guard_tool(tool)
        self._call(tool, args={})
        self._call(tool, args={})
        with self.assertRaises(agents.ToolError):
            self._call(tool, args={})
        key = next(iter(main._loop_guard))
        self.assertIn(key, main._loop_blocked)
        self.assertEqual(
            sum(c for k, c in main._loop_guard.items() if k not in main._loop_blocked), 0
        )

    def test_blocks_alternating_calls_per_key(self):
        lst = _FakeTool("list_workspace_files")
        fmt = _FakeTool("adt_detect_format")
        main._guard_tool(lst)
        main._guard_tool(fmt)
        for _ in range(2):
            self._call(lst, args={})
            self._call(fmt, args={"pattern": "*.adt"})
        with self.assertRaises(agents.ToolError):
            self._call(lst, args={})

    def test_describe_screenshot_keyed_by_image_only(self):
        # A rephrased question must not dodge the guard: the key is the image.
        tool = _FakeTool("describe_screenshot")
        main._guard_tool(tool)
        self._call(tool, args={"image": "shot.png", "question": "Где гора?"})
        # Rephrased question, same image: allowed once (returns the cached
        # description), the third call for the image is hard-blocked.
        self._call(
            tool,
            args={"image": "shot.png", "question": "Какая это часть карты?"},
        )
        self.assertEqual(tool.calls, 2)
        with self.assertRaises(agents.ToolError) as ctx:
            self._call(tool, args={"image": "shot.png", "question": "Что ещё видно?"})
        self.assertIn("LOOP GUARD", str(ctx.exception))
        other = _FakeTool("describe_screenshot")
        main._guard_tool(other)
        self._call(other, args={"image": "other.png", "question": "Где гора?"})

    def test_different_args_counted_separately(self):
        tool = _FakeTool("read_workspace_file")
        main._guard_tool(tool)
        self._call(tool, args={"path": "a.txt"})
        self._call(tool, args={"path": "b.txt"})
        self._call(tool, args={"path": "a.txt"})
        self.assertEqual(tool.calls, 3)
        with self.assertRaises(agents.ToolError):
            self._call(tool, args={"path": "a.txt"})

    def test_reset_clears_counts(self):
        tool = _FakeTool("list_workspace_files")
        main._guard_tool(tool)
        for _ in range(2):
            self._call(tool, args={})
        main.reset_tool_loop_guard()
        self._call(tool, args={})
        self.assertEqual(tool.calls, 3)


if __name__ == "__main__":
    unittest.main()


class UnknownArgumentsTest(unittest.TestCase):
    def setUp(self):
        main.reset_tool_loop_guard()

    def tearDown(self):
        main.reset_tool_loop_guard()

    def test_real_tool_rejects_unknown_argument(self):
        tool = next(
            t for t in (*main._ALL_TOOLS, *main._GROQ_TOOLS)
            if t.tool_definition.name == "adt_detect_format"
        )
        self.assertEqual(tool.__dict__["input_model"].model_config.get("extra"), "allow")
        with self.assertRaises(agents.ToolError) as ctx:
            asyncio.run(tool.invoke(path="some/file.adt"))
        self.assertIn("UNKNOWN ARGUMENTS", str(ctx.exception))
        self.assertIn("pattern", str(ctx.exception))

    def test_unknown_call_does_not_count_toward_loop_guard(self):
        tool = next(
            t for t in (*main._ALL_TOOLS, *main._GROQ_TOOLS)
            if t.tool_definition.name == "adt_detect_format"
        )
        main.reset_tool_loop_guard()
        for _ in range(3):
            with self.assertRaises(agents.ToolError):
                asyncio.run(tool.invoke(path="some/file.adt"))
        key = [k for k in main._loop_guard if k.startswith("adt_detect_format")]
        self.assertEqual(key, [])


class LocalizeGuardTest(unittest.TestCase):
    def setUp(self):
        main.reset_tool_loop_guard()

    def tearDown(self):
        main.reset_tool_loop_guard()

    def _call(self, tool, **kwargs):
        guarded = tool.__dict__["handler"]
        guarded(**kwargs)

    def _unlock_knowledge(self):
        kb = _FakeTool("search_knowledge")
        main._guard_tool(kb)
        self._call(kb, args={"query": "test скриншот тайлы"})

    def test_terrain_edit_blocked_without_preview_in_screenshot_run(self):
        tool = _FakeTool("adt_shape_terrain")
        main._guard_tool(tool)
        main.set_run_screenshot(True)
        with self.assertRaises(agents.ToolError) as ctx:
            self._call(tool, args={"path": "x.adt"})
        self.assertIn("KNOWLEDGE FIRST", str(ctx.exception))
        self.assertEqual(tool.calls, 0)
        self._unlock_knowledge()
        with self.assertRaises(agents.ToolError) as ctx2:
            self._call(tool, args={"path": "x.adt"})
        self.assertIn("LOCALIZE FIRST", str(ctx2.exception))
        self.assertIn("map_preview", str(ctx2.exception))
        self.assertEqual(tool.calls, 0)

    def test_map_preview_unlocks_terrain_edit(self):
        preview = _FakeTool("map_preview")
        main._guard_tool(preview)
        edit = _FakeTool("adt_shape_terrain")
        main._guard_tool(edit)
        main.set_run_screenshot(True)
        self._unlock_knowledge()
        self._call(preview, args={"pattern": "*.adt"})
        self._call(edit, args={"path": "x.adt"})
        self.assertEqual(edit.calls, 1)

    def test_no_screenshot_means_no_gate(self):
        tool = _FakeTool("adt_shape_terrain")
        main._guard_tool(tool)
        self._call(tool, args={"path": "x.adt"})
        self.assertEqual(tool.calls, 1)

    def test_describe_screenshot_arms_gate(self):
        vision = _FakeTool("describe_screenshot")
        main._guard_tool(vision)
        edit = _FakeTool("adt_erode")
        main._guard_tool(edit)
        self._call(vision, args={"image": "shot.png"})
        with self.assertRaises(agents.ToolError):
            self._call(edit, args={"path": "x.adt"})

    def test_reset_clears_screenshot_flag(self):
        tool = _FakeTool("adt_adjust_terrain")
        main._guard_tool(tool)
        main.set_run_screenshot(True)
        main.reset_tool_loop_guard()
        self._call(tool, args={"path": "x.adt"})
        self.assertEqual(tool.calls, 1)


class TaskGateTest(unittest.TestCase):
    """A crash/vision/question run must not mutate map files."""

    def setUp(self):
        main.reset_tool_loop_guard()
        main.set_run_task_kind("crash")

    def tearDown(self):
        main.reset_tool_loop_guard()

    def _call(self, tool, **kwargs):
        guarded = tool.__dict__["handler"]
        guarded(**kwargs)

    def test_mutation_blocked_in_non_map_run(self):
        tool = _FakeTool("adt_fix_seams")
        main._guard_tool(tool)
        with self.assertRaises(agents.ToolError) as ctx:
            self._call(tool, args={"pattern": "*.adt"})
        self.assertIn("TASK GATE", str(ctx.exception))
        self.assertEqual(tool.calls, 0)

    def test_readonly_tools_still_work(self):
        tool = _FakeTool("analyze_crash_log")
        main._guard_tool(tool)
        self._call(tool, args={"path": "crash.txt"})
        self.assertEqual(tool.calls, 1)

    def test_map_run_allows_mutations(self):
        main.set_run_task_kind("map")
        tool = _FakeTool("adt_fix_seams")
        main._guard_tool(tool)
        self._call(tool, args={"pattern": "*.adt"})
        self.assertEqual(tool.calls, 1)
