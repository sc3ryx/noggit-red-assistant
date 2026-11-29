# Noggit Red Assistant (Windows, free)

Mistral Agents SDK agent - expert on the **Noggit Red** map editor (World of Warcraft 3.3.5a / modern client): project setup, sculpting, texturing (4 layers per chunk, Swap tool), object placement (M2/WMO), heightmap/WDL import, UID schemes, server extractors.

**Fully free by default**: runs on a local model via [Ollama](https://ollama.com). No accounts, no API keys, no payments, works offline.

## What is inside

- `app.py` - **web app** (recommended): chat with the agent in your browser, attach files for it to read and edit, download results.
- `main.py` - the `noggit-red-assistant` agent + Noggit Red instructions.
- `workspace_tools.py` - file tools: the agent reads/edits files in the `workspace/` folder.
- `setup.ps1` - one-command setup in PowerShell.
- `start_assistant.bat` - double-click launcher.
- Agent tools:
  - `get_hotkey(topic)` - Noggit Red hotkeys: `camera`, `sculpting`, `texturing`, `objects`, `general`;
  - `tile_from_world_coords(x, y)` - WoW world coordinates -> ADT tile and chunk;
  - `tiles_in_bbox(min_x, max_x, min_y, max_y)` - ADT tiles covering an area;
  - `search_knowledge` - search the built-in knowledge base (`knowledge/` folder):
    Noggit Red guide, error/fix catalog, 9.2.7 & modern-client conversion, ADT format;
  - `web_search` / `search_youtube` / `fetch_web_page` - free internet search (DuckDuckGo,
    no API keys): fresh releases, modding forums, GitHub issues, YouTube videos about Noggit;
  - `search_chat_history` - search all past conversations (chats are saved on disk and
    survive restarts);
  - `annotate_screenshot` / `draw_diagram` - visual hints: arrows, circles and labels
    drawn on an attached screenshot, or a generated SVG scheme shown in the chat;
  - chat modes: switch between `🧠 Вдумчивый` (precise, verified) and `⚡ Быстрый`
    (faster) right above the input field;
  - `adt_info` / `adt_check` - inspect a WotLK 3.3.5 ADT tile: textures, height range,
    all M2/WMO placements; check for common client-crash causes;
  - `adt_adjust_terrain` - real terrain editing: raise/lower (shift), dome, bowl,
    flatten - by area, per chunk or the whole tile; result saved as a new `_edited.adt`;
  - `adt_edit_doodads` / `adt_edit_wmos` - move/rotate/scale existing M2 and WMO
    placements by unique_id (also saved as a new file; the original is never touched).

The agent can directly edit attached map tiles (terrain height and object placement/
rotation/scale in WotLK 3.3.5 ADTs) and send the edited files back in the chat.
Adding/deleting objects, texture painting and water remain Noggit work - the agent gives
exact step-by-step instructions for those instead.

## Smarter model (optional)

The default `qwen2.5:7b-instruct` runs on modest hardware. If your PC has RAM/VRAM to
spare, a bigger model understands map-editing requests noticeably better:

```
ollama pull qwen2.5:14b-instruct     # ~9 GB, good
ollama pull qwen2.5:32b-instruct     # ~20 GB, best, needs strong hardware
```

then set in `.env`: `NOGGIT_MODEL=qwen2.5:14b-instruct` (keep Ollama running).

## Quick start (double-click)

1. Clone or download the repo.
2. Install Ollama (one time):
   - download and run https://ollama.com/download/OllamaSetup.exe
   - then pull the model (one time, ~4.7 GB): `ollama pull qwen2.5:7b-instruct`
   - keep Ollama running (green llama icon in the system tray).
3. **Double-click `start_assistant.bat`** - on first run it installs dependencies, then opens the app in your browser.

The browser opens http://127.0.0.1:8000 automatically. Black interface, white text. Attach files with **+ Files** (`.zip` / `.rar`, up to 1 GB), chat in the box; edited/new files appear as download chips right under the agent's reply and in the **Files** panel. Files live in the project's `workspace/` folder.

Note: `.rar` support needs WinRAR installed (the app uses its `unrar.exe`). `.zip` works out of the box.

## Alternative: PowerShell setup

```powershell
powershell -ExecutionPolicy Bypass -File setup.ps1
uv run --env-file .env python app.py
```

Terminal chat also still works:

```powershell
uv run --env-file .env agents chat
```

## Switching backends (.env)

```
NOGGIT_BACKEND=ollama                        # default, free local model
NOGGIT_MODEL=qwen2.5:7b-instruct             # any Ollama model, e.g. llama3.1:8b
OLLAMA_HOST=http://localhost:11434           # custom Ollama address
```

Mistral API (paid, since the free API tier was removed):

```
NOGGIT_BACKEND=mistral
NOGGIT_MODEL=mistral-small-latest
MISTRAL_API_KEY=your_key
```

## Knowledge sources

- WoTLK Modding Wiki - Your First Map Edit (Noggit Red): https://wotlkdev.github.io/wiki/your_first_mod/your_first_map_edit
- Modern Map Making (Marlamin): https://marlamin.github.io/modern-map-making/
- WoW Modding: https://www.wowmodding.net/
- Noggit Red releases: Noggit Discord, #announcements channel
