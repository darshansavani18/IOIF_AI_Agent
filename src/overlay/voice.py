"""Streaming voice barge-in steering (VAD + ASR protocols, zero forced audio deps)."""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Protocol

import httpx

from ioif.fsm import IOIFKernel
from ioif.models import SteeringEvent, SteeringKind, SteeringSource

# Full whisper-large-v3 gives markedly higher accuracy than turbo on Indian-accented
# English, code-switched Gujarati/Hindi, and domain/brand names (e.g. odoo.com).
DEFAULT_WHISPER_MODEL: Final[str] = "whisper-large-v3"
DEFAULT_VOICE_VOCAB_PATH: Final[Path] = Path(
    os.environ.get("IOIF_VOICE_VOCAB_PATH", r"D:\IOIF\voice_vocab.json")
)
GROQ_TRANSCRIBE_URL: Final[str] = "https://api.groq.com/openai/v1/audio/transcriptions"
# Whisper treats `prompt` as prior transcript text (NOT instructions!).
# Keep it concise, natural, and vocabulary-rich — never instruction prose.
DEFAULT_WHISPER_PROMPT: Final[str] = (
    "Odoo, odoo.com, Python, GitHub, ChatGPT, OpenAI, Gmail, Docker, React, Flutter, "
    "WhatsApp, YouTube, Chrome, Google, Notepad, VS Code, screenshot, Dharm, Darshan. "
    "Search odoo.com. Open Chrome. Send hi to Dharm on WhatsApp. "
    "વોટ્સએપ, યુટ્યુબ, સ્ક્રીનશોટ, ધર્મને, મેસેજ, સર્ચ કરો. "
    "व्हाट्सएप, यूट्यूब, स्क्रीनशॉट, सर्च करो।"
)


@dataclass(frozen=True, slots=True)
class VoiceVocab:
    terms: tuple[str, ...] = ()
    replacements: tuple[tuple[str, str], ...] = ()


def load_voice_vocab(path: Path | None = None) -> VoiceVocab:
    """Load persistent user voice vocabulary & exact corrections (`voice_vocab.json`)."""
    target = path if path is not None else DEFAULT_VOICE_VOCAB_PATH
    if not target.is_file():
        return VoiceVocab()
    try:
        raw = json.loads(target.read_text(encoding="utf-8-sig"))
        if not isinstance(raw, dict):
            return VoiceVocab()
        terms = tuple(
            str(t).strip()
            for t in (raw.get("terms") or [])
            if isinstance(t, (str, int, float)) and str(t).strip()
        )
        repl_dict = raw.get("replacements") or {}
        pairs: list[tuple[str, str]] = []
        if isinstance(repl_dict, dict):
            for k, v in repl_dict.items():
                sk, sv = str(k).strip(), str(v).strip()
                if sk and sv:
                    pairs.append((sk, sv))
        # Longest matches first so domain replacements beat shorter substrings.
        pairs.sort(key=lambda kv: len(kv[0]), reverse=True)
        return VoiceVocab(terms=terms, replacements=tuple(pairs))
    except Exception:
        return VoiceVocab()


def save_voice_vocab(
    *,
    term: str | None = None,
    wrong: str | None = None,
    right: str | None = None,
    path: Path | None = None,
) -> dict[str, Any]:
    """Persist a custom vocabulary word and/or exact mishearing replacement."""
    target = path if path is not None else DEFAULT_VOICE_VOCAB_PATH
    existing = load_voice_vocab(target)
    terms = list(existing.terms)
    repls = dict(existing.replacements)
    if term and term.strip() and term.strip() not in terms:
        terms.append(term.strip())
    if wrong and right and wrong.strip() and right.strip():
        repls[wrong.strip()] = right.strip()
        if right.strip() not in terms:
            terms.append(right.strip())
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {"terms": terms, "replacements": repls}
    target.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return payload


def build_whisper_prompt(
    base_prompt: str | None = DEFAULT_WHISPER_PROMPT,
    vocab: VoiceVocab | None = None,
) -> str | None:
    """Build a concise Whisper vocabulary prompt combining defaults + user terms."""
    active_vocab = vocab if vocab is not None else load_voice_vocab()
    parts: list[str] = []
    if base_prompt and base_prompt.strip():
        parts.append(base_prompt.strip())
    if active_vocab.terms:
        extra = ", ".join(
            t for t in active_vocab.terms if t.lower() not in (base_prompt or "").lower()
        )
        if extra:
            parts.append(extra)
    merged = " ".join(parts).strip()
    return merged or None


def apply_voice_corrections(text: str, vocab: VoiceVocab | None = None) -> str:
    """Apply user-configured exact word/domain replacements (case-insensitive boundary match)."""
    if not text.strip():
        return text
    active_vocab = vocab if vocab is not None else load_voice_vocab()
    if not active_vocab.replacements:
        return text
    updated = text
    for wrong, right in active_vocab.replacements:
        pattern = re.compile(rf"(?<![\w.]){re.escape(wrong)}(?![\w])", re.IGNORECASE)
        updated = pattern.sub(right, updated)
    return updated


@dataclass(frozen=True, slots=True)
class NoiseProfile:
    name: str
    max_no_speech_prob: float
    min_avg_logprob: float
    max_compression_ratio: float


NOISE_PROFILES: Final[dict[str, NoiseProfile]] = {
    "quiet": NoiseProfile(
        "quiet", max_no_speech_prob=0.80, min_avg_logprob=-1.30, max_compression_ratio=2.6
    ),
    "balanced": NoiseProfile(
        "balanced", max_no_speech_prob=0.60, min_avg_logprob=-1.00, max_compression_ratio=2.3
    ),
    "noisy": NoiseProfile(
        "noisy", max_no_speech_prob=0.45, min_avg_logprob=-0.80, max_compression_ratio=2.0
    ),
}

# Classic Whisper hallucinations triggered by fan/TV/street noise or silence.
_HALLUCINATION_PHRASES: Final[frozenset[str]] = frozenset(
    {
        "thank you",
        "thank you so much",
        "thank you for watching",
        "thanks for watching",
        "please subscribe",
        "like and subscribe",
        "subtitles by",
        "captions by",
        "amara org",
        "you",
        "bye",
        "bye bye",
        "okay",
        "ok",
        "hmm",
        "uh",
        "um",
        "ah",
        "music",
        "applause",
        "silence",
    }
)
_WORD_RE: Final[re.Pattern[str]] = re.compile(r"[^\w\u0A80-\u0AFF\u0900-\u097F]+", re.UNICODE)


@dataclass(frozen=True, slots=True)
class TranscriptResult:
    text: str
    raw_text: str
    filtered: bool = False
    reason: str = ""
    avg_no_speech_prob: float | None = None
    avg_logprob: float | None = None


def _is_hallucination_or_loop(text: str, *, elevated_noise: bool = False) -> str | None:
    stripped = text.strip()
    if not stripped:
        return "empty"
    norm = _WORD_RE.sub(" ", stripped).strip().lower()
    if not norm:
        return "punctuation_only"
    if len(norm) <= 1:
        return "too_short"
    if norm in _HALLUCINATION_PHRASES and (
        elevated_noise
        or norm in {"you", "hmm", "uh", "um", "ah", "music", "applause", "silence", "amara org"}
    ):
        return f"hallucination:{norm}"
    if elevated_noise and norm in {
        "thank you",
        "thanks for watching",
        "thank you for watching",
        "please subscribe",
        "bye",
    }:
        return f"hallucination:{norm}"
    words = norm.split()
    if len(words) >= 4 and len(set(words)) == 1:
        return "repetition_loop"
    if len(words) >= 6 and len(set(words)) <= 2:
        return "repetition_loop"
    return None


def filter_whisper_payload(
    payload: dict[str, Any], *, noise_mode: str = "balanced"
) -> TranscriptResult:
    """Drop silent/noisy/hallucinated Whisper segments using verbose_json metrics."""
    profile = NOISE_PROFILES.get(noise_mode.strip().lower(), NOISE_PROFILES["balanced"])
    raw_text = str(payload.get("text") or "").strip()
    segments = payload.get("segments")

    if not isinstance(segments, list) or not segments:
        reason = _is_hallucination_or_loop(raw_text, elevated_noise=False)
        if reason:
            return TranscriptResult(text="", raw_text=raw_text, filtered=True, reason=reason)
        return TranscriptResult(text=raw_text, raw_text=raw_text)

    kept_parts: list[str] = []
    no_speech_vals: list[float] = []
    logprob_vals: list[float] = []
    drop_reasons: list[str] = []

    for seg in segments:
        if not isinstance(seg, dict):
            continue
        seg_text = str(seg.get("text") or "").strip()
        nsp = float(seg.get("no_speech_prob", 0.0) or 0.0)
        lp = float(seg.get("avg_logprob", 0.0) or 0.0)
        comp = float(seg.get("compression_ratio", 1.0) or 1.0)
        no_speech_vals.append(nsp)
        logprob_vals.append(lp)

        if nsp > profile.max_no_speech_prob and lp < profile.min_avg_logprob:
            drop_reasons.append(f"noise_segment(nsp={nsp:.2f},lp={lp:.2f})")
            continue
        if nsp > min(0.92, profile.max_no_speech_prob + 0.25):
            drop_reasons.append(f"no_speech(nsp={nsp:.2f})")
            continue
        if comp > profile.max_compression_ratio:
            drop_reasons.append(f"repetition_ratio({comp:.2f})")
            continue
        if lp < profile.min_avg_logprob - 0.35:
            drop_reasons.append(f"low_confidence(lp={lp:.2f})")
            continue
        bad = _is_hallucination_or_loop(seg_text, elevated_noise=(nsp >= 0.30 or lp <= -0.60))
        if bad:
            drop_reasons.append(bad)
            continue
        if seg_text:
            kept_parts.append(seg_text)

    avg_nsp = round(sum(no_speech_vals) / len(no_speech_vals), 3) if no_speech_vals else None
    avg_lp = round(sum(logprob_vals) / len(logprob_vals), 3) if logprob_vals else None
    final_text = " ".join(kept_parts).strip()

    if not final_text:
        reason = drop_reasons[0] if drop_reasons else "noise_filtered"
        return TranscriptResult(
            text="",
            raw_text=raw_text,
            filtered=bool(raw_text or drop_reasons),
            reason=reason,
            avg_no_speech_prob=avg_nsp,
            avg_logprob=avg_lp,
        )

    final_bad = _is_hallucination_or_loop(
        final_text, elevated_noise=(avg_nsp is not None and avg_nsp >= 0.35)
    )
    if final_bad:
        return TranscriptResult(
            text="",
            raw_text=raw_text,
            filtered=True,
            reason=final_bad,
            avg_no_speech_prob=avg_nsp,
            avg_logprob=avg_lp,
        )

    return TranscriptResult(
        text=final_text,
        raw_text=raw_text,
        filtered=bool(drop_reasons),
        reason=";".join(drop_reasons) if drop_reasons else "",
        avg_no_speech_prob=avg_nsp,
        avg_logprob=avg_lp,
    )


_KILL_PATTERNS: Final[tuple[re.Pattern[str], ...]] = (
    re.compile(r"\b(stop everything|emergency stop|kill switch|abort now|abort task)\b", re.I),
    re.compile(r"^(stop|abort|cancel|kill)[!.\s]*$", re.I),
)
_PAUSE_PATTERNS: Final[tuple[re.Pattern[str], ...]] = (
    re.compile(r"^(pause|hold on|freeze)[!.\s]*$", re.I),
    re.compile(r"\b(pause execution|wait a second|hold everything)\b", re.I),
)
_RESUME_PATTERNS: Final[tuple[re.Pattern[str], ...]] = (
    re.compile(r"^(resume|continue|go ahead|proceed)[!.\s]*$", re.I),
)


class VadDetector(Protocol):
    """Voice activity detector interface (e.g. silero-vad)."""

    def is_speech(self, pcm_frame: bytes) -> bool: ...


class AsrTranscriber(Protocol):
    """Streaming/chunk speech-to-text interface (e.g. faster-whisper or cloud ASR)."""

    async def transcribe(self, audio_bytes: bytes) -> str: ...


def classify_voice_intent(transcript: str) -> SteeringKind:
    """Classify a spoken barge-in utterance into a formal SteeringKind."""
    text = transcript.strip()
    if any(p.search(text) for p in _KILL_PATTERNS):
        return SteeringKind.KILL_SWITCH
    if any(p.search(text) for p in _PAUSE_PATTERNS):
        return SteeringKind.PAUSE
    if any(p.search(text) for p in _RESUME_PATTERNS):
        return SteeringKind.RESUME
    return SteeringKind.REDIRECT


class VoiceSteeringController:
    """Connects VAD + ASR audio chunks directly to IOIFKernel's steering queue."""

    def __init__(
        self,
        *,
        vad: VadDetector,
        transcriber: AsrTranscriber,
    ) -> None:
        self._vad = vad
        self._transcriber = transcriber
        self._last_transcript = ""

    @property
    def last_transcript(self) -> str:
        return self._last_transcript

    async def handle_audio_chunk(
        self,
        kernel: IOIFKernel,
        audio_bytes: bytes,
        *,
        speech_detected_at_perf: float | None = None,
    ) -> SteeringEvent | None:
        """Process one captured utterance; returns emitted SteeringEvent or None if silence."""
        if not audio_bytes or not self._vad.is_speech(audio_bytes):
            return None

        t0 = speech_detected_at_perf if speech_detected_at_perf is not None else time.perf_counter()
        transcript = (await self._transcriber.transcribe(audio_bytes)).strip()
        if not transcript:
            return None

        self._last_transcript = transcript
        kind = classify_voice_intent(transcript)
        event = SteeringEvent(
            source=SteeringSource.VOICE,
            kind=kind,
            payload=transcript,
        )
        await kernel.enqueue_steering(event)

        latency_ms = max(0.0, (time.perf_counter() - t0) * 1000.0)
        kernel.runtime_state.metrics.barge_in_latency_ms = round(latency_ms, 2)
        return event


class GroqWhisperTranscriber:
    """High-accuracy cloud STT adapter using Groq `whisper-large-v3` with noise filtering."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        model_id: str = DEFAULT_WHISPER_MODEL,
        language: str | None = None,
        filename: str = "voice.webm",
        mime_type: str = "audio/webm",
        prompt: str | None = DEFAULT_WHISPER_PROMPT,
        vocab: VoiceVocab | None = None,
        client: httpx.AsyncClient | None = None,
        timeout_s: float = 30.0,
    ) -> None:
        resolved = (api_key or os.environ.get("GROQ_API_KEY") or "").strip()
        if not resolved:
            raise ValueError("GROQ_API_KEY required for Groq Whisper voice transcription.")
        self._api_key = resolved
        self._model_id = model_id.strip() or DEFAULT_WHISPER_MODEL
        lang_norm = (language or "").strip().lower()
        # `auto` lets Whisper v3 detect mixed English/Gujarati/Hindi per utterance!
        self._language = None if (not lang_norm or lang_norm == "auto") else lang_norm.split("-")[0]
        self._filename = filename
        self._mime_type = mime_type
        self._vocab = vocab
        self._prompt = build_whisper_prompt(prompt, vocab=vocab)
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=timeout_s)

    async def transcribe_with_meta(
        self, audio_bytes: bytes, *, noise_mode: str = "balanced"
    ) -> TranscriptResult:
        if not audio_bytes:
            return TranscriptResult(text="", raw_text="")
        data: dict[str, str] = {
            "model": self._model_id,
            "response_format": "verbose_json",
            "temperature": "0",
        }
        if self._language:
            data["language"] = self._language
        if self._prompt:
            data["prompt"] = self._prompt
        files = {"file": (self._filename, audio_bytes, self._mime_type)}
        try:
            resp = await self._client.post(
                GROQ_TRANSCRIBE_URL,
                headers={"Authorization": f"Bearer {self._api_key}"},
                data=data,
                files=files,
            )
            if resp.is_error:
                detail = resp.text[:240].replace("\n", " ")
                raise RuntimeError(f"Groq Whisper HTTP {resp.status_code}: {detail}")
            payload = resp.json()
            res = filter_whisper_payload(
                payload if isinstance(payload, dict) else {}, noise_mode=noise_mode
            )
            corrected = apply_voice_corrections(res.text, vocab=self._vocab)
            if corrected != res.text:
                return TranscriptResult(
                    text=corrected,
                    raw_text=res.raw_text,
                    filtered=True,
                    reason=(res.reason + ";vocab_corrected").strip(";"),
                    avg_no_speech_prob=res.avg_no_speech_prob,
                    avg_logprob=res.avg_logprob,
                )
            return res
        finally:
            if self._owns_client:
                await self._client.aclose()

    async def transcribe(self, audio_bytes: bytes) -> str:
        result = await self.transcribe_with_meta(audio_bytes)
        return result.text
