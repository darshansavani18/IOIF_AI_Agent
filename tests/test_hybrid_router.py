"""Tests for HybridRouter priority, fallback, steering preemption, and end-to-end execution."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from actions.api_fs import ApiFsBackend
from actions.base import ActionResult
from conftest import make_node, make_runtime_state
from ioif.fsm import IOIFKernel
from ioif.models import (
    AcceptanceCriterion,
    BackendType,
    CheckType,
    IOIFState,
    NodeStatus,
    OutputSpec,
    RiskTier,
    RunMode,
    SteeringEvent,
    SteeringKind,
    SteeringSource,
    TaskBrief,
)
from ioif.verifier import DeterministicVerifier
from replay.logger import ReplayLogger, verify_chain
from router.hybrid import HybridRouter
from safety.sandbox import SandboxGuard


class _StubBackend:
    def __init__(self, backend_type: BackendType, supported: set[str], *, ok: bool = True) -> None:
        self._type = backend_type
        self._supported = supported
        self._ok = ok
        self.calls: list[str] = []

    @property
    def backend_type(self) -> BackendType:
        return self._type

    def supports(self, action: str) -> bool:
        return action in self._supported

    async def execute(self, action: str, params: dict[str, Any]) -> ActionResult:
        self.calls.append(action)
        return ActionResult(
            ok=self._ok,
            backend=self._type,
            action=action,
            latency_ms=5.0,
            data={"via": self._type.value},
            error=None if self._ok else f"{self._type.value} failed",
        )


async def test_hybrid_router_fallback_tracks_executed_backend() -> None:
    cdp = _StubBackend(BackendType.CDP, {"open_form"}, ok=False)
    uia = _StubBackend(BackendType.UIA, {"open_form"}, ok=True)
    router = HybridRouter([uia, cdp], allow_fallback=True)

    state = make_runtime_state(mode=RunMode.IOIF)
    kernel = IOIFKernel(state)
    await kernel.set_plan([make_node("f1", backend=BackendType.CDP)])
    state.plan_dag[0].action = "open_form"
    await kernel.transition(IOIFState.INTERPRETING)
    await kernel.transition(IOIFState.CONFIRMING_INTENT)
    await kernel.transition(IOIFState.PLANNING)
    await kernel.transition(IOIFState.EXECUTING)

    result = await router.execute_node(kernel, "f1")
    assert result.ok is True
    assert result.backend == BackendType.UIA
    assert cdp.calls == ["open_form"]
    assert uia.calls == ["open_form"]
    assert state.metrics.per_backend_time_ms.uia == 10.0


async def test_end_to_end_ioif_dag_and_deterministic_verifier(
    sandbox_dir: Path, tmp_path: Path
) -> None:
    sandbox = SandboxGuard(sandbox_dir)
    logger = ReplayLogger(tmp_path / "e2e.jsonl", run_id="e2e-1", mode=RunMode.IOIF)
    brief = TaskBrief(
        goal_summary="Write verified report",
        outputs=[OutputSpec(name="report", format="md", target_path="out/report.md")],
        acceptance_criteria=[
            AcceptanceCriterion(
                id="c1",
                description="report.md exists and contains Q1 Summary",
                check_type=CheckType.DETERMINISTIC,
                mandatory=True,
                assertion={
                    "path": "out/report.md",
                    "exists": True,
                    "extension": ".md",
                    "min_bytes": 10,
                    "contains": ["Q1 Summary", "Total: 300"],
                },
            )
        ],
    )
    state = make_runtime_state(
        mode=RunMode.IOIF, run_id="e2e-1", sandbox_root=sandbox_dir, task_brief=brief
    )
    kernel = IOIFKernel(state, sandbox=sandbox, trace_sink=logger)
    router = HybridRouter([ApiFsBackend(sandbox)])
    verifier = DeterministicVerifier(sandbox)

    await kernel.transition(IOIFState.INTERPRETING)
    await kernel.transition(IOIFState.CONFIRMING_INTENT)
    await kernel.transition(IOIFState.PLANNING)

    n1 = make_node("write_csv", risk_tier=RiskTier.REVERSIBLE, requires_approval=True)
    n1.action = "write_text"
    n1.params = {"path": "data/sales.csv", "content": "item,val\nA,100\nB,200\n"}

    n2 = make_node(
        "write_report",
        depends_on=["write_csv"],
        risk_tier=RiskTier.REVERSIBLE,
        requires_approval=True,
    )
    n2.action = "write_text"
    n2.params = {"path": "out/report.md", "content": "# Q1 Summary\nTotal: 300\n"}

    await kernel.set_plan([n1, n2])
    await kernel.transition(IOIFState.PLAN_PENDING)
    await kernel.approve_all_reversible()
    await kernel.transition(IOIFState.EXECUTING)

    run_res = await router.run_dag(kernel, trace_logger=logger)
    assert run_res.completed_nodes == ("write_csv", "write_report")
    assert run_res.failed_nodes == ()
    assert run_res.interrupted_by is None

    await kernel.transition(IOIFState.VERIFYING)
    report = verifier.verify(state.task_brief)
    await kernel.set_verification_report(report)
    assert report.overall_pass is True
    assert report.requirement_completion_pct == 100.0

    await kernel.transition(IOIFState.VERIFIED)
    await logger.log_snapshot(state)
    state.validate_against_schema()
    assert verify_chain(logger.path).valid is True


async def test_dag_runner_preempts_on_redirect_steering(sandbox_dir: Path) -> None:
    sandbox = SandboxGuard(sandbox_dir)
    kernel = IOIFKernel(
        make_runtime_state(mode=RunMode.IOIF, sandbox_root=sandbox_dir), sandbox=sandbox
    )
    router = HybridRouter([ApiFsBackend(sandbox)])

    n1 = make_node("n1")
    n1.action = "write_text"
    n1.params = {"path": "step1.txt", "content": "one"}
    n2 = make_node("n2", depends_on=["n1"])
    n2.action = "write_text"
    n2.params = {"path": "step2.txt", "content": "two"}

    await kernel.transition(IOIFState.INTERPRETING)
    await kernel.transition(IOIFState.CONFIRMING_INTENT)
    await kernel.transition(IOIFState.PLANNING)
    await kernel.set_plan([n1, n2])
    await kernel.transition(IOIFState.EXECUTING)

    await kernel.enqueue_steering(
        SteeringEvent(source=SteeringSource.VOICE, kind=SteeringKind.REDIRECT, payload="Use Q2")
    )
    res = await router.run_dag(kernel)
    assert res.interrupted_by == SteeringKind.REDIRECT
    assert res.state == IOIFState.STEERING
    assert res.completed_nodes == ()
    assert kernel.runtime_state.plan_dag[0].status == NodeStatus.PENDING
