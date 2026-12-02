"""Screenshot vision: describe/analyze an attached image via a local Ollama vision model.

Free, runs on the user's machine. Requires the vision model to be pulled once:
    ollama pull qwen2.5vl:7b
"""

import asyncio
import base64
import json
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path

from mistralai import agents

import workspace_tools
from workspace_tools import resolve_file_fuzzy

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
_VISION_LOCK = asyncio.Lock()

# A weak local model keeps re-describing the same screenshot with rephrased
# questions hoping the vision model will name the tile; each call costs 15-100 s.
# Cache the description per image (path + mtime + size) and refuse re-runs: the
# loop guard cannot catch these calls because the question text differs.
_DESCRIBE_CACHE: dict[str, dict[str, object]] = {}

# The FIRST analysis of an image always runs with this neutral prompt (the
# agent's question is appended as a hint). Otherwise a leading question like
# "which tile coordinates is this?" makes the 7B vision model INVENT tile
# numbers, and the cache then feeds that poison to every later chat.
_VISION_CANONICAL_PROMPT = (
    "Describe in detail everything visible on this screenshot: what location or zone it is "
    "(if recognizable - by landmarks, colors, terrain shapes), terrain forms, snow/ice/water, "
    "objects, UI elements and any error texts. Answer factually from what is actually visible; "
    "do NOT invent tile numbers, world coordinates or map file names."
)
_DESCRIBE_CACHE_MAX = 50

# The harness compresses old tool-call arguments in history into
# "[CONTENT OMITTED FOR SIZE: N MORE CHARACTERS]" placeholders; a weak local
# model may copy one back as a real argument. Never treat it as a file name.
_CONTENT_OMITTED_RE = re.compile(r"\[CONTENT OMITTED[^\]]*\]", re.IGNORECASE)


def _newest_workspace_image() -> Path | None:
    """Newest attached image in the workspace (attachments land in its root)."""
    try:
        candidates = [
            p
            for p in workspace_tools.WORKSPACE_DIR.rglob("*")
            if p.is_file()
            and p.suffix.lower() in IMAGE_SUFFIXES
            and "unpacked" not in p.parts
        ]
    except Exception:
        return None
    if not candidates:
        return None
    try:
        return max(candidates, key=lambda p: p.stat().st_mtime)
    except OSError:
        return None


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
async def describe_screenshot(image: str, question: str) -> dict[str, object]:
    """Look at an ATTACHED screenshot/image file and answer a question about what is visible
    (Noggit Red interface, error windows, map view, menus...). This is the ONLY vision tool -
    when a message carries an image, always use this.
    Pass `image` - the file name in the workspace, and `question` - what to find or explain on it.
    Returns {'description': ...} plus 'kb_hint' when the knowledge base has a VERIFIED
    tile/localization record for this exact screenshot - trust the hint and verify it.
    Requires a local Ollama vision model (see the error hint if it is not installed)."""
    image_arg = _CONTENT_OMITTED_RE.sub("", image).strip()
    question_arg = re.sub(r"\s+", " ", _CONTENT_OMITTED_RE.sub("", question)).strip().strip("'\"")
    fallback_note = ""
    target: Path | None = None
    if image_arg:
        try:
            candidate = resolve_file_fuzzy(image_arg)
            target = candidate if candidate.is_file() else None
        except Exception:
            target = None
    if target is None:
        newest = _newest_workspace_image()
        if newest is None:
            raise agents.ToolError(
                f"Файл '{image_arg or image}' не найден в рабочей папке, и прикреплённых "
                "изображений там нет. Попроси пользователя прикрепить скриншот ещё раз."
            )
        target = newest
        fallback_note = (
            f"имя файла '{image_arg or image}' из истории было повреждено сжатием "
            f"контекста, использован последний прикреплённый скриншот '{newest.name}'"
        )
    if not question_arg:
        question_arg = "What is visible on the screenshot? What is the location and what needs to be improved?"
    if target.suffix.lower() not in IMAGE_SUFFIXES:
        raise agents.ToolError(
            f"'{target.name}' — не изображение (поддерживаются: png, jpg, webp, bmp, gif)."
        )
    if target.stat().st_size > MAX_IMAGE_BYTES:
        raise agents.ToolError("Изображение больше 8 МБ — сохрани скриншот поменьше.")

    cache_key = f"{target}|{target.stat().st_mtime_ns}|{target.stat().st_size}"
    cached = _DESCRIBE_CACHE.get(cache_key)
    if cached is not None:
        _vdiag("VISION_CACHE", f"повторный describe_screenshot по {target.name} — отдаю прошлый результат")
        return {
            **cached,
            "note": (
                "ПОВТОРНЫЙ ВЫЗОВ по этой же картинке заблокирован: выше её готовое описание "
                "из первого вызова. Нового анализа НЕ будет - описывай скриншот тем, что уже есть, "
                "и переходи к делу: сравни с map_preview, выбери тайлы-кандидаты или задай "
                "пользователю ОДИН уточняющий вопрос. Больше не вызывай describe_screenshot для этого файла."
            ),
        }

    b64 = base64.b64encode(target.read_bytes()).decode("ascii")
    host = os.environ.get("OLLAMA_HOST", "http://localhost:11434").rstrip("/")
    model = os.environ.get("NOGGIT_VISION_MODEL", "qwen2.5vl:7b")
    vision_prompt = _VISION_CANONICAL_PROMPT
    if question_arg:
        vision_prompt += f"\nВопрос агента (как подсказка, что искать): {question_arg}"
    payload = json.dumps({
        "model": model,
        "prompt": vision_prompt,
        "images": [b64],
        "stream": False,
        # Keep the vision model loaded between calls: reloading a 7B model per
        # call cost 40-60 s on top of every describe_screenshot.
        "keep_alive": "30m",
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

    vision_started = time.monotonic()
    async with _VISION_LOCK:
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
    _vdiag("VISION_DONE", f"{model} ответила за {time.monotonic() - vision_started:.1f} с")

    description = str(body.get("response", "")).strip()
    if not description:
        raise agents.ToolError(
            f"Модель зрения '{model}' вернула пустой ответ — "
            "попробуй переформулировать вопрос."
        )
    note = (
        "Скриншот НЕ даёт точных мировых координат - определяй по нему только локацию/ориентиры. "
        "Это единственный анализ этой картинки: второй вызов вернёт это же описание, третий заблокирован. "
        "Дальше действуй инструментами карты: locate_map_files -> map_preview, сверяй тайлы-кандидаты. "
        "Нужны точные координаты - запроси у пользователя (/loc в игре), затем проверь тайл "
        "через search_workspace_files."
    )
    if fallback_note:
        note = f"{note} ({fallback_note})"
    result: dict[str, object] = {
        "image": target.name,
        "model": model,
        "description": description,
        "note": note,
    }
    if len(_DESCRIBE_CACHE) >= _DESCRIBE_CACHE_MAX:
        _DESCRIBE_CACHE.clear()
    _DESCRIBE_CACHE[cache_key] = result
    return result
