"""Global kill-switch hotkey contract and async bridge (default Ctrl+Shift+Esc)."""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Final

from ioif.fsm import IOIFKernel
from ioif.models import IOIFState, SteeringSource

DEFAULT_KILL_CHORD: Final[tuple[str, ...]] = ("ctrl", "shift", "esc")

# Win32 RegisterHotKey modifier flags.
_MOD_ALT: Final[int] = 0x0001
_MOD_CONTROL: Final[int] = 0x0002
_MOD_SHIFT: Final[int] = 0x0004
_MOD_WIN: Final[int] = 0x0008
_WM_HOTKEY: Final[int] = 0x0312


@dataclass(frozen=True, slots=True)
class HotkeySpec:
    keys: tuple[str, ...] = DEFAULT_KILL_CHORD

    def win32_modifiers_and_vk(self) -> tuple[int, int]:
        from actions.live_vision_hid import resolve_virtual_key

        modifiers = 0
        key_token: str | None = None
        for token in self.keys:
            low = token.strip().lower()
            if low in {"ctrl", "control"}:
                modifiers |= _MOD_CONTROL
            elif low == "shift":
                modifiers |= _MOD_SHIFT
            elif low == "alt":
                modifiers |= _MOD_ALT
            elif low == "win":
                modifiers |= _MOD_WIN
            else:
                key_token = low
        if key_token is None:
            raise ValueError(f"HotkeySpec requires one non-modifier key: {self.keys!r}")
        return modifiers, resolve_virtual_key(key_token)


class KillSwitchBridge:
    """Async bridge invoking `kernel.handle_kill_switch()` on global hotkey trigger."""

    def __init__(
        self,
        kernel: IOIFKernel,
        *,
        spec: HotkeySpec | None = None,
        rollback: bool = False,
        on_triggered: Callable[[IOIFState], Awaitable[None]] | None = None,
    ) -> None:
        self._kernel = kernel
        self._spec = spec or HotkeySpec()
        self._rollback = rollback
        self._on_triggered = on_triggered
        self._triggered_count = 0

    @property
    def spec(self) -> HotkeySpec:
        return self._spec

    @property
    def triggered_count(self) -> int:
        return self._triggered_count

    async def trigger(self, reason: str = "Global kill-switch hotkey pressed.") -> IOIFState:
        self._triggered_count += 1
        end_state = await self._kernel.handle_kill_switch(
            rollback=self._rollback,
            source=SteeringSource.HOTKEY,
            reason=reason,
        )
        if self._on_triggered is not None:
            await self._on_triggered(end_state)
        return end_state

    async def listen_win32(self, stop_event: asyncio.Event, *, hotkey_id: int = 1) -> None:
        """Listen for a global Win32 hotkey until `stop_event` is set (Windows only)."""
        if sys.platform != "win32":
            raise RuntimeError("listen_win32 is only supported on Windows.")
        import ctypes
        from ctypes import wintypes

        modifiers, vk = self._spec.win32_modifiers_and_vk()
        user32 = ctypes.windll.user32
        if not user32.RegisterHotKey(None, hotkey_id, modifiers, vk):
            raise OSError(f"Failed to register global hotkey: {self._spec.keys}")

        msg = wintypes.MSG()
        try:
            while not stop_event.is_set():
                if (
                    user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1)
                    and msg.message == _WM_HOTKEY
                    and msg.wParam == hotkey_id
                ):
                    await self.trigger()
                    break
                await asyncio.sleep(0.02)
        finally:
            user32.UnregisterHotKey(None, hotkey_id)
