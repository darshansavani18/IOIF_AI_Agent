"""Tests for the 14-state IOIF FSM kernel, invariants I1-I5, DAG logic, and steering."""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import make_node, make_runtime_state
from ioif.errors import (
    DAGValidationError,
    InvalidTransitionError,
    InvariantViolationError,
    RetryExhaustedError,
    SandboxViolationError,
)
from ioif.fsm import (
    IOIF_TRANSITIONS,
    STANDARD_TRANSITIONS,
    IOIFKernel,
    validate_dag,
)
from ioif.models import (
    AcceptanceCriterion,
    CheckType,
    CriterionVerdict,
    IOIFState,
    MissingSlot,
    NodeStatus,
    OutputSpec,
    RiskTier,
    RunMode,
    SteeringEvent,
    SteeringKind,
    SteeringSource,
    TaskBrief,
    VerificationReport,
    VerificationResultItem,
)
from replay.logger import ReplayLogger, load_events, verify_chain
from safety.sandbox import SandboxGuard


async def _enter_executing(kernel: IOIFKernel) -> None:
    if kernel.mode == RunMode.IOIF:
        await kernel.transition(IOIFState.INTERPRETING)
        await kernel.transition(IOIFState.CONFIRMING_INTENT)
        await kernel.transition(IOIFState.PLANNING)
        await kernel.transition(IOIFState.EXECUTING)
    else:
        await kernel.transition(IOIFState.INTERPRETING)
        await kernel.transition(IOIFState.PLANNING)
        await kernel.transition(IOIFState.EXECUTING)


@pytest.mark.parametrize(
    "mode,table", [(RunMode.IOIF, IOIF_TRANSITIONS), (RunMode.STANDARD, STANDARD_TRANSITIONS)]
)
async def test_transition_table_enforced(
    mode: RunMode, table: dict[IOIFState, frozenset[IOIFState]]
) -> None:
    for src in IOIFState:
        for dst in IOIFState:
            # Skip guarded edges tested separately.
            if src == IOIFState.VERIFYING and dst == IOIFState.VERIFIED:
                continue
            state = make_runtime_state(mode=mode)
            state.state = src
            kernel = IOIFKernel(state)
            expected = dst in table[src]
            assert kernel.can_transition(dst) is expected
            if not expected:
                with pytest.raises((InvalidTransitionError, InvariantViolationError)):
                    await kernel.transition(dst)


async def test_ioif_happy_path_end_to_end(sandbox_dir: Path, tmp_path: Path) -> None:
    brief = TaskBrief(
        goal_summary="Create report",
        outputs=[OutputSpec(name="report", format="md", target_path="report.md")],
        acceptance_criteria=[
            AcceptanceCriterion(
                id="c1",
                description="report exists",
                check_type=CheckType.DETERMINISTIC,
                mandatory=True,
            )
        ],
    )
    logger = ReplayLogger(tmp_path / "trace.jsonl", run_id="r-ioif", mode=RunMode.IOIF)
    state = make_runtime_state(
        mode=RunMode.IOIF, run_id="r-ioif", sandbox_root=sandbox_dir, task_brief=brief
    )
    kernel = IOIFKernel(state, sandbox=SandboxGuard(sandbox_dir), trace_sink=logger)

    await kernel.transition(IOIFState.INTERPRETING)
    await kernel.transition(IOIFState.CLARIFYING)
    await kernel.transition(IOIFState.INTERPRETING)
    await kernel.transition(IOIFState.CONFIRMING_INTENT)
    await kernel.transition(IOIFState.PLANNING)

    await kernel.set_plan(
        [
            make_node("n1", risk_tier=RiskTier.READ_ONLY, params={"path": "input.csv"}),
            make_node(
                "n2",
                depends_on=["n1"],
                risk_tier=RiskTier.REVERSIBLE,
                requires_approval=True,
                params={"target_path": "report.md"},
            ),
        ]
    )
    assert kernel.needs_plan_approval() is True
    await kernel.transition(IOIFState.PLAN_PENDING)
    await kernel.approve_all_reversible()
    await kernel.transition(IOIFState.EXECUTING)

    assert [n.id for n in kernel.ready_nodes()] == ["n1"]
    await kernel.authorize_node_execution("n1")
    await kernel.record_node_outcome("n1", status=NodeStatus.DONE, latency_ms=10.0)

    assert [n.id for n in kernel.ready_nodes()] == ["n2"]
    await kernel.authorize_node_execution("n2")
    await kernel.record_node_outcome("n2", status=NodeStatus.DONE, latency_ms=20.0)

    await kernel.transition(IOIFState.VERIFYING)
    await kernel.set_verification_report(
        VerificationReport(
            ran=True,
            overall_pass=True,
            requirement_completion_pct=100.0,
            results=[
                VerificationResultItem(
                    criterion_id="c1", verdict=CriterionVerdict.PASS, evidence="ok"
                )
            ],
        )
    )
    await kernel.transition(IOIFState.VERIFIED)
    await kernel.transition(IOIFState.IDLE)

    assert kernel.current_state == IOIFState.IDLE
    assert state.metrics.per_backend_time_ms.api == pytest.approx(30.0)
    assert verify_chain(logger.path).valid is True


async def test_invariant_i1_no_silent_success() -> None:
    brief = TaskBrief(
        goal_summary="Test I1",
        acceptance_criteria=[
            AcceptanceCriterion(
                id="m1",
                description="Must pass",
                check_type=CheckType.DETERMINISTIC,
                mandatory=True,
            )
        ],
    )
    kernel = IOIFKernel(make_runtime_state(mode=RunMode.IOIF, task_brief=brief))
    await _enter_executing(kernel)

    # Direct EXECUTING -> VERIFIED forbidden.
    with pytest.raises(InvariantViolationError, match="I1"):
        await kernel.transition(IOIFState.VERIFIED)

    await kernel.transition(IOIFState.VERIFYING)
    # Report has not run.
    with pytest.raises(InvariantViolationError, match="I1"):
        await kernel.transition(IOIFState.VERIFIED)

    # Report ran but failed.
    await kernel.set_verification_report(VerificationReport(ran=True, overall_pass=False))
    with pytest.raises(InvariantViolationError, match="I1"):
        await kernel.transition(IOIFState.VERIFIED)

    # overall_pass True but mandatory criterion missing from results.
    await kernel.set_verification_report(
        VerificationReport(ran=True, overall_pass=True, results=[])
    )
    with pytest.raises(InvariantViolationError, match="m1"):
        await kernel.transition(IOIFState.VERIFIED)


async def test_invariant_i1_holds_in_standard_mode_and_i5_parity(tmp_path: Path) -> None:
    std_log = ReplayLogger(tmp_path / "std.jsonl", run_id="std-1", mode=RunMode.STANDARD)
    std_kernel = IOIFKernel(
        make_runtime_state(mode=RunMode.STANDARD, run_id="std-1"), trace_sink=std_log
    )

    await std_kernel.transition(IOIFState.INTERPRETING)
    with pytest.raises(InvalidTransitionError):
        await std_kernel.transition(IOIFState.CLARIFYING)
    with pytest.raises(InvalidTransitionError):
        await std_kernel.transition(IOIFState.CONFIRMING_INTENT)

    await std_kernel.transition(IOIFState.PLANNING)
    await std_kernel.transition(IOIFState.EXECUTING)

    with pytest.raises(InvariantViolationError, match="I1"):
        await std_kernel.transition(IOIFState.VERIFIED)

    await std_kernel.transition(IOIFState.VERIFYING)
    # No mandatory retry loop in standard mode.
    with pytest.raises(InvalidTransitionError):
        await std_kernel.transition(IOIFState.PLANNING)

    await std_kernel.set_verification_report(VerificationReport(ran=True, overall_pass=False))
    await std_kernel.transition(IOIFState.FAILED)
    await std_log.log_snapshot(std_kernel.runtime_state)

    events = load_events(std_log.path)
    assert verify_chain(std_log.path).valid is True
    assert events[-1].event_type == "snapshot"
    assert events[-1].payload["derived_metrics"]["mode"] == "standard"
    assert events[-1].payload["derived_metrics"]["binary_task_success"] is False


async def test_invariant_i2_irreversible_gate() -> None:
    kernel = IOIFKernel(make_runtime_state(mode=RunMode.IOIF))
    await kernel.transition(IOIFState.INTERPRETING)
    await kernel.transition(IOIFState.CONFIRMING_INTENT)
    await kernel.transition(IOIFState.PLANNING)
    await kernel.set_plan(
        [
            make_node("rev", risk_tier=RiskTier.REVERSIBLE, requires_approval=True),
            make_node("irr", risk_tier=RiskTier.IRREVERSIBLE, requires_approval=False),
        ]
    )

    # Cannot skip PLAN_PENDING with unapproved nodes in IOIF mode.
    with pytest.raises(InvariantViolationError, match="I2"):
        await kernel.transition(IOIFState.EXECUTING)

    await kernel.transition(IOIFState.PLAN_PENDING)
    approved = await kernel.approve_all_reversible()
    assert approved == ["rev"]

    # Irreversible node still blocks transition.
    with pytest.raises(InvariantViolationError, match="irr"):
        await kernel.transition(IOIFState.EXECUTING)

    await kernel.approve_node("irr")
    await kernel.transition(IOIFState.EXECUTING)
    await kernel.authorize_node_execution("irr")


async def test_invariant_i2_blocks_unapproved_irreversible_in_standard_mode() -> None:
    kernel = IOIFKernel(make_runtime_state(mode=RunMode.STANDARD))
    await kernel.set_plan([make_node("irr", risk_tier=RiskTier.IRREVERSIBLE)])
    await _enter_executing(kernel)
    with pytest.raises(InvariantViolationError, match="I2"):
        await kernel.authorize_node_execution("irr")


async def test_invariant_i3_sandbox_check_in_kernel(sandbox_dir: Path) -> None:
    brief = TaskBrief(
        goal_summary="Write output",
        outputs=[OutputSpec(name="bad", format="txt", target_path="../outside.txt")],
    )
    kernel = IOIFKernel(
        make_runtime_state(mode=RunMode.IOIF, sandbox_root=sandbox_dir, task_brief=brief),
        sandbox=SandboxGuard(sandbox_dir),
    )
    with pytest.raises(SandboxViolationError):
        kernel.validate_task_outputs()

    await kernel.set_plan([make_node("esc", params={"target_path": "../escape.txt"})])
    await _enter_executing(kernel)
    with pytest.raises(SandboxViolationError):
        await kernel.authorize_node_execution("esc")


async def test_invariant_i4_node_retry_and_verify_loop_bounds() -> None:
    kernel = IOIFKernel(make_runtime_state(mode=RunMode.IOIF), max_verify_loops=2)
    await kernel.set_plan([make_node("n1", max_retries=2)])
    await _enter_executing(kernel)

    # Initial attempt + 2 retries = 3 executions allowed.
    for _ in range(3):
        await kernel.authorize_node_execution("n1")
        await kernel.record_node_outcome("n1", status=NodeStatus.FAILED, error="boom")

    with pytest.raises(RetryExhaustedError, match="I4"):
        await kernel.authorize_node_execution("n1")

    assert kernel.runtime_state.metrics.execution_errors == 3

    # Verify loop bound = 2.
    await kernel.transition(IOIFState.VERIFYING)
    await kernel.transition(IOIFState.PLANNING)
    await kernel.transition(IOIFState.EXECUTING)
    await kernel.transition(IOIFState.VERIFYING)
    await kernel.transition(IOIFState.PLANNING)
    await kernel.transition(IOIFState.EXECUTING)
    await kernel.transition(IOIFState.VERIFYING)
    with pytest.raises(RetryExhaustedError, match="max_verify_loops"):
        await kernel.transition(IOIFState.PLANNING)


async def test_blocking_ambiguity_blocks_planning() -> None:
    brief = TaskBrief(
        goal_summary="Ambiguous",
        missing_slots=[
            MissingSlot(
                slot="file", reason="2 matches", blocking=True, candidates=["a.csv", "b.csv"]
            )
        ],
    )
    kernel = IOIFKernel(make_runtime_state(mode=RunMode.IOIF, task_brief=brief))
    await kernel.transition(IOIFState.INTERPRETING)
    await kernel.transition(IOIFState.CONFIRMING_INTENT)
    with pytest.raises(InvariantViolationError, match="blocking slots"):
        await kernel.transition(IOIFState.PLANNING)


def test_dag_validation_errors() -> None:
    with pytest.raises(DAGValidationError, match="Duplicate"):
        validate_dag([make_node("a"), make_node("a")])
    with pytest.raises(DAGValidationError, match="unknown"):
        validate_dag([make_node("a", depends_on=["missing"])])
    with pytest.raises(DAGValidationError, match="itself"):
        validate_dag([make_node("a", depends_on=["a"])])
    with pytest.raises(DAGValidationError, match="cycle"):
        validate_dag([make_node("a", depends_on=["b"]), make_node("b", depends_on=["a"])])


async def test_steering_queue_invalidation_and_kill_switch() -> None:
    kernel = IOIFKernel(make_runtime_state(mode=RunMode.IOIF))
    await kernel.set_plan(
        [
            make_node("n1"),
            make_node("n2", depends_on=["n1"]),
            make_node("n3", depends_on=["n2"]),
        ]
    )
    await _enter_executing(kernel)
    await kernel.authorize_node_execution("n1")
    await kernel.record_node_outcome("n1", status=NodeStatus.DONE)

    ev1 = SteeringEvent(source=SteeringSource.VOICE, kind=SteeringKind.REDIRECT, payload="Use Q2")
    ev2 = SteeringEvent(source=SteeringSource.UI, kind=SteeringKind.PAUSE)
    await kernel.enqueue_steering(ev1)
    await kernel.enqueue_steering(ev2)

    drained = kernel.drain_steering()
    assert [e.kind for e in drained] == [SteeringKind.REDIRECT, SteeringKind.PAUSE]
    assert kernel.runtime_state.metrics.user_interventions == 2

    invalidated = await kernel.invalidate_subgraph(["n1", "n2"])
    # n1 is already done and must be preserved.
    assert invalidated == ["n2", "n3"]
    assert kernel.runtime_state.plan_dag[0].status == NodeStatus.DONE
    assert kernel.runtime_state.plan_dag[1].status == NodeStatus.INVALIDATED
    assert kernel.runtime_state.plan_dag[2].status == NodeStatus.INVALIDATED

    end_state = await kernel.handle_kill_switch(rollback=True)
    assert end_state == IOIFState.ROLLED_BACK
