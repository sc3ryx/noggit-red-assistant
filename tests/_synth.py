"""Synthetic WotLK 3.3.5 ADT builder for tests (no external dependencies)."""

import struct

TILE_SIZE = 533.33333
CHUNK_SIZE = TILE_SIZE / 16


def chunk(name: str, payload: bytes) -> bytes:
    return name.encode("ascii")[::-1] + struct.pack("<I", len(payload)) + payload


def build_adt(
    height: float = 50.0,
    chunk_pos=None,
    mclq_chunks=(),
    flag_chunks=(),
    chunk_heights=None,
    mtex=(),
    mcly_chunks=None,
    mddf_entries=(),
    mmdx_names=(),
) -> bytes:
    """Build a minimal but structurally valid 3.3.5 unsplit ADT:
    MVER + MHDR + MCIN (256 entries) + 256 MCNK (header + MCVT [+ MCLQ])."""
    mcnk_bodies = []
    for i in range(256):
        ix, iy = i % 16, i // 16
        header = bytearray(0x80)
        flags = 0x40
        if (ix, iy) in flag_chunks:
            flags |= 0x4
        struct.pack_into("<I", header, 0, flags)
        struct.pack_into("<II", header, 4, ix, iy)
        pos = chunk_pos(ix, iy) if chunk_pos else (0.0, 0.0, 100.0)
        struct.pack_into("<fff", header, 0x68, *pos)
        # ofsHeight (0x14) points at MCVT relative to the MCNK chunk start
        # (8-byte magic + 0x80 header), same convention as real 3.3.5 files.
        struct.pack_into("<I", header, 0x14, 8 + 0x80)
        subs = bytearray()
        values = chunk_heights(ix, iy) if chunk_heights else [height] * 145
        subs += chunk("MCVT", struct.pack("<145f", *values))
        if mcly_chunks and (ix, iy) in mcly_chunks:
            subs += chunk(
                "MCLY",
                b"".join(struct.pack("<IIII", t, 0, 0, 0) for t in mcly_chunks[(ix, iy)]),
            )
        if (ix, iy) in mclq_chunks:
            wmin, wmax = mclq_chunks[(ix, iy)]
            subs += chunk("MCLQ", struct.pack("<ff", wmin, wmax) + b"\x00" * (8 + 81 * 8 + 64))
        mcnk_bodies.append(bytes(header) + bytes(subs))

    prefix = chunk("MVER", struct.pack("<I", 18)) + chunk("MHDR", bytes(64))
    if mtex:
        prefix += chunk("MTEX", "\x00".join(mtex).encode() + b"\x00")
    if mmdx_names:
        mmdx_payload = bytearray()
        mmid_entries = []
        for name in mmdx_names:
            mmid_entries.append(len(mmdx_payload))
            mmdx_payload += name.encode() + b"\x00"
        prefix += chunk("MMDX", bytes(mmdx_payload))
        prefix += chunk("MMID", struct.pack(f"<{len(mmid_entries)}I", *mmid_entries))
    mcin_size = 256 * 16
    base = len(prefix) + 8 + mcin_size
    mcin_entries = bytearray()
    running = 0
    for body in mcnk_bodies:
        mcin_entries += struct.pack("<IIII", base + running, 0, 0, 0)
        running += 8 + len(body)
    mcnk_payload = b"".join(chunk("MCNK", b) for b in mcnk_bodies)
    tail = b""
    if mddf_entries:
        tail += chunk(
            "MDDF",
            b"".join(
                struct.pack("<II6fHH", e[0], e[1], *e[2], *e[3], e[4], e[5])
                for e in mddf_entries
            ),
        )
    return prefix + chunk("MCIN", bytes(mcin_entries)) + mcnk_payload + tail


def build_split_root(
    height: float = 50.0,
    chunk_pos=None,
    with_maid: bool = False,
    chunk_heights=None,
) -> bytes:
    """Build a modern split ADT ROOT file (Noggit Red native save):
    MVER + MHDR [+ MAID] + 256 top-level MCNK chunks with real size fields,
    each MCNK = 0x80 header + MCVT + MCNR (real size), no MCIN."""
    mcnk_payload = bytearray()
    for i in range(256):
        ix, iy = i % 16, i // 16
        header = bytearray(0x80)
        struct.pack_into("<I", header, 0, 0x40)
        struct.pack_into("<II", header, 4, ix, iy)
        pos = chunk_pos(ix, iy) if chunk_pos else (0.0, 0.0, 100.0)
        struct.pack_into("<fff", header, 0x68, *pos)
        values = chunk_heights(ix, iy) if chunk_heights else [height] * 145
        subs = chunk("MCVT", struct.pack("<145f", *values))
        subs += chunk("MCNR", bytes(448))
        mcnk_payload += chunk("MCNK", bytes(header) + bytes(subs))
    data = chunk("MVER", struct.pack("<I", 18)) + chunk("MHDR", bytes(64))
    if with_maid:
        data += chunk("MAID", b"\x00" * 8)
    return data + bytes(mcnk_payload)


def mcnk_offsets_by_index(data: bytes) -> dict[tuple[int, int], int]:
    import adt_tools

    return {
        (struct.unpack_from("<II", data, off + 8 + 4)): off
        for off in adt_tools._mcnks(data)
    }


def mcvt_values(data: bytes, mcnk_off: int) -> list[float]:
    import adt_tools

    cvt_off, _ = adt_tools._find_subchunk(data, mcnk_off, "MCVT")
    return list(struct.unpack_from("<145f", data, cvt_off + 8))


def mcnk_flags(data: bytes, mcnk_off: int) -> int:
    return struct.unpack_from("<I", data, mcnk_off + 8)[0]


def build_mh2o(chunk_layers: dict[tuple[int, int], list[dict]]) -> bytes:
    """Build an MH2O chunk (wowdev ADT/v18): 256 directory entries (u32 ofs_instance,
    u32 layer_count, u32 ofs_attributes) + 24-byte instances + exists bitmaps.
    Offsets are relative to the MH2O data start. Pass to e.g. build_split_root(...) + build_mh2o(...)."""
    dir_size = 256 * 12
    directory = bytearray(dir_size)
    instances = bytearray()
    for (ix, iy), layers in chunk_layers.items():
        idx = ix + iy * 16
        struct.pack_into("<III", directory, idx * 12, dir_size + len(instances), len(layers), 0)
        for spec in layers:
            instances += struct.pack(
                "<HHffBBBBII",
                spec.get("liquid_type", 13), spec.get("lvf", 0),
                spec.get("min", 90.0), spec.get("max", 90.0),
                spec.get("x", 0), spec.get("y", 0), spec.get("w", 8), spec.get("h", 8),
                0, 0,
            )
    bitmap_area = dir_size + len(instances)
    bitmaps = bytearray()
    for (ix, iy), layers in chunk_layers.items():
        idx = ix + iy * 16
        ofs_inst, count, _ = struct.unpack_from("<III", directory, idx * 12)
        for n, spec in enumerate(layers):
            ofs_exists = bitmap_area + len(bitmaps)
            bitmaps += struct.pack("<Q", spec.get("exists", 0xFFFFFFFFFFFFFFFF))
            struct.pack_into("<I", instances, (ofs_inst - dir_size) + n * 24 + 16, ofs_exists)
    return chunk("MH2O", bytes(directory) + bytes(instances) + bytes(bitmaps))
