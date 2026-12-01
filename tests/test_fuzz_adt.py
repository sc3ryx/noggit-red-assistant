import random
import unittest

from mistralai import agents

import adt_tools

from _base import WorkspaceTestCase
from _synth import build_adt


class LoadAdtFuzzTest(WorkspaceTestCase):
    MUTATIONS = 240

    def _assert_only_tool_error(self, path):
        try:
            adt_tools._load_adt(path)
        except agents.ToolError:
            pass
        except Exception as exc:
            self.fail(f"_load_adt raised non-ToolError {type(exc).__name__}: {exc}")

    def test_mutated_valid_adt_never_crashes(self):
        rng = random.Random(1234)
        base = build_adt(height=10.0)
        path = self.ws / "fuzz.adt"
        for i in range(self.MUTATIONS):
            data = bytearray(base)
            for _ in range(rng.randint(1, 8)):
                data[rng.randrange(len(data))] = rng.randrange(256)
            path.write_bytes(bytes(data))
            self._assert_only_tool_error(path)

    def test_truncated_valid_adt_never_crashes(self):
        rng = random.Random(77)
        base = build_adt(height=10.0)
        path = self.ws / "trunc.adt"
        for i in range(60):
            cut = rng.randint(1, len(base) - 1)
            path.write_bytes(base[:cut])
            self._assert_only_tool_error(path)

    def test_random_blobs_never_crash(self):
        rng = random.Random(4242)
        path = self.ws / "blob.adt"
        for i in range(80):
            path.write_bytes(bytes(rng.randrange(256) for _ in range(rng.randint(0, 4096))))
            self._assert_only_tool_error(path)

    def test_valid_adt_still_loads_after_fuzz(self):
        path = self.ws / "ok.adt"
        path.write_bytes(build_adt(height=10.0))
        self.assertEqual(adt_tools._load_adt(path), build_adt(height=10.0))


if __name__ == "__main__":
    unittest.main()
