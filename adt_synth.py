"""Synthetic WotLK 3.3.5 ADT builder (used by the /api/testmap endpoint)."""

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


def build_testmap() -> bytes:
    """One flat test tile at map coordinates (32, 32), height 50, valid chunk positions."""

    def chunk_pos(ix: int, iy: int) -> tuple[float, float, float]:
        return (
            (32 - 32) * TILE_SIZE - ix * CHUNK_SIZE,
            (32 - 32) * TILE_SIZE - iy * CHUNK_SIZE,
            100.0,
        )

    return build_adt(height=50.0, chunk_pos=chunk_pos)
