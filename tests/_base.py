import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import adt_tools
import app
import chat_store
import client_tools
import diagram_tools
import map_batch_tools
import map_tools
import paths_tools
import style_tools
import wdl_tools
import workspace_tools


class WorkspaceTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = Path(tempfile.mkdtemp(prefix="noggit_tests_"))
        self.ws = self._tmp / "workspace"
        self.ws.mkdir()
        unpacked = self.ws / "unpacked"
        unpacked.mkdir()
        backups = self._tmp / "backups"
        # Every module that did `from workspace_tools import WORKSPACE_DIR` holds
        # its OWN reference - patch each one, otherwise a test that misses the
        # patch writes into (or deletes!) the user's real workspace files.
        self._ws_patches = [
            mock.patch.object(mod, "WORKSPACE_DIR", self.ws)
            for mod in (app, adt_tools, chat_store, client_tools, diagram_tools,
                        map_batch_tools, map_tools, paths_tools, style_tools, wdl_tools,
                        workspace_tools)
            if hasattr(mod, "WORKSPACE_DIR")
        ]
        patches = self._ws_patches + [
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
