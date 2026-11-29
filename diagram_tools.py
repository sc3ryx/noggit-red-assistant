"""Diagram and screenshot-annotation tools for the Noggit Red assistant.

The agent cannot see images (local text models have no vision), so these
tools draw exactly what the user asks for: SVG schemes with arrows, boxes
and labels, or marks (arrows/circles/boxes/labels) drawn ON a screenshot
attached to the workspace.
"""

import re
from pathlib import Path

from mistralai import agents
from PIL import Image, ImageDraw, ImageFont

from workspace_tools import WORKSPACE_DIR, resolve_in_workspace

ACCENT = (224, 82, 77)
WHITE = (255, 255, 255)
MAX_SIDE = 1600
MAX_MARKS = 24


def _next_free(stem: str, suffix: str) -> Path:
    for i in range(1, 1000):
        name = f"{stem}{'' if i == 1 else f'_{i}'}{suffix}"
        path = WORKSPACE_DIR / name
        if not path.exists():
            return path
    raise agents.ToolError("Too many files with this name pattern.")


def _num(value, name: str, lo: float, hi: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise agents.ToolError(f"'{name}' must be a number, got: {value!r}")
    return max(lo, min(hi, float(value)))


def _font(size: int):
    for candidate in ("arial.ttf", "segoeui.ttf", "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(candidate, size)
        except Exception:
            continue
    return ImageFont.load_default()


def _parse_marks(marks: list) -> list[dict]:
    if not isinstance(marks, list) or not 1 <= len(marks) <= MAX_MARKS:
        raise agents.ToolError(f"marks must be a list of 1..{MAX_MARKS} objects.")
    parsed = []
    for i, m in enumerate(marks):
        if not isinstance(m, dict):
            raise agents.ToolError(f"marks[{i}] must be an object with x, y keys.")
        kind = str(m.get("kind", "arrow")).lower()
        if kind not in {"arrow", "circle", "box", "label"}:
            raise agents.ToolError(f"marks[{i}].kind must be arrow, circle, box or label.")
        mark = {
            "kind": kind,
            "x": _num(m.get("x"), f"marks[{i}].x", 0, 100000),
            "y": _num(m.get("y"), f"marks[{i}].y", 0, 100000),
        }
        if kind == "arrow":
            mark["x2"] = _num(m.get("x2", m["x"]), f"marks[{i}].x2", 0, 100000)
            mark["y2"] = _num(m.get("y2", m["y"]), f"marks[{i}].y2", 0, 100000)
        for key in ("size", "radius", "w", "h"):
            if m.get(key) is not None:
                mark[key] = _num(m[key], f"marks[{i}].{key}", 2, 100000)
        label = m.get("label")
        if label is not None:
            mark["label"] = str(label)[:120]
        parsed.append(mark)
    return parsed


@agents.tool(model_access="direct")
async def annotate_screenshot(image: str, marks: list) -> dict[str, object]:
    """Draw arrows, circles, boxes and text labels directly ON a user's screenshot.

    Use when the user attached a screenshot and asks where to click, or asks you
    to show what to press. 'image' is the screenshot file name in the workspace;
    'marks' is a list of objects:
      {"kind": "arrow", "x": 500, "y": 300, "x2": 420, "y2": 250, "label": "эта кнопка"}
      {"kind": "circle", "x": 500, "y": 300, "radius": 40, "label": "сюда"}
      {"kind": "box", "x": 400, "y": 200, "w": 200, "h": 60, "label": "панель"}
      {"kind": "label", "x": 400, "y": 200, "label": "текст"}
    Coordinates are pixels of the ORIGINAL screenshot. Ask the user for approximate
    coordinates or describe where to mark if unclear. The annotated copy is saved
    as a new '<name>_annotated.png' and returned in the chat.
    """
    try:
        target = resolve_in_workspace(image)
    except agents.ToolError:
        raise
    except Exception:
        raise agents.ToolError(f"Invalid image name: {image}")
    if not target.is_file() or target.suffix.lower() not in {
        ".png", ".jpg", ".jpeg", ".webp", ".bmp"
    }:
        raise agents.ToolError(
            f"'{image}' is not an image in the workspace. Ask the user to attach a screenshot."
        )
    parsed = _parse_marks(marks)
    img = Image.open(target).convert("RGB")
    scale = 1.0
    if max(img.size) > MAX_SIDE:
        scale = MAX_SIDE / max(img.size)
        img = img.resize((max(1, int(img.width * scale)), max(1, int(img.height * scale))))
    draw = ImageDraw.Draw(img)
    font = _font(max(14, int(18 * min(1.0, max(scale, 0.5)))))

    for m in parsed:
        x, y = m["x"] * scale, m["y"] * scale
        if m["kind"] == "arrow":
            x2, y2 = m["x2"] * scale, m["y2"] * scale
            draw.line([x, y, x2, y2], fill=ACCENT, width=max(4, int(6 * scale or 4)))
            angle = 0.5
            length = 18 if scale == 1.0 else max(10, int(18 * scale))
            dx, dy = x2 - x, y2 - y
            dist = (dx * dx + dy * dy) ** 0.5 or 1.0
            ux, uy = dx / dist, dy / dist
            left = (x2 - length * (ux - uy * angle * 2), y2 - length * (uy + ux * angle * 2))
            right = (x2 - length * (ux + uy * angle * 2), y2 - length * (uy - ux * angle * 2))
            draw.polygon([x2, y2, left[0], left[1], right[0], right[1]], fill=ACCENT)
            tip_x, tip_y = x2, y2
        elif m["kind"] == "circle":
            r = m.get("radius", 40) * scale
            draw.ellipse([x - r, y - r, x + r, y + r], outline=ACCENT, width=max(4, int(5 * scale or 4)))
            tip_x, tip_y = x, y + r
        elif m["kind"] == "box":
            w = m.get("w", 120) * scale
            h = m.get("h", 60) * scale
            draw.rectangle([x, y, x + w, y + h], outline=ACCENT, width=max(4, int(5 * scale or 4)))
            tip_x, tip_y = x, y
        else:
            tip_x, tip_y = x, y
        label = m.get("label")
        if label:
            pad = 6
            bbox = draw.textbbox((0, 0), label, font=font)
            tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
            lx, ly = tip_x + 12, tip_y - th - pad * 2 - 8
            if lx + tw + pad * 2 > img.width:
                lx = img.width - tw - pad * 2 - 4
            ly = max(2, min(ly, img.height - th - pad * 2 - 2))
            draw.rounded_rectangle(
                [lx, ly, lx + tw + pad * 2, ly + th + pad * 2],
                radius=8, fill=(20, 20, 23), outline=ACCENT, width=2,
            )
            draw.text((lx + pad, ly + pad), label, fill=WHITE, font=font)

    out = _next_free(target.stem + "_annotated", ".png")
    img.save(out, "PNG")
    return {
        "saved": out.name,
        "marks_drawn": len(parsed),
        "note": "The annotated image is attached to your reply automatically.",
    }


@agents.tool(model_access="direct")
async def draw_diagram(width: int, height: int, elements: list, background: str = "#ffffff") -> dict[str, object]:
    """Create an SVG diagram/scheme with arrows, boxes, circles and labels.

    Use to explain UI layouts or workflows visually when no screenshot is
    available. 'width'/'height' are canvas size in px (max 2000); 'elements' is
    a list of objects:
      {"kind": "arrow", "x1": 100, "y1": 300, "x2": 300, "y2": 200, "label": "нажмите"}
      {"kind": "box", "x": 40, "y": 40, "w": 200, "h": 60, "label": "Панель инструментов"}
      {"kind": "circle", "x": 300, "y": 200, "radius": 30, "label": "1"}
      {"kind": "label", "x": 20, "y": 20, "text": "Интерфейс Noggit Red"}
    The file is saved as 'diagram_N.svg' in the workspace and shown in the chat.
    """
    if isinstance(width, bool) or isinstance(height, bool) or not isinstance(width, int) or not isinstance(height, int):
        raise agents.ToolError("width and height must be integers.")
    width = max(80, min(width, 2000))
    height = max(80, min(height, 2000))
    if not isinstance(elements, list) or not 1 <= len(elements) <= MAX_MARKS:
        raise agents.ToolError(f"elements must be a list of 1..{MAX_MARKS} objects.")
    if not re.match(r"^#[0-9a-fA-F]{6}$", background):
        raise agents.ToolError("background must be a hex color like '#ffffff'.")

    def esc(t: str) -> str:
        return (t.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;"))

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" font-family="Segoe UI, Arial, sans-serif">',
        f'<rect width="{width}" height="{height}" fill="{background}"/>',
        f'<defs><marker id="ah" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" '
        f'markerHeight="7" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" '
        f'fill="#e0524d"/></marker></defs>',
    ]
    for i, el in enumerate(elements):
        if not isinstance(el, dict):
            raise agents.ToolError(f"elements[{i}] must be an object.")
        kind = str(el.get("kind", "")).lower()
        if kind == "arrow":
            x1 = _num(el.get("x1"), f"elements[{i}].x1", 0, 2000)
            y1 = _num(el.get("y1"), f"elements[{i}].y1", 0, 2000)
            x2 = _num(el.get("x2"), f"elements[{i}].x2", 0, 2000)
            y2 = _num(el.get("y2"), f"elements[{i}].y2", 0, 2000)
            parts.append(
                f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="#e0524d" '
                f'stroke-width="5" marker-end="url(#ah)"/>'
            )
            label = el.get("label")
            if label:
                parts.append(
                    f'<text x="{(x1 + x2) / 2}" y="{(y1 + y2) / 2 - 10}" fill="#1b1b1f" '
                    f'font-size="16" text-anchor="middle" font-weight="600">{esc(str(label)[:120])}</text>'
                )
        elif kind == "box":
            x = _num(el.get("x"), f"elements[{i}].x", 0, 2000)
            y = _num(el.get("y"), f"elements[{i}].y", 0, 2000)
            w = _num(el.get("w", 120), f"elements[{i}].w", 2, 2000)
            h = _num(el.get("h", 60), f"elements[{i}].h", 2, 2000)
            parts.append(
                f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="10" fill="none" '
                f'stroke="#e0524d" stroke-width="4"/>'
            )
            label = el.get("label")
            if label:
                parts.append(
                    f'<text x="{x + w / 2}" y="{y + h / 2 + 6}" fill="#1b1b1f" font-size="15" '
                    f'text-anchor="middle" font-weight="600">{esc(str(label)[:120])}</text>'
                )
        elif kind == "circle":
            x = _num(el.get("x"), f"elements[{i}].x", 0, 2000)
            y = _num(el.get("y"), f"elements[{i}].y", 0, 2000)
            r = _num(el.get("radius", 30), f"elements[{i}].radius", 2, 2000)
            parts.append(
                f'<circle cx="{x}" cy="{y}" r="{r}" fill="none" stroke="#e0524d" stroke-width="4"/>'
            )
            label = el.get("label")
            if label:
                parts.append(
                    f'<text x="{x}" y="{y + 6}" fill="#1b1b1f" font-size="16" text-anchor="middle" '
                    f'font-weight="700">{esc(str(label)[:120])}</text>'
                )
        elif kind == "label":
            x = _num(el.get("x"), f"elements[{i}].x", 0, 2000)
            y = _num(el.get("y"), f"elements[{i}].y", 0, 2000)
            text = el.get("text") or el.get("label") or ""
            parts.append(
                f'<text x="{x}" y="{y}" fill="#1b1b1f" font-size="16" '
                f'font-weight="600">{esc(str(text)[:200])}</text>'
            )
        else:
            raise agents.ToolError(
                f"elements[{i}].kind must be arrow, box, circle or label."
            )
    parts.append("</svg>")

    out = _next_free("diagram", ".svg")
    out.write_text("\n".join(parts), encoding="utf-8")
    return {
        "saved": out.name,
        "elements_drawn": len(elements),
        "note": "The diagram is attached to your reply and shown in the chat.",
    }
