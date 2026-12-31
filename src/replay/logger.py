"""Deterministic, tamper-evident async JSONL replay logger for IOIF traces."""

from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Final

from pydantic import BaseModel, ConfigDict, Field

from ioif.models import (
    IOIFState,
    RunMode,
    RuntimeState,
    SteeringEvent,
    utc_now,
)

GENESIS_HASH: Final[str] = "0" * 64


def _canonical_json(data: dict[str, Any]) -> str:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _compute_hash(record_without_hash: dict[str, Any]) -> str:
    return hashlib.sha256(_canonical_json(record_without_hash).encode("utf-8")).hexdigest()


class TraceEvent(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    seq: int = Field(ge=0)
    timestamp: datetime = Field(default_factory=utc_now)
    run_id: str = Field(min_length=1)
    mode: RunMode
    event_type: str = Field(min_length=1)
    payload: dict[str, Any] = Field(default_factory=dict)
    prev_hash: str = Field(min_length=64, max_length=64)
    event_hash: str = Field(min_length=64, max_length=64)


@dataclass(frozen=True, slots=True)
class ChainVerificationResult:
    valid: bool
    event_count: int
    error_line: int | None = None
    reason: str | None = None


class ReplayLogger:
    """Append-only SHA-256 hash-chained JSONL trace logger (async-safe via asyncio.Lock)."""

    def __init__(
        self,
        log_path: Path | str,
        *,
        run_id: str,
        mode: RunMode,
        fsync: bool = False,
    ) -> None:
        self._path = Path(log_path)
        self._run_id = run_id
        self._mode = mode
        self._fsync = fsync
        self._seq = 0
        self._prev_hash = GENESIS_HASH
        self._lock = asyncio.Lock()
        self._path.parent.mkdir(parents=True, exist_ok=True)

    @property
    def path(self) -> Path:
        return self._path

    @property
    def seq(self) -> int:
        return self._seq

    @property
    def last_hash(self) -> str:
        return self._prev_hash

    async def log_event(
        self,
        event_type: str,
        payload: dict[str, Any] | None = None,
        *,
        timestamp: datetime | None = None,
    ) -> TraceEvent:
        async with self._lock:
            ts = timestamp or utc_now()
            placeholder = TraceEvent(
                seq=self._seq,
                timestamp=ts,
                run_id=self._run_id,
                mode=self._mode,
                event_type=event_type,
                payload=payload or {},
                prev_hash=self._prev_hash,
                event_hash=GENESIS_HASH,
            )
            serialized = placeholder.model_dump(mode="json")
            serialized.pop("event_hash")
            event_hash = _compute_hash(serialized)
            event = placeholder.model_copy(update={"event_hash": event_hash})
            line = _canonical_json(event.model_dump(mode="json")) + "\n"

            await asyncio.to_thread(self._append_line, line)
            self._seq += 1
            self._prev_hash = event_hash
            return event

    async def log_transition(
        self,
        from_state: IOIFState,
        to_state: IOIFState,
        *,
        reason: str = "",
        extra: dict[str, Any] | None = None,
    ) -> TraceEvent:
        payload: dict[str, Any] = {
            "from_state": from_state.value,
            "to_state": to_state.value,
            "reason": reason,
        }
        if extra:
            payload.update(extra)
        return await self.log_event("state_transition", payload)

    async def log_steering(self, event: SteeringEvent) -> TraceEvent:
        return await self.log_event(
            "steering_event", event.model_dump(mode="json", exclude_none=True)
        )

    async def log_snapshot(
        self, state: RuntimeState, *, git_commit: str | None = None
    ) -> TraceEvent:
        """Persist a full schema-compliant snapshot plus §7 derived metrics."""
        mandatory = [c for c in state.task_brief.acceptance_criteria if c.mandatory]
        passed_mandatory = {
            r.criterion_id for r in state.verification.results if r.verdict.value == "pass"
        }
        missed = sum(1 for c in mandatory if c.id not in passed_mandatory)
        binary_success = bool(
            state.verification.ran and state.verification.overall_pass and missed == 0
        )
        payload: dict[str, Any] = {
            "snapshot": state.to_schema_dict(),
            "derived_metrics": {
                "requirement_completion_pct": state.verification.requirement_completion_pct,
                "binary_task_success": binary_success,
                "missed_requirements_count": missed,
                "execution_errors_count": state.metrics.execution_errors,
                "recovery_count": state.metrics.recovery_count,
                "clarification_turns": state.metrics.clarification_turns,
                "user_interventions": state.metrics.user_interventions,
                "barge_in_latency_ms": state.metrics.barge_in_latency_ms,
                "total_wall_time_ms": state.metrics.total_wall_time_ms,
                "per_backend_time_ms": state.metrics.per_backend_time_ms.model_dump(mode="json"),
                "prompt_tokens": state.metrics.prompt_tokens,
                "completion_tokens": state.metrics.completion_tokens,
                "estimated_cost_usd": state.metrics.estimated_cost_usd,
                "mode": state.mode.value,
                "model_id": state.model_id,
                "run_id": state.run_id,
                "git_commit": git_commit,
            },
        }
        return await self.log_event("snapshot", payload)

    def _append_line(self, line: str) -> None:
        with self._path.open("a", encoding="utf-8", newline="\n") as fh:
            fh.write(line)
            fh.flush()
            if self._fsync:
                import os

                os.fsync(fh.fileno())


def load_events(log_path: Path | str) -> list[TraceEvent]:
    """Load and validate all trace events from a JSONL file."""
    path = Path(log_path)
    events: list[TraceEvent] = []
    with path.open("r", encoding="utf-8") as fh:
        for line_no, raw_line in enumerate(fh, start=1):
            stripped = raw_line.strip()
            if not stripped:
                continue
            data = json.loads(stripped)
            try:
                events.append(TraceEvent.model_validate(data))
            except Exception as exc:
                raise ValueError(f"Invalid trace event on line {line_no}: {exc}") from exc
    return events


def verify_chain(log_path: Path | str) -> ChainVerificationResult:
    """Verify sequence continuity and SHA-256 hash-chain integrity across a JSONL trace."""
    path = Path(log_path)
    if not path.exists():
        return ChainVerificationResult(valid=False, event_count=0, reason="Trace file not found.")

    expected_prev = GENESIS_HASH
    expected_seq = 0

    with path.open("r", encoding="utf-8") as fh:
        for line_no, raw_line in enumerate(fh, start=1):
            stripped = raw_line.strip()
            if not stripped:
                continue
            try:
                record = json.loads(stripped)
                event = TraceEvent.model_validate(record)
            except Exception as exc:
                return ChainVerificationResult(
                    valid=False,
                    event_count=expected_seq,
                    error_line=line_no,
                    reason=f"Malformed JSON or schema error: {exc}",
                )

            if event.seq != expected_seq:
                return ChainVerificationResult(
                    valid=False,
                    event_count=expected_seq,
                    error_line=line_no,
                    reason=f"Sequence mismatch: expected {expected_seq}, got {event.seq}",
                )
            if event.prev_hash != expected_prev:
                return ChainVerificationResult(
                    valid=False,
                    event_count=expected_seq,
                    error_line=line_no,
                    reason="Broken prev_hash link.",
                )

            body = {k: v for k, v in record.items() if k != "event_hash"}
            actual_hash = _compute_hash(body)
            if event.event_hash != actual_hash:
                return ChainVerificationResult(
                    valid=False,
                    event_count=expected_seq,
                    error_line=line_no,
                    reason="event_hash mismatch (record tampered).",
                )

            expected_prev = event.event_hash
            expected_seq += 1

    return ChainVerificationResult(valid=True, event_count=expected_seq)
