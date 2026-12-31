"""Validate Pydantic models against Draft 2020-12 ioif_state.schema.json."""

from __future__ import annotations

from pathlib import Path

from ioif.models import (
    AcceptanceCriterion,
    ActionNode,
    BackendType,
    CheckType,
    ClarificationTurn,
    CriterionVerdict,
    IOIFState,
    MissingSlot,
    NodeStatus,
    OutputSpec,
    RiskTier,
    RunMode,
    RuntimeState,
    SteeringEvent,
    SteeringKind,
    SteeringSource,
    TaskBrief,
    VerificationReport,
    VerificationResultItem,
)


def test_minimal_runtime_state_matches_schema(schema_path: Path) -> None:
    state = RuntimeState(
        run_id="min-1",
        mode=RunMode.STANDARD,
        raw_instruction="List files",
    )
    state.validate_against_schema(schema_path)
    payload = state.to_schema_dict()
    assert payload["schema_version"] == "0.1.0"
    assert "model_id" not in payload
    assert "sandbox_root" not in payload


def test_full_runtime_state_matches_schema(schema_path: Path, tmp_path: Path) -> None:
    state = RuntimeState(
        run_id="full-1",
        mode=RunMode.IOIF,
        state=IOIFState.VERIFIED,
        raw_instruction="Create Q1 summary",
        model_id="gemini-2.5-flash",
        sandbox_root=str(tmp_path),
        task_brief=TaskBrief(
            goal_summary="Create Q1 markdown report",
            inputs=["sales_q1.csv"],
            outputs=[OutputSpec(name="report", format="md", target_path="out/report.md")],
            constraints=["Exclude internal rows"],
            missing_slots=[
                MissingSlot(
                    slot="currency",
                    reason="Multiple currencies present",
                    blocking=False,
                    candidates=["USD", "INR"],
                )
            ],
            acceptance_criteria=[
                AcceptanceCriterion(
                    id="c1",
                    description="Report exists and is non-empty",
                    check_type=CheckType.DETERMINISTIC,
                    mandatory=True,
                    assertion={"exists": True, "min_bytes": 1},
                )
            ],
        ),
        clarifications=[
            ClarificationTurn(
                turn_id=1,
                slot="source",
                question="Which CSV should I read?",
                answer="sales_q1.csv",
                resolved=True,
            )
        ],
        plan_dag=[
            ActionNode(
                id="n1",
                title="Read CSV",
                depends_on=[],
                backend=BackendType.API,
                action="read_csv",
                params={"path": "sales_q1.csv"},
                risk_tier=RiskTier.READ_ONLY,
                requires_approval=False,
                approved=True,
                expected_post_state="Rows loaded",
                rollback_hint=None,
                attempt_count=1,
                max_retries=2,
                status=NodeStatus.DONE,
                latency_ms=12.5,
                error=None,
            )
        ],
        steering_events=[
            SteeringEvent(
                source=SteeringSource.VOICE,
                kind=SteeringKind.REDIRECT,
                payload="Use USD totals",
            )
        ],
        verification=VerificationReport(
            ran=True,
            verify_loop=0,
            overall_pass=True,
            requirement_completion_pct=100.0,
            results=[
                VerificationResultItem(
                    criterion_id="c1",
                    verdict=CriterionVerdict.PASS,
                    evidence="out/report.md exists (512 bytes)",
                )
            ],
        ),
    )
    state.validate_against_schema(schema_path)


def test_irreversible_node_forces_requires_approval() -> None:
    node = ActionNode(
        id="del-1",
        title="Delete file",
        backend=BackendType.API,
        action="delete",
        risk_tier=RiskTier.IRREVERSIBLE,
        requires_approval=False,
    )
    assert node.requires_approval is True
