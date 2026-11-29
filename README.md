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
  - `tiles_in_bbox(min_x, max_x, min_y, max_y)` - ADT tiles covering an area.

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
