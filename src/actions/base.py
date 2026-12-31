"""Unified async action backend protocol and structured execution result."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from ioif.models import BackendType

BACKEND_PRIORITY: tuple[BackendType, ...] = (
    BackendType.API,
    BackendType.CDP,
    BackendType.UIA,
    BackendType.VISION,
)


@dataclass(frozen=True, slots=True)
class ActionResult:
    ok: bool
    backend: BackendType
    action: str
    latency_ms: float
    data: dict[str, Any] = field(default_factory=dict)
    error: str | None = None


@runtime_checkable
class ActionBackend(Protocol):
    """Contract implemented by API, Playwright/CDP, Windows UIA, and Vision/HID backends."""

    @property
    def backend_type(self) -> BackendType: ...

    def supports(self, action: str) -> bool: ...

    async def execute(self, action: str, params: dict[str, Any]) -> ActionResult: ...
