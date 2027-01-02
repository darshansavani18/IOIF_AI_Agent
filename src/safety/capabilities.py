"""Least-privilege Capability Broker with HMAC-SHA256 signed tokens (Phase 5)."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time
import uuid
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Final


class Capability(StrEnum):
    """Fine-grained runtime permissions enforced before every action execution."""

    FS_READ = "fs:read"
    FS_WRITE = "fs:write"
    FS_DELETE = "fs:delete"
    HOST_ACCESS = "fs:host_access"
    SHELL_EXEC = "os:shell_exec"
    APP_LAUNCH = "os:app_launch"
    APP_CLOSE = "os:app_close"
    MESSAGING_SEND = "comms:send_message"
    BROWSER_NAVIGATE = "web:navigate"
    UIA_CONTROL = "ui:control"
    SCREEN_CAPTURE = "vision:capture"
    HID_INPUT = "vision:hid_input"


class CapabilityProfile(StrEnum):
    """Pre-defined least-privilege token profiles for common run modes."""

    READ_ONLY = "read_only"
    SANDBOX_AGENT = "sandbox_agent"
    FULL_DESKTOP = "full_desktop"


PROFILE_CAPABILITIES: Final[dict[CapabilityProfile, frozenset[Capability]]] = {
    CapabilityProfile.READ_ONLY: frozenset(
        {
            Capability.FS_READ,
            Capability.SCREEN_CAPTURE,
        }
    ),
    CapabilityProfile.SANDBOX_AGENT: frozenset(
        {
            Capability.FS_READ,
            Capability.FS_WRITE,
            Capability.FS_DELETE,
            Capability.SCREEN_CAPTURE,
            Capability.BROWSER_NAVIGATE,
        }
    ),
    CapabilityProfile.FULL_DESKTOP: frozenset(Capability),
}

# Explicit action -> required capabilities mapping. Unknown actions fail closed!
ACTION_CAPABILITIES: Final[dict[str, frozenset[Capability]]] = {
    # API / FS / Universal Files
    "read_text": frozenset({Capability.FS_READ}),
    "read_file": frozenset({Capability.FS_READ}),
    "read_json": frozenset({Capability.FS_READ}),
    "read_csv_summary": frozenset({Capability.FS_READ}),
    "list_dir": frozenset({Capability.FS_READ}),
    "stat_file": frozenset({Capability.FS_READ}),
    "write_text": frozenset({Capability.FS_WRITE}),
    "append_text": frozenset({Capability.FS_WRITE}),
    "write_file": frozenset({Capability.FS_WRITE}),
    "write_json": frozenset({Capability.FS_WRITE}),
    "make_dir": frozenset({Capability.FS_WRITE}),
    "copy_file": frozenset({Capability.FS_READ, Capability.FS_WRITE}),
    "move_file": frozenset({Capability.FS_READ, Capability.FS_WRITE}),
    "convert_file": frozenset({Capability.FS_READ, Capability.FS_WRITE}),
    "extract_archive": frozenset({Capability.FS_READ, Capability.FS_WRITE}),
    "sqlite_query": frozenset({Capability.FS_READ, Capability.FS_WRITE}),
    "delete_file": frozenset({Capability.FS_DELETE}),
    "delete_dir": frozenset({Capability.FS_DELETE}),
    "open_path": frozenset({Capability.APP_LAUNCH}),
    "copy_file_to_clipboard": frozenset({Capability.FS_READ}),
    "run_command": frozenset({Capability.SHELL_EXEC}),
    # Windows Apps & Messaging
    "open_app": frozenset({Capability.APP_LAUNCH}),
    "open_url": frozenset({Capability.BROWSER_NAVIGATE}),
    "search_web": frozenset({Capability.BROWSER_NAVIGATE}),
    "play_youtube_video": frozenset({Capability.BROWSER_NAVIGATE}),
    "download_image": frozenset({Capability.BROWSER_NAVIGATE, Capability.FS_WRITE}),
    "set_wallpaper": frozenset({Capability.FS_READ, Capability.APP_LAUNCH}),
    "list_running_apps": frozenset({Capability.APP_LAUNCH}),
    "focus_window": frozenset({Capability.APP_LAUNCH}),
    "run_vscode_file": frozenset({Capability.APP_LAUNCH}),
    "close_app": frozenset({Capability.APP_CLOSE}),
    "send_whatsapp_message": frozenset({Capability.MESSAGING_SEND, Capability.HID_INPUT}),
    "send_whatsapp_file": frozenset(
        {Capability.FS_READ, Capability.MESSAGING_SEND, Capability.HID_INPUT}
    ),
    "send_gmail_message": frozenset(
        {Capability.BROWSER_NAVIGATE, Capability.MESSAGING_SEND, Capability.HID_INPUT}
    ),
    # CDP / Browser
    "navigate": frozenset({Capability.BROWSER_NAVIGATE}),
    "click_selector": frozenset({Capability.BROWSER_NAVIGATE}),
    "type_selector": frozenset({Capability.BROWSER_NAVIGATE}),
    "get_text": frozenset({Capability.BROWSER_NAVIGATE}),
    "extract_page_text": frozenset({Capability.BROWSER_NAVIGATE}),
    "get_url": frozenset({Capability.BROWSER_NAVIGATE}),
    "screenshot_page": frozenset({Capability.BROWSER_NAVIGATE, Capability.SCREEN_CAPTURE}),
    # UIA
    "list_windows": frozenset({Capability.UIA_CONTROL}),
    "inspect_window": frozenset({Capability.UIA_CONTROL}),
    "click_control": frozenset({Capability.UIA_CONTROL}),
    "type_control": frozenset({Capability.UIA_CONTROL}),
    "get_control_text": frozenset({Capability.UIA_CONTROL}),
    # Vision / HID
    "capture_screen": frozenset({Capability.SCREEN_CAPTURE}),
    "sleep_ms": frozenset({Capability.SCREEN_CAPTURE}),
    "click_xy": frozenset({Capability.HID_INPUT}),
    "double_click_xy": frozenset({Capability.HID_INPUT}),
    "type_text_hid": frozenset({Capability.HID_INPUT}),
    "press_hotkey": frozenset({Capability.HID_INPUT}),
}


@dataclass(frozen=True, slots=True)
class CapabilityToken:
    """Immutable HMAC-SHA256 signed least-privilege capability token."""

    token_id: str
    run_id: str
    granted: frozenset[Capability]
    issued_at: float
    expires_at: float
    max_uses: int | None
    denied_actions: frozenset[str] = field(default_factory=frozenset)
    signature: str = ""

    def payload_bytes(self) -> bytes:
        caps = ",".join(sorted(c.value for c in self.granted))
        denied = ",".join(sorted(self.denied_actions))
        max_u = "" if self.max_uses is None else str(self.max_uses)
        raw = (
            f"{self.token_id}|{self.run_id}|{caps}|{self.issued_at:.6f}|"
            f"{self.expires_at:.6f}|{max_u}|{denied}"
        )
        return raw.encode("utf-8")


@dataclass(frozen=True, slots=True)
class CapabilityDecision:
    allowed: bool
    action: str
    reason: str
    required: frozenset[Capability]
    token_id: str | None = None


@dataclass(frozen=True, slots=True)
class CapabilityAuditEntry:
    timestamp: float
    token_id: str | None
    action: str
    allowed: bool
    reason: str


class CapabilityBroker:
    """Issues, verifies, tracks, and revokes scoped runtime capability tokens."""

    def __init__(self, *, secret: bytes | None = None) -> None:
        self._secret = secret if secret is not None else secrets.token_bytes(32)
        self._lock = threading.Lock()
        self._revoked: set[str] = set()
        self._uses: dict[str, int] = {}
        self._audit: list[CapabilityAuditEntry] = []

    def _sign(self, token: CapabilityToken) -> str:
        return hmac.new(self._secret, token.payload_bytes(), hashlib.sha256).hexdigest()

    def issue_token(
        self,
        *,
        run_id: str,
        capabilities: frozenset[Capability] | set[Capability],
        ttl_s: float = 600.0,
        max_uses: int | None = None,
        denied_actions: frozenset[str] | set[str] = frozenset(),
    ) -> CapabilityToken:
        if ttl_s <= 0:
            raise ValueError("ttl_s must be positive.")
        if max_uses is not None and max_uses <= 0:
            raise ValueError("max_uses must be positive or None.")
        now = time.time()
        unsigned = CapabilityToken(
            token_id=f"cap-{uuid.uuid4().hex[:12]}",
            run_id=run_id,
            granted=frozenset(capabilities),
            issued_at=now,
            expires_at=now + ttl_s,
            max_uses=max_uses,
            denied_actions=frozenset(denied_actions),
        )
        sig = self._sign(unsigned)
        return CapabilityToken(
            token_id=unsigned.token_id,
            run_id=unsigned.run_id,
            granted=unsigned.granted,
            issued_at=unsigned.issued_at,
            expires_at=unsigned.expires_at,
            max_uses=unsigned.max_uses,
            denied_actions=unsigned.denied_actions,
            signature=sig,
        )

    def issue_profile_token(
        self,
        *,
        run_id: str,
        profile: CapabilityProfile,
        ttl_s: float = 600.0,
        max_uses: int | None = None,
    ) -> CapabilityToken:
        return self.issue_token(
            run_id=run_id,
            capabilities=PROFILE_CAPABILITIES[profile],
            ttl_s=ttl_s,
            max_uses=max_uses,
        )

    def revoke(self, token_id: str) -> None:
        with self._lock:
            self._revoked.add(token_id)

    def _record(
        self, token_id: str | None, action: str, allowed: bool, reason: str
    ) -> CapabilityDecision:
        req = ACTION_CAPABILITIES.get(action, frozenset())
        with self._lock:
            self._audit.append(
                CapabilityAuditEntry(
                    timestamp=time.time(),
                    token_id=token_id,
                    action=action,
                    allowed=allowed,
                    reason=reason,
                )
            )
        return CapabilityDecision(
            allowed=allowed,
            action=action,
            reason=reason,
            required=req,
            token_id=token_id,
        )

    def authorize(
        self,
        token: CapabilityToken | None,
        action: str,
        *,
        params: dict[str, Any] | None = None,
    ) -> CapabilityDecision:
        """Verify token integrity, expiry, revocation, uses, and least-privilege scope."""
        del params
        if token is None:
            return self._record(None, action, False, "Missing capability token.")

        expected_sig = self._sign(token)
        if not hmac.compare_digest(expected_sig, token.signature):
            return self._record(token.token_id, action, False, "Invalid HMAC token signature.")

        with self._lock:
            revoked = token.token_id in self._revoked
            used = self._uses.get(token.token_id, 0)

        if revoked:
            return self._record(token.token_id, action, False, "Capability token was revoked.")
        if time.time() > token.expires_at:
            return self._record(token.token_id, action, False, "Capability token has expired.")
        if token.max_uses is not None and used >= token.max_uses:
            return self._record(
                token.token_id, action, False, "Capability token max_uses limit reached."
            )
        if action in token.denied_actions:
            return self._record(
                token.token_id, action, False, f"Action {action!r} explicitly denied by token."
            )

        required = ACTION_CAPABILITIES.get(action)
        if required is None:
            return self._record(
                token.token_id,
                action,
                False,
                f"Unknown action {action!r} denied (fail-closed policy).",
            )

        missing = required - token.granted
        if missing:
            names = ", ".join(sorted(c.value for c in missing))
            return self._record(
                token.token_id,
                action,
                False,
                f"Missing required capability: {names}",
            )

        with self._lock:
            self._uses[token.token_id] = self._uses.get(token.token_id, 0) + 1
        return self._record(token.token_id, action, True, "Authorized.")

    @property
    def audit_log(self) -> tuple[CapabilityAuditEntry, ...]:
        with self._lock:
            return tuple(self._audit)

    def summary(self) -> dict[str, int]:
        with self._lock:
            allowed = sum(1 for e in self._audit if e.allowed)
            denied = len(self._audit) - allowed
            return {
                "total": len(self._audit),
                "allowed": allowed,
                "denied": denied,
                "revoked_tokens": len(self._revoked),
            }
