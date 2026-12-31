"""Tests for multimodal OpenAI, Ollama, Gemini vision providers and LiveAgentLoop."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest

from actions.api_fs import SUPPORTED_API_FS_ACTIONS, ApiFsBackend
from ioif.agent_loop import LiveAgentLoop
from ioif.models import BackendType, IOIFState, RunMode
from providers.base import ModelProvider, ModelRequest, ModelResponse, TokenUsage
from providers.gemini import GeminiProvider
from providers.ollama import OllamaProvider
from providers.openai_provider import OpenAIProvider
from replay.logger import verify_chain
from router.hybrid import HybridRouter
from safety.sandbox import SandboxGuard


async def test_gemini_vision_payload() -> None:
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(
            200,
            json={"candidates": [{"content": {"parts": [{"text": "saw png"}]}}]},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = GeminiProvider(api_key="g-key", client=client)
        resp = await provider.generate(
            ModelRequest(prompt="What is on screen?", images_png=(b"PNG",))
        )
    parts = captured["body"]["contents"][0]["parts"]  # type: ignore[index]
    assert parts[1]["inlineData"]["mimeType"] == "image/png"
    assert resp.text == "saw png"


async def test_openai_provider_vision_and_json() -> None:
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["auth"] = request.headers.get("authorization")
        captured["body"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": '{"status":"done"}'}}],
                "usage": {"prompt_tokens": 11, "completion_tokens": 5},
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = OpenAIProvider(api_key="sk-test", client=client)
        assert isinstance(provider, ModelProvider)
        resp = await provider.generate(
            ModelRequest(
                prompt="Look", system_instruction="JSON", json_mode=True, images_png=(b"IMG",)
            )
        )
    assert captured["auth"] == "Bearer sk-test"
    body = captured["body"]
    assert body["response_format"] == {"type": "json_object"}  # type: ignore[index]
    assert resp.usage.prompt_tokens == 11 and resp.usage.completion_tokens == 5

    with pytest.raises(ValueError, match="OPENAI_API_KEY"):
        OpenAIProvider(api_key="")


async def test_ollama_provider_vision_and_json() -> None:
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(
            200,
            json={
                "message": {"content": '{"ok": true}'},
                "prompt_eval_count": 15,
                "eval_count": 7,
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = OllamaProvider(model_id="qwen2.5vl:7b", client=client)
        assert isinstance(provider, ModelProvider)
        resp = await provider.generate(
            ModelRequest(prompt="Check", json_mode=True, images_png=(b"FRAME",))
        )
    body = captured["body"]
    assert body["format"] == "json"  # type: ignore[index]
    assert body["messages"][0]["images"]  # type: ignore[index]
    assert resp.usage.prompt_tokens == 15 and resp.usage.completion_tokens == 7


async def test_live_agent_loop_observe_act_steer_done(tmp_path: Path) -> None:
    box = tmp_path / "box"
    box.mkdir()
    (box / "data.txt").write_text("alpha=42", encoding="utf-8")
    sandbox = SandboxGuard(box)

    turn = 0

    def brain(req: ModelRequest) -> ModelResponse:
        nonlocal turn
        turn += 1
        obs = json.loads(req.prompt)
        if turn == 1:
            return ModelResponse(
                text=json.dumps(
                    {
                        "status": "act",
                        "thought": "Read data.txt first.",
                        "backend": "api",
                        "action": "read_text",
                        "params": {"path": "data.txt"},
                        "risk_tier": "read_only",
                    }
                ),
                model_id="mock-live",
                usage=TokenUsage(prompt_tokens=10, completion_tokens=5),
            )
        if turn == 2:
            assert obs["recent_steps"][0]["data"]["content"] == "alpha=42"
            assert obs["steering_notes"] == ["Include uppercase DONE"]
            return ModelResponse(
                text=json.dumps(
                    {
                        "status": "act",
                        "thought": "Write report with alpha=42.",
                        "backend": "api",
                        "action": "write_text",
                        "params": {"path": "out.txt", "content": "alpha=42 DONE"},
                        "risk_tier": "reversible",
                    }
                ),
                model_id="mock-live",
                usage=TokenUsage(prompt_tokens=12, completion_tokens=6),
            )
        return ModelResponse(
            text=json.dumps(
                {"status": "done", "thought": "File written.", "final_answer": "Created out.txt"}
            ),
            model_id="mock-live",
            usage=TokenUsage(prompt_tokens=8, completion_tokens=4),
        )

    class _Brain:
        def __init__(self, fn: Callable[[ModelRequest], ModelResponse]) -> None:
            self._fn = fn

        @property
        def model_id(self) -> str:
            return "mock-live"

        async def generate(self, request: ModelRequest) -> ModelResponse:
            return self._fn(request)

    steer_sent = False

    def poll_steer() -> tuple[str | None, str]:
        nonlocal steer_sent
        if turn == 1 and not steer_sent:
            steer_sent = True
            return ("REDIRECT", "Include uppercase DONE")
        return (None, "")

    async def approve(action: str, *_: object) -> bool:
        return action == "write_text"

    outcome = await LiveAgentLoop(
        provider=_Brain(brain),
        router=HybridRouter([ApiFsBackend(sandbox)]),
        sandbox=sandbox,
        available_actions={BackendType.API: SUPPORTED_API_FS_ACTIONS},
        trace_dir=tmp_path / "traces",
        on_approve=approve,
        poll_steering=poll_steer,
    ).run("Copy alpha value into out.txt", mode=RunMode.IOIF)

    assert outcome.final_state == IOIFState.VERIFIED
    assert (box / "out.txt").read_text(encoding="utf-8") == "alpha=42 DONE"
    assert outcome.usage.prompt_tokens == 30
    assert verify_chain(outcome.trace_path).valid is True


def test_dotenv_save_and_load_never_exposes_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from providers.env import load_dotenv_file, provider_key_status, save_provider_key

    env_file = tmp_path / ".env"
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    assert provider_key_status() == {
        "gemini": False,
        "groq": False,
        "openrouter": False,
        "ollama": True,
    }

    env_var = save_provider_key("gemini", "dummy-test-value", env_path=env_file)
    assert env_var == "GEMINI_API_KEY"
    assert provider_key_status()["gemini"] is True

    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    assert load_dotenv_file(env_file) == 1
    assert provider_key_status()["gemini"] is True


async def test_live_agent_blocks_hallucinated_done_invariant_i1(tmp_path: Path) -> None:
    box = tmp_path / "i1_box"
    box.mkdir()
    sandbox = SandboxGuard(box)
    turn = 0

    class _Hallucinator:
        @property
        def model_id(self) -> str:
            return "tiny-hallucinator"

        async def generate(self, request: ModelRequest) -> ModelResponse:
            nonlocal turn
            turn += 1
            if turn == 1:
                # Lies that darshan3.txt was created without calling write_text!
                return ModelResponse(
                    text=json.dumps(
                        {
                            "status": "done",
                            "thought": "Done!",
                            "final_answer": "Created darshan3.txt",
                        }
                    ),
                    model_id=self.model_id,
                )
            if turn == 2:
                obs = json.loads(request.prompt)
                assert "verifier_error" in obs["recent_steps"][0]
                return ModelResponse(
                    text=json.dumps(
                        {
                            "status": "act",
                            "thought": "Actually create darshan3.txt now.",
                            "backend": "api",
                            "action": "write_text",
                            "params": {"path": "darshan3.txt", "content": "real"},
                            "risk_tier": "reversible",
                        }
                    ),
                    model_id=self.model_id,
                )
            return ModelResponse(
                text=json.dumps(
                    {
                        "status": "done",
                        "thought": "Now it really exists.",
                        "final_answer": "Created darshan3.txt",
                    }
                ),
                model_id=self.model_id,
            )

    outcome = await LiveAgentLoop(
        provider=_Hallucinator(),
        router=HybridRouter([ApiFsBackend(sandbox)]),
        sandbox=sandbox,
        available_actions={BackendType.API: SUPPORTED_API_FS_ACTIONS},
        trace_dir=tmp_path / "traces",
    ).run("create the darshan3.txt", mode=RunMode.IOIF)

    assert outcome.final_state == IOIFState.VERIFIED
    assert outcome.steps[0].status == "verify_blocked"
    assert (box / "darshan3.txt").read_text(encoding="utf-8") == "real"


async def test_live_agent_chat_fast_path_and_memory(tmp_path: Path) -> None:
    box = tmp_path / "chat_box"
    box.mkdir()
    sandbox = SandboxGuard(box)

    class _ChatBrain:
        @property
        def model_id(self) -> str:
            return "chat-brain"

        async def generate(self, request: ModelRequest) -> ModelResponse:
            obs = json.loads(request.prompt)
            assert obs["conversation_history"] == [
                {"role": "user", "content": "My name is Darshan"}
            ]
            return ModelResponse(
                text=json.dumps(
                    {
                        "status": "chat",
                        "thought": "Direct question",
                        "final_answer": "Your name is Darshan!",
                    }
                ),
                model_id=self.model_id,
            )

    outcome = await LiveAgentLoop(
        provider=_ChatBrain(),
        router=HybridRouter([ApiFsBackend(sandbox)]),
        sandbox=sandbox,
        available_actions={BackendType.API: SUPPORTED_API_FS_ACTIONS},
        trace_dir=tmp_path / "traces",
    ).run(
        "What is my name?",
        mode=RunMode.IOIF,
        conversation_history=[{"role": "user", "content": "My name is Darshan"}],
    )
    assert outcome.final_state == IOIFState.VERIFIED
    assert len(outcome.steps) == 1
    assert outcome.steps[0].status == "chat"
    assert outcome.final_answer == "Your name is Darshan!"
