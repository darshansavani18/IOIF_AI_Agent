"""Automatic single-voice neural TTS engine (JARVIS British butler default).

Zero voice picking needed by the user:
- If `ELEVENLABS_API_KEY` and `ELEVENLABS_VOICE_ID` are set in `.env`, uses ElevenLabs
  `eleven_multilingual_v2` so the user's ONE exact cloned voice speaks every language
  automatically (English, Gujarati, Hindi, and 29+ languages).
- Otherwise uses free, lightweight `edge-tts` with calm, deep tuning (`rate="-4%"`,
  `pitch="-8Hz"`), defaulting to `en-GB-RyanNeural` (JARVIS-style British male) and
  automatically switching internally on Gujarati (`gu-IN-NiranjanNeural`), Hindi/Devanagari
  (`hi-IN-MadhurNeural`), or `en-US-BrianMultilingualNeural` fallback for other scripts.
"""

from __future__ import annotations

import os
import re
from typing import Final

import httpx

DEFAULT_TTS_VOICE: Final[str] = "en-GB-RyanNeural"
FALLBACK_MULTILINGUAL_VOICE: Final[str] = "en-US-BrianMultilingualNeural"
DEFAULT_GUJARATI_VOICE: Final[str] = "gu-IN-NiranjanNeural"
DEFAULT_HINDI_VOICE: Final[str] = "hi-IN-MadhurNeural"
DEFAULT_TTS_RATE: Final[str] = "-4%"
DEFAULT_TTS_PITCH: Final[str] = "-8Hz"

ELEVENLABS_TTS_BASE: Final[str] = "https://api.elevenlabs.io/v1/text-to-speech"
DEFAULT_ELEVENLABS_MODEL: Final[str] = "eleven_multilingual_v2"

_GUJARATI_RE: Final = re.compile(r"[\u0A80-\u0AFF]")
_DEVANAGARI_RE: Final = re.compile(r"[\u0900-\u097F]")
_SYMBOL_STRIP_RE: Final = re.compile(r"[\u2000-\u206F\u2190-\u2BFF\U00010000-\U0010FFFF]")
_PUNCT_MAP: Final = str.maketrans(
    {
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2013": "-",
        "\u2014": "-",
        "\u2026": "...",
        "\u2022": " ",
    }
)

_CODE_FENCE_RE: Final = re.compile(r"```[\s\S]*?```")
_INLINE_CODE_RE: Final = re.compile(r"`([^`]+)`")
_MD_LINK_RE: Final = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_URL_RE: Final = re.compile(r"https?://\S+")
_MARKDOWN_SYMS_RE: Final = re.compile(r"[*_#>~]+")
_MULTI_SPACE_RE: Final = re.compile(r"\s+")


def clean_text_for_speech(text: str, *, max_chars: int = 900) -> str:
    """Strip Markdown/code/URLs so spoken replies sound smooth and natural."""
    s = str(text or "").strip()
    if not s:
        return ""
    s = _CODE_FENCE_RE.sub(" (code block shown on screen) ", s)
    s = _MD_LINK_RE.sub(r"\1", s)
    s = _URL_RE.sub("link", s)
    s = _INLINE_CODE_RE.sub(r"\1", s)
    s = _MARKDOWN_SYMS_RE.sub(" ", s)
    s = s.translate(_PUNCT_MAP)
    s = _SYMBOL_STRIP_RE.sub(" ", s)
    s = _MULTI_SPACE_RE.sub(" ", s).strip()
    if len(s) > max_chars:
        cut = s[:max_chars].rsplit(" ", 1)[0]
        s = cut.rstrip(".,;:") + "."
    return s


def select_auto_voice(text: str) -> str:
    """Keep the exact single British JARVIS voice unless real non-Latin script appears."""
    if _GUJARATI_RE.search(text):
        return DEFAULT_GUJARATI_VOICE
    if _DEVANAGARI_RE.search(text):
        return DEFAULT_HINDI_VOICE
    if any(ch.isalpha() and ord(ch) > 0x024F for ch in text):
        return FALLBACK_MULTILINGUAL_VOICE
    return DEFAULT_TTS_VOICE


def is_edge_tts_available() -> bool:
    import importlib.util

    return importlib.util.find_spec("edge_tts") is not None


def has_elevenlabs_clone_config() -> bool:
    return bool(
        os.environ.get("ELEVENLABS_API_KEY", "").strip()
        and os.environ.get("ELEVENLABS_VOICE_ID", "").strip()
    )


class AutoMultilingualTts:
    """Single automatic voice interface speaking any language without user selection."""

    def __init__(
        self,
        *,
        rate: str = DEFAULT_TTS_RATE,
        pitch: str = DEFAULT_TTS_PITCH,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._rate = rate.strip() or DEFAULT_TTS_RATE
        self._pitch = pitch.strip() or DEFAULT_TTS_PITCH
        self._client = client

    async def synthesize_mp3(self, text: str) -> bytes:
        spoken = clean_text_for_speech(text)
        if not spoken:
            return b""
        if has_elevenlabs_clone_config():
            return await self._synthesize_elevenlabs(spoken)
        return await self._synthesize_edge_auto(spoken)

    async def _synthesize_elevenlabs(self, spoken: str) -> bytes:
        api_key = os.environ["ELEVENLABS_API_KEY"].strip()
        voice_id = os.environ["ELEVENLABS_VOICE_ID"].strip()
        model_id = os.environ.get("ELEVENLABS_MODEL_ID", DEFAULT_ELEVENLABS_MODEL).strip()
        url = f"{ELEVENLABS_TTS_BASE}/{voice_id}"
        owns = self._client is None
        client = self._client or httpx.AsyncClient(timeout=45.0)
        try:
            resp = await client.post(
                url,
                headers={"xi-api-key": api_key, "Accept": "audio/mpeg"},
                json={
                    "text": spoken,
                    "model_id": model_id or DEFAULT_ELEVENLABS_MODEL,
                    "voice_settings": {"stability": 0.55, "similarity_boost": 0.8},
                },
            )
            if resp.is_error:
                detail = resp.text[:240].replace("\n", " ")
                raise RuntimeError(f"ElevenLabs TTS HTTP {resp.status_code}: {detail}")
            return resp.content
        finally:
            if owns:
                await client.aclose()

    async def _synthesize_edge_auto(self, spoken: str) -> bytes:
        try:
            import edge_tts  # type: ignore[import-not-found]
        except ImportError as exc:
            raise RuntimeError(
                "edge-tts is not installed. Run: pip install edge-tts (or pip install -e '.[tts]')"
            ) from exc

        primary = select_auto_voice(spoken)
        candidates = [primary]
        if primary != FALLBACK_MULTILINGUAL_VOICE:
            candidates.append(FALLBACK_MULTILINGUAL_VOICE)

        last_err: Exception | None = None
        for voice in candidates:
            try:
                comm = edge_tts.Communicate(
                    spoken,
                    voice=voice,
                    rate=self._rate,
                    pitch=self._pitch,
                )
                chunks: list[bytes] = []
                async for item in comm.stream():
                    if item.get("type") == "audio":
                        data = item.get("data")
                        if isinstance(data, (bytes, bytearray)):
                            chunks.append(bytes(data))
                audio = b"".join(chunks)
                if audio:
                    return audio
            except Exception as exc:
                last_err = exc
                continue
        if last_err is not None:
            raise last_err
        return b""


# Backwards-compatible alias.
EdgeTtsSynthesizer = AutoMultilingualTts
