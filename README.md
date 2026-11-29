# Noggit Red Assistant (Windows)

Mistral Agents SDK агент — эксперт по редактору карт **Noggit Red** (World of Warcraft 3.3.5a / modern client): создание проектов, скульптинг, текстурирование (лимит 4 слоя на чанк, Swap-инструмент), расстановка объектов (M2/WMO), импорт heightmap/WDL, UID-схемы, extractors сервера.

Работает на Windows нативно: нужен только Python-пакет `mistralai-agents` и `uv` (Mistral CLI не требуется).

## Состав

- `main.py` — агент `noggit-red-assistant` (модель `mistral-large-4`) + инструкции по Noggit Red.
- `setup.ps1` — установка и настройка одной командой в PowerShell.
- Инструменты агента:
  - `get_hotkey(topic)` — хоткеи Noggit Red по темам: `camera`, `sculpting`, `texturing`, `objects`, `general`;
  - `tile_from_world_coords(x, y)` — мировые координаты WoW → ADT-тайл и чанк;
  - `tiles_in_bbox(min_x, max_x, min_y, max_y)` — какие ADT-тайлы покрывает область.

## Установка на Windows

1. Скачайте папку проекта (или склонируйте репозиторий).
2. В PowerShell из папки проекта:

```powershell
powershell -ExecutionPolicy Bypass -File setup.ps1
```

Скрипт установит `uv` (если нет), подтянет зависимости и создаст `.env`.

3. Откройте `.env` в блокноте и вставьте ключ API:

```
MISTRAL_API_KEY=ваш_ключ
```

Ключ создаётся на [console.mistral.ai/api-keys](https://console.mistral.ai/api-keys).

4. Запуск:

```powershell
uv run --env-file .env agents chat      # интерактивный чат
uv run --env-file .env python main.py   # одиночный запрос
uv run agents info                      # проверка агента без модели
```

## Деплой в Mistral Studio (опционально)

Нативного Mistral CLI для Windows нет — используйте WSL:

```powershell
wsl --install -d Ubuntu
```

внутри Ubuntu: `curl -fsSL https://mistral.ai/cli/install.sh | bash`, затем `mistral login` и `uv run agents deploy` из папки проекта.

## Источники знаний

- WoTLK Modding Wiki — Your First Map Edit (Noggit Red): https://wotlkdev.github.io/wiki/your_first_mod/your_first_map_edit
- Modern Map Making (Marlamin): https://marlamin.github.io/modern-map-making/
- WoW Modding: https://www.wowmodding.net/
- Релизы Noggit Red: Discord Noggit, канал #announcements
