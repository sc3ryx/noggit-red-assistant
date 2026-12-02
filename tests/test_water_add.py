import asyncio
import struct
import unittest

import adt_tools
from adt_tools import (
    _MH2O_DIR_ENTRY,
    _MH2O_INSTANCE,
    _mh2o_chunk,
)

from _base import WorkspaceTestCase
from _synth import build_adt


def run(coro):
    return asyncio.run(coro)


def _dir_entry(data: bytes, ix: int, iy: int):
    off, _size = _mh2o_chunk(data)
    base = off + 8
    ofs_inst, count, _attr = struct.unpack_from(
        "<III", data, base + (iy * 16 + ix) * _MH2O_DIR_ENTRY
    )
    return ofs_inst, count


def _instance(data: bytes, ix: int, iy: int):
    off, _size = _mh2o_chunk(data)
    base = off + 8
    ofs_inst, count, _attr = struct.unpack_from(
        "<III", data, base + (iy * 16 + ix) * _MH2O_DIR_ENTRY
    )
    if not ofs_inst or not count:
        return None
    return struct.unpack_from("<HHff4BII", data, base + ofs_inst)


class WaterAddTests(WorkspaceTestCase):
    def _file(self, height: float = 50.0):
        return self.write("plain.adt", build_adt(height=height))

    def test_set_creates_mh2o_when_missing(self):
        path = self._file()
        msg = run(adt_tools.adt_add_water.invoke(
            path=str(path), level=60.0, mode="set", chunk_ix=3, chunk_iy=5))
        self.assertIn("Saved", msg)
        data = path.read_bytes()
        self.assertIsNotNone(_mh2o_chunk(data))
        # MHDR.mh2o offset (field 0x28) must point at the new chunk.
        mhdr_off = next(o for n, o, _s in adt_tools._walk_chunks(data)[0]
                        if n == "MHDR")
        rel = struct.unpack_from("<I", data, mhdr_off + 8 + 0x28)[0]
        self.assertEqual(mhdr_off + 8 + rel, _mh2o_chunk(data)[0])
        # One instance on the scoped chunk, none elsewhere.
        self.assertEqual(_dir_entry(data, 3, 5)[1], 1)
        self.assertEqual(_dir_entry(data, 0, 0)[1], 0)
        inst = _instance(data, 3, 5)
        self.assertEqual(inst[0], 2)  # liquid_type
        self.assertAlmostEqual(inst[2], 60.0)
        self.assertAlmostEqual(inst[3], 60.0)
        self.assertEqual(inst[4:8], (0, 0, 8, 8))  # full-chunk exists rect

    def test_set_whole_tile_scope(self):
        path = self._file()
        run(adt_tools.adt_add_water.invoke(path=str(path), level=10.0))
        data = path.read_bytes()
        self.assertEqual(_mh2o_chunk(data)[1],
                         256 * _MH2O_DIR_ENTRY + 256 * _MH2O_INSTANCE)
        for ix, iy in ((0, 0), (15, 15), (7, 8)):
            self.assertEqual(_dir_entry(data, ix, iy)[1], 1)

    def test_dry_run_does_not_write(self):
        path = self._file()
        msg = run(adt_tools.adt_add_water.invoke(
            path=str(path), level=60.0, mode="set", chunk_ix=1, chunk_iy=1,
            dry_run=True))
        self.assertIn("DRY RUN", msg)
        self.assertIsNone(_mh2o_chunk(path.read_bytes()))

    def test_remove_without_mh2o_errors(self):
        path = self._file()
        with self.assertRaisesRegex(Exception, "MH2O"):
            run(adt_tools.adt_add_water.invoke(
                path=str(path), level=60.0, mode="remove", chunk_ix=0, chunk_iy=0))

    def test_set_then_remove_roundtrip(self):
        path = self._file()
        run(adt_tools.adt_add_water.invoke(
            path=str(path), level=55.0, mode="set", chunk_ix=2, chunk_iy=2))
        run(adt_tools.adt_add_water.invoke(
            path=str(path), level=55.0, mode="remove", chunk_ix=2, chunk_iy=2))
        data = path.read_bytes()
        self.assertIsNone(_instance(data, 2, 2))
        self.assertEqual(_dir_entry(data, 2, 2), (0, 0))
        # Other chunks untouched.
        self.assertEqual(_dir_entry(data, 3, 3), (0, 0))

    def test_center_radius_scope(self):
        # Flat terrain at z=100: only chunks near the center should be flooded.
        def chunk_pos(ix, iy):
            x = 533.33333 / 2 - ix * 533.33333 / 16
            y = 533.33333 / 2 - iy * 533.33333 / 16
            return (x, y, 100.0)

        path = self.write("plain.adt", build_adt(chunk_pos=chunk_pos))
        msg = run(adt_tools.adt_add_water.invoke(
            path=str(path), level=105.0, center_x=0.0, center_y=0.0, radius=40.0))
        self.assertIn("Saved", msg)
        data = path.read_bytes()
        flooded = [(ix, iy) for ix in range(16) for iy in range(16)
                   if _dir_entry(data, ix, iy)[1]]
        self.assertTrue(flooded)
        self.assertLess(len(flooded), 256)

    def test_out_writes_copy(self):
        path = self._file()
        msg = run(adt_tools.adt_add_water.invoke(
            path=str(path), level=60.0, mode="set", chunk_ix=0, chunk_iy=0,
            out="copy/wet.adt"))
        self.assertIn("copy/wet.adt", msg)
        self.assertIsNone(_mh2o_chunk(path.read_bytes()))
        self.assertIsNotNone(_mh2o_chunk((self.ws / "copy/wet.adt").read_bytes()))

    def test_bad_mode_and_level(self):
        path = self._file()
        with self.assertRaisesRegex(Exception, "mode"):
            run(adt_tools.adt_add_water.invoke(
                path=str(path), level=60.0, mode="flood", chunk_ix=0, chunk_iy=0))
        with self.assertRaisesRegex(Exception, "level"):
            run(adt_tools.adt_add_water.invoke(
                path=str(path), level=99999.0, mode="set", chunk_ix=0, chunk_iy=0))
        self.assertIsNone(_mh2o_chunk(path.read_bytes()))


if __name__ == "__main__":
    unittest.main()
