"""Unit tests for the Windows UIA backend."""

from __future__ import annotations

from actions.base import ActionBackend
from actions.uia import UiaBackend, UiControl
from ioif.models import BackendType


class _FakeUiaAdapter:
    def __init__(self) -> None:
        self.clicks: list[tuple[str, str]] = []
        self.typed: list[tuple[str, str, str]] = []

    def list_windows(self) -> list[str]:
        return ["Sandbox Notepad", "Personal Email - Secret"]

    def focus_window(self, window_title: str) -> bool:
        return True

    def inspect_tree(self, window_title: str) -> list[UiControl]:
        return [UiControl(control_id="c1", name="Save", control_type="Button")]

    def get_control_text(self, window_title: str, control_name: str) -> str:
        return "Hello UIA"

    def click_control(self, window_title: str, control_name: str) -> None:
        self.clicks.append((window_title, control_name))

    def type_control(self, window_title: str, control_name: str, text: str) -> None:
        self.typed.append((window_title, control_name, text))


async def test_uia_allowlist_and_semantic_actions() -> None:
    adapter = _FakeUiaAdapter()
    backend = UiaBackend(adapter, allowed_window_titles=["Sandbox Notepad"])
    assert isinstance(backend, ActionBackend)
    assert backend.backend_type == BackendType.UIA

    wins = await backend.execute("list_windows", {})
    assert wins.ok is True and wins.data["windows"] == ["Sandbox Notepad"]

    blocked = await backend.execute("focus_window", {"window_title": "Personal Email - Secret"})
    assert blocked.ok is False and "allowlist" in (blocked.error or "")

    assert (await backend.execute("focus_window", {"window_title": "Sandbox Notepad"})).ok is True
    tree = await backend.execute("inspect_tree", {"window_title": "Sandbox Notepad"})
    assert tree.ok is True and tree.data["count"] == 1

    click = await backend.execute(
        "click_control", {"window_title": "Sandbox Notepad", "control_name": "Save"}
    )
    assert click.ok is True
    typed = await backend.execute(
        "type_control",
        {"window_title": "Sandbox Notepad", "control_name": "Editor", "text": "demo"},
    )
    assert typed.ok is True
    txt = await backend.execute(
        "get_control_text", {"window_title": "Sandbox Notepad", "control_name": "Editor"}
    )
    assert txt.ok is True and txt.data["text"] == "Hello UIA"
    assert adapter.clicks == [("Sandbox Notepad", "Save")]
    assert adapter.typed == [("Sandbox Notepad", "Editor", "demo")]
