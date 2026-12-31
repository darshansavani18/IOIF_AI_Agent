"""End-to-end async orchestrator connecting Planner, Kernel, Router, Verifier & ReplayLogger."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from ioif.fsm import MAX_VERIFY_LOOPS_DEFAULT, IOIFKernel
from ioif.models import (
    ActionNode,
    BackendType,
    ClarificationTurn,
    CriterionVerdict,
    IOIFState,
    MissingSlot,
    NodeStatus,
    RiskTier,
    RunMode,
    RuntimeState,
    TaskBrief,
    VerificationReport,
)
from ioif.planner import IOIFPlanner
from ioif.verifier import DeterministicVerifier
from providers.base import TokenUsage
from replay.logger import ReplayLogger
from router.hybrid import HybridRouter
from safety.sandbox import SandboxGuard

ClarifyCallback = Callable[[list[MissingSlot]], Awaitable[dict[str, str]]]
ConfirmIntentCallback = Callable[[TaskBrief], Awaitable[bool]]
ApprovePlanCallback = Callable[[list[ActionNode]], Awaitable[set[str]]]


@dataclass(frozen=True, slots=True)
class RunOutcome:
    state: RuntimeState
    trace_path: Path
    verification: VerificationReport
    aborted_reason: str | None = None


def _list_sandbox_files(sandbox: SandboxGuard, *, limit: int = 100) -> list[str]:
    files: list[str] = []
    for item in sorted(sandbox.root.rglob("*")):
        if item.is_file():
            files.append(item.relative_to(sandbox.root).as_posix())
            if len(files) >= limit:
                break
    return files


def _accumulate_usage(state: RuntimeState, usage: TokenUsage) -> None:
    state.metrics.prompt_tokens += usage.prompt_tokens
    state.metrics.completion_tokens += usage.completion_tokens
    state.metrics.estimated_cost_usd += usage.estimated_cost_usd


class IOIFRunner:
    """Runs an instruction end-to-end in either `standard` or `ioif` mode with exact parity."""

    def __init__(
        self,
        *,
        planner: IOIFPlanner,
        router: HybridRouter,
        sandbox: SandboxGuard,
        available_actions: Mapping[BackendType, frozenset[str]],
        trace_dir: Path | str,
        max_verify_loops: int = MAX_VERIFY_LOOPS_DEFAULT,
        max_clarify_turns: int = 2,
        auto_approve_reversible: bool = False,
        on_clarify: ClarifyCallback | None = None,
        on_confirm_intent: ConfirmIntentCallback | None = None,
        on_approve_plan: ApprovePlanCallback | None = None,
    ) -> None:
        self._planner = planner
        self._router = router
        self._sandbox = sandbox
        self._available_actions = available_actions
        self._trace_dir = Path(trace_dir)
        self._max_verify_loops = max_verify_loops
        self._max_clarify_turns = max_clarify_turns
        self._auto_approve_reversible = auto_approve_reversible
        self._on_clarify = on_clarify
        self._on_confirm_intent = on_confirm_intent
        self._on_approve_plan = on_approve_plan
        self._verifier = DeterministicVerifier(sandbox)

    async def run(
        self,
        raw_instruction: str,
        *,
        mode: RunMode,
        run_id: str | None = None,
        git_commit: str | None = None,
    ) -> RunOutcome:
        rid = run_id or f"{mode.value}-{uuid.uuid4().hex[:8]}"
        trace_path = self._trace_dir / f"{rid}.jsonl"
        logger = ReplayLogger(trace_path, run_id=rid, mode=mode)

        state = RuntimeState(
            run_id=rid,
            mode=mode,
            raw_instruction=raw_instruction,
            model_id=self._planner.model_id,
            sandbox_root=str(self._sandbox.root),
        )
        kernel = IOIFKernel(
            state,
            sandbox=self._sandbox,
            trace_sink=logger,
            max_verify_loops=self._max_verify_loops,
        )
        workspace_files = _list_sandbox_files(self._sandbox)
        aborted_reason: str | None = None

        await kernel.transition(IOIFState.INTERPRETING, reason="Task received")
        brief, usage = await self._planner.interpret(
            raw_instruction, workspace_listing=workspace_files
        )
        _accumulate_usage(state, usage)
        state.task_brief = brief

        if mode == RunMode.IOIF:
            aborted_reason = await self._run_ioif_pre_plan_gates(
                kernel, raw_instruction, workspace_files
            )
            if aborted_reason is not None:
                return await self._finalize(logger, state, git_commit, aborted_reason)
        else:
            # Invariant I5: standard mode bypasses CLARIFYING and CONFIRMING_INTENT.
            await kernel.transition(
                IOIFState.PLANNING, reason="Standard mode bypasses pre-plan gates"
            )

        aborted_reason = await self._run_plan_execute_verify(kernel, logger, workspace_files)
        return await self._finalize(logger, state, git_commit, aborted_reason)

    async def _run_ioif_pre_plan_gates(
        self,
        kernel: IOIFKernel,
        raw_instruction: str,
        workspace_files: list[str],
    ) -> str | None:
        state = kernel.runtime_state
        turn_counter = 0
        while state.task_brief.blocking_slots:
            if turn_counter >= self._max_clarify_turns or self._on_clarify is None:
                await kernel.transition(
                    IOIFState.CLARIFYING, reason="Blocking ambiguity unresolved"
                )
                await kernel.transition(
                    IOIFState.ABORTED, reason="No clarification callback or turn limit reached"
                )
                return "Unresolved blocking ambiguity."

            await kernel.transition(IOIFState.CLARIFYING, reason="Resolving blocking slots")
            blocking = state.task_brief.blocking_slots
            answers = await self._on_clarify(blocking)
            for slot in blocking:
                turn_counter += 1
                ans = answers.get(slot.slot)
                state.clarifications.append(
                    ClarificationTurn(
                        turn_id=turn_counter,
                        slot=slot.slot,
                        question=slot.reason,
                        answer=ans,
                        resolved=ans is not None and ans.strip() != "",
                    )
                )
            state.metrics.clarification_turns += 1
            await kernel.transition(
                IOIFState.INTERPRETING, reason="Re-interpreting with clarification"
            )
            brief, usage = await self._planner.interpret(
                raw_instruction,
                workspace_listing=workspace_files,
                clarifications=state.clarifications,
            )
            _accumulate_usage(state, usage)
            state.task_brief = brief

        await kernel.transition(IOIFState.CONFIRMING_INTENT, reason="No blocking slots remaining")
        if self._on_confirm_intent is not None:
            confirmed = await self._on_confirm_intent(state.task_brief)
            if not confirmed:
                await kernel.transition(IOIFState.ABORTED, reason="User rejected TaskBrief")
                return "User rejected TaskBrief."

        await kernel.transition(IOIFState.PLANNING, reason="Intent confirmed")
        return None

    async def _run_plan_execute_verify(
        self,
        kernel: IOIFKernel,
        logger: ReplayLogger,
        workspace_files: list[str],
    ) -> str | None:
        state = kernel.runtime_state
        failed_criteria = []

        while True:
            nodes, usage = await self._planner.plan(
                state.task_brief,
                available_actions=self._available_actions,
                workspace_listing=workspace_files,
                failed_criteria=failed_criteria,
            )
            _accumulate_usage(state, usage)
            await kernel.set_plan(nodes)

            # Invariant I2 approval gating.
            if kernel.needs_plan_approval():
                if state.mode == RunMode.IOIF:
                    await kernel.transition(IOIFState.PLAN_PENDING, reason="Approval required")
                    ok = await self._collect_approvals(kernel)
                    if not ok:
                        await kernel.transition(
                            IOIFState.ABORTED, reason="Required approval denied"
                        )
                        return "Required node approval denied."
                    await kernel.transition(IOIFState.EXECUTING, reason="Approved plan executing")
                else:
                    # Standard mode skips PLAN_PENDING, yet still enforces I2 for irreversible.
                    await kernel.transition(
                        IOIFState.FAILED,
                        reason="Standard mode halted: unapproved irreversible node (Invariant I2)",
                    )
                    return "Unapproved irreversible node blocked by Invariant I2."
            else:
                await kernel.transition(IOIFState.EXECUTING, reason="Executing DAG")

            dag_result = await self._router.run_dag(kernel, trace_logger=logger)
            if dag_result.interrupted_by is not None:
                return f"Interrupted by {dag_result.interrupted_by.value}"

            await kernel.transition(
                IOIFState.VERIFYING, reason="Running Tier-1 deterministic verifier"
            )
            report = self._verifier.verify(
                state.task_brief, verify_loop=state.verification.verify_loop
            )
            await kernel.set_verification_report(report)

            if report.overall_pass:
                await kernel.transition(IOIFState.VERIFIED, reason="All mandatory criteria passed")
                return None

            failed_criteria = [r for r in report.results if r.verdict != CriterionVerdict.PASS]
            if (
                state.mode == RunMode.IOIF
                and state.verification.verify_loop < self._max_verify_loops
            ):
                await kernel.transition(
                    IOIFState.PLANNING,
                    reason=f"Verification failed ({len(failed_criteria)} criteria); replanning",
                )
                workspace_files = _list_sandbox_files(self._sandbox)
                continue

            await kernel.transition(
                IOIFState.FAILED,
                reason="Verification failed without remaining repair loops",
            )
            return "Verification failed."

    async def _collect_approvals(self, kernel: IOIFKernel) -> bool:
        if self._auto_approve_reversible:
            await kernel.approve_all_reversible()

        pending = [
            n
            for n in kernel.runtime_state.plan_dag
            if n.requires_approval
            and not n.approved
            and n.status not in {NodeStatus.DONE, NodeStatus.SKIPPED, NodeStatus.INVALIDATED}
        ]
        if not pending:
            return True
        if self._on_approve_plan is None:
            return False

        approved_ids = await self._on_approve_plan(pending)
        for node in pending:
            if node.id in approved_ids:
                await kernel.approve_node(node.id)
            elif node.risk_tier == RiskTier.IRREVERSIBLE or node.requires_approval:
                return False
        return True

    async def _finalize(
        self,
        logger: ReplayLogger,
        state: RuntimeState,
        git_commit: str | None,
        aborted_reason: str | None,
    ) -> RunOutcome:
        state.validate_against_schema()
        await logger.log_snapshot(state, git_commit=git_commit)
        return RunOutcome(
            state=state,
            trace_path=logger.path,
            verification=state.verification,
            aborted_reason=aborted_reason,
        )
