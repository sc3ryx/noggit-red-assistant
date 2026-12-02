import asyncio
import struct

from _base import WorkspaceTestCase
from _synth import build_adt


def run(coro):
    return asyncio.run(coro)


def build_wdl(tiles: dict[tuple[int, int], tuple[int, int]]) -> bytes:
    """Minimal 3.3.5 WDL: MVER + MAOF + per-tile MARE (outer/inner int16 heights)."""

    def _chunk(name: str, payload: bytes) -> bytes:
        return name.encode()[::-1] + struct.pack("<I", len(payload)) + payload

    mare_bodies = {}
    for (tx, ty), (outer, inner) in tiles.items():
        mare_bodies[(tx, ty)] = (
            struct.pack("<289h", *([outer] * 289))
            + struct.pack("<256h", *([inner] * 256))
        )
    # Lay out MARE chunks after MAOF; record absolute offsets.
    maof_size = 4096 * 4
    base = 8 + 4 + 8 + maof_size  # MVER chunk + MAOF header
    entries = bytearray(maof_size)
    mare_payload = b""
    for (tx, ty), body in sorted(mare_bodies.items()):
        index = ty * 64 + tx
        struct.pack_into("<I", entries, index * 4, base + len(mare_payload))
        mare_payload += _chunk("MARE", body)
    return (
        _chunk("MVER", struct.pack("<I", 18))
        + _chunk("MAOF", bytes(entries))
        + mare_payload
    )


class WdlFullSyncTests(WorkspaceTestCase):
    def test_full_sync_fixes_stale_wdl(self):
        # ADT: every outer vertex at z=100 + MCVT 50 = 150 yards absolute.
        adt = self.write("wtlmap_16_12.adt", build_adt(height=50.0))
        # WDL tile deliberately wrong: 250 everywhere -> stale.
        self.write("wtlmap.wdl", build_wdl({(16, 12): (250, 250)}))
        result = run(run_sync())
        self.assertEqual(result["before"]["tiles_stale"], 1)
        self.assertEqual(result["after"]["tiles_stale"], 0)
        self.assertIn("полностью синхронизирован", result["verdict"])
        # The WDL on disk now matches 150.
        data = (self.ws / "wtlmap.wdl").read_bytes()
        maof = None
        pos = 0
        while pos + 8 <= len(data):
            magic = data[pos:pos + 4][::-1]
            size = struct.unpack_from("<I", data, pos + 4)[0]
            if magic == b"MAOF":
                maof = pos + 8
                break
            pos += 8 + size
        off = struct.unpack_from("<I", data, maof + (12 * 64 + 16) * 4)[0]
        outer0 = struct.unpack_from("<h", data, off + 8)[0]
        self.assertEqual(outer0, 150)

    def test_full_sync_missing_wdl_errors(self):
        self.write("wtlmap_16_12.adt", build_adt(height=50.0))
        try:
            run(run_sync())
        except Exception as exc:
            self.assertIn("wtlmap.wdl", str(exc))
        else:
            self.fail("expected ToolError for missing WDL")


def run_sync():
    import wdl_tools

    return wdl_tools.wdl_full_sync.invoke(adt_path="wtlmap_16_12.adt")
