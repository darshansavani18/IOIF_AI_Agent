"""Windows UI Automation (UIA) backend (third hybrid routing tier)."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from typing import Any, Final, Protocol

from actions.base import ActionResult
from ioif.models import BackendType

SUPPORTED_UIA_ACTIONS: Final[frozenset[str]] = frozenset(
    {
        "list_windows",
        "focus_window",
        "inspect_tree",
        "get_control_text",
        "click_control",
        "type_control",
    }
)


@dataclass(frozen=True, slots=True)
class UiControl:
    control_id: str
    name: str
    control_type: str
    bounds: tuple[int, int, int, int] = (0, 0, 0, 0)
    value: str = ""
    enabled: bool = True

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class UiaAdapter(Protocol):
    """Adapter interface implemented by pywinauto/UIA COM bridge or test doubles."""

    def list_windows(self) -> list[str]: ...

    def focus_window(self, window_title: str) -> bool: ...

    def inspect_tree(self, window_title: str) -> list[UiControl]: ...

    def get_control_text(self, window_title: str, control_name: str) -> str: ...

    def click_control(self, window_title: str, control_name: str) -> None: ...

    def type_control(self, window_title: str, control_name: str, text: str) -> None: ...


class UiaBackend:
    """Semantic Windows UIA backend gated by an optional window-title allowlist."""

    def __init__(
        self,
        adapter: UiaAdapter,
        *,
        allowed_window_titles: Iterable[str] | None = None,
    ) -> None:
        self._adapter = adapter
        self._allowed_windows = (
            tuple(t.lower().strip() for t in allowed_window_titles if t.strip())
            if allowed_window_titles is not None
            else None
        )

    @property
    def backend_type(self) -> BackendType:
        return BackendType.UIA

    def supports(self, action: str) -> bool:
        return action in SUPPORTED_UIA_ACTIONS

    async def execute(self, action: str, params: dict[str, Any]) -> ActionResult:
        if action not in SUPPORTED_UIA_ACTIONS:
            return ActionResult(
                ok=False,
                backend=BackendType.UIA,
                action=action,
                latency_ms=0.0,
                error=f"Unsupported action for UIA backend: {action!r}",
            )

        start = time.perf_counter()
        try:
            data = await asyncio.to_thread(self._dispatch, action, params)
            elapsed_ms = (time.perf_counter() - start) * 1000.0
            return ActionResult(
                ok=True,
                backend=BackendType.UIA,
                action=action,
                latency_ms=elapsed_ms,
                data=data,
            )
        except Exception as exc:
            elapsed_ms = (time.perf_counter() - start) * 1000.0
            return ActionResult(
                ok=False,
                backend=BackendType.UIA,
                action=action,
                latency_ms=elapsed_ms,
                error=f"{type(exc).__name__}: {exc}",
            )

    def _is_window_allowed(self, title: str) -> bool:
        if self._allowed_windows is None:
            return True
        low = title.lower()
        return any(allowed in low for allowed in self._allowed_windows)

    def _require_allowed_window(self, params: dict[str, Any]) -> str:
        title = params.get("window_title")
        if not isinstance(title, str) or not title.strip():
            raise ValueError("Missing or empty string parameter: 'window_title'")
        if not self._is_window_allowed(title):
            raise PermissionError(f"Window {title!r} is not in allowed_window_titles allowlist.")
        return title

    def _dispatch(self, action: str, params: dict[str, Any]) -> dict[str, Any]:
        if action == "list_windows":
            windows = [w for w in self._adapter.list_windows() if self._is_window_allowed(w)]
            return {"windows": windows, "count": len(windows)}

        window_title = self._require_allowed_window(params)

        if action == "focus_window":
            ok = self._adapter.focus_window(window_title)
            return {"window_title": window_title, "focused": ok}

        if action == "inspect_tree":
            controls = [c.to_dict() for c in self._adapter.inspect_tree(window_title)]
            return {"window_title": window_title, "controls": controls, "count": len(controls)}

        control_name = params.get("control_name")
        if not isinstance(control_name, str) or not control_name.strip():
            raise ValueError("Missing or empty string parameter: 'control_name'")

        if action == "get_control_text":
            text = self._adapter.get_control_text(window_title, control_name)
            return {"window_title": window_title, "control_name": control_name, "text": text}

        if action == "click_control":
            self._adapter.click_control(window_title, control_name)
            return {"window_title": window_title, "control_name": control_name, "clicked": True}

        if action == "type_control":
            text = str(params.get("text", ""))
            self._adapter.type_control(window_title, control_name, text)
            return {"window_title": window_title, "control_name": control_name, "typed": True}

        raise ValueError(f"Unhandled UIA action: {action!r}")
