# Tools ecosystem and information databases

## Map editors (Noggit family)
- Noggit Red — main editor for WotLK 3.3.5 maps (terrain, textures, objects, water). Releases are posted in the Noggit Discord; the editor is in active development, so check #announcements for changes.
- Noggit Green — legacy 3.3.5 fork, older than Red; some old tutorials show its UI.
- ShadowWorld Noggit Red Modern — fork for modern clients (9.2.7/Retail): https://github.com/Jedert-ShadowWorld/ShadowWorld-Noggit-Red-Modern. Needed because classic Noggit Red only saves WotLK 3.3.5 ADTs.
- wowdev/noggit3 — mainline open-source Noggit: https://github.com/wowdev/noggit3 (issues and Lua scripting are documented there).

## Format and reference databases (offline-capable)
- wowdev.wiki — THE reference for every WoW file format: ADT/v18 (3.3.5), WDT, WDL, MH2O water, MCVT heights, M2, WMO, DBC, MPQ: https://wowdev.wiki/ADT/v18
- wowdev.wiki Client Error Analysis — catalog of client-crash causes (MCLQ/MH2O flag mismatch, ReallyLowQualityTextureingMap, MCNK position mismatch, alpha 4444 textures): https://wowdev.wiki/Client_Error_Analysis
- wotlkdev wiki — step-by-step WotLK modding guides, including Your First Map Edit: https://wotlkdev.github.io/wiki/your_first_mod/your_first_map_edit
- azerothcore/noggit todo_1.4.md — historical list of known Noggit bugs (seams, clipboard crash, WMO crashes, UID recalculation): https://github.com/azerothcore/noggit/blob/master/todo_1.4.md

## Conversion and utility tools
- MapUpconverter — converts 3.3.5 maps to 7.3.5/8.3.x/9.2.x: https://github.com/ModernWoWTools/MapUpconverter (README documents every setting, including recursive WMOs, vMaps, liquid data).
- Marlamin's tools — multi-version map viewers and extractors (wow.export, LiquidBuilder, TextureBundler, AreaTable tools): https://marlamin.github.io/modern-map-making/ is the canonical modern map-making guide.
- TSWoW — modern toolchain for creating maps/DBC/Assets for both client and server (own asset pipeline, TypeScript scripting).
- MultiConverter / AdtTool /WoW terra tools — older 3.3.5 converters (AdtWorker, NoggitWebDriver scripts).
- MPQ editors: Ladik's MPQ Editor (create/patch MPQs), MPQEditor CLI for automation; custom maps for 3.3.5 ship as patch-4.MPQ/patch-5.MPQ or unpacked patch folders.
- DBC editors: WDBX Editor, TSWoW — for Map.dbc, AreaTable.dbc, Light.dbc, LiquidType.dbc entries.
- BLP tools: BLP Laboratory, BLPNGConverter (texture conversion png<->blp).

## Communities (where known errors are discussed)
- Noggit Discord — main support channel + releases: https://discord.gg/NqvM3xE5uS
- ShadowWorld Discord — modern fork support: https://discord.gg/sgsRdfDWkD
- modcraft.io forum — classic map-making forum: http://www.modcraft.io/
- Model-Changing / ownedcore — Model Editing sections with Noggit threads: https://www.ownedcore.com/forums/world-of-warcraft/model-editing/
- wowmodding.net — community wiki/site about project paths and MPQ patch layout.
- GitHub issues: wowdev/noggit3, Jedert-ShadowWorld/ShadowWorld-Noggit-Red-Modern, ModernWoWTools/MapUpconverter — real user error reports.
- YouTube: search for "Noggit Red tutorial", "Noggit 3.3.5 map making", "WoW map making heightmap import" — walkthroughs of the same workflows; transcripts are not in this KB, use web_search/search_youtube when needed.
