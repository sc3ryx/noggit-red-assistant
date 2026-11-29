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

## Models

The default model is now `qwen2.5:14b-instruct` (~9 GB) - noticeably smarter about
map-editing requests than 7b and still fast on 16+ GB of RAM. `start_assistant.bat`
asks you to pick the model on first launch (7b / 14b / 32b) and offers to download it;
later you can change it in `.env` (`NOGGIT_MODEL=...`).

Other options (all free):

```
ollama pull qwen2.5:7b-instruct      # ~4.7 GB, fastest
ollama pull qwen2.5:32b-instruct     # ~20 GB, best, needs strong hardware
ollama pull qwen2.5vl:7b             # vision model, ~6 GB - lets the assistant see your screenshots
```

Keep Ollama running while using the assistant (green llama icon in the tray).

`start_assistant.bat` also sets `OLLAMA_KEEP_ALIVE=2h` (once, via `setx`) so Ollama keeps
the model in memory between replies - the assistant stays fast instead of reloading the
model every message. Takes effect after Ollama is restarted.

## Model picker, health and thinking process (in the app)

- **Model picker** - the left sidebar has a dropdown to switch the model on the fly (only
  downloaded models are listed); it also reloads the agent session.
- **Health status** - a dot under the picker shows whether Ollama is running and whether the
  model is downloaded (green = ok, yellow = model missing, red = Ollama down).
- **Thinking process** - the agent's working steps are hidden by default; click
  "Ход работы" above any reply to expand them.
- **Stop button** - while the agent works, the send button turns into a stop button.
- **Drag & drop** - drop files anywhere on the window to attach them.

## Screenshot vision (optional)

With `qwen2.5vl:7b` pulled, ask things like "what is on this screenshot?" or "where do
I click to raise the terrain?" - the assistant looks at the attached image, explains it,
and can draw arrows on it (`annotate_screenshot`).

## Seeing your screen (live view of Noggit)

The assistant can look at your screen itself: click the **📷 Смотреть экран** quick button
(or just ask "что у меня на экране?" / "куда нажать, чтобы поднять рельеф?") - it takes a
screenshot, analyzes it with the vision model and tells you exactly what to click in
Noggit, with hotkeys. Requires `qwen2.5vl:7b` to be pulled.

Honest limits: Noggit has no external API, so the agent cannot press buttons inside Noggit
itself. Terrain and object edits are done by the agent directly in the ADT files (reload
them in Noggit); texture painting and in-editor work are guided step by step while the
agent watches your screen.

## Quick start (double-click)

1. Clone or download the repo.
2. Install Ollama (one time):
   - download and run https://ollama.com/download/OllamaSetup.exe
   - recommended: also pull the vision model for screenshots (one time, ~6 GB): `ollama pull qwen2.5vl:7b`
   - keep Ollama running (green llama icon in the system tray).
3. **Double-click `start_assistant.bat`** - on first run it installs dependencies, asks you to choose the model (7b / 14b / 32b), downloads it if needed, then opens the app in your browser.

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
NOGGIT_MODEL=qwen2.5:14b-instruct            # any Ollama model, e.g. qwen2.5:32b-instruct
NOGGIT_VISION_MODEL=qwen2.5vl:7b             # vision model for screenshots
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
