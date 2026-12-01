"""Bounded, source-only files in a per-run MODULES directory.

The browser is not trusted. Validate again at the runner boundary before creating a temporary
workspace, including direct RunRequest callers that never went through the WebSocket.
"""

from __future__ import annotations

import re
from pathlib import Path

MAX_FILES = 32
MAX_FILE_BYTES = 256 * 1024
MAX_TOTAL_BYTES = 1024 * 1024
MAX_PATH_BYTES = 160
_ALLOWED = {
    "python": frozenset({".py"}),
    "javascript": frozenset({".js"}),
    "c": frozenset({".c", ".h"}),
    "cpp": frozenset({".cpp", ".cc", ".h", ".hpp"}),
    "java": frozenset({".java"}),
}
_SEGMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")


def validate_workspace(language: str, files: object) -> dict[str, str]:
    """Return an independently owned, validated mapping of relative source paths to text."""
    if files is None:
        return {}
    if not isinstance(files, dict) or len(files) > MAX_FILES:
        raise ValueError(f"MODULES must contain at most {MAX_FILES} source files.")
    allowed = _ALLOWED.get(language)
    if allowed is None:
        raise ValueError("Unsupported workspace language.")
    result: dict[str, str] = {}
    seen: set[str] = set()
    total = 0
    for path, text in files.items():
        if not isinstance(path, str) or not isinstance(text, str):
            raise ValueError("MODULES paths and file contents must be text.")
        if len(path.encode("utf-8")) > MAX_PATH_BYTES or "\\" in path or ":" in path:
            raise ValueError(f"Invalid MODULES path: {path!r}.")
        parts = path.split("/")
        if not 2 <= len(parts) <= 5 or parts[0] != "MODULES":
            raise ValueError(f"Files must be relative to MODULES/: {path!r}.")
        stem, dot, extension = parts[-1].rpartition(".")
        if (not dot or not all(_SEGMENT.fullmatch(part) for part in parts[1:-1])
                or not _SEGMENT.fullmatch(stem) or f".{extension}" not in allowed):
            raise ValueError(f"Unsupported or invalid MODULES file: {path!r}.")
        if path.casefold() in seen:
            raise ValueError(f"Duplicate MODULES file: {path!r}.")
        seen.add(path.casefold())
        size = len(text.encode("utf-8"))
        if size > MAX_FILE_BYTES:
            raise ValueError(f"MODULES file exceeds {MAX_FILE_BYTES} bytes: {path!r}.")
        total += size
        if total > MAX_TOTAL_BYTES:
            raise ValueError(f"MODULES exceeds {MAX_TOTAL_BYTES} bytes in total.")
        result[path] = text
    return result


def write_workspace(workdir: Path, files: dict[str, str]) -> None:
    """Materialize validated files inside a fresh temporary directory, before child execution."""
    root = workdir.resolve(strict=True)
    for relative, text in files.items():
        target = root.joinpath(*relative.split("/"))
        if not target.resolve().is_relative_to(root):
            raise ValueError("MODULES path escapes the temporary workspace.")
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.resolve().is_relative_to(root) or target.is_symlink():
            raise ValueError("MODULES path escapes the temporary workspace.")
        target.write_text(text, encoding="utf-8", newline="\n")
