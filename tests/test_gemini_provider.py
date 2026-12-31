"""Unit tests for the async GeminiProvider adapter using httpx.MockTransport."""

from __future__ import annotations

import json

import httpx
import pytest

from providers.base import ModelProvider, ModelRequest
from providers.gemini import GeminiProvider


async def test_gemini_provider_protocol_and_request() -> None:
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["api_key"] = request.headers.get("x-goog-api-key")
        captured["body"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(
            200,
            json={
                "candidates": [{"content": {"parts": [{"text": '{"ok": true}'}]}}],
                "usageMetadata": {
                    "promptTokenCount": 42,
                    "candidatesTokenCount": 8,
                },
            },
        )

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        provider = GeminiProvider(api_key="test-key", client=client)
        assert isinstance(provider, ModelProvider)
        resp = await provider.generate(
            ModelRequest(
                prompt="Plan task",
                system_instruction="Return JSON only",
                json_mode=True,
                max_output_tokens=128,
            )
        )

    assert captured["api_key"] == "test-key"
    body = captured["body"]
    assert isinstance(body, dict)
    assert body["generationConfig"]["responseMimeType"] == "application/json"
    assert body["generationConfig"]["maxOutputTokens"] == 128
    assert resp.text == '{"ok": true}'
    assert resp.usage.prompt_tokens == 42
    assert resp.usage.completion_tokens == 8


def test_gemini_provider_requires_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(ValueError, match="GEMINI_API_KEY"):
        GeminiProvider()
