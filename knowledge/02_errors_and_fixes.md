# Noggit / WoW map errors - catalog (symptom, cause, fix)

Compiled from GitHub issues (wowdev/noggit3, azerothcore/noggit todo lists, forks),
wowdev.wiki Client Error Analysis, modcraft.io and ownedcore forum threads.

## Client crashes on loading a map/tile
- "Failed to get terrain height" / crash loading one specific ADT: MCNK position in the
  header disagrees with the ADT's real coordinates (broken mcnk.position vs tile coords).
  Fix by re-saving that tile in Noggit, or restore from backup.
- Crash right after replacing ADTs with water copied by external tools (CopyWater etc.):
  liquid data (MH2O vs MCLQ) does not match the MCNK flags. Fix: edit water in Noggit
  itself, or fix flags; do not mix water tools from different client versions.
- Crash when approaching one ADT from another (only after an edit): border vertices of
  neighbouring chunks do not match -> seam/hole; Noggit ground brushes write shared border
  vertices, external tools often do not.
- Crash with specific WMOs when object rendering is on: known bad WMO rendering crashes;
  update editor version or remove the object.
- Copy object -> delete source -> paste crashes old Noggit versions: clipboard held a
  freed model; fixed in newer builds - update.
- Crash no matter what on entering an area after moving client files: corrupted MPQs
  (partial copy). Fix: re-extract a clean 3.3.5a Data folder.
- Missing texture files referenced by ADTs after deleting map folders from the client
  Data: restore the folders/MPQs or remove references.

## Visual corruption
- Spikes / holes / "small line on the border where you can look through the ground":
  border vertex mismatch between adjacent ADTs (see above) - fix by flattening across the
  border inside Noggit or by re-importing consistent heights.
- Textures broken / weird alpha: MCNK flags say alphamap is "fixed" 4444 but data is not
  (format mismatch). Re-save the tile in a current editor.
- Shadow artifacts: chunk shadow data (MCSH) mismatch, historically happened when clearing
  shadows; re-paint or clear shadows in a current editor.
- ReallyLowQualityTexture1xxx client errors: ADT MCNK ReallyLowQualityTextureingMap
  references a texture layer that does not exist; caused by some Noggit versions, broken
  and fixed repeatedly. Fix by re-saving the tile with a current editor.
- Fish/mushroom type models render wrong, spikes all over screen: model-specific renderer
  issues in old builds; update the editor.

## Saving / conversion
- "Second save leads to crash but ADT is fine": old version quirk; file is written, update
  Noggit if it reproduces.
- Save fails or objects disappear after reopen: UID problems - run UID fix; on save of an
  ADT all UIDs get recalculated in this and all surrounding ADTs.
- Converted map crashes modern client: missing Map.db2/DB2 rows, wrong rootWDTFileDataID,
  WDT/WDL generated from an incomplete ADT set (extract ALL ADTs of the map into the
  upconverter input dir), or unresolved file name -> FileDataID mappings.
- Client loads but map is invisible/void: WDT flags/ADT presence mismatch; check WDT tile
  offsets vs actual ADT filenames.
- Liquid missing after upconversion: MH2O not converted for those tiles; re-save water in
  the target version's editor (ShadowWorld fork) or re-run converter after fixing flags.

## Editor will not start / misc
- Noggit will not run when the WoW folder is read-only or rights are wrong: run from a
  writable copy; check logfile for config problems (Noggit reports config problems there).
- Selection stops working after window resize (old builds): restart or update.
- Editing brush speed slider could crash old builds after ~5 minutes: update editor.
- bindless-render build (noggit_bindless.exe) fails on old hardware/RenderDoc: use the
  normal build.
- Where do saves go: ProjectPath in Noggit.conf; set a new project folder per map.
- Lighting flicker / skybox changes without warning: WMO-related lighting quirk in old
  builds; modern forks improved lighting.

## Diagnostics workflow (use with the agent's tools)
1. Run `adt_check` on the failing ADT: verifies MVER, MCNK count (must be 256), MCVT
   presence, layer count, water flags, header position vs tile coordinates.
2. Compare `adt_info` output of a broken tile with a known-good neighbouring tile.
3. Never edit the original: all editing tools write a `_edited.adt` copy - diff sizes and
   re-check before replacing the original (keep a backup!).
4. If a tile cannot be parsed at all (not 3.3.5 unsplit format), it may be a modern split
   ADT (root/_tex/_obj parts) - use ShadowWorld Noggit Red Modern for those, see
   03_modern_927_and_conversion.md.
