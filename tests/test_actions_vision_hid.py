"""Unit tests for the Vision/HID fallback backend."""

from __future__ import annotations

from pathlib import Path

from actions.base import ActionBackend
from actions.vision_hid import VisionHidBackend
from ioif.models import BackendType
from safety.sandbox import SandboxGuard


class _FakeCapture:
    def capture_to_file(self, path: str) -> tuple[int, int]:
        Path(path).write_bytes(b"PNGDATA")
        return (1920, 1080)


class _FakeHid:
    def __init__(self) -> None:
        self.events: list[tuple[str, object]] = []

    def click_xy(self, x: int, y: int, *, button: str = "left") -> None:
        self.events.append(("click", (x, y, button)))

    def double_click_xy(self, x: int, y: int) -> None:
        self.events.append(("double_click", (x, y)))

    def type_text(self, text: str) -> None:
        self.events.append(("type", text))

    def press_hotkey(self, keys: tuple[str, ...]) -> None:
        self.events.append(("hotkey", keys))

    def screen_size(self) -> tuple[int, int]:
        return (1920, 1080)


async def test_vision_blocks_live_input_by_default(sandbox_guard: SandboxGuard) -> None:
    backend = VisionHidBackend(sandbox=sandbox_guard, capture=_FakeCapture(), hid=_FakeHid())
    assert isinstance(backend, ActionBackend)
    assert backend.backend_type == BackendType.VISION

    cap = await backend.execute("capture_screen", {"path": "frames/f1.png"})
    assert cap.ok is True and cap.data["width"] == 1920 and cap.data["height"] == 1080

    esc = await backend.execute("capture_screen", {"path": "../bad.png"})
    assert esc.ok is False and "SandboxViolationError" in (esc.error or "")

    click = await backend.execute("click_xy", {"x": 10, "y": 20})
    assert click.ok is False and "disabled" in (click.error or "")


async def test_vision_hid_when_explicitly_enabled(sandbox_guard: SandboxGuard) -> None:
    hid = _FakeHid()
    backend = VisionHidBackend(
        sandbox=sandbox_guard, capture=_FakeCapture(), hid=hid, allow_live_input=True
    )

    assert (await backend.execute("click_xy", {"x": 10, "y": 20})).ok is True
    assert (await backend.execute("double_click_xy", {"x": 30, "y": 40})).ok is True
    assert (await backend.execute("type_text_hid", {"text": "abc"})).ok is True
    assert (await backend.execute("press_hotkey", {"keys": ["ctrl", "s"]})).ok is True
    assert (await backend.execute("click_xy", {"x": -1, "y": 5})).ok is False
    assert len(hid.events) == 4


async def test_vision_normalized_coords_enter_hotkey_and_sleep(
    sandbox_guard: SandboxGuard,
) -> None:
    hid = _FakeHid()
    backend = VisionHidBackend(
        sandbox=sandbox_guard, capture=_FakeCapture(), hid=hid, allow_live_input=True
    )

    c = await backend.execute(
        "click_xy", {"x": 500, "y": 500, "space": "normalized_1000", "button": "left"}
    )
    assert c.ok is True and c.data["x"] == 960 and c.data["y"] == 540

    bad_norm = await backend.execute("click_xy", {"x": 1200, "y": 500, "space": "normalized_1000"})
    assert bad_norm.ok is False

    t = await backend.execute("type_text_hid", {"text": "hii", "press_enter": True})
    assert t.ok is True and t.data["pressed_enter"] is True
    assert hid.events[-2:] == [("type", "hii"), ("hotkey", ("enter",))]

    hk = await backend.execute("press_hotkey", {"keys": "ctrl+f"})
    assert hk.ok is True and hid.events[-1] == ("hotkey", ("ctrl", "f"))

    sl = await backend.execute("sleep_ms", {"ms": 50})
    assert sl.ok is True and sl.data["slept_ms"] == 50
