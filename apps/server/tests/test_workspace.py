"""Workspace paths are untrusted even when the UI constructed the request."""

from __future__ import annotations

import asyncio

import pytest

from flow_view_server.runner import RunRequest, Runner

from flow_view_server.workspace import (
    MAX_FILE_BYTES,
    MAX_FILES,
    MAX_TOTAL_BYTES,
    validate_workspace,
    write_workspace,
)


@pytest.mark.parametrize("language,extension", [
    ("python", "py"), ("javascript", "js"), ("c", "c"),
    ("cpp", "hpp"), ("java", "java"),
])
def test_workspace_accepts_nested_language_sources(tmp_path, language, extension):
    files = {f"MODULES/nested/helper.{extension}": "value\n"}
    safe = validate_workspace(language, files)
    write_workspace(tmp_path, safe)
    assert (tmp_path / f"MODULES/nested/helper.{extension}").read_text(encoding="utf-8") == "value\n"
    files.clear()
    assert len(safe) == 1


@pytest.mark.parametrize("path", [
    "../outside.py", "MODULES/../outside.py", "MODULES//outside.py",
    "MODULES/./outside.py", "MODULES/../../outside.py", "/MODULES/outside.py",
    "C:/MODULES/outside.py", "C:\\MODULES\\outside.py", "//host/share/outside.py",
    "modules/outside.py", "MODULES/outside.txt", "MODULES/.hidden.py",
    "MODULES/name.py/extra.py", "MODULES/nested/evil.py/child.py",
    "MODULES/file-name.py", "MODULES/Ω.py", "MODULES/outside.py ",
])
def test_workspace_rejects_unsafe_and_unsupported_paths(path):
    with pytest.raises(ValueError):
        validate_workspace("python", {path: "safe"})


def test_workspace_rejects_case_insensitive_duplicates():
    with pytest.raises(ValueError, match="Duplicate"):
        validate_workspace("python", {"MODULES/Helper.py": "1", "MODULES/helper.py": "2"})


@pytest.mark.parametrize("files", [
    ["MODULES/a.py"], {"MODULES/a.py": 1},
    {"MODULES/a.py": "a" * (MAX_FILE_BYTES + 1)},
    {f"MODULES/file{i}.py": "" for i in range(MAX_FILES + 1)},
    {f"MODULES/file{i}.py": "a" * MAX_FILE_BYTES for i in range(5)},
])
def test_workspace_rejects_invalid_shapes_and_limits(files):
    with pytest.raises(ValueError):
        validate_workspace("python", files)


def test_workspace_respects_total_limit_exactly():
    safe = validate_workspace("python", {
        f"MODULES/file{i}.py": "a" * MAX_FILE_BYTES for i in range(MAX_TOTAL_BYTES // MAX_FILE_BYTES)
    })
    assert sum(len(text) for text in safe.values()) == MAX_TOTAL_BYTES


def test_runner_rejects_untrusted_paths_before_creating_a_directory(monkeypatch):
    def forbidden(**_kwargs):
        pytest.fail("the runner created a directory before validating MODULES")

    monkeypatch.setattr("flow_view_server.runner.tempfile.mkdtemp", forbidden)
    request = RunRequest(source="print(1)", modules={"MODULES/../../outside.py": "unsafe"})
    with pytest.raises(ValueError, match="MODULES"):
        asyncio.run(Runner(request).start())


def test_workspace_refuses_symlink_escape(tmp_path):
    outside = tmp_path.parent / "escape.py"
    try:
        (tmp_path / "MODULES").symlink_to(tmp_path.parent, target_is_directory=True)
    except OSError:
        pytest.skip("Creating symlinks requires an OS privilege not available here")
    with pytest.raises(ValueError, match="escapes"):
        write_workspace(tmp_path, {"MODULES/escape.py": "unsafe"})
    assert not outside.exists()
