"""Localhost-only interactive Browser Control Center driven by REAL LLM/VLM brains."""

from __future__ import annotations

import argparse
import asyncio
import hmac
import json
import os
import secrets
import tempfile
import threading
import time
import urllib.parse
from dataclasses import dataclass, field
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from actions.api_fs import SHELL_ACTIONS, SUPPORTED_API_FS_ACTIONS, ApiFsBackend
from actions.apps import APP_ACTIONS, MESSAGING_ACTIONS
from actions.live_vision_hid import PilCaptureAdapter, Win32SendInputAdapter
from actions.vision_hid import SUPPORTED_VISION_ACTIONS, VisionHidBackend
from ioif.agent_loop import LiveAgentLoop, StepRecord
from ioif.errors import SandboxViolationError
from ioif.memory import SessionMemory
from ioif.models import BackendType, RiskTier, RunMode, SteeringKind
from overlay.chat_history import (
    DEFAULT_CHAT_HISTORY_DIR,
    ChatHistoryStore,
    make_chat_title,
    new_session_id,
    utc_now_iso,
)
from overlay.tts import (
    DEFAULT_TTS_PITCH,
    DEFAULT_TTS_RATE,
    DEFAULT_TTS_VOICE,
    AutoMultilingualTts,
    has_elevenlabs_clone_config,
    is_edge_tts_available,
)
from overlay.voice import (
    DEFAULT_WHISPER_MODEL,
    GroqWhisperTranscriber,
    classify_voice_intent,
    load_voice_vocab,
    save_voice_vocab,
)
from providers.base import ModelProvider, ModelRequest
from providers.env import (
    DEFAULT_ENV_PATH,
    load_dotenv_file,
    provider_key_status,
    save_provider_key,
)
from providers.gemini import DEFAULT_GEMINI_MODEL, GeminiProvider
from providers.ollama import DEFAULT_OLLAMA_BASE, DEFAULT_OLLAMA_MODEL, OllamaProvider
from providers.openai_provider import OpenAIProvider
from router.hybrid import HybridRouter
from router.profiler import LatencyProfiler
from safety.capabilities import Capability, CapabilityBroker, CapabilityToken
from safety.dpapi_vault import DpapiSecretVault, is_dpapi_available
from safety.sandbox import HostPathGuard, SandboxGuard

_WEB_UI_PATH = Path(__file__).with_name("web_ui.html")
_DESKTOP_DIST_DIR = Path(__file__).resolve().parents[2] / "desktop-ui" / "dist"
_MAX_JSON_BODY_BYTES = 12 * 1024 * 1024  # 12 MB cap (allows 10 MB Whisper clips)
_SESSION_COOKIE_NAME = "ioif_session"
_ALLOWED_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


@dataclass
class _PendingPrompt:
    kind: str
    data: dict[str, Any]
    event: threading.Event = field(default_factory=threading.Event)
    response: Any = None


def build_provider(cfg: dict[str, Any]) -> ModelProvider:
    """Instantiate a live provider (Gemini / Groq / OpenRouter / Ollama)."""
    kind = str(cfg.get("provider", "gemini")).strip().lower()
    model_id = str(cfg.get("model_id", "")).strip()
    api_key = str(cfg.get("api_key", "")).strip() or None
    base_url = str(cfg.get("base_url", "")).strip()

    if kind == "gemini":
        return GeminiProvider(model_id=model_id or DEFAULT_GEMINI_MODEL, api_key=api_key)
    if kind == "groq":
        resolved = api_key or os.environ.get("GROQ_API_KEY", "").strip()
        if not resolved:
            raise ValueError("Groq API key required (free at console.groq.com/keys).")
        return OpenAIProvider(
            model_id=model_id or "openai/gpt-oss-120b",
            api_key=resolved,
            base_url=base_url or "https://api.groq.com/openai/v1",
        )
    if kind == "openrouter":
        resolved = api_key or os.environ.get("OPENROUTER_API_KEY", "").strip()
        if not resolved:
            raise ValueError("OpenRouter API key required (free at openrouter.ai/keys).")
        return OpenAIProvider(
            model_id=model_id or "nvidia/nemotron-3.5-super-vl:free",
            api_key=resolved,
            base_url=base_url or "https://openrouter.ai/api/v1",
        )
    if kind == "ollama":
        return OllamaProvider(
            model_id=model_id or DEFAULT_OLLAMA_MODEL,
            base_url=base_url or DEFAULT_OLLAMA_BASE,
        )
    raise ValueError(f"Unsupported provider: {kind!r}. Choose gemini, groq, openrouter, or ollama.")


class GuiController:
    """Thread-safe controller bridging the browser UI to the real LiveAgentLoop."""

    def __init__(
        self,
        sandbox_dir: Path,
        *,
        trace_dir: Path,
        env_path: Path = DEFAULT_ENV_PATH,
        chat_history_dir: Path | None = None,
    ) -> None:
        self._env_path = env_path
        load_dotenv_file(self._env_path)
        self._sandbox_dir = sandbox_dir
        self._sandbox_dir.mkdir(parents=True, exist_ok=True)
        self._sandbox = SandboxGuard(self._sandbox_dir)
        self._trace_dir = trace_dir
        self._trace_dir.mkdir(parents=True, exist_ok=True)
        history_path = (
            chat_history_dir
            if chat_history_dir is not None
            else (self._trace_dir.parent / "chat_history")
        )
        self._history = ChatHistoryStore(history_path)
        self._capture = PilCaptureAdapter()
        self._broker = CapabilityBroker()
        self._profiler = LatencyProfiler()
        self._active_token_id: str | None = None
        self._active_caps: list[str] = []
        self._lock = threading.Lock()
        self._running = False
        self._fsm_state = "IDLE"
        self._pending: _PendingPrompt | None = None
        self._steps: list[dict[str, Any]] = []
        self._tokens = 0
        self._wall_time_ms = 0.0
        self._conversation: list[dict[str, str]] = []
        self._memory = SessionMemory()
        self._session_id = new_session_id()
        self._session_title = ""
        self._session_created_at = utc_now_iso()
        self._last_provider = ""
        self._last_model_id = ""
        self._steer_kind: str | None = None
        self._steer_note = ""

        sample = self._sandbox_dir / "sales.csv"
        if not any(self._sandbox_dir.iterdir()):
            sample.write_text("region,amount\nWest,100\nEast,200\nNorth,300\n", encoding="utf-8")

    @property
    def sandbox(self) -> SandboxGuard:
        return self._sandbox

    def get_state(self) -> dict[str, Any]:
        with self._lock:
            prompt = (
                {"kind": self._pending.kind, "data": self._pending.data}
                if self._pending is not None
                else None
            )
            return {
                "running": self._running,
                "fsm_state": self._fsm_state,
                "pending_prompt": prompt,
                "steps": list(self._steps),
                "tokens": self._tokens,
                "wall_time_ms": self._wall_time_ms,
                "chat_id": self._session_id,
                "chat_title": self._session_title or "New Chat",
                "chat_count": len(self._history.list_sessions(limit=200)),
                "memory": self._memory.summary_dict(),
                "providers": provider_key_status(),
                "security": {
                    "active_capabilities": list(self._active_caps),
                    "broker": self._broker.summary(),
                    "profiler": self._profiler.summary(),
                    "dpapi_vault_available": is_dpapi_available(),
                    "vault_key_count": (
                        len(DpapiSecretVault().list_keys()) if is_dpapi_available() else 0
                    ),
                },
                "voice": {
                    "whisper_ready": bool(os.environ.get("GROQ_API_KEY", "").strip()),
                    "tts_ready": is_edge_tts_available() or has_elevenlabs_clone_config(),
                    "default_tts_voice": DEFAULT_TTS_VOICE,
                    "elevenlabs_clone_ready": has_elevenlabs_clone_config(),
                },
            }

    def save_key(self, provider: str, api_key: str) -> dict[str, Any]:
        env_var = save_provider_key(provider, api_key, env_path=self._env_path)
        return {"ok": True, "env_var": env_var, "providers": provider_key_status()}

    def _persist_current_chat_unlocked(self) -> None:
        if not self._steps and not self._conversation:
            return
        self._history.save_session(
            session_id=self._session_id,
            title=self._session_title or "Untitled Chat",
            created_at=self._session_created_at,
            provider=self._last_provider,
            model_id=self._last_model_id,
            fsm_state=self._fsm_state,
            tokens=self._tokens,
            wall_time_ms=self._wall_time_ms,
            conversation=self._conversation,
            steps=self._steps,
            action_memory=self._memory.to_dict(),
        )

    def _reset_session_unlocked(self) -> None:
        self._conversation.clear()
        self._memory.clear()
        self._steps.clear()
        self._tokens = 0
        self._wall_time_ms = 0.0
        self._fsm_state = "IDLE"
        self._session_id = new_session_id()
        self._session_title = ""
        self._session_created_at = utc_now_iso()

    def clear_chat(self) -> None:
        with self._lock:
            self._persist_current_chat_unlocked()
            self._reset_session_unlocked()

    def list_chats(self, *, query: str = "") -> dict[str, Any]:
        with self._lock:
            active_id = self._session_id
        return {
            "active_id": active_id,
            "directory": str(self._history.directory),
            "chats": self._history.list_sessions(query=query),
        }

    def get_chat(self, session_id: str) -> dict[str, Any] | None:
        return self._history.load_session(session_id)

    def load_chat(self, session_id: str) -> dict[str, Any] | None:
        with self._lock:
            if self._running:
                raise RuntimeError("Cannot switch chats while the agent is running.")
            loaded = self._history.load_session(session_id)
            if loaded is None:
                return None
            self._persist_current_chat_unlocked()
            self._session_id = str(loaded["id"])
            self._session_title = str(loaded.get("title") or "")
            self._session_created_at = str(loaded.get("created_at") or utc_now_iso())
            self._last_provider = str(loaded.get("provider") or "")
            self._last_model_id = str(loaded.get("model_id") or "")
            self._fsm_state = str(loaded.get("fsm_state") or "IDLE")
            self._tokens = int(loaded.get("tokens") or 0)
            self._wall_time_ms = float(loaded.get("wall_time_ms") or 0.0)
            self._conversation = list(loaded.get("conversation") or [])
            self._memory = SessionMemory.from_dict(
                loaded.get("action_memory")
                if isinstance(loaded.get("action_memory"), dict)
                else None
            )
            self._steps = list(loaded.get("steps") or [])
            return loaded

    def rename_chat(self, session_id: str, title: str) -> dict[str, Any] | None:
        updated = self._history.rename_session(session_id, title)
        if updated is not None:
            with self._lock:
                if self._session_id == updated["id"]:
                    self._session_title = str(updated["title"])
        return updated

    def delete_chat(self, session_id: str) -> bool:
        deleted = self._history.delete_session(session_id)
        if deleted:
            with self._lock:
                if self._session_id == session_id:
                    self._reset_session_unlocked()
        return deleted

    def list_files(self) -> dict[str, Any]:
        files = [
            {
                "path": p.relative_to(self._sandbox.root).as_posix(),
                "bytes": p.stat().st_size,
            }
            for p in sorted(self._sandbox.root.rglob("*"))
            if p.is_file()
        ]
        return {"root": str(self._sandbox.root), "files": files}

    def read_file(self, rel_path: str) -> str:
        from actions.universal_files import universal_read

        target = self._sandbox.ensure_within(rel_path)
        if not target.is_file():
            raise FileNotFoundError(f"File not found: {rel_path}")
        return str(universal_read(target, max_chars=20000).get("content", ""))

    def read_raw_bytes(self, rel_path: str) -> bytes:
        target = self._sandbox.ensure_within(rel_path)
        if not target.is_file():
            raise FileNotFoundError(f"File not found: {rel_path}")
        return target.read_bytes()

    def capture_now(self) -> dict[str, Any]:
        rel = "screen_latest.png"
        target = self._sandbox.ensure_within(rel)
        w, h = self._capture.capture_to_file(str(target))
        return {"path": rel, "width": w, "height": h}

    def test_brain(self, cfg: dict[str, Any]) -> dict[str, Any]:
        provider = build_provider(cfg)

        async def _ping() -> tuple[str, float]:
            t0 = time.perf_counter()
            resp = await provider.generate(
                ModelRequest(
                    prompt="Reply with exact short text: IOIF BRAIN LIVE",
                    temperature=0.0,
                    max_output_tokens=256,
                )
            )
            ms = round((time.perf_counter() - t0) * 1000.0, 1)
            return resp.text.strip(), ms

        reply, ms = asyncio.run(_ping())
        return {"ok": True, "model_id": provider.model_id, "reply": reply, "latency_ms": ms}

    def start_run(self, cfg: dict[str, Any]) -> None:
        instruction = str(cfg.get("instruction", "")).strip()
        if not instruction:
            raise ValueError("Instruction is required.")
        provider = build_provider(cfg)
        mode_str = str(cfg.get("mode", "auto")).strip().lower()
        mode = RunMode.STANDARD if mode_str == "standard" else RunMode.IOIF
        chat_only = mode_str == "chat"
        attach_screen = bool(cfg.get("attach_screen", False))
        allow_live_input = bool(cfg.get("allow_live_input", False))
        auto_approve_safe = bool(cfg.get("auto_approve_safe", True))
        full_pc_access = bool(cfg.get("full_pc_access", False))
        allow_shell = bool(cfg.get("allow_shell", False))

        with self._lock:
            if self._running:
                raise RuntimeError("Agent is already running a task.")
            self._running = True
            self._fsm_state = "CHATTING" if chat_only else "EXECUTING"
            self._steer_kind = None
            self._steer_note = ""
            if not self._session_title:
                self._session_title = make_chat_title(instruction)
            self._last_provider = str(cfg.get("provider", "")).strip().lower()
            self._last_model_id = provider.model_id
            self._steps.append(
                {
                    "step": len(self._steps) + 1,
                    "status": "user",
                    "thought": "",
                    "ok": True,
                    "output": {
                        "text": instruction,
                        "label": f"[{mode_str} | {provider.model_id}]",
                    },
                    "latency_ms": 0.0,
                }
            )
            self._persist_current_chat_unlocked()

        thread = threading.Thread(
            target=self._worker,
            args=(
                instruction,
                mode,
                provider,
                allow_live_input,
                auto_approve_safe,
                chat_only,
                attach_screen,
                full_pc_access,
                allow_shell,
            ),
            daemon=True,
        )
        thread.start()

    def set_steer(self, kind: str, note: str = "") -> None:
        with self._lock:
            self._steer_kind = kind
            self._steer_note = note
            if kind == "KILL":
                if self._active_token_id is not None:
                    self._broker.revoke(self._active_token_id)
                if self._pending is not None:
                    p = self._pending
                    p.response = None
                    self._pending = None
                    p.event.set()
                self._fsm_state = "ABORTED"

    def handle_voice_intent(self, transcript: str) -> dict[str, Any]:
        """Classify a spoken mid-flight utterance and dispatch the matching IOIF steering event."""
        text = transcript.strip()
        if not text:
            raise ValueError("Empty voice transcript.")
        kind = classify_voice_intent(text)
        if kind == SteeringKind.KILL_SWITCH:
            self.set_steer("KILL", f"Voice kill-switch: {text}")
        elif kind == SteeringKind.PAUSE:
            self.set_steer("PAUSE", text)
        elif kind == SteeringKind.RESUME:
            self.set_steer("RESUME", text)
        else:
            self.set_steer("REDIRECT", text)
        return {"ok": True, "kind": kind.value, "transcript": text}

    def transcribe_voice(
        self,
        audio_b64: str,
        *,
        mime_type: str = "audio/webm",
        language: str | None = None,
        noise_mode: str = "balanced",
    ) -> dict[str, Any]:
        """Transcribe recorded browser audio with Whisper noise/hallucination filtering."""
        import base64

        if not audio_b64.strip():
            raise ValueError("Empty audio payload.")
        raw = base64.b64decode(audio_b64, validate=False)
        if len(raw) > 10 * 1024 * 1024:
            raise ValueError("Audio clip exceeds 10 MB limit.")
        ext = "wav" if "wav" in mime_type else ("ogg" if "ogg" in mime_type else "webm")
        mode = noise_mode.strip().lower() or "balanced"
        t0 = time.perf_counter()
        transcriber = GroqWhisperTranscriber(
            language=language,
            filename=f"voice.{ext}",
            mime_type=mime_type or "audio/webm",
        )
        res = asyncio.run(transcriber.transcribe_with_meta(raw, noise_mode=mode))
        ms = round((time.perf_counter() - t0) * 1000.0, 1)
        return {
            "ok": True,
            "text": res.text,
            "raw_text": res.raw_text,
            "filtered": res.filtered,
            "reason": res.reason,
            "avg_no_speech_prob": res.avg_no_speech_prob,
            "avg_logprob": res.avg_logprob,
            "noise_mode": mode,
            "latency_ms": ms,
            "model": DEFAULT_WHISPER_MODEL,
        }

    def get_voice_vocab(self) -> dict[str, Any]:
        v = load_voice_vocab()
        return {"terms": list(v.terms), "replacements": dict(v.replacements)}

    def update_voice_vocab(
        self,
        *,
        term: str | None = None,
        wrong: str | None = None,
        right: str | None = None,
    ) -> dict[str, Any]:
        return save_voice_vocab(term=term, wrong=wrong, right=right)

    def synthesize_speech(
        self,
        text: str,
        *,
        rate: str = DEFAULT_TTS_RATE,
        pitch: str = DEFAULT_TTS_PITCH,
    ) -> bytes:
        """Synthesize assistant reply in one automatic multilingual voice (no selection needed)."""
        if not text.strip():
            raise ValueError("Empty text for speech synthesis.")
        synth = AutoMultilingualTts(rate=rate, pitch=pitch)
        return asyncio.run(synth.synthesize_mp3(text))

    def submit_prompt(self, expected_kind: str, response: Any) -> bool:
        with self._lock:
            if self._pending is None or self._pending.kind != expected_kind:
                return False
            prompt = self._pending
            prompt.response = response
            self._pending = None
        prompt.event.set()
        return True

    def _poll_steering(self) -> tuple[str | None, str]:
        with self._lock:
            kind, note = self._steer_kind, self._steer_note
            self._steer_kind = None
            self._steer_note = ""
            return kind, note

    def _ask(self, kind: str, data: dict[str, Any]) -> Any:
        prompt = _PendingPrompt(kind=kind, data=data)
        with self._lock:
            if self._steer_kind == "KILL":
                return None
            self._fsm_state = "CLARIFYING" if kind == "clarify" else "PLAN_PENDING"
            self._pending = prompt
        prompt.event.wait()
        with self._lock:
            self._fsm_state = "EXECUTING"
        return prompt.response

    def _build_router(
        self,
        *,
        allow_live_input: bool,
        full_pc_access: bool = False,
        allow_shell: bool = False,
    ) -> tuple[HybridRouter, dict[BackendType, frozenset[str]], Any]:
        allow_apps = allow_shell
        active_guard: Any = HostPathGuard(self._sandbox.root) if full_pc_access else self._sandbox
        hid = Win32SendInputAdapter() if allow_live_input else None
        api_backend = ApiFsBackend(
            active_guard,
            allow_shell=allow_shell,
            allow_apps=allow_apps,
            hid=hid,
        )
        vis_backend = VisionHidBackend(
            sandbox=self._sandbox,
            capture=self._capture,
            hid=hid,
            allow_live_input=allow_live_input,
        )
        router = HybridRouter([api_backend, vis_backend])
        api_actions = SUPPORTED_API_FS_ACTIONS
        if allow_shell:
            api_actions = api_actions | SHELL_ACTIONS
        if allow_apps:
            api_actions = api_actions | APP_ACTIONS
        if allow_apps and allow_live_input:
            api_actions = api_actions | MESSAGING_ACTIONS
        vis_actions = (
            SUPPORTED_VISION_ACTIONS if allow_live_input else frozenset({"capture_screen"})
        )
        available: dict[BackendType, frozenset[str]] = {
            BackendType.API: api_actions,
            BackendType.VISION: vis_actions,
        }
        return router, available, active_guard

    def _worker(
        self,
        instruction: str,
        mode: RunMode,
        provider: ModelProvider,
        allow_live_input: bool,
        auto_approve_safe: bool,
        chat_only: bool,
        attach_screen: bool,
        full_pc_access: bool,
        allow_shell: bool,
    ) -> None:
        try:
            if chat_only:
                self._run_chat_only(instruction, provider, attach_screen=attach_screen)
                return
            outcome = asyncio.run(
                self._execute_async(
                    instruction,
                    mode,
                    provider,
                    allow_live_input,
                    auto_approve_safe,
                    full_pc_access,
                    allow_shell,
                )
            )
            with self._lock:
                self._fsm_state = outcome.final_state.value
                self._tokens = outcome.usage.prompt_tokens + outcome.usage.completion_tokens
                self._wall_time_ms = outcome.total_wall_time_ms
                self._conversation.append({"role": "user", "content": instruction})
                self._conversation.append({"role": "assistant", "content": outcome.final_answer})
                if len(self._conversation) > 16:
                    self._conversation = self._conversation[-16:]
                self._memory.record_outcome(
                    instruction=instruction,
                    steps=outcome.steps,
                    final_answer=outcome.final_answer,
                )
        except Exception as exc:
            with self._lock:
                self._fsm_state = "FAILED"
                self._steps.append(
                    {
                        "step": len(self._steps) + 1,
                        "status": "fail",
                        "thought": "Worker crashed unexpectedly.",
                        "ok": False,
                        "error": f"{type(exc).__name__}: {exc}",
                        "latency_ms": 0.0,
                    }
                )
        finally:
            with self._lock:
                self._running = False
                self._pending = None
                self._persist_current_chat_unlocked()

    def _run_chat_only(
        self,
        instruction: str,
        provider: ModelProvider,
        *,
        attach_screen: bool = False,
    ) -> None:
        """Direct multi-turn LLM chat (no tool loop, optional live screenshot vision)."""
        images: tuple[bytes, ...] = ()
        shot_rel: str | None = None
        if attach_screen:
            shot = self.capture_now()
            shot_rel = str(shot["path"])
            images = (self.read_raw_bytes(shot_rel),)

        with self._lock:
            history_snapshot = list(self._conversation[-10:])

        prompt_parts = [f"{m['role'].capitalize()}: {m['content']}" for m in history_snapshot]
        prompt_parts.append(f"User: {instruction}")
        full_prompt = "\n\n".join(prompt_parts)

        t0 = time.perf_counter()
        resp = asyncio.run(
            provider.generate(
                ModelRequest(
                    prompt=full_prompt,
                    system_instruction=(
                        "You are IOIF-Desktop, a helpful, sharp, general-purpose AI assistant. "
                        "Answer any question clearly, concisely, and accurately using Markdown "
                        "when helpful. If a screenshot is attached, analyze what you see directly."
                    ),
                    temperature=0.4,
                    images_png=images,
                )
            )
        )
        ms = round((time.perf_counter() - t0) * 1000.0, 1)
        tok = resp.usage.prompt_tokens + resp.usage.completion_tokens
        answer = resp.text.strip() or "(Empty reply)"
        with self._lock:
            self._conversation.append({"role": "user", "content": instruction})
            self._conversation.append({"role": "assistant", "content": answer})
            if len(self._conversation) > 16:
                self._conversation = self._conversation[-16:]
            self._tokens += tok
            self._wall_time_ms = ms
            self._fsm_state = "IDLE"
            self._steps.append(
                {
                    "step": len(self._steps) + 1,
                    "status": "chat",
                    "thought": "",
                    "ok": True,
                    "output": {"final_answer": answer},
                    "latency_ms": ms,
                    "screenshot_rel_path": shot_rel,
                }
            )

    async def _execute_async(
        self,
        instruction: str,
        mode: RunMode,
        provider: ModelProvider,
        allow_live_input: bool,
        auto_approve_safe: bool,
        full_pc_access: bool,
        allow_shell: bool,
    ) -> Any:
        router, available, active_guard = self._build_router(
            allow_live_input=allow_live_input,
            full_pc_access=full_pc_access,
            allow_shell=allow_shell,
        )

        async def on_step(rec: StepRecord) -> None:
            with self._lock:
                if rec.total_tokens:
                    self._tokens = rec.total_tokens
                if rec.elapsed_wall_ms:
                    self._wall_time_ms = rec.elapsed_wall_ms
                self._steps.append(
                    {
                        "step": rec.step,
                        "thought": rec.thought,
                        "status": rec.status,
                        "backend": rec.backend,
                        "action": rec.action,
                        "params": rec.params,
                        "risk_tier": rec.risk_tier,
                        "ok": rec.ok,
                        "output": rec.output,
                        "error": rec.error,
                        "latency_ms": rec.latency_ms,
                        "screenshot_rel_path": rec.screenshot_rel_path,
                    }
                )

        async def on_clarify(question: str, options: list[str]) -> str:
            ans = await asyncio.to_thread(
                self._ask, "clarify", {"question": question, "options": options}
            )
            return str(ans or "")

        async def on_approve(
            action: str, thought: str, params: dict[str, Any], risk: RiskTier
        ) -> bool:
            # Safe sandbox writes auto-approve when enabled; irreversible ALWAYS prompts (I2).
            if auto_approve_safe and risk != RiskTier.IRREVERSIBLE:
                return True
            ans = await asyncio.to_thread(
                self._ask,
                "approve",
                {"action": action, "thought": thought, "params": params, "risk_tier": risk.value},
            )
            return bool(ans)

        token = self._issue_run_token(
            full_pc_access=full_pc_access,
            allow_shell=allow_shell,
            allow_live_input=allow_live_input,
        )
        loop = LiveAgentLoop(
            provider=provider,
            router=router,
            sandbox=active_guard,
            available_actions=available,
            trace_dir=self._trace_dir,
            full_pc_access=full_pc_access,
            capability_broker=self._broker,
            capability_token=token,
            enable_injection_guard=True,
            profiler=self._profiler,
            on_step=on_step,
            on_clarify=on_clarify,
            on_approve=on_approve,
            poll_steering=self._poll_steering,
        )
        with self._lock:
            conv_snapshot = list(self._conversation)
            mem_snapshot = self._memory.copy()
        return await loop.run(
            instruction,
            mode=mode,
            conversation_history=conv_snapshot,
            session_memory=mem_snapshot,
        )

    def _issue_run_token(
        self, *, full_pc_access: bool, allow_shell: bool, allow_live_input: bool
    ) -> CapabilityToken:
        caps: set[Capability] = {
            Capability.FS_READ,
            Capability.FS_WRITE,
            Capability.FS_DELETE,
            Capability.SCREEN_CAPTURE,
        }
        if full_pc_access:
            caps.add(Capability.HOST_ACCESS)
        if allow_shell:
            caps.update(
                {
                    Capability.SHELL_EXEC,
                    Capability.APP_LAUNCH,
                    Capability.APP_CLOSE,
                    Capability.BROWSER_NAVIGATE,
                }
            )
        if allow_live_input:
            caps.add(Capability.HID_INPUT)
        if allow_shell and allow_live_input:
            caps.add(Capability.MESSAGING_SEND)
        token = self._broker.issue_token(
            run_id=f"gui-{int(time.time())}",
            capabilities=caps,
            ttl_s=900.0,
        )
        with self._lock:
            self._active_token_id = token.token_id
            self._active_caps = sorted(c.value for c in token.granted)
        return token


def make_server(
    controller: GuiController,
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    auth_token: str | None = None,
) -> ThreadingHTTPServer:
    """Create a hardened localhost-only ThreadingHTTPServer with Host/Origin/token guards."""
    token = auth_token or secrets.token_urlsafe(32)

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def _add_security_headers(self, *, set_session_cookie: bool = False) -> None:
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            if set_session_cookie:
                self.send_header(
                    "Set-Cookie",
                    f"{_SESSION_COOKIE_NAME}={token}; HttpOnly; SameSite=Strict; Path=/",
                )

        def _send_json(self, code: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self._add_security_headers()
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _host_allowed(self) -> bool:
            raw_host = (self.headers.get("Host") or "").strip().lower()
            if not raw_host:
                return True
            if raw_host.startswith("["):
                bracket_end = raw_host.find("]")
                hostname = raw_host[1:bracket_end] if bracket_end > 1 else ""
            else:
                hostname = raw_host.split(":", 1)[0]
            return hostname in _ALLOWED_LOOPBACK_HOSTS

        def _origin_allowed(self) -> bool:
            origin = (self.headers.get("Origin") or "").strip().lower()
            if not origin:
                return True
            if origin in {"tauri://localhost", "http://tauri.localhost", "https://tauri.localhost"}:
                return True
            parsed = urllib.parse.urlparse(origin)
            return parsed.scheme == "http" and (parsed.hostname or "") in _ALLOWED_LOOPBACK_HOSTS

        def _is_authenticated(self) -> bool:
            header_tok = (self.headers.get("X-IOIF-Token") or "").strip()
            if header_tok and hmac.compare_digest(header_tok, token):
                return True
            auth_hdr = (self.headers.get("Authorization") or "").strip()
            if auth_hdr.lower().startswith("bearer "):
                bearer = auth_hdr[7:].strip()
                if bearer and hmac.compare_digest(bearer, token):
                    return True
            cookie_hdr = self.headers.get("Cookie") or ""
            if cookie_hdr:
                jar = SimpleCookie()
                try:
                    jar.load(cookie_hdr)
                except Exception:
                    return False
                morsel = jar.get(_SESSION_COOKIE_NAME)
                if morsel and hmac.compare_digest(morsel.value, token):
                    return True
            return False

        def _read_json(self) -> dict[str, Any]:
            raw_len = (self.headers.get("Content-Length") or "0").strip()
            try:
                length = int(raw_len)
            except ValueError as exc:
                raise ValueError("Invalid Content-Length header.") from exc
            if length < 0:
                raise ValueError("Negative Content-Length header.")
            if length > _MAX_JSON_BODY_BYTES:
                raise OverflowError(
                    f"Request body exceeds {_MAX_JSON_BODY_BYTES // (1024 * 1024)} MB limit."
                )
            raw = self.rfile.read(length) if length > 0 else b"{}"
            parsed = json.loads(raw.decode("utf-8"))
            return parsed if isinstance(parsed, dict) else {}

        def do_GET(self) -> None:
            if not self._host_allowed():
                self._send_json(HTTPStatus.FORBIDDEN, {"error": "Forbidden Host header."})
                return
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path == "/app":
                self.send_response(HTTPStatus.MOVED_PERMANENTLY)
                self.send_header("Location", "/app/")
                self._add_security_headers()
                self.end_headers()
                return
            if parsed.path.startswith("/app/"):
                if not _DESKTOP_DIST_DIR.is_dir():
                    self._send_json(
                        HTTPStatus.NOT_FOUND,
                        {"error": "desktop-ui/dist not built. Run npm run build in desktop-ui."},
                    )
                    return
                rel_asset = parsed.path.removeprefix("/app/").lstrip("/") or "index.html"
                root_resolved = _DESKTOP_DIST_DIR.resolve()
                candidate = (root_resolved / rel_asset).resolve()
                try:
                    candidate.relative_to(root_resolved)
                except ValueError:
                    self._send_json(HTTPStatus.FORBIDDEN, {"error": "Forbidden path"})
                    return
                if not candidate.is_file():
                    candidate = root_resolved / "index.html"
                import mimetypes

                raw_asset = candidate.read_bytes()
                ctype, _ = mimetypes.guess_type(candidate.name)
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", ctype or "application/octet-stream")
                self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
                self._add_security_headers(set_session_cookie=(candidate.name == "index.html"))
                self.send_header("Content-Length", str(len(raw_asset)))
                self.end_headers()
                self.wfile.write(raw_asset)
                return
            if parsed.path == "/":
                live_html = _WEB_UI_PATH.read_bytes()
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
                self.send_header("Pragma", "no-cache")
                self._add_security_headers(set_session_cookie=True)
                self.send_header("Content-Length", str(len(live_html)))
                self.end_headers()
                self.wfile.write(live_html)
                return
            if parsed.path.startswith("/api/") and not self._is_authenticated():
                self._send_json(
                    HTTPStatus.UNAUTHORIZED,
                    {"error": "Unauthorized: open Control Center UI or pass X-IOIF-Token."},
                )
                return
            if parsed.path == "/api/state":
                self._send_json(HTTPStatus.OK, controller.get_state())
                return
            if parsed.path == "/api/voice/vocab":
                self._send_json(HTTPStatus.OK, controller.get_voice_vocab())
                return
            if parsed.path == "/api/chats":
                q = urllib.parse.parse_qs(parsed.query).get("q", [""])[0]
                self._send_json(HTTPStatus.OK, controller.list_chats(query=q))
                return
            if parsed.path == "/api/chats/get":
                cid = urllib.parse.parse_qs(parsed.query).get("id", [""])[0]
                try:
                    item = controller.get_chat(cid)
                    if item is None:
                        self._send_json(HTTPStatus.NOT_FOUND, {"error": "Chat not found"})
                    else:
                        self._send_json(HTTPStatus.OK, item)
                except ValueError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            if parsed.path == "/api/providers":
                self._send_json(HTTPStatus.OK, {"providers": provider_key_status()})
                return
            if parsed.path == "/api/sandbox/files":
                self._send_json(HTTPStatus.OK, controller.list_files())
                return
            if parsed.path == "/api/sandbox/file":
                rel = urllib.parse.parse_qs(parsed.query).get("path", [""])[0]
                try:
                    self._send_json(
                        HTTPStatus.OK, {"path": rel, "content": controller.read_file(rel)}
                    )
                except SandboxViolationError as exc:
                    self._send_json(HTTPStatus.FORBIDDEN, {"error": str(exc)})
                except FileNotFoundError as exc:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                return
            if parsed.path == "/api/sandbox/raw":
                rel = urllib.parse.parse_qs(parsed.query).get("path", [""])[0]
                try:
                    raw = controller.read_raw_bytes(rel)
                    import mimetypes

                    guessed, _ = mimetypes.guess_type(rel)
                    ctype = guessed or "application/octet-stream"
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", ctype)
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                except SandboxViolationError as exc:
                    self._send_json(HTTPStatus.FORBIDDEN, {"error": str(exc)})
                except FileNotFoundError as exc:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

        def do_POST(self) -> None:
            if not self._host_allowed():
                self._send_json(HTTPStatus.FORBIDDEN, {"error": "Forbidden Host header."})
                return
            if not self._origin_allowed():
                self._send_json(HTTPStatus.FORBIDDEN, {"error": "Forbidden Origin header."})
                return
            if not self._is_authenticated():
                self._send_json(
                    HTTPStatus.UNAUTHORIZED,
                    {"error": "Unauthorized: open Control Center UI or pass X-IOIF-Token."},
                )
                return
            parsed = urllib.parse.urlparse(self.path)
            try:
                body = self._read_json()
                if parsed.path == "/api/test-brain":
                    self._send_json(HTTPStatus.OK, controller.test_brain(body))
                    return
                if parsed.path == "/api/save-key":
                    self._send_json(
                        HTTPStatus.OK,
                        controller.save_key(
                            str(body.get("provider", "")),
                            str(body.get("api_key", "")),
                        ),
                    )
                    return
                if parsed.path == "/api/run":
                    controller.start_run(body)
                    self._send_json(HTTPStatus.ACCEPTED, {"ok": True})
                    return
                if parsed.path == "/api/steer":
                    controller.set_steer("REDIRECT", str(body.get("note", "")).strip())
                    self._send_json(HTTPStatus.OK, {"ok": True})
                    return
                if parsed.path == "/api/voice/intent":
                    self._send_json(
                        HTTPStatus.OK,
                        controller.handle_voice_intent(str(body.get("transcript", ""))),
                    )
                    return
                if parsed.path == "/api/voice/transcribe":
                    self._send_json(
                        HTTPStatus.OK,
                        controller.transcribe_voice(
                            str(body.get("audio_b64", "")),
                            mime_type=str(body.get("mime_type", "audio/webm")),
                            language=(
                                str(body["language"]).strip() if body.get("language") else None
                            ),
                            noise_mode=str(body.get("noise_mode", "balanced")),
                        ),
                    )
                    return
                if parsed.path == "/api/voice/vocab":
                    self._send_json(
                        HTTPStatus.OK,
                        controller.update_voice_vocab(
                            term=str(body["term"]) if body.get("term") else None,
                            wrong=str(body["wrong"]) if body.get("wrong") else None,
                            right=str(body["right"]) if body.get("right") else None,
                        ),
                    )
                    return
                if parsed.path == "/api/voice/speak":
                    mp3 = controller.synthesize_speech(
                        str(body.get("text", "")),
                        rate=str(body.get("rate", DEFAULT_TTS_RATE)),
                        pitch=str(body.get("pitch", DEFAULT_TTS_PITCH)),
                    )
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "audio/mpeg")
                    self.send_header("Content-Length", str(len(mp3)))
                    self.end_headers()
                    self.wfile.write(mp3)
                    return
                if parsed.path == "/api/kill":
                    controller.set_steer("KILL", "Kill-switch pressed in UI.")
                    self._send_json(HTTPStatus.OK, {"ok": True})
                    return
                if parsed.path == "/api/clear":
                    controller.clear_chat()
                    self._send_json(HTTPStatus.OK, {"ok": True})
                    return
                if parsed.path == "/api/chats/load":
                    try:
                        loaded = controller.load_chat(str(body.get("id", "")))
                    except RuntimeError as exc:
                        self._send_json(HTTPStatus.CONFLICT, {"error": str(exc)})
                        return
                    if loaded is None:
                        self._send_json(HTTPStatus.NOT_FOUND, {"error": "Chat not found"})
                    else:
                        self._send_json(HTTPStatus.OK, {"ok": True, "chat": loaded})
                    return
                if parsed.path == "/api/chats/rename":
                    updated = controller.rename_chat(
                        str(body.get("id", "")),
                        str(body.get("title", "")),
                    )
                    if updated is None:
                        self._send_json(HTTPStatus.NOT_FOUND, {"error": "Chat not found"})
                    else:
                        self._send_json(HTTPStatus.OK, {"ok": True, "chat": updated})
                    return
                if parsed.path == "/api/chats/delete":
                    ok = controller.delete_chat(str(body.get("id", "")))
                    self._send_json(
                        HTTPStatus.OK if ok else HTTPStatus.NOT_FOUND,
                        {"ok": ok},
                    )
                    return
                if parsed.path == "/api/capture":
                    self._send_json(HTTPStatus.OK, controller.capture_now())
                    return
                if parsed.path == "/api/clarify":
                    ok = controller.submit_prompt("clarify", str(body.get("answer", "")))
                    self._send_json(HTTPStatus.OK if ok else HTTPStatus.CONFLICT, {"ok": ok})
                    return
                if parsed.path == "/api/approve":
                    ok = controller.submit_prompt("approve", bool(body.get("approved", False)))
                    self._send_json(HTTPStatus.OK if ok else HTTPStatus.CONFLICT, {"ok": ok})
                    return
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})
            except OverflowError as exc:
                self._send_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": str(exc)})
            except Exception as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": f"{type(exc).__name__}: {exc}"})

    server = ThreadingHTTPServer((host, port), _Handler)
    server.auth_token = token  # type: ignore[attr-defined]
    return server


def main() -> None:
    parser = argparse.ArgumentParser(description="Launch IOIF-Desktop Live Agent Control Center.")
    parser.add_argument(
        "--sandbox",
        type=Path,
        default=Path(tempfile.gettempdir()) / "ioif_gui_sandbox",
        help="Dummy sandbox directory.",
    )
    default_traces = Path(
        os.environ.get("IOIF_TRACE_DIR", str(Path(tempfile.gettempdir()) / "ioif_runs"))
    )
    parser.add_argument("--trace-dir", type=Path, default=default_traces)
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()

    controller = GuiController(
        args.sandbox,
        trace_dir=args.trace_dir,
        chat_history_dir=DEFAULT_CHAT_HISTORY_DIR,
    )
    server = make_server(controller, host="127.0.0.1", port=args.port)
    print(f"IOIF-Desktop Live Agent running at http://127.0.0.1:{args.port}")
    print(f"Sandbox: {controller.sandbox.root}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
