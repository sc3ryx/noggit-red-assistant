# Noggit Red FAQ and known error catalog

## Installation and launch
- Noggit Red needs a modern GPU driver and OpenGL; a black screen on launch is almost always driver-related.
- Project Path must point to a FOLDER (unpacked patch folder or TSWoW assets dir), never to a .MPQ archive.
- Client Path must contain wow.exe (the 3.3.5 client for Noggit Red).
- If the map list is empty: the client's Data folder is missing the base MPQs, or the project path has no WDT.

## Terrain problems
- Cracks/tears at tile borders = seam: shared border vertices stored twice and drifted apart; fix by averaging border vertices (adt_fix_seams) or by editing both tiles consistently in Noggit.
- Distant mountains/water look wrong after an edit = stale WDL; regenerate it (Editor menu > Generate new WDL) or wdl_sync_from_adt.
- "Falling through the world" in game = server vmaps/mmaps outdated or ADT saved with broken MCVT; re-run extractors, then adt_check.
- Spiky/missing terrain in game = MCVT heights out of client tolerance or corrupt MCIN offsets; adt_check detects bad chunk tables.

## Texturing problems
- Black or pink terrain in the client = missing texture layer for the low-quality distance texture, or BLP saved as 4444 alpha where the client expects 8888.
- Cannot paint a 5th texture = 4 layers per chunk limit; use the Swap tool to replace an existing layer.
- Textures look blurry up close = low-resolution BLP; repack the source PNG at higher resolution.

## Object problems
- Object floats/sinks after moving = reposition and re-save; check that the object was moved with the gizmo, not by editing MDDF/MODF position alone (the editor recalculates AABB).
- "UID out of range" or disappearing objects = UID scheme mismatch; pick "Get max UID" when opening unedited maps and never mix schemes.
- WMO crashes on save = known historical Noggit bug with WMO extents; update Noggit Red to the latest release before reporting.
- Multi-select fails = Drag Selection Depth too low; set it above 100 (e.g. 2000).

## Water problems
- Water invisible in the client = MH2O/MCLQ conflict inside one chunk; strip the legacy MCLQ or fix flags (adt_check reports the conflict).
- Water at wrong height after terrain edit = water level is per-chunk and does not follow terrain; adjust in the water editor.

## Crashes and logs
- Client crashes on entering a zone: missing/broken ADT in the map folder, bad DBC entries, or water flag mismatch; check the crash log module and any .adt/.wdl names in it (analyze_crash_log does this).
- Noggit crashes on save: usually an ADT with more than 4 texture layers or a broken WMO placement; run adt_check on the tile.
- "Assertion failed" in Noggit = often an unsupported ADT version or a file saved by a newer fork; do not mix files between Noggit Red and modern forks for the same client version.

## 9.2.7 / modern conversion errors (from user reports)
- Upconverter fails with liquid errors: enable/disable the liquid data option and re-run; some MCLQ-only chunks need manual water rebuild.
- Textures missing after conversion: run TextureBundler / list modern texture items; old BLP paths do not exist in modern clients.
- Models missing: M2/WMO versions differ; replace with modern equivalents or re-export via wow.export.
- Map loads but is invisible: WDT flags or Map.dbc internal name mismatch between client and server.
