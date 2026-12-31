"""Live screen capture (mss) and Win32 SendInput HID adapters."""

from __future__ import annotations

import ctypes
import sys
import time
from typing import Any, Final

# Win32 SendInput constants.
_INPUT_MOUSE: Final[int] = 0
_INPUT_KEYBOARD: Final[int] = 1
_MOUSEEVENTF_MOVE: Final[int] = 0x0001
_MOUSEEVENTF_LEFTDOWN: Final[int] = 0x0002
_MOUSEEVENTF_LEFTUP: Final[int] = 0x0004
_MOUSEEVENTF_RIGHTDOWN: Final[int] = 0x0008
_MOUSEEVENTF_RIGHTUP: Final[int] = 0x0010
_MOUSEEVENTF_ABSOLUTE: Final[int] = 0x8000
_KEYEVENTF_KEYUP: Final[int] = 0x0002
_KEYEVENTF_UNICODE: Final[int] = 0x0004

_VK_MAP: Final[dict[str, int]] = {
    "ctrl": 0x11,
    "control": 0x11,
    "shift": 0x10,
    "alt": 0x12,
    "win": 0x5B,
    "enter": 0x0D,
    "return": 0x0D,
    "tab": 0x09,
    "esc": 0x1B,
    "escape": 0x1B,
    "space": 0x20,
    "backspace": 0x08,
    "delete": 0x2E,
    "up": 0x26,
    "down": 0x28,
    "left": 0x25,
    "right": 0x27,
    "home": 0x24,
    "end": 0x23,
    "pgup": 0x21,
    "pgdn": 0x22,
    "pageup": 0x21,
    "pagedown": 0x22,
    "f1": 0x70,
    "f2": 0x71,
    "f3": 0x72,
    "f4": 0x73,
    "f5": 0x74,
    "f6": 0x75,
    "f7": 0x76,
    "f8": 0x77,
    "f9": 0x78,
    "f10": 0x79,
    "f11": 0x7A,
    "f12": 0x7B,
}


def resolve_virtual_key(key: str) -> int:
    """Map a normalized key name (e.g. 'ctrl', 's', 'enter') to its Windows VK code."""
    low = key.strip().lower()
    if low in _VK_MAP:
        return _VK_MAP[low]
    if len(low) == 1 and low.isalnum():
        return ord(low.upper())
    raise ValueError(f"Unsupported hotkey token: {key!r}")


def normalize_absolute_xy(x: int, y: int, screen_width: int, screen_height: int) -> tuple[int, int]:
    """Convert pixel coordinates into Win32 SendInput absolute coordinates [0..65535]."""
    if screen_width <= 0 or screen_height <= 0:
        raise ValueError("Screen dimensions must be positive.")
    clamped_x = min(max(x, 0), screen_width - 1)
    clamped_y = min(max(y, 0), screen_height - 1)
    abs_x = round((clamped_x * 65535) / max(1, screen_width - 1))
    abs_y = round((clamped_y * 65535) / max(1, screen_height - 1))
    return abs_x, abs_y


class PilCaptureAdapter:
    """Windows/desktop screen capture using Pillow's ImageGrab (no mss dependency required)."""

    def __init__(self, *, max_width: int = 1280) -> None:
        self._max_width = max_width

    def capture_to_file(self, path: str) -> tuple[int, int]:
        from PIL import ImageGrab  # type: ignore[import-not-found]

        img = ImageGrab.grab()
        width, height = img.size
        if width > self._max_width:
            ratio = self._max_width / width
            img = img.resize((self._max_width, max(1, int(height * ratio))))
        img.save(path, format="PNG")
        return int(width), int(height)


class MssCaptureAdapter:
    """Lazy `mss` screen capture adapter saving PNG frames to a sandbox-approved path."""

    def __init__(self, *, monitor_index: int = 1, mss_factory: Any | None = None) -> None:
        if monitor_index < 0:
            raise ValueError("monitor_index must be >= 0.")
        self._monitor_index = monitor_index
        self._mss_factory = mss_factory

    def capture_to_file(self, path: str) -> tuple[int, int]:
        if self._mss_factory is not None:
            factory = self._mss_factory
            to_png = None
        else:
            try:
                import mss  # type: ignore[import-not-found]
                import mss.tools  # type: ignore[import-not-found]
            except ImportError as exc:
                raise RuntimeError("mss is not installed. Run: pip install -e '.[vision]'") from exc
            factory = mss.mss
            to_png = mss.tools.to_png

        with factory() as sct:
            monitor = sct.monitors[self._monitor_index]
            shot = sct.grab(monitor)
            if to_png is not None:
                to_png(shot.rgb, shot.size, output=path)
            else:
                sct.save(shot, path)
            return int(shot.width), int(shot.height)


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", ctypes.c_long),
        ("dy", ctypes.c_long),
        ("mouseData", ctypes.c_ulong),
        ("dwFlags", ctypes.c_ulong),
        ("time", ctypes.c_ulong),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", ctypes.c_ushort),
        ("wScan", ctypes.c_ushort),
        ("dwFlags", ctypes.c_ulong),
        ("time", ctypes.c_ulong),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT)]


class _INPUT(ctypes.Structure):
    _fields_ = [("type", ctypes.c_ulong), ("union", _INPUT_UNION)]


class Win32SendInputAdapter:
    """Zero-dependency stdlib ctypes Win32 SendInput adapter for HID fallback."""

    def __init__(self, *, double_click_delay_s: float = 0.05) -> None:
        if sys.platform != "win32":
            raise RuntimeError("Win32SendInputAdapter is only supported on Windows.")
        self._double_click_delay_s = double_click_delay_s

    @staticmethod
    def _send(events: list[_INPUT]) -> None:
        if not events:
            return
        arr = (_INPUT * len(events))(*events)
        sent = ctypes.windll.user32.SendInput(len(events), arr, ctypes.sizeof(_INPUT))
        if sent != len(events):
            raise OSError(f"SendInput sent {sent}/{len(events)} events.")

    @staticmethod
    def _screen_size() -> tuple[int, int]:
        user32 = ctypes.windll.user32
        return int(user32.GetSystemMetrics(0)), int(user32.GetSystemMetrics(1))

    def screen_size(self) -> tuple[int, int]:
        return self._screen_size()

    def click_xy(self, x: int, y: int, *, button: str = "left") -> None:
        if button not in {"left", "right"}:
            raise ValueError(f"Unsupported mouse button: {button!r}")
        width, height = self._screen_size()
        abs_x, abs_y = normalize_absolute_xy(x, y, width, height)
        down_flag = _MOUSEEVENTF_LEFTDOWN if button == "left" else _MOUSEEVENTF_RIGHTDOWN
        up_flag = _MOUSEEVENTF_LEFTUP if button == "left" else _MOUSEEVENTF_RIGHTUP
        # Move first, wait briefly so Electron/WebView2/WinUI3 apps register hover/focus,
        # then press and release cleanly.
        self._send(
            [
                _INPUT(
                    type=_INPUT_MOUSE,
                    union=_INPUT_UNION(
                        mi=_MOUSEINPUT(
                            dx=abs_x, dy=abs_y, dwFlags=_MOUSEEVENTF_MOVE | _MOUSEEVENTF_ABSOLUTE
                        )
                    ),
                )
            ]
        )
        time.sleep(0.04)
        self._send(
            [_INPUT(type=_INPUT_MOUSE, union=_INPUT_UNION(mi=_MOUSEINPUT(dwFlags=down_flag)))]
        )
        time.sleep(0.03)
        self._send([_INPUT(type=_INPUT_MOUSE, union=_INPUT_UNION(mi=_MOUSEINPUT(dwFlags=up_flag)))])

    def double_click_xy(self, x: int, y: int) -> None:
        self.click_xy(x, y, button="left")
        time.sleep(self._double_click_delay_s)
        self.click_xy(x, y, button="left")

    def type_text(self, text: str) -> None:
        events: list[_INPUT] = []
        normalized = text.replace("\r\n", "\n").replace("\r", "\n")
        for ch in normalized:
            if ch == "\n":
                vk = _VK_MAP["enter"]
                events.append(
                    _INPUT(type=_INPUT_KEYBOARD, union=_INPUT_UNION(ki=_KEYBDINPUT(wVk=vk)))
                )
                events.append(
                    _INPUT(
                        type=_INPUT_KEYBOARD,
                        union=_INPUT_UNION(ki=_KEYBDINPUT(wVk=vk, dwFlags=_KEYEVENTF_KEYUP)),
                    )
                )
                continue
            utf16 = ch.encode("utf-16-le")
            for idx in range(0, len(utf16), 2):
                code = int.from_bytes(utf16[idx : idx + 2], "little")
                events.append(
                    _INPUT(
                        type=_INPUT_KEYBOARD,
                        union=_INPUT_UNION(
                            ki=_KEYBDINPUT(wVk=0, wScan=code, dwFlags=_KEYEVENTF_UNICODE)
                        ),
                    )
                )
                events.append(
                    _INPUT(
                        type=_INPUT_KEYBOARD,
                        union=_INPUT_UNION(
                            ki=_KEYBDINPUT(
                                wVk=0, wScan=code, dwFlags=_KEYEVENTF_UNICODE | _KEYEVENTF_KEYUP
                            )
                        ),
                    )
                )
        self._send(events)

    def press_hotkey(self, keys: tuple[str, ...]) -> None:
        vks = [resolve_virtual_key(k) for k in keys]
        events = [
            _INPUT(type=_INPUT_KEYBOARD, union=_INPUT_UNION(ki=_KEYBDINPUT(wVk=vk))) for vk in vks
        ]
        events.extend(
            _INPUT(
                type=_INPUT_KEYBOARD,
                union=_INPUT_UNION(ki=_KEYBDINPUT(wVk=vk, dwFlags=_KEYEVENTF_KEYUP)),
            )
            for vk in reversed(vks)
        )
        self._send(events)
