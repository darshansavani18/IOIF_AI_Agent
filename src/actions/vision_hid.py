"""Screen capture (DXGI/mss) + HID coordinate fallback backend (fourth routing tier)."""

from __future__ import annotations

import asyncio
import time
from typing import Any, Final, Protocol

from actions.base import ActionResult
from ioif.models import BackendType
from safety.sandbox import SandboxGuard

SUPPORTED_VISION_ACTIONS: Final[frozenset[str]] = frozenset(
    {
        "capture_screen",
        "click_xy",
        "double_click_xy",
        "type_text_hid",
        "press_hotkey",
        "sleep_ms",
    }
)


class ScreenCaptureAdapter(Protocol):
    """Captures the active screen into a PNG file."""

    def capture_to_file(self, path: str) -> tuple[int, int]: ...


class HidInputAdapter(Protocol):
    """Low-level Win32 SendInput / HID adapter interface."""

    def click_xy(self, x: int, y: int, *, button: str = "left") -> None: ...

    def double_click_xy(self, x: int, y: int) -> None: ...

    def type_text(self, text: str) -> None: ...

    def press_hotkey(self, keys: tuple[str, ...]) -> None: ...


class VisionHidBackend:
    """Universal Vision/HID fallback with sandboxed captures and live-input safety gate."""

    def __init__(
        self,
        *,
        sandbox: SandboxGuard,
        capture: ScreenCaptureAdapter | None = None,
        hid: HidInputAdapter | None = None,
        allow_live_input: bool = False,
    ) -> None:
        self._sandbox = sandbox
        self._capture = capture
        self._hid = hid
        self._allow_live_input = allow_live_input

    @property
    def backend_type(self) -> BackendType:
        return BackendType.VISION

    def supports(self, action: str) -> bool:
        return action in SUPPORTED_VISION_ACTIONS

    async def execute(self, action: str, params: dict[str, Any]) -> ActionResult:
        if action not in SUPPORTED_VISION_ACTIONS:
            return ActionResult(
                ok=False,
                backend=BackendType.VISION,
                action=action,
                latency_ms=0.0,
                error=f"Unsupported action for Vision/HID backend: {action!r}",
            )

        start = time.perf_counter()
        try:
            data = await asyncio.to_thread(self._dispatch, action, params)
            elapsed_ms = (time.perf_counter() - start) * 1000.0
            return ActionResult(
                ok=True,
                backend=BackendType.VISION,
                action=action,
                latency_ms=elapsed_ms,
                data=data,
            )
        except Exception as exc:
            elapsed_ms = (time.perf_counter() - start) * 1000.0
            return ActionResult(
                ok=False,
                backend=BackendType.VISION,
                action=action,
                latency_ms=elapsed_ms,
                error=f"{type(exc).__name__}: {exc}",
            )

    def _require_hid(self) -> HidInputAdapter:
        if not self._allow_live_input:
            raise PermissionError(
                "HID live input is disabled (set allow_live_input=True inside sandbox/VM)."
            )
        if self._hid is None:
            raise RuntimeError("No HidInputAdapter configured.")
        return self._hid

    def _dispatch(self, action: str, params: dict[str, Any]) -> dict[str, Any]:
        if action == "capture_screen":
            if self._capture is None:
                raise RuntimeError("No ScreenCaptureAdapter configured.")
            raw_path = params.get("path")
            if not isinstance(raw_path, str) or not raw_path.strip():
                raise ValueError("Missing or empty string parameter: 'path'")
            target = self._sandbox.ensure_within(raw_path)
            target.parent.mkdir(parents=True, exist_ok=True)
            width, height = self._capture.capture_to_file(str(target))
            return {
                "path": target.relative_to(self._sandbox.root).as_posix(),
                "width": width,
                "height": height,
            }

        if action == "sleep_ms":
            raw_ms = params.get("ms", 1000)
            ms = max(50, min(10_000, int(raw_ms)))
            time.sleep(ms / 1000.0)
            return {"slept_ms": ms}

        hid = self._require_hid()

        if action == "click_xy":
            x, y = self._resolve_xy(params, hid)
            button = str(params.get("button", "left"))
            hid.click_xy(x, y, button=button)
            return {"x": x, "y": y, "button": button, "clicked": True}

        if action == "double_click_xy":
            x, y = self._resolve_xy(params, hid)
            hid.double_click_xy(x, y)
            return {"x": x, "y": y, "double_clicked": True}

        if action == "type_text_hid":
            text = str(params.get("text", ""))
            hid.type_text(text)
            pressed_enter = False
            if bool(params.get("press_enter", False)):
                time.sleep(0.15)
                hid.press_hotkey(("enter",))
                pressed_enter = True
            return {"typed_chars": len(text), "pressed_enter": pressed_enter}

        if action == "press_hotkey":
            raw_keys = params.get("keys")
            if isinstance(raw_keys, str):
                keys = tuple(k.strip() for k in raw_keys.split("+") if k.strip())
            elif isinstance(raw_keys, list) and raw_keys:
                keys = tuple(str(k).strip() for k in raw_keys if str(k).strip())
            else:
                raise ValueError("Parameter 'keys' must be a non-empty list of key names.")
            if not keys:
                raise ValueError("Parameter 'keys' contains no valid key names.")
            hid.press_hotkey(keys)
            return {"keys": list(keys), "pressed": True}

        raise ValueError(f"Unhandled Vision/HID action: {action!r}")

    @staticmethod
    def _resolve_xy(params: dict[str, Any], hid: HidInputAdapter) -> tuple[int, int]:
        raw_x = params.get("x")
        raw_y = params.get("y")
        if (
            isinstance(raw_x, bool)
            or isinstance(raw_y, bool)
            or not isinstance(raw_x, (int, float))
            or not isinstance(raw_y, (int, float))
            or raw_x < 0
            or raw_y < 0
        ):
            raise ValueError("Parameters 'x' and 'y' must be non-negative numbers.")
        space = str(params.get("space", "pixel")).strip().lower()
        if space in {"normalized_1000", "norm_1000", "normalized", "norm"}:
            if raw_x > 1000 or raw_y > 1000:
                raise ValueError("Normalized coordinates must be within [0, 1000].")
            size_fn = getattr(hid, "screen_size", None)
            if callable(size_fn):
                sw, sh = size_fn()
                return (
                    round((float(raw_x) / 1000.0) * max(1, int(sw) - 1)),
                    round((float(raw_y) / 1000.0) * max(1, int(sh) - 1)),
                )
        return round(raw_x), round(raw_y)
