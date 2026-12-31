"""Overlay HUD, voice barge-in steering, and global kill-switch package."""

from overlay.hotkey import DEFAULT_KILL_CHORD, HotkeySpec, KillSwitchBridge
from overlay.hud_state import HighlightBox, HudSnapshot, build_hud_snapshot
from overlay.voice import (
    AsrTranscriber,
    VadDetector,
    VoiceSteeringController,
    classify_voice_intent,
)
from overlay.web_gui import GuiController, make_server

__all__ = [
    "DEFAULT_KILL_CHORD",
    "AsrTranscriber",
    "GuiController",
    "HighlightBox",
    "HotkeySpec",
    "HudSnapshot",
    "KillSwitchBridge",
    "VadDetector",
    "VoiceSteeringController",
    "build_hud_snapshot",
    "classify_voice_intent",
    "make_server",
]
