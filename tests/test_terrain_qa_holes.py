"""Regression: adt_terrain_qa detects hole flags and texture issues."""

import asyncio
import struct

import adt_tools
from _base import WorkspaceTestCase
from _synth import build_adt, mcnk_offsets_by_index, chunk


def run(coro):
    return asyncio.run(coro)


class TerrainQaHolesTests(WorkspaceTestCase):
    def test_qa_reports_hole_flags(self):
        self.write("plain.adt", build_adt(mtex=("tileset/grass.blp",)))
        path = self.ws / "plain.adt"
        data = bytearray(path.read_bytes())
        # Set hole bits (2 quads of quadrant 0) on chunk (3, 4).
        off = mcnk_offsets_by_index(bytes(data))[(3, 4)]
        struct.pack_into("<I", data, off + 8 + 0x3C, 0b11)
        path.write_bytes(bytes(data))

        qa = run(adt_tools.adt_terrain_qa("plain.adt"))
        self.assertEqual(qa["holes_chunks_total"], 2)
        self.assertEqual(qa["holes_chunks"][0]["chunk"], [3, 4])
        self.assertIn("transparent", qa["verdict"])

    def test_qa_reports_textureless_chunks(self):
        # Tile defines a texture but one chunk has no MCLY layer.
        self.write("plain.adt", build_adt(mtex=("tileset/grass.blp",)))
        qa = run(adt_tools.adt_terrain_qa("plain.adt"))
        self.assertEqual(qa["texture_issues_total"], 256)
        self.assertIn("no texture layers", qa["texture_issues"][0]["issue"])

    def test_qa_clean_tile_passes_with_textures(self):
        mcly = {(ix, iy): [0] for ix in range(16) for iy in range(16)}
        self.write(
            "plain.adt",
            build_adt(mtex=("tileset/grass.blp",), mcly_chunks=mcly),
        )
        qa = run(adt_tools.adt_terrain_qa("plain.adt"))
        self.assertEqual(qa["verdict"], "ok")
        self.assertEqual(qa["holes_chunks_total"], 0)
        self.assertEqual(qa["texture_issues_total"], 0)
        self.assertEqual(qa["nan_vertices_total"], 0)
