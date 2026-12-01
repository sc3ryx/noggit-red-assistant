import asyncio
import struct
import unittest

from PIL import Image

import client_tools
import map_tools
from tests._base import WorkspaceTestCase

CHUNK = 533.33333 / 16


def run(coro):
    return asyncio.run(coro)


def _chunk(name: str, payload: bytes) -> bytes:
    return name.encode("ascii")[::-1] + struct.pack("<I", len(payload)) + payload


def build_mclq_adt(water_level: float | None) -> bytes:
    """One-chunk unsplit ADT (chunk 0,0 at ground z=100, flat MCVT) with an optional
    MCLQ subchunk: 8-byte min/max header, 81 records of (float height, depth, flow,
    2 filler bytes), 64 tile-flag bytes."""
    header = bytearray(0x80)
    struct.pack_into("<I", header, 0, 0x40)
    struct.pack_into("<II", header, 4, 0, 0)
    struct.pack_into("<fff", header, 0x68, CHUNK, CHUNK, 100.0)
    struct.pack_into("<I", header, 0x14, 0x80)
    subs = _chunk("MCVT", struct.pack("<145f", *([0.0] * 145)))
    if water_level is not None:
        records = b"".join(struct.pack("<fBBBB", water_level, 0, 0, 0, 0) for _ in range(81))
        mclq = struct.pack("<ff", water_level, water_level) + records + bytes(64)
        subs += _chunk("MCLQ", mclq)
    body = bytes(header) + subs
    prefix = _chunk("MVER", struct.pack("<I", 18)) + _chunk("MHDR", bytes(64))
    mcnk_off = len(prefix) + 8 + 16
    mcin = struct.pack("<IIII", mcnk_off, 8 + len(body), 0, 0)
    return prefix + _chunk("MCIN", mcin) + _chunk("MCNK", body)


class MclqRenderTests(WorkspaceTestCase):
    def test_water_level_read_from_record_height(self):
        img_shallow = client_tools._render_tile(build_mclq_adt(95.0))
        img_deep = client_tools._render_tile(build_mclq_adt(60.0))
        self.assertNotEqual(img_shallow.tobytes(), img_deep.tobytes())

    def test_water_present_against_dry_tile(self):
        img_water = client_tools._render_tile(build_mclq_adt(95.0))
        img_dry = client_tools._render_tile(build_mclq_adt(None))
        self.assertNotEqual(img_water.tobytes(), img_dry.tobytes())

    def test_shallow_water_matches_expected_color(self):
        self.assertEqual(client_tools._water_color(5.0), (28, 46, 96))
        self.assertNotEqual(client_tools._water_color(5.0), client_tools._water_color(40.0))


class BlpBytesTests(unittest.TestCase):
    def test_uncompressed_blp_has_no_palette(self):
        img = Image.new("RGBA", (4, 4), (10, 20, 30, 40))
        data = client_tools._blp_bytes(img)
        magic, version, compression, _ad, _ae, _mips, width, height = struct.unpack_from(
            "<4sIBBBBII", data, 0
        )
        self.assertEqual(magic, b"BLP2")
        self.assertEqual(version, 1)
        self.assertEqual(compression, 3)
        self.assertEqual((width, height), (4, 4))
        header_tail = struct.unpack_from("<16I16I", data, 20)
        offsets, sizes = header_tail[:16], header_tail[16:]
        self.assertEqual(offsets[0], 148)
        self.assertEqual(sizes[0], 4 * 4 * 4)
        self.assertEqual(len(data), 148 + 4 * 4 * 4)
        self.assertEqual(data[148:152], bytes([30, 20, 10, 40]))


class TileRegexTests(unittest.TestCase):
    def test_plain_tile_stem_matches(self):
        match = client_tools._TILE_RE_STEM.match("northrend_30_48")
        self.assertEqual((match.group("tx"), match.group("ty")), ("30", "48"))
        match = map_tools._TILE_RE.match("northrend_30_48")
        self.assertEqual((match.group("tx"), match.group("ty")), ("30", "48"))

    def test_stale_edited_suffix_no_longer_matches(self):
        self.assertIsNone(client_tools._TILE_RE_STEM.match("northrend_30_48_edited"))
        self.assertIsNone(map_tools._TILE_RE.match("northrend_30_48_edited2"))


if __name__ == "__main__":
    unittest.main()
