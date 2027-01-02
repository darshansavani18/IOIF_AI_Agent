"""Hybrid action backends for IOIF-Desktop."""

from actions.api_fs import SHELL_ACTIONS, SUPPORTED_API_FS_ACTIONS, ApiFsBackend
from actions.apps import (
    APP_ACTIONS,
    MESSAGING_ACTIONS,
    copy_file_to_clipboard,
    download_image,
    find_youtube_video,
    play_youtube_video,
    search_web,
    send_gmail_message,
    send_whatsapp_file,
    set_wallpaper,
)
from actions.base import BACKEND_PRIORITY, ActionBackend, ActionResult
from actions.cdp import SUPPORTED_CDP_ACTIONS, CdpBackend, CdpPageAdapter
from actions.live_cdp import PlaywrightCdpSession
from actions.live_uia import PywinautoUiaAdapter
from actions.live_vision_hid import (
    MssCaptureAdapter,
    PilCaptureAdapter,
    Win32SendInputAdapter,
    normalize_absolute_xy,
    resolve_virtual_key,
)
from actions.uia import SUPPORTED_UIA_ACTIONS, UiaAdapter, UiaBackend, UiControl
from actions.vision_hid import (
    SUPPORTED_VISION_ACTIONS,
    HidInputAdapter,
    ScreenCaptureAdapter,
    VisionHidBackend,
)

__all__ = [
    "APP_ACTIONS",
    "BACKEND_PRIORITY",
    "MESSAGING_ACTIONS",
    "SHELL_ACTIONS",
    "SUPPORTED_API_FS_ACTIONS",
    "SUPPORTED_CDP_ACTIONS",
    "SUPPORTED_UIA_ACTIONS",
    "SUPPORTED_VISION_ACTIONS",
    "ActionBackend",
    "ActionResult",
    "ApiFsBackend",
    "CdpBackend",
    "CdpPageAdapter",
    "HidInputAdapter",
    "MssCaptureAdapter",
    "PilCaptureAdapter",
    "PlaywrightCdpSession",
    "PywinautoUiaAdapter",
    "ScreenCaptureAdapter",
    "UiControl",
    "UiaAdapter",
    "UiaBackend",
    "VisionHidBackend",
    "Win32SendInputAdapter",
    "copy_file_to_clipboard",
    "download_image",
    "find_youtube_video",
    "normalize_absolute_xy",
    "play_youtube_video",
    "resolve_virtual_key",
    "search_web",
    "send_gmail_message",
    "send_whatsapp_file",
    "set_wallpaper",
]
