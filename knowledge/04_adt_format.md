# ADT (v18) format reference - what the agent's editing tools do

ADT files (World/Maps/<map>/<map>_<x>_<y>.adt) contain reversed-fourcc chunks: each chunk
in file is "MVER" stored as "REV M" (bytes reversed) + uint32 little-endian size + payload.

Two supported layouts:
- WotLK 3.3.5 unsplit: one file per tile with MCIN + 256 MCNK.
- Modern split ROOT (Noggit Red native save for Shadowlands/Retail/Forever projects):
  root file <map>_<x>_<y>.adt holds terrain (256 top-level MCNK chunks with REAL size
  fields, 0x80-byte header + MCVT/MCNR subchunks) and water (MH2O); MCIN does not exist.
  _tex (texture layers), _obj (M2/WMO placements) and _lod are separate files; their
  MCNK chunks have NO 0x80 header and are NOT edited by the tools - only the root file is.

Chunk layout (root):
- MVER (uint32 version = 18)
- MHDR: flags u32, offsets (relative to MHDR+0x14+... actually 'MDHM' data start): mcin,
  mtex, mhdr offsets to MTEX/MHWQ/MH2O/MCLQ/MTEX etc. with sizes; only used for
  lazy-loading, tools can walk chunks directly.
- MTEX: list of null-terminated texture path strings (used by MCLY textureId indexes).
- MH2O: modern water (structured: instances per chunk); MCLQ: legacy per-chunk water
  (also flagged in MCNK header flags).
- MCIN: 256 entries of 16 bytes: absolute offset of MCNK chunk in file, size, flags,
  asyncId. NOTE: MCNK chunk size field in the file is often 0 - always use MCIN sizes.
- MDDF: doodad (M2) placement entries, 36 bytes each: u32 nameId (index into MMID),
  u32 uniqueId, float position[3] (WoW coords: X, Y, Z), float rotation[3] (radians),
  u16 scale (1024 = 1.0), u16 flags.
- MODF: WMO placement entries, 64 bytes each: u32 nameId, u32 uniqueId, float position[3],
  float rotation[3], float lowerBounds[3], float upperBounds[3] (AABB), u16 flags,
  u16 doodadSet, u16 nameSet, u16 padding.
- MMID/MWID: name string offsets into MMDX/MWMO string blocks.

MCNK chunk (256 of them, indexed [row iy][column ix] by MCIN order in 3.3.5, sequential
top-level chunks in modern root):
- 8-byte chunk header ('KNCM' reversed + size: often 0 in 3.3.5, real in modern root)
  then a 0x80-byte header (identical layout in both variants):
  0x00 flags u32, 0x04 indexX u32, 0x08 indexY u32, 0x0C nLayers u32, 0x10 nDoodadRefs u32,
  0x14 ofsHeight (MCVT), 0x18 ofsNormal (MCNR), 0x1C ofsLayer (MCLY), 0x20 ofsRefs (MCRF),
  0x24 ofsAlpha (MCAL), 0x28 sizeAlpha (high bit 0x8000 = compressed), 0x2C ofsShadow
  (MCSH), 0x30 sizeShadow, 0x34 areaId u32, 0x38 nMapObjRefs u32, 0x3C holes u16,
  0x3E ? u16, 0x40 ReallyLowQualityTextureingMap u16[8], 0x50 predTex? u16, noEffectDoodad
  u16, 0x54 ?, 0x58 ?, 0x5C lowQualityTextureMap u32[2]?, 0x64 ?, 0x68 position float[3]
  (chunk origin, WoW coords), 0x74 objectId u32, 0x78 flags u32?, ...
- Sub-chunk offsets in the header are relative to the start of the MCNK header (i.e.
  mcnk_offset + 8 + value in common implementations). Sub-chunks follow: MCVT (145 floats:
  9x9 grid then 8x8 inner, heights relative to chunk position Y... value in MCVT is
  relative to the MCNK position's Z), MCNR (145*3 signed normals + padding), MCLY
  (16 bytes/layer: u32 textureId (MTEX index), u32 flags, u32 ofsAlpha (MCAL), u32
  effectId), MCAL, MCSH, MCSE (sound emitters), optional MCLQ (legacy water).
- Modern root MCNK: MCLY/MCAL/MCSH live in the _tex part; root usually has MCVT + MCNR
  (+ MCSE); in modern files MCNR carries a real size (448), not the 3.3.5 size=0 quirk.

WoW coordinate system / ADT math:
- tile row = floor(32 - y / 533.33333), tile col = floor(32 - x / 533.33333); 64x64 tiles,
  each 533.33333 world units, 16x16 chunks per tile (chunk = 33.33333 units).
- Height edits must keep border vertices of neighbouring tiles identical or seams appear.

Editing rules implemented by the agent's tools:
- All edits are performed in place on float/int fields only (sizes never change), so all
  offsets (MCIN, MHDR, header sub-chunk offsets) stay valid.
- Edits are written IN PLACE: the file keeps its original name; the previous version is
  auto-backed up (workspace backups/, restorable via restore_backup).
- After editing, verify with adt_check/adt_info and test in the game client before use.
- Supported for editing: 3.3.5 unsplit tiles AND modern split root files (terrain heights,
  seams, MCNK water flags). _tex/_obj/_lod parts are never edited. MH2O water geometry
  (levels/shape) is NOT writable - edit it in Noggit Red.

Texture layers, adding/deleting objects, adding chunks and MH2O water editing change chunk
sizes or require re-linking - do those in Noggit (or the ShadowWorld fork for modern),
not with the binary patch tools. The agent can: report map structure, raise/lower
terrain (whole tile, per chunk, or smooth dome/bowl), and move/rotate/scale/re-model
existing M2 and WMO placements by uniqueId (3.3.5 unsplit; in split maps placements
live in the _obj part and are not writable).
