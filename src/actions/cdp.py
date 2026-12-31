"""Playwright / CDP browser backend (second hybrid routing tier)."""

from __future__ import annotations

import time
from collections.abc import Iterable
from typing import Any, Final, Protocol
from urllib.parse import urlparse

from actions.base import ActionResult
from ioif.models import BackendType
from safety.sandbox import SandboxGuard

SUPPORTED_CDP_ACTIONS: Final[frozenset[str]] = frozenset(
    {
        "open_url",
        "get_title",
        "get_text",
        "click_selector",
        "fill_selector",
        "wait_for_selector",
        "screenshot_page",
    }
)

_ALLOWED_SCHEMES: Final[frozenset[str]] = frozenset({"http", "https"})


class CdpPageAdapter(Protocol):
    """Minimal async page interface implemented by Playwright Page or test doubles."""

    async def goto(self, url: str) -> None: ...

    async def title(self) -> str: ...

    async def text_content(self, selector: str) -> str | None: ...

    async def click(self, selector: str) -> None: ...

    async def fill(self, selector: str, value: str) -> None: ...

    async def wait_for_selector(self, selector: str, timeout_ms: int = 5000) -> None: ...

    async def screenshot(self, path: str) -> None: ...


class CdpBackend:
    """Safe Playwright/CDP backend with scheme/host allowlist and sandboxed screenshots."""

    def __init__(
        self,
        page: CdpPageAdapter,
        *,
        sandbox: SandboxGuard,
        allowed_hosts: Iterable[str] | None = None,
    ) -> None:
        self._page = page
        self._sandbox = sandbox
        self._allowed_hosts = (
            frozenset(h.lower().strip() for h in allowed_hosts if h.strip())
            if allowed_hosts is not None
            else None
        )

    @property
    def backend_type(self) -> BackendType:
        return BackendType.CDP

    def supports(self, action: str) -> bool:
        return action in SUPPORTED_CDP_ACTIONS

    async def execute(self, action: str, params: dict[str, Any]) -> ActionResult:
        if action not in SUPPORTED_CDP_ACTIONS:
            return ActionResult(
                ok=False,
                backend=BackendType.CDP,
                action=action,
                latency_ms=0.0,
                error=f"Unsupported action for CDP backend: {action!r}",
            )

        start = time.perf_counter()
        try:
            data = await self._dispatch(action, params)
            elapsed_ms = (time.perf_counter() - start) * 1000.0
            return ActionResult(
                ok=True,
                backend=BackendType.CDP,
                action=action,
                latency_ms=elapsed_ms,
                data=data,
            )
        except Exception as exc:
            elapsed_ms = (time.perf_counter() - start) * 1000.0
            return ActionResult(
                ok=False,
                backend=BackendType.CDP,
                action=action,
                latency_ms=elapsed_ms,
                error=f"{type(exc).__name__}: {exc}",
            )

    def _validate_url(self, raw_url: str) -> str:
        parsed = urlparse(raw_url)
        scheme = parsed.scheme.lower()
        if scheme not in _ALLOWED_SCHEMES:
            raise ValueError(f"Blocked URL scheme {scheme!r}; only http/https allowed.")
        host = (parsed.hostname or "").lower()
        if not host:
            raise ValueError(f"URL missing host: {raw_url!r}")
        if self._allowed_hosts is not None and host not in self._allowed_hosts:
            raise PermissionError(f"Host {host!r} is not in allowed_hosts allowlist.")
        return raw_url

    async def _dispatch(self, action: str, params: dict[str, Any]) -> dict[str, Any]:
        if action == "open_url":
            url = self._validate_url(str(params.get("url", "")))
            await self._page.goto(url)
            return {"url": url, "title": await self._page.title()}

        if action == "get_title":
            return {"title": await self._page.title()}

        if action == "get_text":
            selector = self._require_str(params, "selector")
            return {"selector": selector, "text": await self._page.text_content(selector) or ""}

        if action == "click_selector":
            selector = self._require_str(params, "selector")
            await self._page.click(selector)
            return {"selector": selector, "clicked": True}

        if action == "fill_selector":
            selector = self._require_str(params, "selector")
            value = str(params.get("value", ""))
            await self._page.fill(selector, value)
            return {"selector": selector, "filled": True}

        if action == "wait_for_selector":
            selector = self._require_str(params, "selector")
            timeout_ms = max(1, int(params.get("timeout_ms", 5000)))
            await self._page.wait_for_selector(selector, timeout_ms=timeout_ms)
            return {"selector": selector, "visible": True}

        if action == "screenshot_page":
            raw_path = self._require_str(params, "path")
            target = self._sandbox.ensure_within(raw_path)
            target.parent.mkdir(parents=True, exist_ok=True)
            await self._page.screenshot(str(target))
            return {"path": target.relative_to(self._sandbox.root).as_posix()}

        raise ValueError(f"Unhandled CDP action: {action!r}")

    @staticmethod
    def _require_str(params: dict[str, Any], key: str) -> str:
        val = params.get(key)
        if not isinstance(val, str) or not val.strip():
            raise ValueError(f"Missing or empty string parameter: {key!r}")
        return val
