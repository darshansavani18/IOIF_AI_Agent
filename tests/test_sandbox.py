"""Tests for Windows-safe canonical SandboxGuard (Invariant I3)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from ioif.errors import SandboxViolationError
from safety.sandbox import SandboxGuard


def test_allows_paths_inside_sandbox(sandbox_dir: Path, sandbox_guard: SandboxGuard) -> None:
    rel = sandbox_guard.resolve("reports/q1.md")
    assert rel == Path(os.path.realpath(sandbox_dir / "reports" / "q1.md"))

    nested = sandbox_guard.resolve(sandbox_dir / "data" / "sales.csv")
    assert nested.is_relative_to(sandbox_guard.root)
    assert sandbox_guard.is_within("ok.txt") is True


def test_rejects_traversal_and_sibling_prefix(
    sandbox_dir: Path, sandbox_guard: SandboxGuard
) -> None:
    with pytest.raises(SandboxViolationError):
        sandbox_guard.resolve("../outside.txt")

    with pytest.raises(SandboxViolationError):
        sandbox_guard.resolve("sub/../../outside.txt")

    sibling = sandbox_dir.parent / f"{sandbox_dir.name}_evil" / "secret.txt"
    with pytest.raises(SandboxViolationError):
        sandbox_guard.resolve(sibling)


def test_root_requires_allow_root_flag(sandbox_dir: Path, sandbox_guard: SandboxGuard) -> None:
    with pytest.raises(SandboxViolationError):
        sandbox_guard.resolve(".")
    with pytest.raises(SandboxViolationError):
        sandbox_guard.resolve(sandbox_dir)
    assert sandbox_guard.resolve(".", allow_root=True) == sandbox_guard.root


@pytest.mark.parametrize(
    "bad_path",
    [
        "",
        "   ",
        "good.txt\x00.exe",
        r"\\.\PhysicalDrive0",
        r"\\?\GLOBALROOT\Device\Harddisk0",
        r"\\server\share\file.txt",
        "report.txt:hidden_stream",
    ],
)
def test_rejects_windows_escape_vectors(sandbox_guard: SandboxGuard, bad_path: str) -> None:
    with pytest.raises(SandboxViolationError):
        sandbox_guard.resolve(bad_path)


def test_rejects_symlink_escape_when_supported(
    tmp_path: Path, sandbox_dir: Path, sandbox_guard: SandboxGuard
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    secret = outside / "secret.txt"
    secret.write_text("do not read", encoding="utf-8")

    link = sandbox_dir / "escape_link"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("OS policy does not allow creating symlinks without elevation.")

    with pytest.raises(SandboxViolationError):
        sandbox_guard.resolve(link / "secret.txt")
    with pytest.raises(SandboxViolationError):
        sandbox_guard.resolve(link / "new_file.txt")
