"""Live Windows UI Automation (pywinauto COM) adapter implementing UiaAdapter."""

from __future__ import annotations

import sys
from typing import Any

from actions.uia import UiControl


def _rect_to_bounds(wrapper: Any) -> tuple[int, int, int, int]:
    try:
        r = wrapper.rectangle()
        return (int(r.left), int(r.top), int(r.right), int(r.bottom))
    except Exception:
        return (0, 0, 0, 0)


def _control_id(wrapper: Any, index: int) -> str:
    try:
        info = wrapper.element_info
        auto_id = str(getattr(info, "automation_id", "") or "").strip()
        if auto_id:
            return auto_id
        runtime_id = getattr(info, "runtime_id", None)
        if runtime_id:
            return ".".join(str(x) for x in runtime_id)
    except Exception:
        pass
    return f"ctrl-{index}"


class PywinautoUiaAdapter:
    """Lazy pywinauto `uia` backend adapter for Windows 10/11 semantic desktop control."""

    def __init__(self, *, desktop: Any | None = None, max_controls: int = 200) -> None:
        if max_controls <= 0:
            raise ValueError("max_controls must be positive.")
        self._desktop = desktop
        self._max_controls = max_controls

    def _get_desktop(self) -> Any:
        if self._desktop is not None:
            return self._desktop
        if sys.platform != "win32":
            raise RuntimeError("PywinautoUiaAdapter is only supported on Windows.")
        try:
            from pywinauto import Desktop  # type: ignore[import-not-found]
        except ImportError as exc:
            raise RuntimeError("pywinauto is not installed. Run: pip install -e '.[uia]'") from exc
        self._desktop = Desktop(backend="uia")
        return self._desktop

    def _find_window(self, window_title: str) -> Any:
        needle = window_title.lower()
        for win in self._get_desktop().windows():
            title = str(win.window_text() or "")
            if title and needle in title.lower():
                return win
        raise LookupError(f"Window matching {window_title!r} not found.")

    def _find_control(self, window_title: str, control_name: str) -> Any:
        win = self._find_window(window_title)
        needle = control_name.lower()
        for child in win.descendants()[: self._max_controls]:
            name = str(child.window_text() or "")
            if name and needle == name.lower():
                return child
        for child in win.descendants()[: self._max_controls]:
            name = str(child.window_text() or "")
            if name and needle in name.lower():
                return child
        raise LookupError(f"Control {control_name!r} not found in window {window_title!r}.")

    def list_windows(self) -> list[str]:
        titles: list[str] = []
        for win in self._get_desktop().windows():
            title = str(win.window_text() or "").strip()
            if title:
                titles.append(title)
        return titles

    def focus_window(self, window_title: str) -> bool:
        win = self._find_window(window_title)
        win.set_focus()
        return True

    def inspect_tree(self, window_title: str) -> list[UiControl]:
        win = self._find_window(window_title)
        controls: list[UiControl] = []
        for idx, child in enumerate(win.descendants()[: self._max_controls]):
            try:
                info = child.element_info
                ctype = str(getattr(info, "control_type", "") or "Unknown")
                name = str(child.window_text() or "")
                enabled = bool(child.is_enabled())
                value = ""
                if hasattr(child, "get_value"):
                    try:
                        value = str(child.get_value() or "")
                    except Exception:
                        value = ""
                controls.append(
                    UiControl(
                        control_id=_control_id(child, idx),
                        name=name,
                        control_type=ctype,
                        bounds=_rect_to_bounds(child),
                        value=value,
                        enabled=enabled,
                    )
                )
            except Exception:
                continue
        return controls

    def get_control_text(self, window_title: str, control_name: str) -> str:
        ctrl = self._find_control(window_title, control_name)
        if hasattr(ctrl, "get_value"):
            try:
                return str(ctrl.get_value() or "")
            except Exception:
                pass
        return str(ctrl.window_text() or "")

    def click_control(self, window_title: str, control_name: str) -> None:
        ctrl = self._find_control(window_title, control_name)
        ctrl.click_input()

    def type_control(self, window_title: str, control_name: str, text: str) -> None:
        ctrl = self._find_control(window_title, control_name)
        ctrl.set_focus()
        if hasattr(ctrl, "set_edit_text"):
            ctrl.set_edit_text(text)
        else:
            ctrl.type_keys(text, with_spaces=True, set_foreground=False)
