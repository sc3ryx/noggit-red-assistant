# WDT and WDL reference (wowdev.wiki WDT / WDL, verified against real files)

Primary sources: https://wowdev.wiki/WDT and https://wowdev.wiki/WDL.

## WDT — map definition (World/Maps/<map>/<map>.wdt)

One WDT per map. Declares which of the 64x64 tiles exist and map-wide flags.

- MVER: uint32 = 18.
- MPHD: flags uint32 (and uint32 lgtBits in modern):
  - 0x1: map has a global WMO (MODF with the whole-map object, e.g. instances).
  - 0x2: vertex shading on (MCNK shading colors) - WotLK+ maps.
  - 0x4: always set since 3.3.5 ("unk").
  - 0x8: big alpha / high-res holes semantics in modern clients.
  - Wrong MPHD flags are the classic cause of "Noggit opens nothing" or tiles loading
    with wrong alpha: a 3.3.5 WDT used for a modern map (or vice versa) breaks loading.
- MODF: global WMO placement (same 64-byte record as in ADT) when MPHD 0x1.
- 3.3.5: MAIN chunk - 64x64 entries of (flags uint32, asyncId uint32); flags bit 0x1 =
  tile exists (has ADT files).
- Modern split: MAOF (64x64 uint32 indexes into MAID; 0 = no tile), MAID (tile file ids),
  MAHB (borders), MAOI/MACO? extras; MAID entries point at root/_tex/_obj file set.

WDT facts for tools:
- If Noggit Red shows a map but tiles are "empty", the WDT/MAOF may not mark the tiles
  or the tile files are missing - check with locate_map_files / list_archive_contents.
- Tile naming <map>_<x>_<y>.adt: x = column, y = row in the 64x64 grid; a WDT listing
  tile (17, 24) corresponds to file <map>_17_24.adt.

## WDL — low-resolution heights (World/Maps/<map>/<map>.wdl)

Used for the far horizon (low-detail terrain seen at distance) and by some tools.

- MAOF-like MHDR index + MAOF: 64x64 uint32 offsets into the MARE area (0 = no data).
- MARE: per tile 17x17 int16 heights (overlapping border samples shared between tiles).
- MAMO? (rare): model references; MAAD? extras in modern files.
- 3.3.5 MARE heights are compressed: value = (int16 sample) with an offset table
  (MHDR MAOF layout) - converters recompute; hand edits are rare.

WDL facts for tools:
- WDL out of sync with ADT heights = visible "floating horizon" / mismatched distant
  terrain. The project tool wdl_sync_from_adt rewrites the affected MARE area from the
  edited ADT tiles; verify with wdl_info.
- Missing WDL file: modern clients tolerate it (horizon far below), 3.3.5 may render a
  black void at distance - copy/generate the WDL when delivering a full map.
