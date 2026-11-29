# Modern WoW map editing, Shadowlands 9.2.7, and 3.3.5 -> modern conversion

## ShadowWorld Noggit Red Modern (the 9.2.7-capable Noggit fork)
GitHub: Jedert-ShadowWorld/ShadowWorld-Noggit-Red-Modern (forks/mirrors: rp-s-tech/Noggit,
madmankev/ShadowWorld-Noggit-Modern, neily2nd/...). Community: ShadowWorld Discord
(discord.gg/sgsRdfDWkD). Noggit Red prebuilt binaries: Noggit Discord (discord.gg/NqvM3xE5uS).

- One Windows x64 executable with project targets: **WotLK, Shadowlands 9.2.7,
  Retail 12.1, Forever 1.60.x**. Pick the target when creating the project.
- Reads modern client data directly via CASC (`_retail_` path detection via .build.info).
- Terrain edits and M2/WMO placements save in the **native modern format** (split ADTs:
  root/_tex/_obj/_lod parts) for Shadowlands/Retail/Forever; WotLK saves WotLK format.
- Saves are NOT cross-version conversion: a Shadowlands project stays Shadowlands.
  Two-way WotLK<->modern conversion is planned, not implemented.
- Up to **16 texture layers per chunk**; alphamap PNG import/export for layers 1-15
  (chunk must already contain the layer; base layer has no alphamap).
- Native DB2 writes (v1.4.3+): modern map creation edits native `Map.db2`; area, trigger,
  light, ground effect, music and ambience edits write modern DB2 tables (WDC3/WDC4/WDC5
  layouts handled with DBD definitions; WDC4 routed through the WDC5 reader).
- "Review and fix UIDs..." (Retail): lists broken placements, removes them with backups
  and a report, rebuilds UIDs/bounds/tile references; full-map repair transfers LOD and
  instance data across tiles.
- Known-save history: v1.4.3 SaveFix - Shadowlands split-ADT saving accepts OBJ1 layouts
  without optional MLDL/MLFD chunks including empty object lists; parts staged before
  replacement with rollback on failure; 36 Hillsbrad OBJ1 regression tests. v1.4.4 -
  MTXP/MHID height-texture metadata retained on layer edits; texture-only modern saves
  preserve original OBJ0/OBJ1 when placements unchanged. v1.4.6 - Retail rendering fixes
  and deferred derived map generation (maptextures in world/maptextures/<map>/, terrain
  LOD height updates, closure of obsolete LOD holes); legacy split maps without terrain
  LOD no longer wait forever for a nonexistent asset.
- Limits: some modern materials/lighting/particles/liquids/WMO variants render differently
  from the client; unknown DB2 layouts and unresolved encrypted sections fail visibly;
  always keep backups and verify saves in the matching client.

## MapUpconverter (3.3.5 -> 7.3.5 / 8.3.x / 9.2.x)
GitHub: ModernWoWTools/MapUpconverter (Marlamin). GUI on Windows (MapUpconverterGUI.exe)
or settings.json + MapUpconverter.exe; target `"targetVersion": 735 | 830 | 927`.

Key settings (all keys must be present):
- inputDir: folder with the 3.3.5 ADTs (e.g. inside the Noggit project dir);
- outputDir: converted output; mapName: map name (WDT naming etc.);
- generateWDTWDL: true for fully custom maps; when regenerating WDT/WDL of an existing
  map, extract ALL ADTs of the map into inputDir first or the WDT breaks;
- rootWDTFileDataID: set when overwriting an existing WDT id (needed for Epsilon);
- convertOnSave: true = watch inputDir and convert on every Noggit save for quick
  in-game previews (run once with false first - required for first generation);
- clientRefresh/casRefresh/mapID: experimental in-client refresh via external DLL;
- exportTarget: "Generic" or "Epsilon" (epsilonDir/epsilonPatchName), Arctium patching via
  arctiumDir/arctiumPatchName; mapID: for client refresh mode, default -1;
- lightBaseIntensity (default 1.25) / lightBaseAttenuationEnd (7.5) / useAdvancedLightConfig.
- Adds height texturing info (MTXP), filename->FileDataID conversion, WDT/WDL generation,
  optional Epsilon patch updates.

## Typical 3.3.5 -> 9.2.7 pipeline
1. Edit the map in Noggit Red (WotLK project, 3.3.5 ADTs).
2. Run MapUpconverter once (convertOnSave=false, targetVersion=927) to produce modern
   ADT/WDT/WDL; then optionally switch convertOnSave=true to convert on every save.
3. Inject with Epsilon or Arctium patch (exportTarget/patch names), refresh the client.
4. Verify terrain, objects and water in the 9.2.7 client before distributing.
Common failure points: incomplete ADT set in inputDir (broken WDT), missing
rootWDTFileDataID when overwriting an official WDT, DB2 (Map.db2) rows not created for a
new map id, water MH2O conversion gaps, filename->FileDataID misses for custom assets.

## Modern formats in one paragraph
Modern (Cata+) ADTs are split into root (terrain metadata, objects), _tex (texture layers,
MTXP height texturing), _obj (M2/WMO placements) and optional _lod files; MCIN is gone and
MCNK in tex/obj parts has no 0x80-byte header. Databases are DB2 (WDC3/WDC4/WDC5) with
layout-hash-selected DBD definitions. Custom assets are addressed by FileDataID, not
filenames; custom maps need patch delivery (Epsilon/Arctium) because clients read data
from CASC, not loose MPQs.
