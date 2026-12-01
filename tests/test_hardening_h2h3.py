import asyncio
import unittest
from unittest import mock

from mistralai import agents
from starlette.testclient import TestClient

import adt_tools
import app
import main

from _base import WorkspaceTestCase
from _synth import build_adt


def run(coro):
    return asyncio.run(coro)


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


class _Args:
    def __init__(self, payload, extra=None):
        self._payload = dict(payload)
        self.model_extra = extra or {}

    def model_dump(self, mode="json"):
        return dict(self._payload)


class IdempotencyGuardUnitTest(unittest.TestCase):
    def setUp(self):
        main.reset_tool_loop_guard()

    def tearDown(self):
        main.reset_tool_loop_guard()

    def _call(self, tool, **kwargs):
        return tool.__dict__["handler"](**kwargs)

    def test_second_identical_mutator_call_blocked(self):
        tool = _FakeTool("adt_adjust_terrain")
        main._guard_tool(tool)
        self._call(tool, args=_Args({"path": "plain.adt", "mode": "shift", "amount": 10.0}))
        with self.assertRaises(agents.ToolError) as ctx:
            self._call(tool, args=_Args({"path": "plain.adt", "mode": "shift", "amount": 10.0}))
        self.assertIn("IDEMPOTENCY GUARD", str(ctx.exception))

    def test_after_reset_same_call_allowed(self):
        tool = _FakeTool("adt_adjust_terrain")
        main._guard_tool(tool)
        args = _Args({"path": "plain.adt", "mode": "shift", "amount": 10.0})
        self._call(tool, args=args)
        with self.assertRaises(agents.ToolError):
            self._call(tool, args=_Args({"path": "plain.adt", "mode": "shift", "amount": 10.0}))
        main.reset_tool_loop_guard()
        self._call(tool, args=args)

    def test_different_args_not_blocked(self):
        tool = _FakeTool("adt_adjust_terrain")
        main._guard_tool(tool)
        self._call(tool, args=_Args({"path": "plain.adt", "mode": "shift", "amount": 10.0}))
        self._call(tool, args=_Args({"path": "plain.adt", "mode": "shift", "amount": 5.0}))

    def test_failed_call_does_not_mark(self):
        tool = _FakeTool("adt_erode")
        state = {"fail": True}

        def _flaky(**kwargs):
            if state["fail"]:
                raise agents.ToolError("transient")
            return "ok"

        tool.handler = _flaky
        main._guard_tool(tool)
        args = _Args({"path": "plain.adt"})
        with self.assertRaises(agents.ToolError):
            self._call(tool, args=args)
        state["fail"] = False
        self._call(tool, args=args)

    def test_dry_run_not_marked(self):
        tool = _FakeTool("adt_adjust_terrain")
        main._guard_tool(tool)
        args = _Args({"path": "plain.adt", "mode": "shift", "amount": 10.0, "dry_run": True})
        self._call(tool, args=args)
        self._call(tool, args=args)

    def test_info_tool_untouched(self):
        tool = _FakeTool("adt_info")
        main._guard_tool(tool)
        self._call(tool, args=_Args({"path": "plain.adt"}))
        self._call(tool, args=_Args({"path": "plain.adt"}))


class IdempotencyIntegrationTest(WorkspaceTestCase):
    def setUp(self):
        super().setUp()
        main.reset_tool_loop_guard()
        self.addCleanup(main.reset_tool_loop_guard)
        self.write("plain.adt", build_adt(height=10.0))

    def _invoke(self, **kwargs):
        tool = adt_tools.adt_adjust_terrain
        handler = tool.__dict__["handler"]
        model = tool.input_model.model_validate(kwargs)
        return run(handler(args=model))

    def test_double_shift_blocked(self):
        self._invoke(path="plain.adt", mode="shift", amount=10.0)
        with self.assertRaises(agents.ToolError) as ctx:
            self._invoke(path="plain.adt", mode="shift", amount=10.0)
        self.assertIn("IDEMPOTENCY GUARD", str(ctx.exception))

    def test_retry_after_failed_call_allowed(self):
        with mock.patch.object(
            adt_tools, "_load_adt", side_effect=agents.ToolError("transient")
        ):
            with self.assertRaises(agents.ToolError):
                self._invoke(path="plain.adt", mode="shift", amount=10.0)
        self._invoke(path="plain.adt", mode="shift", amount=10.0)
        self.write("plain.adt", build_adt(height=10.0))
        main.reset_tool_loop_guard()
        self._invoke(path="plain.adt", mode="shift", amount=10.0)


class CspHeaderTest(unittest.TestCase):
    def test_index_has_csp(self):
        client = TestClient(app.app, base_url="http://127.0.0.1:8000")
        r = client.get("/")
        self.assertEqual(r.status_code, 200)
        self.assertIn("default-src 'self'", r.headers.get("content-security-policy", ""))

    def test_api_has_csp(self):
        client = TestClient(app.app, base_url="http://127.0.0.1:8000")
        r = client.get("/api/health")
        self.assertEqual(r.status_code, 200)
        self.assertIn("connect-src 'self'", r.headers.get("content-security-policy", ""))


class PastRefRegexTest(unittest.TestCase):
    def test_matches_past_reference_phrases(self):
        cases = [
            "сделай как в прошлый раз",
            "в прошлый раз ты поднимал рельеф",
            "как мы делали раньше",
            "в том чате ты нашёл швы",
            "do it like last time",
            "as before, fix the seams",
        ]
        for text in cases:
            with self.subTest(text=text):
                self.assertIsNotNone(app._PAST_REF_RE.search(text), text)

    def test_does_not_match_normal_requests(self):
        cases = [
            "подними рельеф на 10 ярдов",
            "проверь карту на швы",
            "fix the seams on northrend_17_24.adt",
        ]
        for text in cases:
            with self.subTest(text=text):
                self.assertIsNone(app._PAST_REF_RE.search(text), text)


if __name__ == "__main__":
    unittest.main()
