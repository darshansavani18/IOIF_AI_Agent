"""Hybrid Action Router (API -> CDP -> UIA -> Vision) with DAG execution & fallback."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from actions.base import BACKEND_PRIORITY, ActionBackend, ActionResult
from ioif.fsm import IOIFKernel
from ioif.models import (
    ActionNode,
    BackendType,
    IOIFState,
    NodeStatus,
    RunMode,
    SteeringKind,
)


@dataclass(frozen=True, slots=True)
class DagRunResult:
    completed_nodes: tuple[str, ...]
    failed_nodes: tuple[str, ...]
    interrupted_by: SteeringKind | None = None
    state: IOIFState = IOIFState.EXECUTING


class HybridRouter:
    """Routes ActionNodes down the priority ladder (API -> CDP -> UIA -> Vision)."""

    def __init__(
        self,
        backends: Iterable[ActionBackend] = (),
        *,
        allow_fallback: bool = True,
    ) -> None:
        self._backends: dict[BackendType, ActionBackend] = {}
        self._allow_fallback = allow_fallback
        for backend in backends:
            self.register(backend)

    def register(self, backend: ActionBackend) -> None:
        self._backends[backend.backend_type] = backend

    @property
    def registered_backends(self) -> tuple[BackendType, ...]:
        return tuple(bt for bt in BACKEND_PRIORITY if bt in self._backends)

    def select_chain(self, node: ActionNode) -> list[ActionBackend]:
        """Choose ordered candidate backends respecting `API -> CDP -> UIA -> Vision`."""
        chain: list[ActionBackend] = []
        preferred = self._backends.get(node.backend)
        if preferred is not None and preferred.supports(node.action):
            chain.append(preferred)

        if self._allow_fallback or not chain:
            for bt in BACKEND_PRIORITY:
                backend = self._backends.get(bt)
                if backend is None or backend in chain:
                    continue
                if backend.supports(node.action):
                    chain.append(backend)
        return chain

    async def execute_node(
        self,
        kernel: IOIFKernel,
        node_id: str,
        *,
        trace_logger: Any | None = None,
    ) -> ActionResult:
        """Authorize via IOIFKernel (I2/I3/I4), execute with fallback, and record telemetry."""
        node = await kernel.authorize_node_execution(node_id)
        candidates = self.select_chain(node)
        if not candidates:
            err = (
                f"No registered backend supports action {node.action!r} "
                f"(requested {node.backend.value})."
            )
            await kernel.record_node_outcome(
                node_id, status=NodeStatus.FAILED, latency_ms=0.0, error=err
            )
            return ActionResult(
                ok=False, backend=node.backend, action=node.action, latency_ms=0.0, error=err
            )

        last_result: ActionResult | None = None
        total_latency_ms = 0.0
        for attempt_idx, backend in enumerate(candidates):
            result = await backend.execute(node.action, node.params)
            total_latency_ms += result.latency_ms
            last_result = result
            if trace_logger is not None:
                await trace_logger.log_event(
                    "node_attempt",
                    {
                        "node_id": node.id,
                        "action": node.action,
                        "planned_backend": node.backend.value,
                        "executed_backend": backend.backend_type.value,
                        "fallback_index": attempt_idx,
                        "ok": result.ok,
                        "latency_ms": result.latency_ms,
                        "error": result.error,
                    },
                )
            if result.ok:
                await kernel.record_node_outcome(
                    node_id,
                    status=NodeStatus.DONE,
                    latency_ms=total_latency_ms,
                    executed_backend=backend.backend_type,
                )
                return ActionResult(
                    ok=True,
                    backend=backend.backend_type,
                    action=node.action,
                    latency_ms=total_latency_ms,
                    data=result.data,
                )

        assert last_result is not None
        await kernel.record_node_outcome(
            node_id,
            status=NodeStatus.FAILED,
            latency_ms=total_latency_ms,
            error=last_result.error,
            executed_backend=last_result.backend,
        )
        return ActionResult(
            ok=False,
            backend=last_result.backend,
            action=node.action,
            latency_ms=total_latency_ms,
            data=last_result.data,
            error=last_result.error,
        )

    async def run_dag(
        self,
        kernel: IOIFKernel,
        *,
        trace_logger: Any | None = None,
    ) -> DagRunResult:
        """Execute ready DAG nodes sequentially with mid-flight steering preemption."""
        completed: list[str] = []
        failed: list[str] = []

        while True:
            # Poll live steering events before every step boundary.
            interrupt = await self._process_steering(kernel)
            if interrupt is not None:
                return DagRunResult(
                    completed_nodes=tuple(completed),
                    failed_nodes=tuple(failed),
                    interrupted_by=interrupt,
                    state=kernel.current_state,
                )

            ready = kernel.ready_nodes()
            if not ready:
                break

            node = ready[0]
            result = await self.execute_node(kernel, node.id, trace_logger=trace_logger)
            if result.ok:
                completed.append(node.id)
            else:
                failed.append(node.id)
                break

        return DagRunResult(
            completed_nodes=tuple(completed),
            failed_nodes=tuple(failed),
            interrupted_by=None,
            state=kernel.current_state,
        )

    async def _process_steering(self, kernel: IOIFKernel) -> SteeringKind | None:
        events = kernel.drain_steering()
        for event in events:
            if event.kind == SteeringKind.KILL_SWITCH:
                await kernel.handle_kill_switch(
                    reason=event.payload or "Kill switch during DAG run."
                )
                return SteeringKind.KILL_SWITCH
            if event.kind == SteeringKind.PAUSE:
                await kernel.transition(IOIFState.PAUSED, reason=event.payload or "Paused by user.")
                return SteeringKind.PAUSE
            if event.kind == SteeringKind.REDIRECT and kernel.mode == RunMode.IOIF:
                await kernel.transition(
                    IOIFState.STEERING, reason=event.payload or "Redirected by user."
                )
                return SteeringKind.REDIRECT
        return None
