"""Formal 14-state async-first IOIF finite-state machine kernel."""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any, Final, Protocol

from ioif.errors import (
    DAGValidationError,
    InvalidTransitionError,
    InvariantViolationError,
    RetryExhaustedError,
)
from ioif.models import (
    ActionNode,
    CriterionVerdict,
    IOIFState,
    NodeStatus,
    RiskTier,
    RunMode,
    RuntimeState,
    SteeringEvent,
    SteeringKind,
    SteeringSource,
    VerificationReport,
)


class PathGuard(Protocol):
    """Minimal structural protocol matching safety.sandbox.SandboxGuard (avoids circular import)."""

    def ensure_within(self, candidate: Path | str, *, allow_root: bool = False) -> Path: ...


MAX_VERIFY_LOOPS_DEFAULT: Final[int] = 2

_DEFAULT_PATH_KEYS: Final[frozenset[str]] = frozenset(
    {
        "path",
        "paths",
        "file_path",
        "target_path",
        "source_path",
        "output_path",
        "input_path",
        "src",
        "dst",
        "dest",
        "dir",
        "directory",
        "cwd",
    }
)

# Formal transition table from docs/IOIF_FORMAL_SPEC.md §2.
IOIF_TRANSITIONS: Final[Mapping[IOIFState, frozenset[IOIFState]]] = {
    IOIFState.IDLE: frozenset({IOIFState.INTERPRETING}),
    IOIFState.INTERPRETING: frozenset(
        {IOIFState.CLARIFYING, IOIFState.CONFIRMING_INTENT, IOIFState.FAILED}
    ),
    IOIFState.CLARIFYING: frozenset({IOIFState.INTERPRETING, IOIFState.ABORTED}),
    IOIFState.CONFIRMING_INTENT: frozenset(
        {IOIFState.PLANNING, IOIFState.CLARIFYING, IOIFState.ABORTED}
    ),
    IOIFState.PLANNING: frozenset({IOIFState.PLAN_PENDING, IOIFState.EXECUTING, IOIFState.FAILED}),
    IOIFState.PLAN_PENDING: frozenset({IOIFState.EXECUTING, IOIFState.PLANNING, IOIFState.ABORTED}),
    IOIFState.EXECUTING: frozenset(
        {
            IOIFState.PAUSED,
            IOIFState.STEERING,
            IOIFState.PLANNING,
            IOIFState.VERIFYING,
            IOIFState.ROLLED_BACK,
            IOIFState.FAILED,
        }
    ),
    IOIFState.PAUSED: frozenset(
        {IOIFState.EXECUTING, IOIFState.STEERING, IOIFState.ROLLED_BACK, IOIFState.ABORTED}
    ),
    IOIFState.STEERING: frozenset(
        {IOIFState.PLAN_PENDING, IOIFState.EXECUTING, IOIFState.CLARIFYING, IOIFState.ABORTED}
    ),
    IOIFState.VERIFYING: frozenset(
        {
            IOIFState.VERIFIED,
            IOIFState.PLANNING,
            IOIFState.CLARIFYING,
            IOIFState.ROLLED_BACK,
            IOIFState.FAILED,
        }
    ),
    IOIFState.VERIFIED: frozenset({IOIFState.IDLE}),
    IOIFState.ROLLED_BACK: frozenset({IOIFState.IDLE}),
    IOIFState.ABORTED: frozenset({IOIFState.IDLE}),
    IOIFState.FAILED: frozenset({IOIFState.IDLE}),
}

# Baseline parity transition table (Invariant I5):
# bypasses CLARIFYING, CONFIRMING_INTENT, PLAN_PENDING, STEERING, and VERIFYING repair loops.
# Still enforces I1 (EXECUTING -> VERIFIED forbidden; metrics collected in VERIFYING).
STANDARD_TRANSITIONS: Final[Mapping[IOIFState, frozenset[IOIFState]]] = {
    IOIFState.IDLE: frozenset({IOIFState.INTERPRETING}),
    IOIFState.INTERPRETING: frozenset({IOIFState.PLANNING, IOIFState.FAILED}),
    IOIFState.CLARIFYING: frozenset(),
    IOIFState.CONFIRMING_INTENT: frozenset(),
    IOIFState.PLANNING: frozenset({IOIFState.EXECUTING, IOIFState.FAILED}),
    IOIFState.PLAN_PENDING: frozenset(),
    IOIFState.EXECUTING: frozenset(
        {
            IOIFState.PAUSED,
            IOIFState.PLANNING,
            IOIFState.VERIFYING,
            IOIFState.ROLLED_BACK,
            IOIFState.FAILED,
        }
    ),
    IOIFState.PAUSED: frozenset({IOIFState.EXECUTING, IOIFState.ROLLED_BACK, IOIFState.ABORTED}),
    IOIFState.STEERING: frozenset(),
    IOIFState.VERIFYING: frozenset({IOIFState.VERIFIED, IOIFState.ROLLED_BACK, IOIFState.FAILED}),
    IOIFState.VERIFIED: frozenset({IOIFState.IDLE}),
    IOIFState.ROLLED_BACK: frozenset({IOIFState.IDLE}),
    IOIFState.ABORTED: frozenset({IOIFState.IDLE}),
    IOIFState.FAILED: frozenset({IOIFState.IDLE}),
}

TERMINAL_STATES: Final[frozenset[IOIFState]] = frozenset(
    {IOIFState.VERIFIED, IOIFState.ROLLED_BACK, IOIFState.ABORTED, IOIFState.FAILED}
)


class TraceSink(Protocol):
    """Minimal structural protocol so ReplayLogger plugs in without tight coupling."""

    async def log_transition(
        self,
        from_state: IOIFState,
        to_state: IOIFState,
        *,
        reason: str = "",
        extra: dict[str, Any] | None = None,
    ) -> Any: ...

    async def log_steering(self, event: SteeringEvent) -> Any: ...


def allowed_transitions(mode: RunMode) -> Mapping[IOIFState, frozenset[IOIFState]]:
    return IOIF_TRANSITIONS if mode == RunMode.IOIF else STANDARD_TRANSITIONS


def validate_dag(nodes: Sequence[ActionNode], *, known_ids: Iterable[str] = ()) -> None:
    """Validate unique node IDs, resolvable dependencies, and acyclicity (Kahn's algorithm)."""
    by_id: dict[str, ActionNode] = {}
    for node in nodes:
        if node.id in by_id:
            raise DAGValidationError(f"Duplicate ActionNode id: {node.id!r}")
        by_id[node.id] = node

    external_ids = set(known_ids)
    in_degree: dict[str, int] = {node.id: 0 for node in nodes}
    dependents: dict[str, list[str]] = {node.id: [] for node in nodes}

    for node in nodes:
        for dep in node.depends_on:
            if dep == node.id:
                raise DAGValidationError(f"Node {node.id!r} cannot depend on itself")
            if dep in by_id:
                dependents[dep].append(node.id)
                in_degree[node.id] += 1
            elif dep not in external_ids:
                raise DAGValidationError(f"Node {node.id!r} depends on unknown node {dep!r}")

    queue: deque[str] = deque(nid for nid, deg in in_degree.items() if deg == 0)
    visited = 0
    while queue:
        current = queue.popleft()
        visited += 1
        for nxt in dependents[current]:
            in_degree[nxt] -= 1
            if in_degree[nxt] == 0:
                queue.append(nxt)

    if visited != len(nodes):
        raise DAGValidationError("Action DAG contains a cycle.")


def _iter_param_paths(params: Mapping[str, Any], path_keys: frozenset[str]) -> Iterable[str | Path]:
    for key, value in params.items():
        if key in path_keys:
            if isinstance(value, (str, Path)):
                yield value
            elif isinstance(value, (list, tuple)):
                for item in value:
                    if isinstance(item, (str, Path)):
                        yield item
        elif isinstance(value, Mapping):
            yield from _iter_param_paths(value, path_keys)


class IOIFKernel:
    """Async-safe execution kernel enforcing the IOIF FSM and hard invariants I1-I5."""

    def __init__(
        self,
        runtime_state: RuntimeState,
        *,
        sandbox: PathGuard | None = None,
        trace_sink: TraceSink | None = None,
        max_verify_loops: int = MAX_VERIFY_LOOPS_DEFAULT,
        path_keys: frozenset[str] = _DEFAULT_PATH_KEYS,
    ) -> None:
        if max_verify_loops < 0:
            raise ValueError("max_verify_loops must be >= 0")
        self._state = runtime_state
        if sandbox is not None:
            self._sandbox: PathGuard | None = sandbox
        elif runtime_state.sandbox_root:
            from safety.sandbox import SandboxGuard

            self._sandbox = SandboxGuard(runtime_state.sandbox_root)
        else:
            self._sandbox = None
        self._sink = trace_sink
        self._max_verify_loops = max_verify_loops
        self._path_keys = path_keys
        self._lock = asyncio.Lock()
        self._steering_queue: asyncio.Queue[SteeringEvent] = asyncio.Queue()

        if runtime_state.plan_dag:
            validate_dag(runtime_state.plan_dag)

    @property
    def runtime_state(self) -> RuntimeState:
        return self._state

    @property
    def current_state(self) -> IOIFState:
        return self._state.state

    @property
    def mode(self) -> RunMode:
        return self._state.mode

    @property
    def sandbox(self) -> PathGuard | None:
        return self._sandbox

    def can_transition(self, target: IOIFState) -> bool:
        return target in allowed_transitions(self._state.mode)[self._state.state]

    async def transition(
        self,
        target: IOIFState,
        *,
        reason: str = "",
        extra: dict[str, Any] | None = None,
    ) -> IOIFState:
        async with self._lock:
            return await self._transition_unlocked(target, reason=reason, extra=extra)

    async def _transition_unlocked(
        self,
        target: IOIFState,
        *,
        reason: str = "",
        extra: dict[str, Any] | None = None,
    ) -> IOIFState:
        src = self._state.state

        # Invariant I1: Explicit message even before generic table check.
        if src == IOIFState.EXECUTING and target == IOIFState.VERIFIED:
            raise InvariantViolationError(
                "Invariant I1 violated: EXECUTING -> VERIFIED is forbidden; "
                "must pass through VERIFYING."
            )

        if target not in allowed_transitions(self._state.mode)[src]:
            raise InvalidTransitionError(
                f"Transition {src.value} -> {target.value} is not allowed "
                f"in mode={self._state.mode.value!r}."
            )

        self._check_transition_guards(src, target)

        self._state.state = target
        if src == IOIFState.VERIFYING and target == IOIFState.PLANNING:
            self._state.verification.verify_loop += 1

        if self._sink is not None:
            await self._sink.log_transition(src, target, reason=reason, extra=extra)
        return target

    def _check_transition_guards(self, src: IOIFState, target: IOIFState) -> None:
        # Invariant I1: VERIFYING -> VERIFIED requires a passing report covering mandatory criteria.
        if src == IOIFState.VERIFYING and target == IOIFState.VERIFIED:
            report = self._state.verification
            if not report.ran:
                raise InvariantViolationError(
                    "Invariant I1 violated: verification report has not run."
                )
            if not report.overall_pass:
                raise InvariantViolationError(
                    "Invariant I1 violated: cannot enter VERIFIED when overall_pass is False."
                )
            mandatory_ids = {
                c.id for c in self._state.task_brief.acceptance_criteria if c.mandatory
            }
            passed_ids = {
                r.criterion_id for r in report.results if r.verdict == CriterionVerdict.PASS
            }
            missing = sorted(mandatory_ids - passed_ids)
            if missing:
                raise InvariantViolationError(
                    f"Invariant I1 violated: mandatory criteria not passed: {missing}"
                )

        # Invariant I4: cap VERIFYING -> PLANNING repair loops.
        if (
            src == IOIFState.VERIFYING
            and target == IOIFState.PLANNING
            and self._state.verification.verify_loop >= self._max_verify_loops
        ):
            raise RetryExhaustedError(
                f"Invariant I4 violated: max_verify_loops ({self._max_verify_loops}) reached."
            )

        # Blocking ambiguity check in IOIF mode before planning.
        if (
            self._state.mode == RunMode.IOIF
            and src == IOIFState.CONFIRMING_INTENT
            and target == IOIFState.PLANNING
            and self._state.task_brief.blocking_slots
        ):
            names = [slot.slot for slot in self._state.task_brief.blocking_slots]
            raise InvariantViolationError(
                f"Cannot enter PLANNING in ioif mode with unresolved blocking slots: {names}"
            )

        # Invariant I2: Approval gate when leaving PLAN_PENDING or skipping PLAN_PENDING directly.
        if target == IOIFState.EXECUTING:
            active_nodes = [
                n
                for n in self._state.plan_dag
                if n.status not in {NodeStatus.DONE, NodeStatus.SKIPPED, NodeStatus.INVALIDATED}
            ]
            if src == IOIFState.PLANNING and self._state.mode == RunMode.IOIF:
                unapproved_required = [
                    n.id for n in active_nodes if n.requires_approval and not n.approved
                ]
                if unapproved_required:
                    raise InvariantViolationError(
                        "Invariant I2 violated: PLANNING -> EXECUTING blocked; "
                        f"nodes require approval via PLAN_PENDING: {unapproved_required}"
                    )
            if src == IOIFState.PLAN_PENDING:
                unapproved = [n.id for n in active_nodes if n.requires_approval and not n.approved]
                if unapproved:
                    raise InvariantViolationError(
                        f"Invariant I2 violated: unapproved nodes in PLAN_PENDING: {unapproved}"
                    )

    async def set_plan(self, nodes: Sequence[ActionNode]) -> None:
        """Replace the active DAG after validating acyclicity and dependency integrity."""
        async with self._lock:
            validate_dag(nodes)
            self._state.plan_dag = list(nodes)

    async def approve_node(self, node_id: str) -> ActionNode:
        """Grant explicit approval for a specific node (required per-node for irreversible)."""
        async with self._lock:
            node = self._get_node(node_id)
            node.approved = True
            return node

    async def approve_all_reversible(self) -> list[str]:
        """Batch-approve read_only and reversible nodes (never irreversible — Invariant I2)."""
        async with self._lock:
            approved_ids: list[str] = []
            for node in self._state.plan_dag:
                if node.risk_tier != RiskTier.IRREVERSIBLE and node.requires_approval:
                    node.approved = True
                    approved_ids.append(node.id)
            return approved_ids

    def ready_nodes(self) -> list[ActionNode]:
        """Return pending DAG nodes whose dependencies have all completed (`done` or `skipped`)."""
        by_id = {n.id: n for n in self._state.plan_dag}
        ready: list[ActionNode] = []
        for node in self._state.plan_dag:
            if node.status != NodeStatus.PENDING:
                continue
            if all(
                by_id[dep].status in {NodeStatus.DONE, NodeStatus.SKIPPED}
                for dep in node.depends_on
            ):
                ready.append(node)
        return ready

    async def authorize_node_execution(
        self,
        node_id: str,
        *,
        extra_paths: Sequence[str | Path] = (),
    ) -> ActionNode:
        """Gate node start under state check and Invariants I2, I3, and I4."""
        async with self._lock:
            if self._state.state != IOIFState.EXECUTING:
                raise InvalidTransitionError(
                    f"Cannot execute node {node_id!r} while state is {self._state.state.value}."
                )
            node = self._get_node(node_id)

            # Dependency check
            by_id = {n.id: n for n in self._state.plan_dag}
            unmet = [
                dep
                for dep in node.depends_on
                if by_id[dep].status not in {NodeStatus.DONE, NodeStatus.SKIPPED}
            ]
            if unmet:
                raise DAGValidationError(f"Node {node_id!r} has unmet dependencies: {unmet}")

            # Invariant I2: Irreversible nodes must ALWAYS have explicit per-node approval.
            if node.risk_tier == RiskTier.IRREVERSIBLE and not node.approved:
                raise InvariantViolationError(
                    f"Invariant I2 violated: irreversible node {node.id!r} lacks explicit approval."
                )

            # Invariant I3: Sandbox containment check on declared path params + extra paths.
            if self._sandbox is not None:
                for p in (*_iter_param_paths(node.params, self._path_keys), *extra_paths):
                    self._sandbox.ensure_within(p)

            # Invariant I4: Bounded retry check.
            if node.attempt_count > node.max_retries:
                raise RetryExhaustedError(
                    f"Invariant I4 violated: node {node.id!r} "
                    f"exceeded max_retries={node.max_retries}."
                )

            node.attempt_count += 1
            node.status = NodeStatus.RUNNING
            return node

    async def record_node_outcome(
        self,
        node_id: str,
        *,
        status: NodeStatus,
        latency_ms: float | None = None,
        error: str | None = None,
        executed_backend: Any | None = None,
    ) -> ActionNode:
        async with self._lock:
            node = self._get_node(node_id)
            node.status = status
            node.latency_ms = latency_ms
            node.error = error

            if latency_ms is not None and latency_ms >= 0.0:
                backend = executed_backend if executed_backend is not None else node.backend
                backend_key = backend.value if hasattr(backend, "value") else str(backend)
                backend_times = self._state.metrics.per_backend_time_ms
                current = getattr(backend_times, backend_key)
                setattr(backend_times, backend_key, current + latency_ms)
                self._state.metrics.total_wall_time_ms += latency_ms

            if status == NodeStatus.FAILED:
                self._state.metrics.execution_errors += 1
            elif status == NodeStatus.DONE and node.attempt_count > 1:
                self._state.metrics.recovery_count += 1

            return node

    def validate_task_outputs(self) -> list[Path]:
        """Validate all TaskBrief output target paths against the sandbox guard (Invariant I3)."""
        if self._sandbox is None:
            return []
        return [
            self._sandbox.ensure_within(out.target_path) for out in self._state.task_brief.outputs
        ]

    async def set_verification_report(self, report: VerificationReport) -> None:
        async with self._lock:
            self._state.verification = report

    async def enqueue_steering(self, event: SteeringEvent) -> None:
        """Push a live UI/voice/hotkey steering interrupt onto the async queue."""
        await self._steering_queue.put(event)
        async with self._lock:
            self._state.steering_events.append(event)
            if event.kind in {
                SteeringKind.PAUSE,
                SteeringKind.REDIRECT,
                SteeringKind.REJECT,
                SteeringKind.KILL_SWITCH,
            }:
                self._state.metrics.user_interventions += 1
            if self._sink is not None:
                await self._sink.log_steering(event)

    def drain_steering(self) -> list[SteeringEvent]:
        """Synchronously drain all pending steering events in FIFO order."""
        events: list[SteeringEvent] = []
        while True:
            try:
                events.append(self._steering_queue.get_nowait())
            except asyncio.QueueEmpty:
                break
        return events

    async def invalidate_subgraph(self, root_node_ids: Iterable[str]) -> list[str]:
        """Invalidate target nodes and non-done dependents while preserving done work."""
        async with self._lock:
            roots = set(root_node_ids)
            by_id = {n.id: n for n in self._state.plan_dag}
            for rid in roots:
                if rid not in by_id:
                    raise DAGValidationError(f"Unknown node id for invalidation: {rid!r}")

            dependents: dict[str, list[str]] = {n.id: [] for n in self._state.plan_dag}
            for n in self._state.plan_dag:
                for dep in n.depends_on:
                    dependents[dep].append(n.id)

            queue: deque[str] = deque(roots)
            visited: set[str] = set()
            invalidated: list[str] = []
            while queue:
                nid = queue.popleft()
                if nid in visited:
                    continue
                visited.add(nid)
                node = by_id[nid]
                if node.status != NodeStatus.DONE:
                    node.status = NodeStatus.INVALIDATED
                    invalidated.append(nid)
                for nxt in dependents[nid]:
                    queue.append(nxt)
            return invalidated

    async def handle_kill_switch(
        self,
        *,
        rollback: bool = False,
        source: SteeringSource = SteeringSource.HOTKEY,
        reason: str = "Kill switch triggered.",
    ) -> IOIFState:
        """Halt execution cleanly following the formal FSM edges (no undeclared jumps)."""
        event = SteeringEvent(source=source, kind=SteeringKind.KILL_SWITCH, payload=reason)
        await self.enqueue_steering(event)
        async with self._lock:
            src = self._state.state
            if src == IOIFState.EXECUTING:
                await self._transition_unlocked(IOIFState.PAUSED, reason=reason)
                target = IOIFState.ROLLED_BACK if rollback else IOIFState.ABORTED
                return await self._transition_unlocked(target, reason=reason)
            if src == IOIFState.PAUSED:
                target = IOIFState.ROLLED_BACK if rollback else IOIFState.ABORTED
                return await self._transition_unlocked(target, reason=reason)
            if src in {
                IOIFState.CLARIFYING,
                IOIFState.CONFIRMING_INTENT,
                IOIFState.PLAN_PENDING,
                IOIFState.STEERING,
            }:
                return await self._transition_unlocked(IOIFState.ABORTED, reason=reason)
            if src == IOIFState.VERIFYING:
                target = IOIFState.ROLLED_BACK if rollback else IOIFState.FAILED
                return await self._transition_unlocked(target, reason=reason)
            return self._state.state

    def needs_plan_approval(self) -> bool:
        """True if any active node requires approval under current mode."""
        if self._state.mode == RunMode.STANDARD:
            return any(
                n.risk_tier == RiskTier.IRREVERSIBLE
                and not n.approved
                and n.status not in {NodeStatus.DONE, NodeStatus.SKIPPED, NodeStatus.INVALIDATED}
                for n in self._state.plan_dag
            )
        return any(
            n.requires_approval
            and not n.approved
            and n.status not in {NodeStatus.DONE, NodeStatus.SKIPPED, NodeStatus.INVALIDATED}
            for n in self._state.plan_dag
        )

    def _get_node(self, node_id: str) -> ActionNode:
        for node in self._state.plan_dag:
            if node.id == node_id:
                return node
        raise DAGValidationError(f"Unknown ActionNode id: {node_id!r}")
