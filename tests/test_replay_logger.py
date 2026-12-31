"""Tests for deterministic SHA-256 hash-chained ReplayLogger."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from conftest import make_runtime_state
from ioif.models import (
    AcceptanceCriterion,
    CheckType,
    CriterionVerdict,
    IOIFState,
    RunMode,
    TaskBrief,
    VerificationReport,
    VerificationResultItem,
)
from replay.logger import GENESIS_HASH, ReplayLogger, load_events, verify_chain


async def test_hash_chain_and_concurrent_writes(tmp_path: Path) -> None:
    log_path = tmp_path / "run.jsonl"
    logger = ReplayLogger(log_path, run_id="r-1", mode=RunMode.IOIF)

    await asyncio.gather(*[logger.log_event("tick", {"i": i}) for i in range(25)])
    assert logger.seq == 25

    events = load_events(log_path)
    assert len(events) == 25
    assert events[0].prev_hash == GENESIS_HASH
    assert [e.seq for e in events] == list(range(25))

    result = verify_chain(log_path)
    assert result.valid is True
    assert result.event_count == 25


async def test_tamper_detection(tmp_path: Path) -> None:
    log_path = tmp_path / "tamper.jsonl"
    logger = ReplayLogger(log_path, run_id="r-2", mode=RunMode.IOIF)
    await logger.log_transition(IOIFState.IDLE, IOIFState.INTERPRETING, reason="start")
    await logger.log_event("note", {"msg": "clean"})
    assert verify_chain(log_path).valid is True

    lines = log_path.read_text(encoding="utf-8").splitlines()
    second = json.loads(lines[1])
    second["payload"]["msg"] = "tampered"
    lines[1] = json.dumps(second)
    log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    check = verify_chain(log_path)
    assert check.valid is False
    assert check.error_line == 2
    assert "tampered" in (check.reason or "")


def test_verify_missing_file(tmp_path: Path) -> None:
    check = verify_chain(tmp_path / "does_not_exist.jsonl")
    assert check.valid is False
    assert check.event_count == 0


async def test_log_snapshot_emits_schema_and_metrics(tmp_path: Path, schema_path: Path) -> None:
    log_path = tmp_path / "snap.jsonl"
    logger = ReplayLogger(log_path, run_id="r-3", mode=RunMode.IOIF)
    state = make_runtime_state(
        mode=RunMode.IOIF,
        run_id="r-3",
        task_brief=TaskBrief(
            goal_summary="Check snapshot",
            acceptance_criteria=[
                AcceptanceCriterion(
                    id="c1",
                    description="Mandatory pass",
                    check_type=CheckType.DETERMINISTIC,
                    mandatory=True,
                )
            ],
        ),
    )
    state.verification = VerificationReport(
        ran=True,
        overall_pass=True,
        requirement_completion_pct=100.0,
        results=[
            VerificationResultItem(criterion_id="c1", verdict=CriterionVerdict.PASS, evidence="ok")
        ],
    )
    state.validate_against_schema(schema_path)

    ev = await logger.log_snapshot(state, git_commit="abc1234")
    derived = ev.payload["derived_metrics"]
    assert derived["binary_task_success"] is True
    assert derived["missed_requirements_count"] == 0
    assert derived["git_commit"] == "abc1234"
    assert verify_chain(log_path).valid is True
