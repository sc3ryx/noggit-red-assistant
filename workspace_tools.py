"""Workspace file tools for the Noggit Red assistant."""

import contextvars
import fnmatch
import io
import json
import os
import re
import shutil
import subprocess
import time
import zipfile
from pathlib import Path

from mistralai import agents

WORKSPACE_DIR = Path(__file__).resolve().parent / "workspace"
WORKSPACE_DIR.mkdir(exist_ok=True)
UNPACKED_DIR = WORKSPACE_DIR / "unpacked"
BACKUPS_DIR = WORKSPACE_DIR.parent / "backups"


def backup_file(workspace_path: Path) -> Path | None:
    """Copy an existing workspace file into backups/ before it gets overwritten."""
    if not workspace_path.is_file():
        return None
    rel = workspace_path.relative_to(WORKSPACE_DIR)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup_path = BACKUPS_DIR / f"{rel.parent / rel.stem}.{stamp}{rel.suffix}.bak"
    counter = 2
    while backup_path.exists():
        backup_path = BACKUPS_DIR / f"{rel.parent / rel.stem}.{stamp}_{counter}{rel.suffix}.bak"
        counter += 1
    backup_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(workspace_path, backup_path)
    return backup_path

_stage_sink: contextvars.ContextVar = contextvars.ContextVar("noggit_stage_sink", default=None)


def report_stage(text: str) -> None:
    """Push a progress line to the UI stream when a request is active; no-op otherwise."""
    sink = _stage_sink.get()
    if sink is None:
        return
    try:
        sink(text)
    except Exception:
        pass


_active_tool_name: contextvars.ContextVar = contextvars.ContextVar("noggit_active_tool", default="")


def note_map_change(tool: str, target: str) -> None:
    """Append a change record to workspace/.map_state.json (best-effort, never raises)."""
    try:
        state_file = WORKSPACE_DIR / ".map_state.json"
        entries: list = []
        if state_file.is_file():
            try:
                loaded = json.loads(state_file.read_text(encoding="utf-8"))
                if isinstance(loaded, list):
                    entries = loaded
            except (OSError, ValueError):
                entries = []
        entries.append({
            "ts": time.strftime("%Y-%m-%d %H:%M"),
            "tool": tool or "edit",
            "file": target,
        })
        if len(entries) > 500:
            entries = entries[-400:]
        tmp = state_file.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(entries, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(state_file)
    except Exception:
        pass


def read_map_state(limit: int = 12) -> list[dict[str, str]]:
    """Read the last map change records from workspace/.map_state.json ([] when none).

    Entries pointing at files that no longer exist (deleted test copies, moved
    folders) are dropped: the change log is injected into the agent's prompt as
    "take this into account", and stale paths sent the agent chasing files that
    are gone.
    """
    try:
        state_file = WORKSPACE_DIR / ".map_state.json"
        if not state_file.is_file():
            return []
        loaded = json.loads(state_file.read_text(encoding="utf-8"))
        if not isinstance(loaded, list):
            return []
        alive = []
        for e in loaded:
            if not isinstance(e, dict):
                continue
            file_ref = str(e.get("file", "")).strip()
            if file_ref:
                try:
                    if not resolve_in_workspace(file_ref).exists():
                        continue
                except Exception:
                    continue
            alive.append(e)
        return alive[-limit:]
    except Exception:
        return []


MAX_TEXT_FILE_BYTES = 10 * 1024 * 1024
MAX_EXTRACT_TOTAL_BYTES = 2 * 1024 * 1024 * 1024
MAX_EXTRACT_FILES = 20_000


def resolve_in_workspace(relative_name: str) -> Path:
    name = relative_name.strip().lstrip("/\\")
    path = (WORKSPACE_DIR / name).resolve()
    if WORKSPACE_DIR.resolve() not in path.parents and path != WORKSPACE_DIR.resolve():
        raise agents.ToolError(
            f"Путь '{relative_name}' вне рабочей папки. Используй относительное имя, например 'unpacked/имя_архива/файл.adt' или 'notes.txt'."
        )
    return path


def list_files(include_unpacked: bool = False) -> list[dict[str, object]]:
    files = []
    for path in sorted(WORKSPACE_DIR.rglob("*")):
        if path.is_file():
            rel = path.relative_to(WORKSPACE_DIR).as_posix()
            if not include_unpacked and (rel == "unpacked" or rel.startswith("unpacked/")):
                continue
            files.append({"name": rel, "size_bytes": path.stat().st_size})
    return files


def match_pattern(path: Path, pattern: str) -> bool:
    """Match a workspace file against a wildcard pattern by its relative path or by name,
    so patterns like 'unpacked/mymap/*.adt' and plain '*.adt' both work.
    A comma- or semicolon-separated list acts as alternatives (any of them matches),
    so 'northrend_28_21.adt,northrend_28_22.adt' selects exactly those two tiles."""
    pattern = (pattern or "*.adt").lower().strip()
    rel = path.relative_to(WORKSPACE_DIR).as_posix().lower()
    return any(
        fnmatch.fnmatch(rel, one) or fnmatch.fnmatch(path.name.lower(), one)
        for one in (part.strip() for part in re.split(r"[,;]", pattern))
        if one
    )


def resolve_file_fuzzy(path: str):
    """Exact match first; then unpacked/ prefix fixes; then same name anywhere."""
    target = resolve_in_workspace(path)
    if target.is_file():
        return target
    try:
        rel = target.relative_to(WORKSPACE_DIR).as_posix()
    except ValueError:
        rel = path.replace("\\", "/")
    parts = [p for p in rel.split("/") if p]
    base = parts[-1] if parts else ""
    if not base:
        return target
    if parts[0] == "unpacked" and len(parts) > 1:
        cand = resolve_in_workspace("/".join(parts[1:]))
    else:
        cand = resolve_in_workspace("unpacked/" + "/".join(parts))
    if cand.is_file():
        return cand
    for base_variant in (base, base.replace(" ", "_"), base.replace("_", " ")):
        if any(ch in base_variant for ch in "*?["):
            continue
        matches = sorted(
            (p for p in WORKSPACE_DIR.rglob(base_variant) if p.is_file()),
            key=lambda p: (len(p.parts), str(p)),
        )
        if len(matches) > 1:
            rels = ", ".join(
                p.relative_to(WORKSPACE_DIR).as_posix() for p in matches[:5]
            )
            raise agents.ToolError(
                f"Имя файла неоднозначно: '{base_variant}' найдено в {len(matches)} местах "
                f"({rels}). Укажи точный относительный путь, иначе можно отредактировать не тот файл."
            )
        if matches:
            return matches[0]
    tile = re.fullmatch(r"(-?\d+)[ _](-?\d+)\.(\w+)", base)
    if tile:
        x, y, ext = tile.groups()
        ext = re.sub(r"[^A-Za-z0-9]", "", ext)
        if not ext:
            return target
        for p in sorted(WORKSPACE_DIR.rglob(f"*_{x}_{y}.{ext}")):
            if p.is_file():
                return p
    # zone-named tile ("icecrown_29_21.adt" -> "northrend_29_21.adt"): the model
    # keeps building paths from the zone it was given; the same tile exists
    # under the continent map name once copy_map_files resolved the zone.
    zone_tile = re.fullmatch(r"([a-z]+)[ _](-?\d+)[ _](-?\d+)\.(\w+)", base.lower())
    if zone_tile:
        zone, x, y, ext = zone_tile.groups()
        resolved, _note = _zone_map_for_tile(zone)
        if resolved:
            for p in sorted(WORKSPACE_DIR.rglob(f"{resolved}_{x}_{y}.{ext}")):
                if p.is_file():
                    return p
    return target


def _zone_map_for_tile(zone: str) -> tuple[str, str]:
    try:
        from paths_tools import resolve_zone_to_map

        return resolve_zone_to_map(zone)
    except Exception:
        return "", ""


def _is_groq() -> bool:
    return os.environ.get("NOGGIT_BACKEND", "").strip().lower() == "groq"


def _client_path_hint(folder: str) -> str:
    f = (folder or "").replace("/", "\\").lower()
    if ":\\" in f or f.startswith("\\\\") or "\\world\\" in f:
        return (
            " Это абсолютный путь с диска - рабочие инструменты видят ТОЛЬКО папку workspace приложения. "
            "Для файлов из сохранённых папок (клиент 3.3.5, Noggit Red, upconverter) вызывай "
            "locate_map_files(map_name='<имя карты>') - он ищет по всем сохранённым путям, включая вложенные "
            "World\\Maps, а скопировать найденное позволяет copy_map_files. Сохранённые пути показывает show_paths."
        )
    return (
        " В workspace файлов карты нет. Цепочка: 1) locate_map_files('<имя карты>') - он ищет по сохранённым "
        "папкам и сам находит папку карт на диске, если пути не сохранены; 2) copy_map_files('<имя карты>') - "
        "копирует файлы в workspace; 3) дальше adt_detect_format и правка. Не спрашивай пользователя путь - найди сам."
    )


@agents.tool(model_access="direct")
async def list_workspace_files(folder: str = "") -> list[dict[str, object]]:
    """List workspace files with sizes, including files unpacked from archives (unpacked/).
    In a big workspace narrow it down: folder="unpacked/northrend" lists only that subtree.
    """
    files = list_files(include_unpacked=True)
    if not files and not folder:
        raise agents.ToolError(
            "Рабочая папка пуста - файлов карты здесь нет. Цепочка: 1) locate_map_files('<имя карты>') - "
            "он ищет по сохранённым папкам и сам находит папку карт на диске, если пути не сохранены; "
            "2) copy_map_files('<имя карты>') - копирует файлы в workspace; 3) дальше adt_detect_format и правка. "
            "Не спрашивай пользователя путь - найди сам."
        )
    if folder:
        clean = folder.strip().strip("/")
        prefix = clean + "/"
        matched = [f for f in files if f["name"] == clean or f["name"].startswith(prefix)]
        if not matched:
            top = sorted({n.split("/")[0] for n in (f["name"] for f in files)})
            parts = clean.split("/")
            existing = ""
            for depth in range(len(parts) - 1, 0, -1):
                prefix = "/".join(parts[:depth])
                if any(f["name"] == prefix or f["name"].startswith(prefix + "/") for f in files):
                    existing = prefix
                    break
            location = f" Файлы есть в '{existing}' - вызывай с этим folder." if existing else ""
            raise agents.ToolError(
                f"В рабочей папке нет файлов в '{folder}'. Папки верхнего уровня: {', '.join(top[:20])}.{location}"
                + _client_path_hint(folder)
            )
        files = matched
    budget = 4000 if not _is_groq() else 2500
    out: list[dict[str, object]] = []
    used = 0
    for f in files:
        line = len(str(f["name"])) + 25
        if out and used + line > budget:
            out.append({
                "truncated": True,
                "total_files": len(files),
                "shown": len(out),
                "name": (f"\u2026 и ещё {len(files) - len(out)} файлов — вызови снова с folder=\"<папка>\", "
                         "например folder=\"unpacked/northrend\""),
                "size_bytes": 0,
            })
            break
        out.append(f)
        used += line
    return out


@agents.tool(model_access="direct")
async def search_workspace_files(pattern: str, folder: str = "") -> dict[str, object]:
    """Search the WHOLE workspace recursively - every subfolder, including unpacked/ - for files
    whose name or path matches a wildcard mask. pattern examples: '*.adt', '*17_24*',
    'northrend*.wdt', '*.wdl', '*tex*'. folder: optional subfolder to search inside
    (e.g. 'unpacked/northrend'). Use this instead of repeated list_workspace_files calls when
    looking for specific files. Returns matched file paths with sizes and the total count."""
    mask = (pattern or "").strip().replace("\\", "")
    if not mask:
        raise agents.ToolError("Укажи маску поиска, например '*.adt' или '*17_24*'.")
    files = list_files(include_unpacked=True)
    if folder:
        clean = folder.strip().replace("\\", "/").strip("/")
        prefix = clean + "/"
        files = [f for f in files if f["name"] == clean or f["name"].startswith(prefix)]
        if not files:
            top = sorted({n.split("/")[0] for n in (f["name"] for f in list_files(include_unpacked=True))})
            raise agents.ToolError(
                f"В рабочей папке нет файлов в '{folder}'. Папки верхнего уровня: {', '.join(top[:20])}."
                + _client_path_hint(folder)
            )
    mask_l = mask.lower().strip("/")
    matched = [
        f for f in files
        if fnmatch.fnmatch(f["name"].lower(), mask_l)
        or fnmatch.fnmatch(f["name"].rsplit("/", 1)[-1].lower(), mask_l)
    ]
    next_action: str = ""
    if not matched:
        ext = os.path.splitext(mask_l)[1]
        same_ext = sorted({f["name"] for f in files if ext and f["name"].lower().endswith(ext)})
        tokens = [t for t in re.findall(r"[a-z0-9]+", mask_l) if len(t) > 2]
        similar = sorted(
            {
                f["name"]
                for f in files
                if any(t in f["name"].lower() for t in tokens)
            }
        )
        examples = (same_ext or similar or [f["name"] for f in files])[:12]
        next_action = (
            "Ничего не найдено — файла/тайла НЕ СУЩЕСТВУЕТ. НЕ повторяй поиск этого же файла "
            "с другими масками. Существующие файлы (с расширением "
            f"{ext or 'любым'}): " + (", ".join(examples) if examples else "(рабочая папка пуста)")
            + ". Дальше: покажи пользователю, какие тайлы реально есть, map_preview "
            "(только по явной просьбе) или спроси точное имя/место."
        )
    cap = 300
    return {
        "next_action": next_action,
        "pattern": mask,
        "folder": folder or "вся рабочая папка (все подпапки)",
        "matched_count": len(matched),
        "truncated": len(matched) > cap,
        "matches": matched[:cap],
    }


@agents.tool(model_access="direct")
async def read_workspace_file(path: str) -> str:
    """Read a workspace file's full text content. Call list_workspace_files first to see what exists."""
    target = resolve_file_fuzzy(path)
    if not target.is_file():
        available = ", ".join(f["name"] for f in list_files(include_unpacked=True)) or "(empty)"
        raise agents.ToolError(f"Файл '{path}' не найден. Файлы рабочей папки: {available}")
    path = target.relative_to(WORKSPACE_DIR).as_posix()
    if target.stat().st_size > MAX_TEXT_FILE_BYTES:
        raise agents.ToolError(f"Файл '{path}' слишком большой для чтения как текст (максимум 10 МБ).")
    text = target.read_text(encoding="utf-8", errors="replace")
    cap = 4000 if _is_groq() else 60000
    if len(text) > cap:
        total = len(text)
        text = (
            text[:cap]
            + f"\n(\u043f\u043e\u043a\u0430\u0437\u0430\u043d\u044b \u043f\u0435\u0440\u0432\u044b\u0435 {cap} \u0438\u0437 {total} \u0441\u0438\u043c\u0432\u043e\u043b\u043e\u0432 \u0444\u0430\u0439\u043b\u0430; \u043f\u043e\u043f\u0440\u043e\u0441\u0438 \u043d\u0443\u0436\u043d\u0443\u044e \u0447\u0430\u0441\u0442\u044c \u043e\u0442\u0434\u0435\u043b\u044c\u043d\u043e)"
        )
    return text


@agents.tool(model_access="direct")
async def list_backups() -> list[dict[str, object]]:
    """List backup copies (made automatically before a file was overwritten)."""
    out = []
    if BACKUPS_DIR.is_dir():
        for path in sorted(BACKUPS_DIR.rglob("*.bak"), key=lambda p: p.stat().st_mtime, reverse=True):
            out.append(
                {
                    "name": path.relative_to(BACKUPS_DIR).as_posix(),
                    "size_bytes": path.stat().st_size,
                    "time": path.stat().st_mtime,
                }
            )
    return out


@agents.tool(model_access="direct")
async def restore_backup(name: str) -> str:
    """Restore a backup copy back into the workspace (the current version is
    itself backed up first). Use list_backups to see available names."""
    import re

    rel = name.strip().lstrip("/\\")
    backup_path = (BACKUPS_DIR / rel).resolve()
    if BACKUPS_DIR.resolve() not in backup_path.parents or backup_path.suffix != ".bak":
        raise agents.ToolError(
            f"Invalid backup name '{name}'. Use list_backups and pass a name from the list."
        )
    if not backup_path.is_file():
        raise agents.ToolError(f"Бэкап '{name}' не найден.")
    rel_without_bak = rel.removesuffix(".bak")
    match = re.match(r"^(?:(.+)\.)?\d{8}-\d{6}(?:_\d+)?(?:\.([^.]+))?$", rel_without_bak)
    if not match:
        raise agents.ToolError(
            f"Cannot map backup '{name}' back to a workspace file."
        )
    if match.group(1):
        restored_name = ".".join(p for p in (match.group(1), match.group(2)) if p)
    else:
        restored_name = rel_without_bak
    restored = WORKSPACE_DIR / restored_name
    restored.parent.mkdir(parents=True, exist_ok=True)
    if restored.exists():
        backup_file(restored)
    shutil.copy2(backup_path, restored)
    note_map_change("restore_backup", restored.relative_to(WORKSPACE_DIR).as_posix())
    return (
        f"Restored '{restored.relative_to(WORKSPACE_DIR).as_posix()}' from backup."
    )


@agents.tool(model_access="direct")
async def diagnose_regression(path: str) -> dict[str, object]:
    """'It worked before, it is broken now'? Compares the current workspace file with its automatic
    backup copies (newest first) and reports which backup first differs, since when, and - for ADT
    files - which of the two passes adt_check. Read-only: changes nothing. Use restore_backup with the
    reported backup name to roll back."""
    target = resolve_in_workspace(path)
    if not target.is_file():
        raise agents.ToolError(f"файл '{path}' не найден в workspace - вызови list_workspace_files.")
    rel = target.relative_to(WORKSPACE_DIR).as_posix()
    current = target.read_bytes()

    candidates: list[Path] = []
    if BACKUPS_DIR.is_dir():
        for backup_path in BACKUPS_DIR.rglob("*.bak"):
            rel_without_bak = backup_path.relative_to(BACKUPS_DIR).as_posix().removesuffix(".bak")
            match = re.match(r"^(?:(.+)\.)?\d{8}-\d{6}(?:_\d+)?(?:\.([^.]+))?$", rel_without_bak)
            if not match:
                continue
            if match.group(1):
                original = ".".join(p for p in (match.group(1), match.group(2)) if p)
            else:
                original = rel_without_bak
            if original == rel:
                candidates.append(backup_path)
    candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)

    result: dict[str, object] = {
        "file": rel,
        "current_size_bytes": len(current),
        "backups_found": len(candidates),
    }
    if not candidates:
        result["verdict"] = (
            "бэкапов для этого файла нет - откатить нечего. "
            "Если файл был сломан изначально, попроси у пользователя исходник."
        )
        return result

    matches_newest = False
    try:
        matches_newest = candidates[0].read_bytes() == current
    except OSError:
        pass
    result["current_matches_newest_backup"] = matches_newest

    first_diff: Path | None = None
    checked = 0
    for backup_path in candidates:
        if checked >= 10:
            break
        checked += 1
        try:
            if backup_path.read_bytes() != current:
                first_diff = backup_path
                break
        except OSError:
            continue

    current_warnings: list[str] | None = None
    backup_warnings: list[str] | None = None
    if target.suffix.lower() == ".adt":
        from adt_tools import _ADT_CACHE, _adt_check_report

        try:
            current_warnings = list(_adt_check_report(target)["warnings"])
        except Exception:
            current_warnings = None
        if first_diff is not None:
            probe = WORKSPACE_DIR / f".__regression_probe_{os.getpid()}.adt"
            try:
                shutil.copy2(first_diff, probe)
                backup_warnings = list(_adt_check_report(probe)["warnings"])
            except Exception:
                backup_warnings = None
            finally:
                try:
                    probe.unlink(missing_ok=True)
                    _ADT_CACHE.pop(probe, None)
                except Exception:
                    pass
    result["current_adt_check"] = current_warnings
    result["backup_adt_check"] = backup_warnings

    if first_diff is None:
        result["verdict"] = (
            "текущий файл байт-в-байт совпадает со всеми последними бэкапами - "
            "правки после них не сохранялись; проблема, скорее всего, была в файле изначально."
        )
        return result

    backup_name = first_diff.relative_to(BACKUPS_DIR).as_posix()
    result["first_differing_backup"] = {
        "name": backup_name,
        "time": first_diff.stat().st_mtime,
        "size_bytes": first_diff.stat().st_size,
    }
    if matches_newest:
        result["verdict"] = (
            f"файл совпадает с последним бэкапом ({backup_name}); отличия есть только со "
            "старыми копиями."
        )
    elif (
        current_warnings is not None
        and backup_warnings is not None
        and backup_warnings == ["no problems detected"]
        and current_warnings != ["no problems detected"]
    ):
        result["verdict"] = (
            f"в текущей версии {len(current_warnings)} предупреждений adt_check, а в бэкапе "
            f"{backup_name} их нет - повредила одна из последних правок. Откат: "
            f"restore_backup('{backup_name}') (текущая версия сама сохранится в бэкап)."
        )
    else:
        result["verdict"] = (
            f"ближайшее состояние до правки - бэкап {backup_name}. Откат: "
            f"restore_backup('{backup_name}') (текущая версия сама сохранится в бэкап)."
        )
    return result


@agents.tool(model_access="direct")
async def write_workspace_file(path: str, new_content: str) -> str:
    """Create or overwrite a workspace file with new full text content."""
    target = resolve_in_workspace(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    backup_file(target)
    target.write_text(new_content, encoding="utf-8")
    return f"Saved '{target.relative_to(WORKSPACE_DIR).as_posix()}' ({len(new_content.encode('utf-8'))} bytes)."


class _SevenZipInfo:
    def __init__(self, filename: str, size: int, is_dir: bool) -> None:
        self.filename = filename
        self.file_size = size
        self._dir = is_dir

    def is_dir(self) -> bool:
        return self._dir


class _SevenZipArchive:
    def __init__(self, path: Path) -> None:
        try:
            import py7zr
        except ImportError:
            raise agents.ToolError("Для .7z нужен пакет 'py7zr': выполни uv add py7zr и перезапусти приложение.")
        try:
            self._archive = py7zr.SevenZipFile(path)
        except Exception as exc:
            raise agents.ToolError(f"Не удалось открыть 7z-архив: {exc}")

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> bool:
        self._archive.close()
        return False

    def infolist(self) -> list[_SevenZipInfo]:
        return [
            _SevenZipInfo(info.filename, info.uncompressed, info.is_directory)
            for info in self._archive.list()
        ]

    def extract_to(self, dest: Path) -> None:
        self._archive.extractall(dest)

    def extract_member(self, info: _SevenZipInfo, dest: Path) -> None:
        self._archive.reset()
        self._archive.extract(targets=[info.filename], path=str(dest))


_RAR_TOOL: list[tuple[str, str]] = []


def _find_rar_tool() -> str:
    """Find an unpacker executable: unrar, WinRAR or 7-Zip (Windows paths included)."""
    if _RAR_TOOL:
        if Path(_RAR_TOOL[0][0]).exists():
            return _RAR_TOOL[0][0]
        _RAR_TOOL.clear()
    candidates: list[str] = []
    for name in ("unrar", "rar", "7z"):
        exe = shutil.which(name)
        if exe:
            candidates.append(exe)
    pf = os.environ.get("ProgramFiles", r"C:\Program Files")
    pf86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    lad = os.environ.get("LOCALAPPDATA", "")
    for base in (pf, pf86, lad):
        if not base:
            continue
        b = Path(base)
        candidates += [
            str(b / "WinRAR" / "UnRAR.exe"),
            str(b / "WinRAR" / "Rar.exe"),
            str(b / "7-Zip" / "7z.exe"),
        ]
    for cand in candidates:
        if Path(cand).exists():
            kind = "7z" if cand.lower().endswith("7z.exe") else "unrar"
            _RAR_TOOL.append((cand, kind))
            return cand
    return ""


class _RarEntry:
    def __init__(self, filename: str, file_size: int, is_directory: bool):
        self.filename = filename
        self.file_size = file_size
        self._dir = is_directory

    def is_dir(self) -> bool:
        return self._dir


class _RarToolArchive:
    """RAR adapter backed by 7z.exe when no unrar executable exists."""

    def __init__(self, path: Path, tool: str):
        self.path = path
        self.tool = tool

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def _run(self, args: list[str], binary: bool = False):
        try:
            proc = subprocess.run([self.tool, *args], capture_output=True, timeout=900)
        except Exception as exc:
            raise agents.ToolError(f"Не удалось распаковать RAR-архив: {exc}")
        if proc.returncode != 0:
            err = proc.stderr.decode("utf-8", "replace").strip() or proc.stdout.decode("utf-8", "replace").strip()
            raise agents.ToolError(f"Не удалось распаковать RAR-архив: {err[:300]}")
        return proc.stdout if binary else proc.stdout.decode("utf-8", "replace")

    def infolist(self) -> list[_RarEntry]:
        out = self._run(["l", "-ba", str(self.path)])
        entries: list[_RarEntry] = []
        for line in out.splitlines():
            parts = line.split(None, 5)
            if len(parts) < 6:
                continue
            try:
                size = int(parts[3])
            except ValueError:
                continue
            entries.append(_RarEntry(parts[5].strip(), size, "D" in parts[2].upper()))
        return entries

    def open(self, info: _RarEntry):
        data = self._run(["e", "-so", str(self.path), info.filename], binary=True)
        return io.BytesIO(data)

    def extract_to(self, dest: Path) -> None:
        self._run(["x", "-y", "-o" + str(dest), str(self.path)])

    def extract_member(self, info: _RarEntry, dest: Path) -> None:
        target = dest / info.filename
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(self.open(info).read())


def _open_archive(target: Path):
    suffix = target.suffix.lower()
    if suffix == ".zip":
        return zipfile.ZipFile(target)
    if suffix == ".rar":
        try:
            import rarfile
        except ImportError:
            raise agents.ToolError("Поддержка RAR требует пакет 'rarfile': uv add rarfile")
        tool = _find_rar_tool()
        if not tool:
            raise agents.ToolError(
                "Не найден распаковщик RAR. Установи WinRAR или 7-Zip и перезапусти приложение."
            )
        if _RAR_TOOL[0][1] == "7z":
            return _RarToolArchive(target, tool)
        rarfile.UNRAR_TOOL = tool
        try:
            return rarfile.RarFile(target)
        except rarfile.Error as exc:
            raise agents.ToolError(f"Не удалось открыть RAR-архив: {exc}")
    if suffix == ".7z":
        return _SevenZipArchive(target)
    raise agents.ToolError(f"Неподдерживаемый тип архива '{suffix}'. Поддерживаются .zip, .rar и .7z.")


def _member_path_safe(name: str) -> bool:
    if not name or name.startswith(("/", "\\")) or (len(name) > 1 and name[1] == ":"):
        return False
    return ".." not in re.split(r"[\\\\/]+", name)


def _finish_bulk_extract(dest: Path, members: list) -> tuple[int, int]:
    dest_res = dest.resolve()
    extracted = 0
    written_total = 0
    for info in members:
        path = dest / info.filename
        if path.is_symlink():
            path.unlink(missing_ok=True)
            continue
        if info.is_dir() or info.filename.endswith("/") or not path.is_file():
            continue
        try:
            if dest_res not in path.resolve().parents:
                path.unlink(missing_ok=True)
                continue
            written_total += path.stat().st_size
        except OSError:
            continue
        extracted += 1
    if written_total > MAX_EXTRACT_TOTAL_BYTES:
        shutil.rmtree(dest, ignore_errors=True)
        raise agents.ToolError(
            "Распаковка остановлена: извлечено больше чем 2 ГБ реальных данных — "
            "архив повреждён или это zip-бомба. Распакуй выборочно."
        )
    return extracted, written_total


def auto_unpack(target: Path, folder: str = "", pattern: str = "") -> tuple[str, int]:
    """Unpack an archive into a workspace folder, merging into any existing folder without deleting it:
    files from the archive are overwritten, all other files (e.g. user edits) are kept. pattern: optional
    wildcard mask ("*17_24*") to extract only matching members. Returns (folder_name, file_count)."""
    base = (folder or target.stem).strip() or "extracted"
    dest = (UNPACKED_DIR / base).resolve()
    if UNPACKED_DIR.resolve() not in dest.parents and dest != UNPACKED_DIR.resolve():
        raise agents.ToolError(f"Некорректное имя папки для распаковки: '{base}'.")
    dest.mkdir(parents=True, exist_ok=True)
    with _open_archive(target) as archive:
        members = archive.infolist()
        if pattern.strip():
            pat = pattern.strip()
            members = [
                info for info in members
                if fnmatch.fnmatch(info.filename, pat)
                or fnmatch.fnmatch(info.filename.rsplit("/", 1)[-1], pat)
            ]
            if not members:
                raise agents.ToolError(
                    f"\u0412 \u0430\u0440\u0445\u0438\u0432\u0435 \u043d\u0435\u0442 \u0444\u0430\u0439\u043b\u043e\u0432 \u043f\u043e \u043c\u0430\u0441\u043a\u0435 '{pattern}'. "
                    "\u041f\u043e\u0441\u043c\u043e\u0442\u0440\u0438 \u0442\u043e\u0447\u043d\u044b\u0435 \u0438\u043c\u0435\u043d\u0430 \u0447\u0435\u0440\u0435\u0437 list_archive_contents."
                )
        if len(members) > MAX_EXTRACT_FILES:
            raise agents.ToolError(f"В архиве слишком много файлов ({len(members)}) — распакуй выборочно.")
        total = 0
        for info in members:
            total += info.file_size
            if total > MAX_EXTRACT_TOTAL_BYTES:
                raise agents.ToolError("Архив распаковывается больше чем в 2 ГБ — распакуй выборочно.")
        extracted = 0
        written_total = 0
        bulk = (
            hasattr(archive, "extract_to")
            and not pattern.strip()
            and all(_member_path_safe(info.filename) for info in members)
        )
        if bulk:
            if len(members) > 50:
                report_stage(f"Распаковываю {len(members)} файлов одним проходом…")
            archive.extract_to(dest)
            extracted, written_total = _finish_bulk_extract(dest, members)
            if len(members) > 50:
                report_stage(f"Распаковка завершена: {extracted} файлов")
            return dest.relative_to(WORKSPACE_DIR).as_posix(), extracted
        for member_ix, info in enumerate(members):
            if len(members) > 50 and member_ix % 25 == 0:
                report_stage(f"Распаковка: {member_ix}/{len(members)} файлов")
            raw_member = dest / info.filename
            if raw_member.is_symlink():
                raw_member.unlink()
            member_target = raw_member.resolve()
            if dest.resolve() not in member_target.parents and member_target != dest.resolve():
                continue
            if info.is_dir() or info.filename.endswith("/"):
                raw_member.mkdir(parents=True, exist_ok=True)
                continue
            raw_member.parent.mkdir(parents=True, exist_ok=True)
            if hasattr(archive, "extract_member"):
                archive.extract_member(info, dest)
                if raw_member.is_symlink():
                    raw_member.unlink(missing_ok=True)
                    continue
                written_total += raw_member.stat().st_size
            else:
                try:
                    with archive.open(info) as src, open(raw_member, "wb") as out:
                        while chunk := src.read(1024 * 1024):
                            written_total += len(chunk)
                            if written_total > MAX_EXTRACT_TOTAL_BYTES:
                                raise agents.ToolError(
                                    "Распаковка остановлена: извлечено больше 2 ГБ реальных данных — "
                                    "архив повреждён или это zip-бомба. Распакуй выборочно."
                                )
                            out.write(chunk)
                except agents.ToolError:
                    raw_member.unlink(missing_ok=True)
                    raise
            if written_total > MAX_EXTRACT_TOTAL_BYTES:
                raise agents.ToolError(
                    "Распаковка остановлена: извлечено больше 2 ГБ реальных данных — "
                    "архив повреждён или это zip-бомба. Распакуй выборочно."
                )
            extracted += 1
    return dest.relative_to(WORKSPACE_DIR).as_posix(), extracted


@agents.tool(model_access="direct")
async def list_archive_contents(path: str) -> list[dict[str, object]]:
    """List members of a .zip, .rar or .7z archive in the workspace, with sizes."""
    target = resolve_in_workspace(path)
    if not target.is_file():
        raise agents.ToolError(f"Архив '{path}' не найден в рабочей папке.")
    with _open_archive(target) as archive:
        entries = [
            {"name": info.filename, "size_bytes": info.file_size}
            for info in archive.infolist()
        ]
    budget = 8000
    out: list[dict[str, object]] = []
    used = 0
    for e in entries:
        line = len(str(e["name"])) + 25
        if out and used + line > budget:
            out.append({
                "truncated": True,
                "total_entries": len(entries),
                "shown": len(out),
                "note": (f"Показаны первые {len(out)} из {len(entries)} записей — список обрезан, "
                         "чтобы не переполнять контекст. Не читай архив целиком: вызови extract_archive "
                         "и работай с распакованными файлами через list_workspace_files."),
            })
            break
        out.append(e)
        used += line
    return out


@agents.tool(model_access="direct")
async def extract_archive(path: str, folder: str = "", pattern: str = "") -> str:
    """Extract a .zip, .rar or .7z archive from the workspace into a new folder (default: named after the archive).
    pattern: optional wildcard mask ("*17_24*") to extract ONLY matching files - much faster for big archives.
    Returns the number of extracted files. The app already auto-unpacks uploads - check list_workspace_files first.
    """
    target = resolve_in_workspace(path)
    if not target.is_file():
        raise agents.ToolError(f"Архив '{path}' не найден в рабочей папке.")
    folder, extracted = auto_unpack(target, folder, pattern)
    matched = f" по маске '{pattern}'" if pattern.strip() else ""
    return f"Распаковано файлов: {extracted}{matched} из '{path}' в папку '{folder}/'."
