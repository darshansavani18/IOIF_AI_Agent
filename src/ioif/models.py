"""Strict Pydantic v2 models mirroring schemas/ioif_state.schema.json (0.1.0)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from jsonschema import Draft202012Validator, FormatChecker
from pydantic import BaseModel, ConfigDict, Field, model_validator

from ioif.errors import SchemaValidationError

SCHEMA_VERSION: Literal["0.1.0"] = "0.1.0"
DEFAULT_SCHEMA_PATH = Path(__file__).resolve().parents[2] / "schemas" / "ioif_state.schema.json"


def utc_now() -> datetime:
    return datetime.now(UTC)


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True, use_enum_values=False)


class RunMode(StrEnum):
    STANDARD = "standard"
    IOIF = "ioif"


class IOIFState(StrEnum):
    IDLE = "IDLE"
    INTERPRETING = "INTERPRETING"
    CLARIFYING = "CLARIFYING"
    CONFIRMING_INTENT = "CONFIRMING_INTENT"
    PLANNING = "PLANNING"
    PLAN_PENDING = "PLAN_PENDING"
    EXECUTING = "EXECUTING"
    PAUSED = "PAUSED"
    STEERING = "STEERING"
    VERIFYING = "VERIFYING"
    VERIFIED = "VERIFIED"
    ROLLED_BACK = "ROLLED_BACK"
    ABORTED = "ABORTED"
    FAILED = "FAILED"


class RiskTier(StrEnum):
    READ_ONLY = "read_only"
    REVERSIBLE = "reversible"
    IRREVERSIBLE = "irreversible"


class BackendType(StrEnum):
    API = "api"
    CDP = "cdp"
    UIA = "uia"
    VISION = "vision"


class CheckType(StrEnum):
    DETERMINISTIC = "deterministic"
    SEMANTIC = "semantic"


class NodeStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    SKIPPED = "skipped"
    INVALIDATED = "invalidated"


class SteeringSource(StrEnum):
    UI = "ui"
    VOICE = "voice"
    HOTKEY = "hotkey"
    SYSTEM = "system"


class SteeringKind(StrEnum):
    PAUSE = "PAUSE"
    RESUME = "RESUME"
    REDIRECT = "REDIRECT"
    APPROVE = "APPROVE"
    REJECT = "REJECT"
    KILL_SWITCH = "KILL_SWITCH"


class CriterionVerdict(StrEnum):
    PASS = "pass"
    FAIL = "fail"
    UNCERTAIN = "uncertain"


class OutputSpec(_StrictModel):
    name: str
    format: str
    target_path: str


class MissingSlot(_StrictModel):
    slot: str
    reason: str
    blocking: bool
    candidates: list[str] | None = None


class AcceptanceCriterion(_StrictModel):
    id: str
    description: str
    check_type: CheckType
    mandatory: bool
    assertion: dict[str, Any] | None = None


class TaskBrief(_StrictModel):
    goal_summary: str
    inputs: list[str] = Field(default_factory=list)
    outputs: list[OutputSpec] = Field(default_factory=list)
    constraints: list[str] = Field(default_factory=list)
    missing_slots: list[MissingSlot] = Field(default_factory=list)
    acceptance_criteria: list[AcceptanceCriterion] = Field(default_factory=list)

    @property
    def blocking_slots(self) -> list[MissingSlot]:
        return [s for s in self.missing_slots if s.blocking]


class ClarificationTurn(_StrictModel):
    turn_id: int = Field(ge=1)
    slot: str
    question: str
    answer: str | None = None
    resolved: bool = False


class ActionNode(_StrictModel):
    id: str
    title: str
    depends_on: list[str] = Field(default_factory=list)
    backend: BackendType
    action: str
    params: dict[str, Any] = Field(default_factory=dict)
    risk_tier: RiskTier
    requires_approval: bool
    approved: bool = False
    expected_post_state: str | None = None
    rollback_hint: str | None = None
    attempt_count: int = Field(default=0, ge=0)
    max_retries: int = Field(default=2, ge=0)
    status: NodeStatus = NodeStatus.PENDING
    latency_ms: float | None = Field(default=None, ge=0.0)
    error: str | None = None

    @model_validator(mode="after")
    def _enforce_irreversible_approval_flag(self) -> ActionNode:
        # Invariant I2: irreversible nodes can never waive approval.
        if self.risk_tier == RiskTier.IRREVERSIBLE and not self.requires_approval:
            object.__setattr__(self, "requires_approval", True)
        return self


class SteeringEvent(_StrictModel):
    timestamp: datetime = Field(default_factory=utc_now)
    source: SteeringSource | None = None
    kind: SteeringKind
    payload: str | None = None


class VerificationResultItem(_StrictModel):
    criterion_id: str
    verdict: CriterionVerdict
    evidence: str


class VerificationReport(_StrictModel):
    ran: bool = False
    verify_loop: int = Field(default=0, ge=0)
    overall_pass: bool = False
    requirement_completion_pct: float = Field(default=0.0, ge=0.0, le=100.0)
    results: list[VerificationResultItem] = Field(default_factory=list)


class PerBackendTimeMs(_StrictModel):
    api: float = Field(default=0.0, ge=0.0)
    cdp: float = Field(default=0.0, ge=0.0)
    uia: float = Field(default=0.0, ge=0.0)
    vision: float = Field(default=0.0, ge=0.0)


class RunMetrics(_StrictModel):
    total_wall_time_ms: float = Field(default=0.0, ge=0.0)
    barge_in_latency_ms: float | None = Field(default=None, ge=0.0)
    clarification_turns: int = Field(default=0, ge=0)
    user_interventions: int = Field(default=0, ge=0)
    execution_errors: int = Field(default=0, ge=0)
    recovery_count: int = Field(default=0, ge=0)
    prompt_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)
    estimated_cost_usd: float = Field(default=0.0, ge=0.0)
    per_backend_time_ms: PerBackendTimeMs = Field(default_factory=PerBackendTimeMs)


class RuntimeState(_StrictModel):
    schema_version: Literal["0.1.0"] = SCHEMA_VERSION
    run_id: str = Field(min_length=1)
    mode: RunMode
    state: IOIFState = IOIFState.IDLE
    created_at: datetime = Field(default_factory=utc_now)
    raw_instruction: str = Field(min_length=1)
    model_id: str | None = None
    sandbox_root: str | None = None
    task_brief: TaskBrief = Field(default_factory=lambda: TaskBrief(goal_summary=""))
    clarifications: list[ClarificationTurn] = Field(default_factory=list)
    plan_dag: list[ActionNode] = Field(default_factory=list)
    steering_events: list[SteeringEvent] = Field(default_factory=list)
    verification: VerificationReport = Field(default_factory=VerificationReport)
    metrics: RunMetrics = Field(default_factory=RunMetrics)

    def to_schema_dict(self) -> dict[str, Any]:
        """Serialize matching schemas/ioif_state.schema.json (omitting non-nullable Nones)."""
        raw = self.model_dump(mode="json")
        return _strip_non_nullable_nones(raw)

    def validate_against_schema(self, schema_path: Path = DEFAULT_SCHEMA_PATH) -> None:
        """Validate this state snapshot against Draft 2020-12 ioif_state.schema.json."""
        validator = _load_validator(schema_path)
        payload = self.to_schema_dict()
        errors = sorted(validator.iter_errors(payload), key=lambda err: list(err.path))
        if errors:
            first = errors[0]
            path = ".".join(str(p) for p in first.path) or "<root>"
            raise SchemaValidationError(f"Schema validation failed at {path}: {first.message}")


def _strip_non_nullable_nones(obj: Any) -> Any:
    nullable_keys = {"answer", "rollback_hint", "latency_ms", "error", "barge_in_latency_ms"}
    if isinstance(obj, dict):
        cleaned: dict[str, Any] = {}
        for k, v in obj.items():
            if v is None and k not in nullable_keys:
                continue
            cleaned[k] = _strip_non_nullable_nones(v)
        return cleaned
    if isinstance(obj, list):
        return [_strip_non_nullable_nones(item) for item in obj]
    return obj


@lru_cache(maxsize=4)
def _load_validator(schema_path: Path) -> Draft202012Validator:
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema, format_checker=FormatChecker())
