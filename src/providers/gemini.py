"""Async Gemini REST adapter implementing multimodal ModelProvider (text + PNG vision)."""

from __future__ import annotations

import base64
import os
from typing import Any, Final

import httpx

from providers.base import ModelRequest, ModelResponse, TokenUsage

DEFAULT_GEMINI_MODEL: Final[str] = "gemini-3.5-flash-lite"
GEMINI_API_BASE: Final[str] = "https://generativelanguage.googleapis.com/v1beta/models"


class GeminiProvider:
    """Thin async httpx adapter for Google Gemini generateContent API."""

    def __init__(
        self,
        *,
        model_id: str = DEFAULT_GEMINI_MODEL,
        api_key: str | None = None,
        client: httpx.AsyncClient | None = None,
        timeout_s: float = 60.0,
    ) -> None:
        resolved_key = (api_key or os.environ.get("GEMINI_API_KEY") or "").strip()
        if not resolved_key:
            raise ValueError("Gemini API key required via `api_key` or GEMINI_API_KEY env var.")
        self._model_id = model_id.strip() or DEFAULT_GEMINI_MODEL
        self._api_key = resolved_key
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=timeout_s)

    @property
    def model_id(self) -> str:
        return self._model_id

    async def generate(self, request: ModelRequest) -> ModelResponse:
        url = f"{GEMINI_API_BASE}/{self._model_id}:generateContent"
        parts: list[dict[str, Any]] = [{"text": request.prompt}]
        for png in request.images_png:
            parts.append(
                {
                    "inlineData": {
                        "mimeType": "image/png",
                        "data": base64.b64encode(png).decode("ascii"),
                    }
                }
            )

        body: dict[str, Any] = {
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": {"temperature": request.temperature},
        }
        if request.system_instruction:
            body["systemInstruction"] = {"parts": [{"text": request.system_instruction}]}
        if request.json_mode:
            body["generationConfig"]["responseMimeType"] = "application/json"
        if request.max_output_tokens is not None:
            body["generationConfig"]["maxOutputTokens"] = request.max_output_tokens

        import asyncio

        response: httpx.Response | None = None
        for attempt in range(3):
            response = await self._client.post(
                url,
                headers={"x-goog-api-key": self._api_key},
                json=body,
            )
            if response.status_code not in {429, 503} or attempt == 2:
                break
            await asyncio.sleep(1.0 * (attempt + 1))

        assert response is not None
        if response.is_error:
            detail = response.text[:300].replace("\n", " ")
            raise RuntimeError(
                f"Gemini API HTTP {response.status_code} for {self._model_id}: {detail}"
            )
        data: dict[str, Any] = response.json()

        candidates = data.get("candidates") or []
        resp_parts = ((candidates[0].get("content") or {}).get("parts") or []) if candidates else []
        text = "".join(str(part.get("text", "")) for part in resp_parts if isinstance(part, dict))

        usage_meta = data.get("usageMetadata") or {}
        usage = TokenUsage(
            prompt_tokens=int(usage_meta.get("promptTokenCount", 0)),
            completion_tokens=int(usage_meta.get("candidatesTokenCount", 0)),
        )
        return ModelResponse(text=text, model_id=self._model_id, usage=usage, raw=data)

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def __aenter__(self) -> GeminiProvider:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.aclose()
