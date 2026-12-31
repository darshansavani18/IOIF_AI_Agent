"""Async local Ollama REST adapter (free, local, supports vision models)."""

from __future__ import annotations

import base64
from typing import Any, Final

import httpx

from providers.base import ModelRequest, ModelResponse, TokenUsage

DEFAULT_OLLAMA_MODEL: Final[str] = "qwen2.5:1.5b"
DEFAULT_OLLAMA_BASE: Final[str] = "http://127.0.0.1:11434"


class OllamaProvider:
    """Thin async httpx adapter for local Ollama `/api/chat`."""

    def __init__(
        self,
        *,
        model_id: str = DEFAULT_OLLAMA_MODEL,
        base_url: str = DEFAULT_OLLAMA_BASE,
        client: httpx.AsyncClient | None = None,
        timeout_s: float = 120.0,
    ) -> None:
        self._model_id = model_id.strip() or DEFAULT_OLLAMA_MODEL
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

        user_msg: dict[str, Any] = {"role": "user", "content": request.prompt}
        if request.images_png:
            user_msg["images"] = [
                base64.b64encode(png).decode("ascii") for png in request.images_png
            ]
        messages.append(user_msg)

        body: dict[str, Any] = {
            "model": self._model_id,
            "messages": messages,
            "stream": False,
            "options": {"temperature": request.temperature, "num_ctx": 4096},
        }
        if request.json_mode:
            body["format"] = "json"
        if request.max_output_tokens is not None:
            body["options"]["num_predict"] = request.max_output_tokens

        response = await self._client.post(f"{self._base_url}/api/chat", json=body)
        response.raise_for_status()
        data: dict[str, Any] = response.json()

        message = data.get("message") or {}
        text = str(message.get("content") or "")
        usage = TokenUsage(
            prompt_tokens=int(data.get("prompt_eval_count", 0)),
            completion_tokens=int(data.get("eval_count", 0)),
        )
        return ModelResponse(text=text, model_id=self._model_id, usage=usage, raw=data)

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def __aenter__(self) -> OllamaProvider:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.aclose()
