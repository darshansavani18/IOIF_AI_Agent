"""Live Playwright/CDP session adapter (lazy import; implements CdpPageAdapter)."""

from __future__ import annotations

from typing import Any

from actions.cdp import CdpPageAdapter


class _PlaywrightPageWrapper:
    """Thin wrapper matching CdpPageAdapter exactly."""

    def __init__(self, page: Any) -> None:
        self._page = page

    async def goto(self, url: str) -> None:
        await self._page.goto(url)

    async def title(self) -> str:
        return str(await self._page.title())

    async def text_content(self, selector: str) -> str | None:
        val = await self._page.text_content(selector)
        return str(val) if val is not None else None

    async def click(self, selector: str) -> None:
        await self._page.click(selector)

    async def fill(self, selector: str, value: str) -> None:
        await self._page.fill(selector, value)

    async def wait_for_selector(self, selector: str, timeout_ms: int = 5000) -> None:
        await self._page.wait_for_selector(selector, timeout=timeout_ms)

    async def screenshot(self, path: str) -> None:
        await self._page.screenshot(path=path)


class PlaywrightCdpSession:
    """Async context manager launching Chromium/Edge via Playwright lazily."""

    def __init__(
        self,
        *,
        headless: bool = True,
        channel: str | None = None,
        viewport: tuple[int, int] = (1280, 720),
    ) -> None:
        self._headless = headless
        self._channel = channel
        self._viewport = viewport
        self._pw: Any | None = None
        self._browser: Any | None = None
        self._context: Any | None = None
        self._page_wrapper: _PlaywrightPageWrapper | None = None

    @property
    def page(self) -> CdpPageAdapter:
        if self._page_wrapper is None:
            raise RuntimeError("PlaywrightCdpSession is not started; use `async with`.")
        return self._page_wrapper

    async def start(self) -> CdpPageAdapter:
        try:
            from playwright.async_api import async_playwright  # type: ignore[import-not-found]
        except ImportError as exc:
            raise RuntimeError(
                "playwright is not installed. Run: pip install -e '.[browser]' "
                "and python -m playwright install chromium"
            ) from exc

        self._pw = await async_playwright().start()
        launch_kwargs: dict[str, Any] = {"headless": self._headless}
        if self._channel:
            launch_kwargs["channel"] = self._channel
        self._browser = await self._pw.chromium.launch(**launch_kwargs)
        width, height = self._viewport
        self._context = await self._browser.new_context(viewport={"width": width, "height": height})
        raw_page = await self._context.new_page()
        self._page_wrapper = _PlaywrightPageWrapper(raw_page)
        return self._page_wrapper

    async def close(self) -> None:
        if self._context is not None:
            await self._context.close()
            self._context = None
        if self._browser is not None:
            await self._browser.close()
            self._browser = None
        if self._pw is not None:
            await self._pw.stop()
            self._pw = None
        self._page_wrapper = None

    async def __aenter__(self) -> CdpPageAdapter:
        return await self.start()

    async def __aexit__(self, *_: object) -> None:
        await self.close()
