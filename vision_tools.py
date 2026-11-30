"""Screenshot vision: describe/analyze an attached image via a local Ollama vision model.

Free, runs on the user's machine. Requires the vision model to be pulled once:
    ollama pull qwen2.5vl:7b
"""

import asyncio
import base64
import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path

from mistralai import agents

from workspace_tools import WORKSPACE_DIR, resolve_file_fuzzy, resolve_in_workspace

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}
DIAG_PATH = Path(__file__).resolve().parent / "diagnostics.log"


def _vdiag(kind: str, msg: str) -> None:
    try:
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        with open(DIAG_PATH, "a", encoding="utf-8") as fh:
            fh.write(f"{stamp} | {kind} | {msg}\n")
    except Exception:
        pass
MAX_IMAGE_BYTES = 8 * 1024 * 1024


def _pull_vision_model(host: str, model: str) -> bool:
    """Download the vision model through Ollama (blocking; run in a thread)."""
    payload = json.dumps({"model": model, "stream": True}).encode("utf-8")
    request = urllib.request.Request(
        f"{host}/api/pull",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    _vdiag("VISION", f"скачиваю модель зрения {model} — это один раз, файл около 6 ГБ")
    last_pct = -1
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            for line in response:
                try:
                    evt = json.loads(line.decode("utf-8", "replace"))
                except Exception:
                    continue
                if evt.get("error"):
                    _vdiag("VISION_ERROR", f"скачивание не удалось: {evt['error']}")
                    return False
                total = evt.get("total") or 0
                done = evt.get("completed") or 0
                status = str(evt.get("status") or "")
                pct = int(done * 100 / total) if total and done else -1
                if pct >= 0 and pct - last_pct >= 10:
                    last_pct = pct
                    _vdiag("VISION", f"скачивание {model}: {pct}%")
                elif pct < 0 and status and status not in ("pulling manifest",):
                    _vdiag("VISION", f"скачивание {model}: {status}")
    except Exception as exc:
        _vdiag("VISION_ERROR", f"скачивание не удалось: {exc}")
        return False
    _vdiag("VISION", f"модель зрения {model} скачана, повторяю анализ скриншота")
    return True


@agents.tool(model_access="direct")
async def look_at_screen(question: str = "Что открыто на экране? Опиши, что сейчас видно в Noggit Red.") -> dict[str, object]:
    """Take a screenshot of the user's screen RIGHT NOW and analyze it with the vision
    model. PRIVACY: call ONLY when the user EXPLICITLY asks to look at their screen
    ("посмотри на мой экран", "что у меня на экране"). NEVER call it on your own
    initiative, not even when the user asks where to click or describes a problem -
    answer from their words and attached screenshots instead. Pass `question` -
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
    """Look at an ATTACHED screenshot/image file and answer a question about what is visible
    (Noggit Red interface, error windows, map view, menus...). This is the ONLY vision tool
    for files the user sends - when a message carries an image, use this, never look_at_screen.
    Pass `image` - the file name in the workspace, and `question` - what to find or explain on it.
    Returns {'description': ...}. Requires a local Ollama vision model
    (see the error hint if it is not installed)."""
    target = resolve_file_fuzzy(image)
    if not target.is_file():
        raise agents.ToolError(f"Файл '{image}' не найден в рабочей папке. Вызови list_workspace_files и возьми точный путь.")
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

    def _generate() -> dict:
        request = urllib.request.Request(
            f"{host}/api/generate",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=300) as response:
            return json.loads(response.read().decode("utf-8", "replace"))

    try:
        body = await asyncio.to_thread(_generate)
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            raise agents.ToolError(
                f"Ollama вернула ошибку {exc.code} для модели зрения '{model}' "
                f"на {host}. Попробуй ещё раз или перезапусти Ollama."
            ) from exc
        pulled = await asyncio.to_thread(_pull_vision_model, host, model)
        if not pulled:
            raise agents.ToolError(
                f"Модель зрения '{model}' не скачана, и автоскачивание не удалось "
                "(проверь интернет и запущенную Ollama — подробности в журнале диагностики). "
                f"Либо скачай сам одной командой: ollama pull {model}"
            ) from exc
        try:
            body = await asyncio.to_thread(_generate)
        except Exception as exc2:
            raise agents.ToolError(
                f"Модель зрения скачана, но не ответила ({exc2}). Попробуй ещё раз."
            ) from exc2
    except urllib.error.URLError as exc:
        reason = str(getattr(exc, "reason", exc))
        raise agents.ToolError(
            f"Не могу подключиться к Ollama на {host} ({reason}). "
            "Похоже, программа Ollama не запущена — открой её и попробуй ещё раз."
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
