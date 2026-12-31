"""Offline unit tests for live Windows adapters (zero real GUI/mouse/screen side effects)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from actions.live_cdp import PlaywrightCdpSession, _PlaywrightPageWrapper
from actions.live_uia import PywinautoUiaAdapter
from actions.live_vision_hid import (
    MssCaptureAdapter,
    normalize_absolute_xy,
    resolve_virtual_key,
)


async def test_playwright_cdp_wrapper_and_unstarted_guard() -> None:
    session = PlaywrightCdpSession()
    with pytest.raises(RuntimeError, match="not started"):
        _ = session.page

    class _RawPage:
        def __init__(self) -> None:
            self.calls: list[tuple[str, Any]] = []

        async def goto(self, url: str) -> None:
            self.calls.append(("goto", url))

        async def title(self) -> str:
            return "Demo"

        async def text_content(self, selector: str) -> str | None:
            return f"val:{selector}"

        async def click(self, selector: str) -> None:
            self.calls.append(("click", selector))

        async def fill(self, selector: str, value: str) -> None:
            self.calls.append(("fill", (selector, value)))

        async def wait_for_selector(
            self,
            selector: str,
            timeout: int = 5000,  # noqa: ASYNC109
        ) -> None:
            self.calls.append(("wait", (selector, timeout)))

        async def screenshot(self, path: str) -> None:
            self.calls.append(("shot", path))

    raw = _RawPage()
    wrap = _PlaywrightPageWrapper(raw)
    await wrap.goto("https://example.com")
    assert await wrap.title() == "Demo"
    assert await wrap.text_content("#a") == "val:#a"
    await wrap.click("#btn")
    await wrap.fill("#in", "hi")
    await wrap.wait_for_selector("#done", timeout_ms=250)
    await wrap.screenshot("shot.png")
    assert ("wait", ("#done", 250)) in raw.calls
    assert ("shot", "shot.png") in raw.calls


def test_pywinauto_uia_adapter_with_fake_desktop() -> None:
    class _Rect:
        left, top, right, bottom = 10, 20, 110, 60

    class _Info:
        automation_id = "btn_save"
        control_type = "Button"
        runtime_id = (1, 2, 3)

    class _Ctrl:
        element_info = _Info()

        def __init__(self, text: str) -> None:
            self._text = text
            self.clicked = False
            self.focused = False
            self.edited = ""

        def window_text(self) -> str:
            return self._text

        def is_enabled(self) -> bool:
            return True

        def rectangle(self) -> _Rect:
            return _Rect()

        def get_value(self) -> str:
            return self.edited or self._text

        def click_input(self) -> None:
            self.clicked = True

        def set_focus(self) -> None:
            self.focused = True

        def set_edit_text(self, text: str) -> None:
            self.edited = text

    save_btn = _Ctrl("Save")
    editor = _Ctrl("Editor")

    class _Win:
        def __init__(self, title: str) -> None:
            self._title = title
            self.focused = False

        def window_text(self) -> str:
            return self._title

        def set_focus(self) -> None:
            self.focused = True

        def descendants(self) -> list[_Ctrl]:
            return [save_btn, editor]

    class _Desktop:
        def windows(self) -> list[_Win]:
            return [_Win("Sandbox Notepad"), _Win("")]

    adapter = PywinautoUiaAdapter(desktop=_Desktop())
    assert adapter.list_windows() == ["Sandbox Notepad"]
    assert adapter.focus_window("Sandbox") is True

    controls = adapter.inspect_tree("Sandbox Notepad")
    assert len(controls) == 2
    assert controls[0].control_id == "btn_save"
    assert controls[0].bounds == (10, 20, 110, 60)

    adapter.click_control("Sandbox Notepad", "Save")
    assert save_btn.clicked is True

    adapter.type_control("Sandbox Notepad", "Editor", "hello")
    assert editor.focused is True and editor.edited == "hello"
    assert adapter.get_control_text("Sandbox Notepad", "Editor") == "hello"

    with pytest.raises(LookupError, match="not found"):
        adapter.focus_window("Missing App")


def test_mss_capture_adapter_with_fake_factory(tmp_path: Path) -> None:
    class _Shot:
        width = 800
        height = 600
        rgb = b"0"
        size = (800, 600)

    class _Sct:
        def __init__(self) -> None:
            self.monitors = [{"top": 0}, {"top": 0, "left": 0}]

        def __enter__(self) -> _Sct:
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def grab(self, monitor: dict[str, int]) -> _Shot:
            return _Shot()

        def save(self, shot: _Shot, path: str) -> None:
            Path(path).write_bytes(b"PNG")

    out = tmp_path / "cap.png"
    adapter = MssCaptureAdapter(monitor_index=1, mss_factory=_Sct)
    assert adapter.capture_to_file(str(out)) == (800, 600)
    assert out.read_bytes() == b"PNG"


def test_win32_hid_helpers() -> None:
    assert resolve_virtual_key("ctrl") == 0x11
    assert resolve_virtual_key("s") == ord("S")
    assert resolve_virtual_key("Enter") == 0x0D
    with pytest.raises(ValueError, match="Unsupported hotkey"):
        resolve_virtual_key("badkey")

    assert normalize_absolute_xy(0, 0, 1920, 1080) == (0, 0)
    assert normalize_absolute_xy(1919, 1079, 1920, 1080) == (65535, 65535)
    assert normalize_absolute_xy(-50, 9999, 1920, 1080) == (0, 65535)
    with pytest.raises(ValueError, match="positive"):
        normalize_absolute_xy(0, 0, 0, 1080)
