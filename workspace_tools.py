"""Workspace file tools for the Noggit Red assistant."""

from pathlib import Path

from mistralai import agents

WORKSPACE_DIR = Path(__file__).resolve().parent / "workspace"
WORKSPACE_DIR.mkdir(exist_ok=True)

MAX_FILE_BYTES = 10 * 1024 * 1024


def resolve_in_workspace(relative_name: str) -> Path:
    name = relative_name.strip().lstrip("/\\")
    path = (WORKSPACE_DIR / name).resolve()
    if WORKSPACE_DIR.resolve() not in path.parents and path != WORKSPACE_DIR.resolve():
        raise agents.ToolError(
            f"Path '{relative_name}' is outside the workspace. Use a plain file name like 'notes.txt'."
        )
    return path


def list_files() -> list[dict[str, object]]:
    files = []
    for path in sorted(WORKSPACE_DIR.rglob("*")):
        if path.is_file():
            rel = path.relative_to(WORKSPACE_DIR).as_posix()
            files.append({"name": rel, "size_bytes": path.stat().st_size})
    return files


@agents.tool(model_access="direct")
async def list_workspace_files() -> list[dict[str, object]]:
    """List files in the workspace with their sizes."""
    return list_files()


@agents.tool(model_access="direct")
async def read_workspace_file(path: str) -> str:
    """Read a workspace file's full text content. Call list_workspace_files first to see what exists."""
    target = resolve_in_workspace(path)
    if not target.is_file():
        available = ", ".join(f["name"] for f in list_files()) or "(empty)"
        raise agents.ToolError(f"File '{path}' not found. Workspace files: {available}")
    if target.stat().st_size > MAX_FILE_BYTES:
        raise agents.ToolError(f"File '{path}' is too large to read as text (max 10 MB).")
    return target.read_text(encoding="utf-8", errors="replace")


@agents.tool(model_access="direct")
async def write_workspace_file(path: str, new_content: str) -> str:
    """Create or overwrite a workspace file with new full text content."""
    target = resolve_in_workspace(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(new_content, encoding="utf-8")
    return f"Saved '{target.relative_to(WORKSPACE_DIR).as_posix()}' ({len(new_content.encode('utf-8'))} bytes)."
