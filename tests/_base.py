import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import adt_tools
import map_batch_tools
import workspace_tools


class WorkspaceTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = Path(tempfile.mkdtemp(prefix="noggit_tests_"))
        self.ws = self._tmp / "workspace"
        self.ws.mkdir()
        unpacked = self.ws / "unpacked"
        unpacked.mkdir()
        backups = self._tmp / "backups"
        patches = [
            mock.patch.object(adt_tools, "WORKSPACE_DIR", self.ws),
            mock.patch.object(map_batch_tools, "WORKSPACE_DIR", self.ws),
            mock.patch.object(workspace_tools, "WORKSPACE_DIR", self.ws),
            mock.patch.object(workspace_tools, "UNPACKED_DIR", unpacked),
            mock.patch.object(workspace_tools, "BACKUPS_DIR", backups),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        adt_tools._ADT_CACHE.clear()

    def tearDown(self):
        shutil.rmtree(self._tmp, ignore_errors=True)

    def write(self, name: str, data: bytes) -> Path:
        path = self.ws / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path
