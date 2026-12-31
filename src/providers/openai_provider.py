"""Async OpenAI-compatible REST adapter (OpenAI, OpenRouter, Groq, LM Studio, vLLM)."""

from __future__ import annotations

import base64
import os
from typing import Any, Final

import httpx

from providers.base import ModelRequest, ModelResponse, TokenUsage

DEFAULT_OPENAI_MODEL: Final[str] = "gpt-4o-mini"
DEFAULT_OPENAI_BASE: Final[str] = "https://api.openai.com/v1"


class OpenAIProvider:
    """Thin async httpx adapter for OpenAI `/chat/completions` compatible endpoints."""

    def __init__(
        self,
        *,
        model_id: str = DEFAULT_OPENAI_MODEL,
        api_key: str | None = None,
        base_url: str = DEFAULT_OPENAI_BASE,
        client: httpx.AsyncClient | None = None,
        timeout_s: float = 60.0,
    ) -> None:
        resolved_key = (api_key or os.environ.get("OPENAI_API_KEY") or "").strip()
        if not resolved_key:
            raise ValueError("OpenAI API key required via `api_key` or OPENAI_API_KEY env var.")
        self._model_id = model_id.strip() or DEFAULT_OPENAI_MODEL
        self._api_key = resolved_key
        self._base_url = base_url.rstrip("/")
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=timeout_s)

    @property
    def model_id(self) -> str:
        return self._model_id

    async def generate(self, request: ModelRequest) -> ModelResponse:
        messages: list[dict[str, Any]] = []
        if request.system_instruction:
            messages.append({"role": "system", "content": request.system_instruction})

        if request.images_png:
            content: list[dict[str, Any]] = [{"type": "text", "text": request.prompt}]
            for png in request.images_png:
                b64 = base64.b64encode(png).decode("ascii")
                content.append(
                    {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}}
                )
            messages.append({"role": "user", "content": content})
        else:
            messages.append({"role": "user", "content": request.prompt})

        body: dict[str, Any] = {
            "model": self._model_id,
            "messages": messages,
            "temperature": request.temperature,
        }
        if request.json_mode:
            body["response_format"] = {"type": "json_object"}
        if request.max_output_tokens is not None:
            body["max_tokens"] = request.max_output_tokens

        import asyncio

        response: httpx.Response | None = None
        for attempt in range(3):
            response = await self._client.post(
                f"{self._base_url}/chat/completions",
                headers={"Authorization": f"Bearer {self._api_key}"},
                json=body,
            )
            if (
                response.status_code == 400
                and "response_format" in body
                and "response_format" in response.text.lower()
            ):
                body.pop("response_format", None)
                continue
            if response.status_code not in {429, 503} or attempt == 2:
                break
            await asyncio.sleep(1.0 * (attempt + 1))

        assert response is not None
        if response.is_error:
            detail = response.text[:300].replace("\n", " ")
            raise RuntimeError(
                f"OpenAI API HTTP {response.status_code} for {self._model_id}: {detail}"
            )
        data: dict[str, Any] = response.json()

        choices = data.get("choices") or []
        message = (choices[0].get("message") or {}) if choices else {}
        text = str(message.get("content") or "")

        usage_meta = data.get("usage") or {}
        usage = TokenUsage(
            prompt_tokens=int(usage_meta.get("prompt_tokens", 0)),
            completion_tokens=int(usage_meta.get("completion_tokens", 0)),
        )
        return ModelResponse(text=text, model_id=self._model_id, usage=usage, raw=data)

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def __aenter__(self) -> OpenAIProvider:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.aclose()
