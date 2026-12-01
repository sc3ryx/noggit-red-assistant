# ADT chunks — detailed reference (wowdev.wiki ADT/v18, verified against real files)

Primary source: https://wowdev.wiki/ADT/v18 (blocked for bots in some regions — content
below cross-checked with real 3.3.5 and 9.2.7 files by the project tools).

Common chunk framing: reversed fourcc + uint32 LE size + payload. Fourcc is stored
byte-reversed in file ("MVER" -> bytes "REV M").

## Top-level chunks (3.3.5 unsplit and modern root)

- MVER: uint32 = 18 for both 3.3.5 and modern. A different value means a foreign or
  corrupted file - refuse to edit.
- MHDR: uint32 flags + 8 offset/size pairs (MCIN, MTEX, MDDF, MODF, MH2O, MH2O extra,
  MTFX, offto-MH2O). Offsets are informational; robust tools walk chunks sequentially.
- MCIN (3.3.5 only): 256 entries x 16 bytes: uint32 MCNK offset, uint32 size, uint32
  flags, uint32 asyncId. Sizes in the MCNK chunk header are often 0 in 3.3.5 - always
  take the size from MCIN. Missing MCIN in a file claiming to be 3.3.5 = corruption.
- MTEX: null-terminated texture path strings, referenced by index from MCLY textureId.
- MH2O: modern water (see MH2O section). MCLQ: legacy water (see MCLQ section).
- MDDF: doodad (M2) placements, 36 bytes each: nameId (index into MMID), uniqueId,
  position float[3], rotation float[3] (radians), uint16 scale (1024 = 1.0), uint16 flags.
- MODF: WMO placements, 64 bytes each: nameId, uniqueId, position, rotation,
  lowerBounds[3], upperBounds[3], uint16 flags, uint16 doodadSet, uint16 nameSet, pad.
- MMID / MWID: uint32 offsets into MMDX / MWMO string blocks.
- MFBO (3.3.5+): flight box limits - 2 planes x 9 int16 points. Corrupt MFBO can cause
  client falling-through-map; do not remove blindly.
- MCRD / MCRW (Cataclysm+): doodad/WMO root references for split files.

## Modern split layout (9.2.7 / Noggit Red native)

- Root file <map>_<x>_<y>.adt: terrain only - 256 top-level MCNK chunks with REAL size
  fields (no MCIN), 0x80-byte MCNK header + MCVT/MCNR subchunks, plus MH2O water.
- _tex file: texture layers (MCLY/MCAL/MCSH, MTX?); MCNK chunks there have NO 0x80 header.
- _obj file: M2/WMO placements (MDDF/MODF moved here); not writable by binary patching.
- _lod: level-of-detail data; never edited.
- Same tile = same file stem across root/_tex/_obj; a root without its _obj part renders
  a tile without objects (common conversion symptom).

## MCNK header (0x80 bytes, identical layout in both layouts)

0x00 flags u32, 0x04 indexX, 0x08 indexY, 0x0C nLayers, 0x10 nDoodadRefs,
0x14 ofsHeight (MCVT), 0x18 ofsNormal (MCNR), 0x1C ofsLayer (MCLY), 0x20 ofsRefs (MCRF),
0x24 ofsAlpha (MCAL), 0x28 sizeAlpha (bit 0x8000 = compressed), 0x2C ofsShadow (MCSH),
0x30 sizeShadow, 0x34 areaId, 0x38 nMapObjRefs, 0x3C holes u16, 0x3E ?,
0x40 ReallyLowQualityTextureingMap u16[8], 0x50 predTex?, noEffectDoodad, 0x54/0x58/0x5C
lowQualityTextureMap, 0x64 ?, 0x68 position float[3] (chunk origin, WoW coords),
0x74 objectId, 0x78 flags2.

Known MCNK flags: 0x1 has MCSH, 0x2 has MCLQ (legacy), 0x4 has MCVT+MCNR? (always),
0x40 water/liquid related (legacy), 0x8000 ??? - flag semantics differ per version;
tools only read them, adt_fix_water_flags aligns legacy water flags with actual data.

Sub-chunk offsets in the header are relative to MCNK start + 8 (chunk header).
Sub-chunks: MCVT, MCNR, MCLY, MCAL, MCSH, MCSE, optional MCLQ.

## MCVT (heights)

145 floats: 9x9 outer grid then 8x8 inner grid. Values are RELATIVE to the MCNK
position Z (header 0x68). Chunk is 33.33333 world units; vertex spacing 33.33333/8.
Border vertices (outer rows 0/8, columns 0/8) must match the neighbouring chunk/tile
exactly or seams appear. Corrupt case: heights not relative to chunk Z (absolute values
written by a broken tool) -> terrain exploding to the sky.

## MCNR (normals)

145 normals x 3 signed bytes + 3 padding bytes per vertex group; 3.3.5 size field is 0
(quirk), modern root carries real size 448. Normals do not need recomputation after
height edits (renderer interpolates), but wildly wrong normals show as flat lighting.

## MCLY (texture layers) / MCAL / MCSH

- MCLY: 16 bytes per layer: textureId (MTEX index), flags, ofsAlpha (MCAL), effectId.
  Layer 0 is the base (no alpha). Flags: 0x200 use alpha, 0x80 compressed alpha... -
  semantics version-dependent; stored in _tex part in modern files.
- MCAL: alpha maps 64x64 (4096 bytes) or compressed (sizeAlpha high bit 0x8000).
  wowdev Client Error Analysis lists "alpha 4444 mismatch" as a client crash cause:
  a 3.3.5 alpha layout pushed into a modern client without conversion crashes it.
- MCSH: shadow map 64x64 (0x800 bytes / 2048 when compressed bit).

## MH2O (modern water, 3.3.5+ and all later clients)

Per chunk (256 entries): uint32 offset into the MH2O data area (0 = no water in chunk).
Instance record per chunk: uint16 liquidType (LiquidType.dbc/db2 row; 0 water), uint16
flags (0x1 fishable, 0x2 shared, others rare), float minHeight, float maxHeight,
uint8 x_offset, y_offset, width, height (sub-rectangle of the 8x8 chunk grid), then
bitmask uint32 exists (which of the 64 cells have liquid) and optional per-vertex
heights bitmap + floats on a 9x9 grid (S_HTiles).

Key facts for tools:
- Water geometry (heights, masks) lives here in modern maps; editing it means
  re-serializing variable-size data -> NOT implemented by binary patch tools; edit in
  Noggit Red, then reconvert.
- Flags and legacy-flag consistency ARE editable (adt_fix_water_flags): a mismatch
  between MCNK legacy water flag and real MCLQ/MH2O presence makes water invisible or
  crashes the client (wowdev.wiki Client Error Analysis: MCLQ/MH2O flag mismatch).
- liquidType 0 with non-water LiquidType expectations renders nothing: check
  LiquidType.dbc/db2 row exists in the target client.
- MCLQ and MH2O both present is legal in 3.3.5 (MH2O wins in modern clients) but
  converters may duplicate water - a classic "double water / invisible water" source.

## MCLQ (legacy water, pre-WotLK primary)

Per MCNK when header flag set: uint16 liquidType + uint16 flags, float minHeight,
float maxHeight, then 9x9 heightmap floats + 8x8 flags bitmap (0x8 = green lava etc.).
3.3.5 Noggit writes MCLQ or MH2O; modern clients read MH2O only.

## Version differences (do not mix!)

- 3.3.5 unsplit: MCIN present, MCNK size often 0, MCLQ common, MDDF/MODF in the file.
- Modern root: no MCIN, real MCNK sizes, MH2O only, placements in _obj, textures in _tex.
- A tool that assumes one layout for all versions corrupts the other. The project tools
  detect the layout first (adt_detect_format) and refuse foreign layouts.
