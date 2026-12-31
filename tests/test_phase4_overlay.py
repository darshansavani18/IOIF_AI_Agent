"""Tests for Phase 4: HUD snapshot, voice barge-in steering, kill-switch & lazy PySide6."""

from __future__ import annotations

import pytest

from conftest import make_node, make_runtime_state
from ioif.fsm import IOIFKernel
from ioif.models import IOIFState, NodeStatus, RiskTier, RunMode, SteeringKind, SteeringSource
from overlay.hotkey import HotkeySpec, KillSwitchBridge
from overlay.hud_state import HighlightBox, build_hud_snapshot
from overlay.pyside_hud import create_pyside_overlay_app
from overlay.voice import VoiceSteeringController, classify_voice_intent


def test_hud_snapshot_and_highlight_box() -> None:
    state = make_runtime_state(mode=RunMode.IOIF)
    n1 = make_node("n1")
    n1.status = NodeStatus.DONE
    n2 = make_node("n2", risk_tier=RiskTier.IRREVERSIBLE)
    n2.status = NodeStatus.RUNNING
    state.plan_dag = [n1, n2]
    state.state = IOIFState.EXECUTING

    box = HighlightBox(
        left=10, top=20, right=110, bottom=70, label="Delete", risk_tier="irreversible"
    )
    assert box.width == 100 and box.height == 50

    snap = build_hud_snapshot(state, highlight_box=box, last_transcript="Wait, hold on")
    assert snap.progress_pct == 50.0
    assert snap.active_node_id == "n2"
    assert snap.has_irreversible_pending is True
    assert snap.pending_approval_ids == ("n2",)
    assert snap.to_dict()["highlight_box"]["label"] == "Delete"


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Stop everything!", SteeringKind.KILL_SWITCH),
        ("abort", SteeringKind.KILL_SWITCH),
        ("pause", SteeringKind.PAUSE),
        ("Wait a second please", SteeringKind.PAUSE),
        ("resume", SteeringKind.RESUME),
        ("Use Q2 spreadsheet instead", SteeringKind.REDIRECT),
    ],
)
def test_classify_voice_intent(text: str, expected: SteeringKind) -> None:
    assert classify_voice_intent(text) == expected


async def test_voice_steering_controller_enqueues_and_records_latency() -> None:
    class _Vad:
        def __init__(self, speech: bool) -> None:
            self._speech = speech

        def is_speech(self, pcm_frame: bytes) -> bool:
            return self._speech

    class _Asr:
        async def transcribe(self, audio_bytes: bytes) -> str:
            return "Use Q2 instead"

    kernel = IOIFKernel(make_runtime_state(mode=RunMode.IOIF))
    silent = VoiceSteeringController(vad=_Vad(False), transcriber=_Asr())
    assert await silent.handle_audio_chunk(kernel, b"0000") is None

    active = VoiceSteeringController(vad=_Vad(True), transcriber=_Asr())
    event = await active.handle_audio_chunk(kernel, b"PCM")
    assert event is not None
    assert event.source == SteeringSource.VOICE
    assert event.kind == SteeringKind.REDIRECT
    assert event.payload == "Use Q2 instead"
    assert kernel.runtime_state.metrics.barge_in_latency_ms is not None
    assert kernel.runtime_state.metrics.user_interventions == 1
    assert active.last_transcript == "Use Q2 instead"


async def test_kill_switch_hotkey_spec_and_bridge() -> None:
    spec = HotkeySpec(("ctrl", "shift", "esc"))
    mods, vk = spec.win32_modifiers_and_vk()
    assert mods == (0x0002 | 0x0004)
    assert vk == 0x1B

    with pytest.raises(ValueError, match="non-modifier"):
        HotkeySpec(("ctrl", "shift")).win32_modifiers_and_vk()

    kernel = IOIFKernel(make_runtime_state(mode=RunMode.IOIF))
    await kernel.transition(IOIFState.INTERPRETING)
    await kernel.transition(IOIFState.CONFIRMING_INTENT)
    await kernel.transition(IOIFState.PLANNING)
    await kernel.transition(IOIFState.EXECUTING)

    notified: list[IOIFState] = []

    async def _cb(end_state: IOIFState) -> None:
        notified.append(end_state)

    bridge = KillSwitchBridge(kernel, spec=spec, rollback=True, on_triggered=_cb)
    end_state = await bridge.trigger()
    assert end_state == IOIFState.ROLLED_BACK
    assert notified == [IOIFState.ROLLED_BACK]
    assert bridge.triggered_count == 1


def test_pyside_overlay_lazy_import_message() -> None:
    try:
        import PySide6  # noqa: F401
    except ImportError:
        with pytest.raises(RuntimeError, match="PySide6"):
            create_pyside_overlay_app()


async def test_groq_whisper_transcriber_and_gui_voice_intent(tmp_path: object) -> None:
    from pathlib import Path

    import httpx

    from overlay.voice import GroqWhisperTranscriber
    from overlay.web_gui import GuiController

    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["auth"] = request.headers.get("authorization")
        return httpx.Response(200, json={"text": "send hi to Dharm on whatsapp"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        stt = GroqWhisperTranscriber(
            api_key="gsk_test_key",
            language="en-IN",
            client=client,
        )
        text = await stt.transcribe(b"FAKEAUDIO")
    assert text == "send hi to Dharm on whatsapp"
    assert str(captured["url"]).endswith("/audio/transcriptions")
    assert captured["auth"] == "Bearer gsk_test_key"

    # GuiController voice intent dispatch.
    base = Path(str(tmp_path))
    ctrl = GuiController(
        base / "v_sandbox", trace_dir=base / "v_runs", env_path=base / "missing.env"
    )
    r_kill = ctrl.handle_voice_intent("stop everything")
    assert r_kill["kind"] == "KILL_SWITCH" and ctrl.get_state()["fsm_state"] == "ABORTED"
    r_pause = ctrl.handle_voice_intent("pause")
    assert r_pause["kind"] == "PAUSE"
    r_red = ctrl.handle_voice_intent("save as JSON instead")
    assert r_red["kind"] == "REDIRECT"


def test_tts_text_sanitizer_and_voice_defaults() -> None:
    from overlay.tts import (
        DEFAULT_GUJARATI_VOICE,
        DEFAULT_HINDI_VOICE,
        DEFAULT_TTS_PITCH,
        DEFAULT_TTS_RATE,
        DEFAULT_TTS_VOICE,
        FALLBACK_MULTILINGUAL_VOICE,
        clean_text_for_speech,
        select_auto_voice,
    )

    assert DEFAULT_TTS_VOICE == "en-GB-RyanNeural"
    assert DEFAULT_TTS_RATE == "-4%" and DEFAULT_TTS_PITCH == "-8Hz"
    assert select_auto_voice("Good evening, sir.") == DEFAULT_TTS_VOICE
    assert select_auto_voice("I\u2019ve sent it \u2014 done \u2705") == DEFAULT_TTS_VOICE
    assert select_auto_voice("શુભ સાંજ સર.") == DEFAULT_GUJARATI_VOICE
    assert select_auto_voice("शुभ संध्या सर।") == DEFAULT_HINDI_VOICE
    assert select_auto_voice("こんにちは") == FALLBACK_MULTILINGUAL_VOICE
    cleaned = clean_text_for_speech(
        "Here is **your** result:\n```python\nprint(1)\n```\n"
        "See [docs](https://example.com) and `main.py`."
    )
    assert "code block shown on screen" in cleaned
    assert "https://" not in cleaned and "**" not in cleaned and "```" not in cleaned
    assert "main.py" in cleaned


def test_whisper_noise_and_hallucination_filtering() -> None:
    from overlay.voice import filter_whisper_payload

    # 1) Real command segment kept while noisy/silent segment is dropped!
    mixed = filter_whisper_payload(
        {
            "text": "Thank you. send hi to Dharm on whatsapp",
            "segments": [
                {
                    "text": "Thank you.",
                    "no_speech_prob": 0.82,
                    "avg_logprob": -1.45,
                    "compression_ratio": 1.1,
                },
                {
                    "text": "send hi to Dharm on whatsapp",
                    "no_speech_prob": 0.04,
                    "avg_logprob": -0.18,
                    "compression_ratio": 1.2,
                },
            ],
        },
        noise_mode="balanced",
    )
    assert mixed.text == "send hi to Dharm on whatsapp"
    assert mixed.filtered is True

    # 2) Repetition loop caused by steady fan/traffic hum is dropped completely.
    loop = filter_whisper_payload(
        {
            "text": "hello hello hello hello hello",
            "segments": [
                {
                    "text": "hello hello hello hello hello",
                    "no_speech_prob": 0.25,
                    "avg_logprob": -0.40,
                    "compression_ratio": 2.9,
                }
            ],
        },
        noise_mode="balanced",
    )
    assert loop.text == "" and loop.filtered is True

    # 3) Noisy-room phantom hallucination dropped completely.
    phantom = filter_whisper_payload(
        {
            "text": "Thanks for watching!",
            "segments": [
                {
                    "text": "Thanks for watching!",
                    "no_speech_prob": 0.48,
                    "avg_logprob": -0.85,
                    "compression_ratio": 1.0,
                }
            ],
        },
        noise_mode="noisy",
    )
    assert phantom.text == "" and phantom.filtered is True

    # 4) Short legitimate English, Gujarati, and Hindi commands stay intact.
    for cmd in ("stop", "pause", "સ્ક્રીનશોટ લો", "क्रोम खोलो"):
        kept = filter_whisper_payload(
            {
                "text": cmd,
                "segments": [
                    {
                        "text": cmd,
                        "no_speech_prob": 0.05,
                        "avg_logprob": -0.20,
                        "compression_ratio": 1.0,
                    }
                ],
            },
            noise_mode="noisy",
        )
        assert kept.text == cmd and kept.filtered is False

    # 5) Noisy mode rejects marginal low-confidence audio that quiet mode accepts.
    marginal = {
        "text": "open chrome",
        "segments": [
            {
                "text": "open chrome",
                "no_speech_prob": 0.55,
                "avg_logprob": -0.95,
                "compression_ratio": 1.1,
            }
        ],
    }
    assert filter_whisper_payload(marginal, noise_mode="noisy").text == ""
    assert filter_whisper_payload(marginal, noise_mode="quiet").text == "open chrome"


async def test_whisper_v3_auto_lang_and_persistent_vocab(tmp_path: object) -> None:
    from pathlib import Path

    import httpx

    from overlay.voice import (
        DEFAULT_WHISPER_MODEL,
        GroqWhisperTranscriber,
        apply_voice_corrections,
        build_whisper_prompt,
        load_voice_vocab,
        save_voice_vocab,
    )

    assert DEFAULT_WHISPER_MODEL == "whisper-large-v3"

    vocab_file = Path(str(tmp_path)) / "voice_vocab.json"
    save_voice_vocab(wrong="voodoo.com", right="odoo.com", path=vocab_file)
    save_voice_vocab(term="SSCCS Bhavnagar", path=vocab_file)
    vocab = load_voice_vocab(vocab_file)
    assert "odoo.com" in vocab.terms and "SSCCS Bhavnagar" in vocab.terms
    assert apply_voice_corrections("Search the voodoo.com.", vocab=vocab) == "Search the odoo.com."
    prompt = build_whisper_prompt(vocab=vocab) or ""
    assert "odoo.com" in prompt and "SSCCS Bhavnagar" in prompt

    captured_body = b""

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal captured_body
        captured_body = request.content
        return httpx.Response(200, json={"text": "Search the voodoo.com."})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        stt = GroqWhisperTranscriber(
            api_key="gsk_test",
            language="auto",
            vocab=vocab,
            client=client,
        )
        res = await stt.transcribe_with_meta(b"FAKEAUDIO")
    assert res.text == "Search the odoo.com."
    assert b'name="language"' not in captured_body
    assert b"whisper-large-v3" in captured_body
