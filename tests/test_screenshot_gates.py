import asyncio
import unittest

from mistralai import agents

import main


class _ToolDef:
    def __init__(self, name):
        self.name = name


class _FakeTool:
    def __init__(self, name, handler=None):
        self.tool_definition = _ToolDef(name)
        self.calls = 0
        self.handler = handler or self._run

    def _run(self, **kwargs):
        self.calls += 1
        return "ok"


class _AsyncFakeTool(_FakeTool):
    async def _run(self, **kwargs):
        self.calls += 1
        return self.result


class ScreenshotGatesTest(unittest.TestCase):
    def setUp(self):
        main.reset_tool_loop_guard()
        main.set_run_task_kind("map")

    def tearDown(self):
        main.reset_tool_loop_guard()
        main.set_run_task_kind("map")

    def _shape_tool(self):
        tool = _FakeTool("adt_shape_terrain")
        main._guard_tool(tool)
        return tool

    def test_knowledge_first_blocks_first_terrain_edit(self):
        main.set_run_screenshot(True)
        tool = self._shape_tool()
        with self.assertRaises(agents.ToolError) as ctx:
            tool.__dict__["handler"](args={"path": "t.adt"})
        self.assertIn("KNOWLEDGE FIRST", str(ctx.exception))
        self.assertEqual(tool.calls, 0)

    def test_knowledge_then_localize_then_edit_passes(self):
        main.set_run_screenshot(True)
        kb = _FakeTool("search_knowledge")
        main._guard_tool(kb)
        tool = self._shape_tool()
        h = tool.__dict__["handler"]
        with self.assertRaises(agents.ToolError) as ctx1:
            h(args={"path": "t.adt"})
        self.assertIn("KNOWLEDGE FIRST", str(ctx1.exception))
        kb.__dict__["handler"](args={"query": "x скриншот тайлы"})
        with self.assertRaises(agents.ToolError) as ctx2:
            h(args={"path": "t.adt"})
        self.assertIn("LOCALIZE FIRST", str(ctx2.exception))
        preview = _FakeTool("map_preview")
        main._guard_tool(preview)
        preview.__dict__["handler"](args={"pattern": "t.adt"})
        self.assertEqual(h(args={"path": "t.adt"}), "ok")
        self.assertEqual(tool.calls, 1)

    def test_dry_run_skips_knowledge_gate(self):
        main.set_run_screenshot(True)
        tool = self._shape_tool()
        self.assertEqual(
            tool.__dict__["handler"](args={"path": "t.adt", "dry_run": True}), "ok"
        )

    def test_non_map_task_skips_knowledge_gate(self):
        main.set_run_screenshot(True)
        main.set_run_task_kind("crash")
        tool = self._shape_tool()
        with self.assertRaises(agents.ToolError) as ctx:
            tool.__dict__["handler"](args={"path": "t.adt"})
        self.assertNotIn("KNOWLEDGE FIRST", str(ctx.exception))

    def test_knowledge_error_names_the_screenshot_query(self):
        main.set_run_screenshot(True)
        main._run_vision["last_image"] = "icecrown_mountain.png"
        tool = self._shape_tool()
        with self.assertRaises(agents.ToolError) as ctx:
            tool.__dict__["handler"](args={"path": "t.adt"})
        self.assertIn("icecrown_mountain", str(ctx.exception))

    def test_kb_hint_attached_to_describe_result(self):
        tool = _AsyncFakeTool("describe_screenshot")
        tool.result = {"description": "гора"}
        main._guard_tool(tool)
        result = asyncio.run(
            tool.__dict__["handler"](args={"image": "icecrown_mountain.png", "question": "где"})
        )
        self.assertIn("kb_hint", result)
        self.assertIn("northrend_28_21", result["kb_hint"])

    def test_kb_hint_absent_when_kb_has_nothing(self):
        tool = _AsyncFakeTool("describe_screenshot")
        tool.result = {"description": "что-то"}
        main._guard_tool(tool)
        result = asyncio.run(
            tool.__dict__["handler"](args={"image": "totally_unknown_screenshot.png", "question": "где"})
        )
        self.assertNotIn("kb_hint", result)

    def test_screenshot_flag_set_and_reset(self):
        main.set_run_screenshot(True)
        self.assertTrue(main._run_vision["screenshot"])
        main.reset_tool_loop_guard()
        self.assertFalse(main._run_vision["screenshot"])
        self.assertFalse(main._run_vision["knowledge_done"])
        self.assertEqual(main._run_vision["last_image"], "")


if __name__ == "__main__":
    unittest.main()
