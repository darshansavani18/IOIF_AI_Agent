"""Persistent localhost chat history store (atomic JSON files, zero extra deps)."""

from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

DEFAULT_CHAT_HISTORY_DIR: Final[Path] = Path(
    os.environ.get("IOIF_CHAT_HISTORY_DIR", r"D:\IOIF\chat_history")
)
_SAFE_ID_RE: Final = re.compile(r"^[A-Za-z0-9_-]{4,64}$")
_MAX_TITLE_LEN: Final = 60


def new_session_id() -> str:
    """Generate a collision-free, filesystem-safe chat session ID."""
    return f"chat-{int(time.time())}-{uuid.uuid4().hex[:6]}"


def make_chat_title(first_message: str) -> str:
    """Build a short human-readable title from the first user message."""
    clean = " ".join((first_message or "").strip().split())
    if not clean:
        return "Untitled Chat"
    if len(clean) <= _MAX_TITLE_LEN:
        return clean
    return clean[: _MAX_TITLE_LEN - 1].rstrip() + "…"


def utc_now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


class ChatHistoryStore:
    """Thread-safe JSON-per-session persistent chat archive."""

    def __init__(self, directory: Path | None = None) -> None:
        self._dir = Path(directory) if directory is not None else DEFAULT_CHAT_HISTORY_DIR
        self._dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    @property
    def directory(self) -> Path:
        return self._dir

    def _path_for(self, session_id: str) -> Path:
        sid = session_id.strip()
        if not _SAFE_ID_RE.match(sid):
            raise ValueError(f"Invalid chat session ID: {session_id!r}")
        return self._dir / f"{sid}.json"

    def save_session(
        self,
        *,
        session_id: str,
        title: str,
        created_at: str,
        provider: str,
        model_id: str,
        fsm_state: str,
        tokens: int,
        wall_time_ms: float,
        conversation: list[dict[str, str]],
        steps: list[dict[str, Any]],
        action_memory: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Atomically persist a chat session (`tmp -> replace`) so crashes never corrupt data."""
        path = self._path_for(session_id)
        now = utc_now_iso()
        clean_title = (title or "").strip()[:_MAX_TITLE_LEN] or "Untitled Chat"
        msg_count = sum(1 for m in conversation if m.get("role") == "user")
        if msg_count == 0:
            msg_count = sum(1 for s in steps if s.get("status") == "user")
        payload: dict[str, Any] = {
            "id": session_id,
            "title": clean_title,
            "created_at": created_at or now,
            "updated_at": now,
            "provider": provider,
            "model_id": model_id,
            "fsm_state": fsm_state,
            "tokens": int(tokens),
            "wall_time_ms": float(wall_time_ms),
            "message_count": msg_count,
            "conversation": list(conversation),
            "steps": list(steps),
            "action_memory": dict(action_memory) if isinstance(action_memory, dict) else {},
        }
        encoded = json.dumps(payload, indent=2, ensure_ascii=False)
        with self._lock:
            self._dir.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".json.tmp")
            tmp.write_text(encoded + "\n", encoding="utf-8")
            tmp.replace(path)
        return payload

    def load_session(self, session_id: str) -> dict[str, Any] | None:
        path = self._path_for(session_id)
        with self._lock:
            if not path.is_file():
                return None
            try:
                raw = json.loads(path.read_text(encoding="utf-8-sig"))
                return raw if isinstance(raw, dict) else None
            except Exception:
                return None

    def list_sessions(self, *, query: str = "", limit: int = 100) -> list[dict[str, Any]]:
        """Return lightweight chat summaries sorted newest-updated first."""
        needle = query.strip().lower()
        items: list[dict[str, Any]] = []
        with self._lock:
            if not self._dir.is_dir():
                return []
            files = sorted(self._dir.glob("*.json"))
        for fp in files:
            try:
                raw = json.loads(fp.read_text(encoding="utf-8-sig"))
                if not isinstance(raw, dict) or not raw.get("id"):
                    continue
            except Exception:
                continue
            title = str(raw.get("title") or "Untitled Chat")
            if needle:
                conv_blob = " ".join(
                    str(m.get("content") or "") for m in (raw.get("conversation") or [])
                )
                step_blob = " ".join(
                    str((s.get("output") or {}).get("text") or "")
                    + " "
                    + str((s.get("output") or {}).get("final_answer") or "")
                    for s in (raw.get("steps") or [])
                )
                hay = f"{title} {conv_blob} {step_blob}".lower()
                if needle not in hay:
                    continue
            items.append(
                {
                    "id": str(raw["id"]),
                    "title": title,
                    "created_at": str(raw.get("created_at") or ""),
                    "updated_at": str(raw.get("updated_at") or ""),
                    "provider": str(raw.get("provider") or ""),
                    "model_id": str(raw.get("model_id") or ""),
                    "fsm_state": str(raw.get("fsm_state") or "IDLE"),
                    "tokens": int(raw.get("tokens") or 0),
                    "message_count": int(raw.get("message_count") or 0),
                    "step_count": len(raw.get("steps") or []),
                }
            )
        items.sort(key=lambda item: item["updated_at"], reverse=True)
        return items[: max(1, limit)]

    def rename_session(self, session_id: str, new_title: str) -> dict[str, Any] | None:
        clean = " ".join((new_title or "").strip().split())
        if not clean:
            raise ValueError("Chat title cannot be empty.")
        existing = self.load_session(session_id)
        if existing is None:
            return None
        return self.save_session(
            session_id=str(existing["id"]),
            title=clean,
            created_at=str(existing.get("created_at") or utc_now_iso()),
            provider=str(existing.get("provider") or ""),
            model_id=str(existing.get("model_id") or ""),
            fsm_state=str(existing.get("fsm_state") or "IDLE"),
            tokens=int(existing.get("tokens") or 0),
            wall_time_ms=float(existing.get("wall_time_ms") or 0.0),
            conversation=list(existing.get("conversation") or []),
            steps=list(existing.get("steps") or []),
            action_memory=existing.get("action_memory")
            if isinstance(existing.get("action_memory"), dict)
            else None,
        )

    def delete_session(self, session_id: str) -> bool:
        path = self._path_for(session_id)
        with self._lock:
            if not path.is_file():
                return False
            path.unlink()
            return True
