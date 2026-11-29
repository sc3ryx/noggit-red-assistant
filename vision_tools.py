"""Screenshot vision: describe/analyze an attached image via a local Ollama vision model.

Free, runs on the user's machine. Requires the vision model to be pulled once:
    ollama pull qwen2.5vl:7b
"""

import base64
import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path

from mistralai import agents

from workspace_tools import WORKSPACE_DIR, resolve_in_workspace

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}
MAX_IMAGE_BYTES = 8 * 1024 * 1024


@agents.tool(model_access="direct")
async def look_at_screen(question: str = "Что открыто на экране? Опиши, что сейчас видно в Noggit Red.") -> dict[str, object]:
    """Take a screenshot of the user's screen RIGHT NOW and analyze it with the vision
    model. Use whenever the user asks what is on their screen, what is open in Noggit,
    where to click, or wants guidance based on the current editor state. Pass `question` -
    what to look for on the screen. Returns {'image': saved file name, 'description': ...}.
    Requires the local Ollama vision model (see the error hint if missing)."""
    from PIL import ImageGrab

    try:
        img = ImageGrab.grab()
    except Exception as exc:
        raise agents.ToolError(
            f"Не удалось снять экран: {exc}. Скорее всего, приложение запущено не в "
            "графической сессии Windows."
        ) from exc
    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")
    img.thumbnail((1600, 1600))
    name = time.strftime("screen_%H%M%S.png")
    path = WORKSPACE_DIR / name
    n = 1
    while path.exists():
        n += 1
        path = WORKSPACE_DIR / time.strftime(f"screen_%H%M%S_{n}.png")
    img.save(path)
    return await describe_screenshot(image=name, question=question)


@agents.tool(model_access="direct")
async def describe_screenshot(image: str, question: str) -> dict[str, object]:
    """Look at an attached screenshot/image and answer a question about what is visible
    (Noggit Red interface, error windows, map view, menus...). Pass `image` - the file
    name in the workspace, and `question` - what to find or explain on it.
    Returns {'description': ...}. Requires a local Ollama vision model
    (see the error hint if it is not installed)."""
    target = resolve_in_workspace(image)
    if not target.is_file():
        raise agents.ToolError(f"Файл '{image}' не найден в рабочей папке.")
    if target.suffix.lower() not in IMAGE_SUFFIXES:
        raise agents.ToolError(
            f"'{target.name}' — не изображение (поддерживаются: png, jpg, webp, bmp, gif)."
        )
    if target.stat().st_size > MAX_IMAGE_BYTES:
        raise agents.ToolError("Изображение больше 8 МБ — сохрани скриншот поменьше.")

    b64 = base64.b64encode(target.read_bytes()).decode("ascii")
    host = os.environ.get("OLLAMA_HOST", "http://localhost:11434").rstrip("/")
    model = os.environ.get("NOGGIT_VISION_MODEL", "qwen2.5vl:7b")
    payload = json.dumps({
        "model": model,
        "prompt": question,
        "images": [b64],
        "stream": False,
    }).encode("utf-8")

    request = urllib.request.Request(
        f"{host}/api/generate",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=300) as response:
            body = json.loads(response.read().decode("utf-8", "replace"))
    except urllib.error.URLError as exc:
        reason = str(getattr(exc, "reason", exc))
        raise agents.ToolError(
            f"Не могу подключиться к модели зрения на {host} ({reason}). "
            "Запусти Ollama и скачай модель зрения одной командой: "
            f"ollama pull {model}"
        ) from exc
    except TimeoutError:
        raise agents.ToolError(
            "Модель зрения отвечала слишком долго. "
            "Попробуй скриншот поменьше или вопрос покороче."
        ) from None

    description = str(body.get("response", "")).strip()
    if not description:
        raise agents.ToolError(
            f"Модель зрения '{model}' вернула пустой ответ — "
            "попробуй переформулировать вопрос."
        )
    return {"image": target.name, "model": model, "description": description}
