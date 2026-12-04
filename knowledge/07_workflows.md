# Full map creation and editing workflows

## Creating a brand-new map for WotLK 3.3.5
1. Create the map entry in Map.dbc: unique map ID, internal name (directory name), displayed name, map type (0 = world), and set the WDT file reference.
2. Create the WDT: a 64x64 table (MAOF) marking which ADT tiles exist; Noggit Red can generate a blank WDT when you create a new map project.
3. In Noggit Red: set Project Path to an unpacked patch folder (data/custommaps/YourMap for example); Client Path to the folder containing wow.exe. When opening an unedited map choose the "Get max UID" UID scheme.
4. Sculpt terrain: Raise/Lower (Shift/Ctrl + LMB), Smooth (Shift/Ctrl + LMB), flatten tool; brush parameters: Type (falloff formula), Radius, Inner Radius, Speed.
5. Paint textures: Texture Painter (Shift + LMB); max 4 layers per chunk; Ctrl + LMB shows the chunk's layers; Swap tool replaces a full layer.
6. Import heightmaps: per-tile PNGs named after the tile (via GIMP/TexturemapTiler/Gaea), Editor menu > Global > Import with height multiplier. Wrong tile-name pattern is the common failure (e.g. "vColor" vs "vcol").
7. Water: water editor per chunk; WotLK uses MH2O (new) and legacy MCLQ - mixing flags wrong causes client crashes.
8. Place objects: Asset Browser, Ctrl + V to place selected asset; M2 can be scaled, WMO cannot; duplicate with Ctrl+C/Ctrl+V; delete with Del; set Drag Selection Depth >100 (e.g. 2000) for multi-select.
9. Save with Ctrl+S (clears undo buffer); save the WDL (Editor menu > Generate new WDL) so distant terrain shadows match.
10. For the game client: pack the map files into patch-4.MPQ/patch-5.MPQ (or an unpacked patch folder); for servers: run the map/vmap/mmap extractors and copy the produced folders (maps, vmaps, mmaps, dbc) to the core. The assistant automates this with install_map_to_client: give it the client folder once and it writes a custom patch-4..9.MPQ (edited ADT/WDT/WDL plus colored M-key world map textures map<x>_<y>.blp rendered from the edited terrain), saves a <map>_worldmap.png preview, tracks its own patches with a noggit-assistant-patch-N.json sidecar and never touches foreign patches or the server database. Modern (CASC) clients get MapUpconverter steps instead.
11. Add AreaTable.dbc entries for new zones, Light.dbc for lighting, LiquidType.dbc for custom water; without an AreaTable entry the minimap/zone name will be broken.

## Editing an existing (converted) map
- Always work on copies; keep backups. Noggit Red saves unsplit ADTs; after editing check the tiles with adt_check before shipping.
- After terrain edits near tile borders run seam checks (adt_check_seams/adt_fix_seams) - mismatched border vertices create visible cracks and can crash older clients.
- After ANY terrain change: re-run server extractors; a stale WDL shows broken distant cliffs/water (fix with wdl_sync_from_adt).

## Reshaping terrain to match a screenshot / reference ("сделай гору как ...")

MANDATORY multi-tile rule: a natural landform almost never fits one ADT. Before ANY edit determine the full set of tiles under the landform from the reference itself (map_preview of the 3x3 neighbourhood around the first guess + describe_screenshot landmarks), and carry EVERY step below out on ALL of them. Editing only one tile leaves half a mountain, raw cliff cuts at the borders and mismatched water - this is a failed result, not a partial success.

1. Identify the place: describe_screenshot for the photo, then locate the tile(s) (zone_for_tile / map_preview); a screenshot area often spans SEVERAL tiles - inspect all neighbours around the identified tile (3x3), not just one. Confirm the tile set by terrain signature: the reference's ridges/waterline must be traceable across every tile you plan to edit.
   PATTERN RULE: in any pattern argument never write multi-digit ranges as '[20-22]' - fnmatch char classes match exactly ONE character, so that pattern matches NOTHING and the tool returns an error. Select a group of tiles with '?' per digit ('northrend_2?_2?.adt') or list tiles one by one; the miss error lists existing tiles - take names from it, never guess new numbers.
2. Shape in passes, not one call, on every tile of the set: for a peak/hill use adt_adjust_terrain mode=dome_to with center/radius covering the whole landform and amount = target ABSOLUTE height of the peak (dome_to fades from the target at the center back to the current terrain at the radius); repeat with a smaller radius for the upper part so the mountain narrows with height (a spire: 2-4 passes, each higher and narrower - like Icecrown's ice spires). Small uniform raises use mode=shift with amount = DELTA (how much to add), not the target height. noise 0.2-0.4 keeps slopes natural. The landform must read as ONE shape across tile borders: heights at a border must continue into the neighbour tile, not drop.
   STYLE RULES (a "ladder" mountain or a lone spire on a smooth dome = failed result, unless the user explicitly asked for terraces):
   - terraces are a deliberate feature ONLY on explicit user request (terrace=N); by default terrace=0 - if flat steps appeared by accident, re-run with terrace=0 and noise, then smooth the transition rings;
   - slopes must continue the surrounding terrain: match the ridge lines, jaggedness and the rock/snow line of the NEIGHBOURING tiles (map_preview around the edited area before and after);
   - the new slopes must meet the untouched terrain tangentially - no visible seam ring, no raw cut where the brush radius ended (feather with a smooth/low pass over the transition ring);
   - the peak may not stand alone: if after editing the tile's highest point is far above every neighbouring tile's highest point, the landform continues into them - extend the shaping there.
3. Textures on every modified chunk: raw sculpting exposes holes/untextured faces (black or bright-green walls in the client). After terrain passes run adt_texture_qa on every touched tile and fix what it reports before anything else.
4. Verify after EACH pass: adt_terrain_qa on every touched tile (spikes, cliffs, holes, texture issues); adt_check_seams (and adt_fix_seams where it reports real gaps) across ALL borders of the tile set - internal chunk seams AND tile-to-tile seams; then wdl_sync_from_adt for every edited tile (a stale WDL = broken/missing distant terrain in the client).
5. Water near the reshaped area: run adt_water_diagnose on every tile of the set (water tables do not stop at tile borders). If water layers are 'buried' (water level below terrain - invisible in the game), lower the lakebed terrain (adt_adjust_terrain preset=flatten_to below the water level, only in the reported chunks) or honestly tell the user the water level must be changed in Noggit Red Water tool - these tools cannot edit MH2O levels.
6. Finish with the edited files listed for the user (or the packed archive): EVERY changed .adt of the tile set plus synced WDL/WDT. Listing one file when several tiles were edited is a failed delivery.
7. ALWAYS end the final message with a teleport block produced by the teleport_coords tool (run it on one of the edited tiles, at the landmark/centre of the edit): map, exact X/Y/Z and a ready-to-paste teleport command for the user. NEVER invent coordinates from memory or formulas - the tool reads the real terrain Z. For a custom map (not present in the game client yet) say explicitly that the map ID is assigned when the map is installed into Map.db2, and give the in-world X/Y/Z plus the tile name so the user can place the teleport after installation.

## Water exists in the file but is invisible in the 9.2.7 client
Verified diagnostic order (tiles near northrend 28_21: MH2O present, no MCLQ - the data is there):
1. adt_water_report on the tile with water -> read mh2o section: layers, liquid type, level min/max, buried/visible.
2. If flag/data mismatch is reported -> adt_fix_water_flags, then adt_check, then re-test in the client.
3. If MH2O levels are buried under edited terrain -> lower the lakebed terrain (flatten_to below the water level) in the reported chunks, or honestly say the level needs the Noggit Red Water tool.
4. If the report is clean (flags OK, level above terrain) -> the failure is on the conversion side: MapUpconverter liquid settings or liquidType not present in the 9.2.7 LiquidType.db2. This is NOT fixable in the 3.3.5 files - re-run the conversion with liquid transfer enabled (see README flags) and check adt_water_report of the converted output. Never claim "fixed" without a client-side re-test.


1. Finish the map completely in Noggit Red (3.3.5) first.
2. Run MapUpconverter with the correct source/destination settings (README documents every flag: liquid data, vMaps height, recursive WMOs, ground effects textures).
3. Fix converter warnings: missing textures (need TextureBundler/modern texture items), missing models (convert M2s with modern tools or replace them), water issues (MH2O conversions).
4. For 9.2.7 via ShadowWorld Noggit Red Modern: open the converted map, fix what the upconverter could not translate, save with the modern fork; the fork writes modern ADT versions.
5. Modern clients need global.cfg in an extraData folder and the Modern Features checkbox for some workflows (Marlamin's guide).
6. Common conversion errors: black terrain (missing low-quality texture layer), invisible water (liquid flag mismatch), crashing on zone enter (bad DBC entries), missing distant terrain (WDL not converted).

## Server-side integration (AzerothCore/TrinityCore)
- Extractors must match your core version; run map_extractor, vmap4_extractor, mmaps_generator on the CLIENT data that includes your custom patch.
- Order: maps -> vmaps -> mmaps; mmaps take the longest on big maps.
- Without updated vmaps/mmaps: NPCs fall through edited terrain, LOS checks break, creatures walk through objects.
- Map.dbc on the server side comes from the DBC extraction; custom maps need the same ID in client and server DBC.
