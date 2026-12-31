"""Tests for the sandboxed programmatic API/FS backend."""

from __future__ import annotations

from pathlib import Path

from actions.api_fs import ApiFsBackend
from actions.base import ActionBackend
from ioif.models import BackendType
from safety.sandbox import SandboxGuard


async def test_api_fs_round_trip_operations(sandbox_guard: SandboxGuard) -> None:
    backend = ApiFsBackend(sandbox_guard)
    assert isinstance(backend, ActionBackend)
    assert backend.backend_type == BackendType.API
    assert backend.supports("write_text") is True
    assert backend.supports("click_pixel") is False

    w = await backend.execute("write_text", {"path": "notes/a.txt", "content": "hello"})
    assert w.ok is True and w.data["bytes"] == 5

    a = await backend.execute("append_text", {"path": "notes/a.txt", "content": " world"})
    assert a.ok is True

    r = await backend.execute("read_text", {"path": "notes/a.txt"})
    assert r.ok is True and r.data["content"] == "hello world"

    # overwrite=False guard
    no_ow = await backend.execute(
        "write_text", {"path": "notes/a.txt", "content": "nope", "overwrite": False}
    )
    assert no_ow.ok is False and "FileExistsError" in (no_ow.error or "")

    # copy, move, stat, list_dir, delete
    cp = await backend.execute("copy_file", {"src": "notes/a.txt", "dst": "notes/b.txt"})
    assert cp.ok is True
    mv = await backend.execute("move_file", {"src": "notes/b.txt", "dst": "notes/c.txt"})
    assert mv.ok is True
    st = await backend.execute("stat_file", {"path": "notes/c.txt"})
    assert st.ok is True and st.data["exists"] is True and st.data["suffix"] == ".txt"
    ls = await backend.execute("list_dir", {"path": "notes"})
    assert ls.ok is True and [e["name"] for e in ls.data["entries"]] == ["a.txt", "c.txt"]
    dl = await backend.execute("delete_file", {"path": "notes/c.txt"})
    assert dl.ok is True and dl.data["deleted"] is True


async def test_api_fs_json_and_csv(sandbox_guard: SandboxGuard) -> None:
    backend = ApiFsBackend(sandbox_guard)

    wj = await backend.execute(
        "write_json", {"path": "out.json", "data": {"total": 42, "ok": True}}
    )
    assert wj.ok is True
    rj = await backend.execute("read_json", {"path": "out.json"})
    assert rj.ok is True and rj.data["json"] == {"total": 42, "ok": True}

    await backend.execute(
        "write_text",
        {"path": "sales.csv", "content": "region,amount\nWest,100\nEast,200\nNorth,300\n"},
    )
    cs = await backend.execute("read_csv_summary", {"path": "sales.csv", "preview_rows": 2})
    assert cs.ok is True
    assert cs.data["columns"] == ["region", "amount"]
    assert cs.data["row_count"] == 3
    assert len(cs.data["preview"]) == 2


async def test_api_fs_blocks_sandbox_escape(sandbox_guard: SandboxGuard, sandbox_dir: Path) -> None:
    backend = ApiFsBackend(sandbox_guard)
    res = await backend.execute("write_text", {"path": "../evil.txt", "content": "x"})
    assert res.ok is False and "SandboxViolationError" in (res.error or "")
    assert not (sandbox_dir.parent / "evil.txt").exists()

    cp = await backend.execute("copy_file", {"src": "a.txt", "dst": "../evil2.txt"})
    assert cp.ok is False and "SandboxViolationError" in (cp.error or "")
