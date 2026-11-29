# Noggit Red - practical guide (3.3.5a and modern targets)

Noggit Red (Prophecy RP fork, GitLab: prophecy-rp/noggit-red) is the actively developed
World of Warcraft map editor for 3.3.5, with active development toward 9.1.5 functionality.
Noggit Green (Marlamin) is a parallel fork with chunk moving and working Lua scripts;
Noggit Red has undo/redo and position/rotation gizmos. ShadowWorld Noggit Red Modern
adds Shadowlands 9.2.7 / Retail / Forever targets (see 03_modern_927_and_conversion.md).

## Project setup
- Noggit needs a 3.3.5a clientData path: a clean 3.3.5a client Data folder (MPQs intact).
- Project path: Noggit.conf line `ProjectPath = <folder>`; saves write ADTs into
  `<ProjectPath>\World\Maps\<MapName>\`. Use a fresh project folder per map.
- Custom maps need: World\Maps\<map>\<map>.wdt, _<x>_<y>.adt tiles, World\Minimaps\<map>\,
  a Map.dbc/Map.db2 row and AreaTable entries for new areas; server extractors (map.exe/maps
  and vmaps/mmaps extractors) rebuild navmesh after edits.
- Never edit files directly inside the game client Data MPQs; work in the project folder.

## Terrain
- Sculpt/raise/lower, flatten, blur, ridge brushes; Shift+right drag lowers in many layouts.
- Chunk borders: vertices shared between two ADTs must match or a thin see-through seam line
  appears at tile borders (classic bug, see 02_errors_and_fixes.md).
- Ground effect texture (dirt/footstep sounds) comes from the ground effect texture ID of the
  top texture layer.
- WDL (low-res LOD / distant mountains) must be regenerated when terrain changes far enough;
  up-to-date tooling handles this on upconvert or via map editing forks.

## Texturing
- 3.3.5: up to 4 texture layers per chunk (base + 3 with alpha); ShadowWorld modern fork:
  up to 16 layers per chunk (client acceptance still varies).
- Layers: base layer has no alphamap; higher layers blend via alpha. Paint with brush,
  Switch texture tool picks the texture under cursor, fill chunk paints whole chunk.
- Alphamap PNG import/export (layers 1-15 in ShadowWorld fork) - the chunk must already
  contain that texture layer.
- Big blobby seams or stretched textures = wrong tex unit look / texture size issues;
  use 512x512 or 1024x1024 tiling textures.

## Objects (M2 / WMO)
- Place models from listfile (search by path, e.g. "tree" or "ironforge"), duplicate with
  Ctrl+C / paste Ctrl+V, rotate/scale via gizmo or modifiers, snap to ground.
- UID discipline: every object placement in a map must have a globally unique ID; after
  manual ADT copying or external editing, run the UID fix so UIDs are recalculated in this
  and all surrounding ADTs, otherwise objects disappear or the client crashes.
- Big WMOs (Stormwind-size) span several ADTs; after insert/move/delete the editor must
  mark and load all tiles they touch - if an object vanishes on tile reload, check UIDs
  and tile references.

## Liquids
- 3.3.5 chunks store water either as MH2O (new) or MCLQ (legacy); flags in the MCNK header
  control which one the client reads. Tools that copy water between ADTs (e.g. CopyWater)
  have crashed clients when the replaced ADTs' flags did not match the stored liquid type.

## Saving and pitfalls
- Save often; keep manual backups of the whole map folder before big operations - several
  editor releases historically had save bugs (see 02_errors_and_fixes.md).
- "Save tile" writes the ADT; "save all" writes every modified tile. Closing without saving
  loses only unsaved edits.
- After adding new ADTs to a map, regenerate WDT/WDL (MapUpconverter with
  generateWDTWDL=true extracts ALL ADTs of the map into inputDir first, otherwise the
  WDT will only reference the new tiles and break the map).
- Noggit Lua scripting (noggit3): script brushes and bulk object operations; recent mainline
  releases broke some iteration script functions (verts, chunks, models, tex units) - check
  the migration guide when upgrading.
