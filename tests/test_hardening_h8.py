import asyncio
import struct

import adt_tools
import map_batch_tools
from tests._base import WorkspaceTestCase

TILE = 533.33333
CHUNK = TILE / 16


def run(coro):
    return asyncio.run(coro)


def _chunk(name: str, payload: bytes) -> bytes:
    return name.encode("ascii")[::-1] + struct.pack("<I", len(payload)) + payload


def build_refs_adt(
    height: float = 50.0,
    chunk_heights=None,
    mddf_entries=(),
    modf_entries=(),
    mcrf_doo=None,
    mcrf_wmo=None,
    mcrf_all_wmo=False,
    mcrf_junk=None,
    mcse=None,
    zero_ofs_cvt=False,
    origin=(0.0, 0.0),
) -> bytes:
    """Unsplit 3.3.5 ADT with correct ofsMCVT (base 0), MCNR 435+13 pad, MCIN with
    absolute offsets, optional per-chunk MCRF (doodad refs, wmo refs) and MCSE emitters.

    mddf_entries: (name_id, unique_id, (x, y, z), (rx, ry, rz), scale_raw, flags)
    modf_entries: (name_id, unique_id, (x, y, z), (rx, ry, rz), lo, hi, flags)
    mcrf_doo: {(ix, iy): [doodad indices]}, mcrf_wmo: {(ix, iy): [wmo indices]}
    mcse: {(ix, iy): [emitter z, ...]} (absolute world z)
    Chunk (ix, iy) header pos = ((ix+1)*CHUNK, (iy+1)*CHUNK, 100.0).
    """
    mddf_entries = list(mddf_entries)
    modf_entries = list(modf_entries)
    mcrf_doo = dict(mcrf_doo or {})
    mcrf_wmo = dict(mcrf_wmo or {})

    prefix = _chunk("MVER", struct.pack("<I", 18)) + _chunk("MHDR", bytes(64))
    if mddf_entries:
        payload = b"".join((n + b"\x00") for n in (b"doodad.m2",))
        prefix += _chunk("MMDX", payload)
        prefix += _chunk("MMID", struct.pack("<I", 0))
    if modf_entries:
        prefix += _chunk("MWMO", b"wmo.wmo\x00")
        prefix += _chunk("MOID", struct.pack("<I", 0))

    mcnk_bodies = []
    for i in range(256):
        ix, iy = i % 16, i // 16
        header = bytearray(0x80)
        struct.pack_into("<I", header, 0, 0x40)
        struct.pack_into("<II", header, 4, ix, iy)
        pos = (
            (ix + 1) * CHUNK + origin[0],
            (iy + 1) * CHUNK + origin[1],
            100.0,
        )
        struct.pack_into("<fff", header, 0x68, *pos)

        values = chunk_heights(ix, iy) if chunk_heights else [height] * 145
        subs = _chunk("MCVT", struct.pack("<145f", *values))
        ofs_cvt = 0 if zero_ofs_cvt else 0x80
        struct.pack_into("<I", header, 0x14, ofs_cvt)
        ofs_mcnr = 0x80 + 8 + 580
        struct.pack_into("<I", header, 0x18, ofs_mcnr)
        subs += _chunk("MCNR", bytes(435)) + b"\x00" * 13

        doo_refs = list(mcrf_doo.get((ix, iy), []))
        wmo_refs = list(mcrf_wmo.get((ix, iy), []))
        if mcrf_all_wmo:
            wmo_refs = [0] * len(modf_entries)
        junk = list(mcrf_junk.get((ix, iy), [])) if mcrf_junk else []
        if doo_refs or wmo_refs or junk:
            struct.pack_into("<I", header, 0x10, len(doo_refs))
            struct.pack_into("<I", header, 0x38, len(wmo_refs))
            ofs_mcrf = len(subs) + 8
            struct.pack_into("<I", header, 0x20, ofs_mcrf)
            subs += _chunk(
                "MCRF",
                struct.pack(
                    f"<{len(doo_refs) + len(wmo_refs) + len(junk)}I",
                    *(doo_refs + wmo_refs + junk),
                ),
            )

        emitters = list(mcse.get((ix, iy), [])) if mcse else []
        if emitters:
            struct.pack_into("<I", header, 0x74, len(subs) + 8)
            payload = b""
            for z in emitters:
                payload += (
                    struct.pack("<I", 0)
                    + b"\x00" * 4
                    + struct.pack("<fff", 0.0, 0.0, z)
                    + b"\x00" * 32
                )
            subs += _chunk("MCSE", payload)

        mcnk_bodies.append(bytes(header) + bytes(subs))

    mcin_size = 256 * 16
    base = len(prefix) + 8 + mcin_size
    mcin_entries = bytearray()
    running = 0
    for body in mcnk_bodies:
        mcin_entries += struct.pack("<IIII", base + running, 8 + len(body), 0, 0)
        running += 8 + len(body)
    mcnk_payload = b"".join(_chunk("MCNK", b) for b in mcnk_bodies)

    tail = b""
    if mddf_entries:
        tail += _chunk(
            "MDDF",
            b"".join(
                struct.pack("<II6fHH", e[0], e[1], *e[2], *e[3], e[4], e[5])
                for e in mddf_entries
            ),
        )
    if modf_entries:
        tail += _chunk(
            "MODF",
            b"".join(
                struct.pack("<II6f6fHHHH", e[0], e[1], *e[2], *e[3], *e[4], *e[5], e[6], 0, 0, 0)
                for e in modf_entries
            ),
        )
    return prefix + _chunk("MCIN", bytes(mcin_entries)) + mcnk_payload + tail


def _mcnk_off(data: bytes, ix: int, iy: int) -> int:
    for off in adt_tools._mcnks(data):
        if struct.unpack_from("<II", data, off + 8 + 4) == (ix, iy):
            return off
    raise AssertionError(f"chunk [{ix},{iy}] not found")


def _mcnr_payload(data: bytes, mcnk_off: int) -> bytes:
    cnr_off, cnr_size = adt_tools._find_subchunk(data, mcnk_off, "MCNR")
    assert cnr_off is not None and cnr_size == 435
    return bytes(data[cnr_off + 8:cnr_off + 8 + 435])


def _mcrf_state(data: bytes, mcnk_off: int):
    n_doo = struct.unpack_from("<I", data, mcnk_off + 8 + 0x10)[0]
    n_wmo = struct.unpack_from("<I", data, mcnk_off + 8 + 0x38)[0]
    mcrf_off, mcrf_size = adt_tools._find_subchunk(data, mcnk_off, "MCRF")
    if mcrf_off is None:
        return None, n_doo, n_wmo
    return list(struct.unpack_from(f"<{mcrf_size // 4}I", data, mcrf_off + 8)), n_doo, n_wmo


class McnrRecalcTests(WorkspaceTestCase):
    def test_flat_normals_become_up(self):
        data = bytearray(build_refs_adt())
        updated = adt_tools._recalc_mcnr(data)
        self.assertEqual(updated, 256)
        self.assertEqual(len(data), len(build_refs_adt()))
        self.assertEqual(_mcnr_payload(bytes(data), _mcnk_off(bytes(data), 5, 7)), b"\x00\x00\x7f" * 145)

    def test_slope_normals_direction(self):
        unit = adt_tools._MCVT_UNIT
        heights = [(i // 17) * unit for i in range(145)]
        data = bytearray(build_refs_adt(chunk_heights=lambda ix, iy: list(heights)))
        self.assertEqual(adt_tools._recalc_mcnr(data), 256)
        self.assertEqual(_mcnr_payload(bytes(data), _mcnk_off(bytes(data), 0, 0)), b"\x00ZZ" * 145)

    def test_flatten_to_recalcs_normals(self):
        unit = adt_tools._MCVT_UNIT
        heights = [(i // 17) * unit for i in range(145)]
        self.write("t.adt", build_refs_adt(chunk_heights=lambda ix, iy: list(heights)))
        run(adt_tools.adt_adjust_terrain(path="t.adt", mode="flatten_to", amount=10.0))
        data = (self.ws / "t.adt").read_bytes()
        self.assertEqual(_mcnr_payload(data, _mcnk_off(data, 2, 2)), b"\x00\x00\x7f" * 145)

    def test_batch_flatten_recalcs_normals(self):
        unit = adt_tools._MCVT_UNIT
        heights = [(i // 17) * unit for i in range(145)]
        self.write("m_0_0.adt", build_refs_adt(chunk_heights=lambda ix, iy: list(heights)))
        result = run(map_batch_tools.adt_batch_terrain("*.adt", "flatten_to", 10.0, confirm=True))
        self.assertEqual(result["files_saved"], 1)
        data = (self.ws / "m_0_0.adt").read_bytes()
        self.assertEqual(_mcnr_payload(data, _mcnk_off(data, 0, 0)), b"\x00\x00\x7f" * 145)


class McrfDoodadTests(WorkspaceTestCase):
    def test_move_within_chunk_keeps_refs_and_message(self):
        entry = (0, 42, (0.5 * CHUNK, 0.5 * CHUNK, 100.0), (0.0, 0.0, 0.0), 1024, 0)
        self.write("t.adt", build_refs_adt(mddf_entries=[entry], mcrf_doo={(0, 0): [0]}))
        msg = run(adt_tools.adt_edit_doodads(path="t.adt", unique_id=42, move_z=5.0))
        self.assertIn("unique_id=42", msg)
        self.assertIn("MCRF references are up to date", msg)
        data = (self.ws / "t.adt").read_bytes()
        entries, n_doo, _n_wmo = _mcrf_state(data, _mcnk_off(data, 0, 0))
        self.assertEqual((entries, n_doo), ([0], 1))

    def test_move_across_chunks_reuses_junk_slot_without_growth(self):
        entry = (0, 42, (0.5 * CHUNK, 0.5 * CHUNK, 100.0), (0.0, 0.0, 0.0), 1024, 0)
        self.write(
            "t.adt",
            build_refs_adt(
                mddf_entries=[entry], mcrf_doo={(0, 0): [0]}, mcrf_junk={(1, 0): [0xFFFF]}
            ),
        )
        before = (self.ws / "t.adt").read_bytes()
        msg = run(adt_tools.adt_edit_doodads(path="t.adt", unique_id=42, move_x=CHUNK))
        self.assertIn("MCRF refs updated", msg)
        after = (self.ws / "t.adt").read_bytes()
        self.assertEqual(len(after), len(before))
        entries, n_doo, _ = _mcrf_state(after, _mcnk_off(after, 1, 0))
        self.assertEqual((entries, n_doo), ([0], 1))
        entries, n_doo, _ = _mcrf_state(after, _mcnk_off(after, 0, 0))
        self.assertEqual((entries, n_doo), ([0], 0))

    def test_move_across_chunks_grows_mcrf_and_fixes_offsets(self):
        entry = (0, 42, (0.5 * CHUNK, 0.5 * CHUNK, 100.0), (0.0, 0.0, 0.0), 1024, 0)
        self.write(
            "t.adt",
            build_refs_adt(mddf_entries=[entry], mcrf_doo={(0, 0): [0]}, mcse={(1, 0): [160.0]}),
        )
        before = (self.ws / "t.adt").read_bytes()
        msg = run(adt_tools.adt_edit_doodads(path="t.adt", unique_id=42, move_x=CHUNK))
        self.assertIn("MCRF refs updated", msg)
        after = (self.ws / "t.adt").read_bytes()
        self.assertEqual(len(after), len(before) + 12)
        _tops, complete = adt_tools._walk_chunks(after)
        self.assertTrue(complete)

        target = _mcnk_off(after, 1, 0)
        self.assertEqual(
            struct.unpack_from("<I", after, target + 4)[0],
            0x80 + (8 + 580) + (8 + 435 + 13) + (8 + 52) + (8 + 4),
        )
        entries, n_doo, _ = _mcrf_state(after, target)
        self.assertEqual((entries, n_doo), ([0], 1))
        se_off, se_size = adt_tools._find_subchunk(after, target, "MCSE")
        self.assertIsNotNone(se_off)
        self.assertEqual(se_size, 52)

        mcin_off = next(off for name, off, _s in adt_tools._chunks(after) if name == "MCIN")
        for i in range(256):
            entry_off, entry_size = struct.unpack_from("<II", after, mcin_off + 8 + i * 16)
            mcnk = _mcnk_off(after, i % 16, i // 16)
            self.assertEqual(entry_off, mcnk)
            expected = struct.unpack_from("<I", before, mcin_off + 8 + i * 16 + 4)[0]
            if mcnk == target:
                expected += 12
            self.assertEqual(entry_size, expected)

    def test_fallback_when_offsets_unverifiable(self):
        entry = (0, 42, (0.5 * CHUNK, 0.5 * CHUNK, 100.0), (0.0, 0.0, 0.0), 1024, 0)
        self.write(
            "t.adt",
            build_refs_adt(
                mddf_entries=[entry], mcrf_doo={(0, 0): [0]}, zero_ofs_cvt=True
            ),
        )
        before = (self.ws / "t.adt").read_bytes()
        msg = run(adt_tools.adt_edit_doodads(path="t.adt", unique_id=42, move_x=CHUNK))
        self.assertIn("MCRF update skipped", msg)
        after = (self.ws / "t.adt").read_bytes()
        self.assertEqual(len(after), len(before))
        entries, n_doo, _ = _mcrf_state(after, _mcnk_off(after, 0, 0))
        self.assertEqual((entries, n_doo), ([0], 1))

    def test_move_outside_tile_reports_and_keeps_refs(self):
        entry = (0, 42, (0.5 * CHUNK, 0.5 * CHUNK, 100.0), (0.0, 0.0, 0.0), 1024, 0)
        self.write("t.adt", build_refs_adt(mddf_entries=[entry], mcrf_doo={(0, 0): [0]}))
        msg = run(adt_tools.adt_edit_doodads(path="t.adt", unique_id=42, move_x=16 * CHUNK))
        self.assertIn("moved outside this tile", msg)
        data = (self.ws / "t.adt").read_bytes()
        entries, n_doo, _ = _mcrf_state(data, _mcnk_off(data, 0, 0))
        self.assertEqual((entries, n_doo), ([0], 1))


class McrfWmoTests(WorkspaceTestCase):
    def test_wmo_bounds_crossing_updates_all_chunks(self):
        lo = (0.5 * CHUNK, 0.5 * CHUNK, 90.0)
        hi = (1.5 * CHUNK, 1.5 * CHUNK, 110.0)
        entry = (0, 7, (CHUNK, CHUNK, 100.0), (0.0, 0.0, 0.0), lo, hi, 0)
        self.write(
            "t.adt",
            build_refs_adt(
                modf_entries=[entry],
                mcrf_wmo={(0, 0): [0], (1, 0): [0], (0, 1): [0], (1, 1): [0]},
            ),
        )
        before = (self.ws / "t.adt").read_bytes()
        msg = run(adt_tools.adt_edit_wmos(path="t.adt", unique_id=7, move_x=CHUNK))
        self.assertIn("MCRF refs updated", msg)
        after = (self.ws / "t.adt").read_bytes()
        self.assertEqual(len(after), len(before) + 24)
        _tops, complete = adt_tools._walk_chunks(after)
        self.assertTrue(complete)
        for ix, iy in ((1, 0), (1, 1), (2, 0), (2, 1)):
            _entries, _n_doo, n_wmo = _mcrf_state(after, _mcnk_off(after, ix, iy))
            self.assertEqual(n_wmo, 1, f"chunk [{ix},{iy}] should reference the WMO")
        for ix, iy in ((0, 0), (0, 1)):
            _entries, _n_doo, n_wmo = _mcrf_state(after, _mcnk_off(after, ix, iy))
            self.assertEqual(n_wmo, 0, f"chunk [{ix},{iy}] should not reference the WMO")


class McseCheckTests(WorkspaceTestCase):
    def test_floating_emitter_warns(self):
        self.write("t.adt", build_refs_adt(mcse={(3, 3): [260.0, 160.0]}))
        report = run(adt_tools.adt_check(path="t.adt"))
        sound = [w for w in report["warnings"] if "sound emitter" in w]
        self.assertEqual(len(sound), 1)
        self.assertIn("chunk [3,3]", sound[0])

    def test_ground_emitter_silent(self):
        self.write("t.adt", build_refs_adt(mcse={(3, 3): [160.0]}))
        report = run(adt_tools.adt_check(path="t.adt"))
        self.assertEqual(report["warnings"], ["no problems detected"])


class WdlNoteTests(WorkspaceTestCase):
    def setUp(self):
        super().setUp()
        self.write("m_0_0.adt", build_refs_adt())

    def test_note_present_with_wdl(self):
        (self.ws / "m_0_0.wdl").write_bytes(b"\x00" * 16)
        result = run(map_batch_tools.adt_batch_terrain("*.adt", "shift", 2.0, confirm=True))
        self.assertEqual(result["files_saved"], 1)
        self.assertIn("wdl_sync_from_adt", result["wdl_note"])

    def test_note_absent_without_wdl(self):
        result = run(map_batch_tools.adt_batch_terrain("*.adt", "shift", 2.0, confirm=True))
        self.assertEqual(result["files_saved"], 1)
        self.assertNotIn("wdl_note", result)


class BatchObjectsMcrfTests(WorkspaceTestCase):
    def test_batch_move_reports_mcrf(self):
        entry = (0, 42, (0.5 * CHUNK, 0.5 * CHUNK, 100.0), (0.0, 0.0, 0.0), 1024, 0)
        self.write("m_0_0.adt", build_refs_adt(mddf_entries=[entry], mcrf_doo={(0, 0): [0]}))
        result = run(
            map_batch_tools.adt_batch_objects("*.adt", "doodads", 42, move_x=CHUNK, confirm=True)
        )
        self.assertEqual(result["files_saved"], 1)
        self.assertIn("MCRF refs updated", result["results"][0]["mcrf"])
