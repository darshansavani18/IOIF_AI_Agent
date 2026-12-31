"""Unit tests for the Playwright/CDP browser backend."""

from __future__ import annotations

from pathlib import Path

from actions.base import ActionBackend
from actions.cdp import CdpBackend
from ioif.models import BackendType
from safety.sandbox import SandboxGuard


class _FakePage:
    def __init__(self) -> None:
        self.url = ""
        self.clicked: list[str] = []
        self.filled: list[tuple[str, str]] = []
        self.waited: list[tuple[str, int]] = []

    async def goto(self, url: str) -> None:
        self.url = url

    async def title(self) -> str:
        return "Example Page"

    async def text_content(self, selector: str) -> str | None:
        return f"text:{selector}"

    async def click(self, selector: str) -> None:
        self.clicked.append(selector)

    async def fill(self, selector: str, value: str) -> None:
        self.filled.append((selector, value))

    async def wait_for_selector(self, selector: str, timeout_ms: int = 5000) -> None:
        self.waited.append((selector, timeout_ms))

    async def screenshot(self, path: str) -> None:
        import asyncio

        await asyncio.to_thread(Path(path).write_bytes, b"PNG")


async def test_cdp_actions_and_sandboxed_screenshot(sandbox_guard: SandboxGuard) -> None:
    page = _FakePage()
    backend = CdpBackend(page, sandbox=sandbox_guard, allowed_hosts={"example.com"})
    assert isinstance(backend, ActionBackend)
    assert backend.backend_type == BackendType.CDP

    res = await backend.execute("open_url", {"url": "https://example.com/demo"})
    assert res.ok is True and res.data["title"] == "Example Page"

    assert (await backend.execute("get_text", {"selector": "#h1"})).data["text"] == "text:#h1"
    assert (await backend.execute("click_selector", {"selector": "#btn"})).ok is True
    assert (await backend.execute("fill_selector", {"selector": "#q", "value": "ioif"})).ok is True
    assert (
        await backend.execute("wait_for_selector", {"selector": "#ok", "timeout_ms": 100})
    ).ok is True

    shot = await backend.execute("screenshot_page", {"path": "shots/page.png"})
    assert shot.ok is True and shot.data["path"] == "shots/page.png"
    assert (sandbox_guard.root / "shots" / "page.png").exists()


async def test_cdp_blocks_unsafe_url_and_escape_screenshot(sandbox_guard: SandboxGuard) -> None:
    backend = CdpBackend(_FakePage(), sandbox=sandbox_guard, allowed_hosts={"example.com"})

    bad_scheme = await backend.execute("open_url", {"url": "file:///C:/Windows/win.ini"})
    assert bad_scheme.ok is False and "scheme" in (bad_scheme.error or "")

    bad_host = await backend.execute("open_url", {"url": "https://evil.invalid/"})
    assert bad_host.ok is False and "allowlist" in (bad_host.error or "")

    esc_shot = await backend.execute("screenshot_page", {"path": "../outside.png"})
    assert esc_shot.ok is False and "SandboxViolationError" in (esc_shot.error or "")
