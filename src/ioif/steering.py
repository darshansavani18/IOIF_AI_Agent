"""Mid-flight DAG repatching protocol preserving completed work (IOIF spec section 5)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from ioif.fsm import IOIFKernel, validate_dag
from ioif.models import (
    ActionNode,
    BackendType,
    IOIFState,
    NodeStatus,
    SteeringEvent,
    SteeringKind,
    SteeringSource,
)
from ioif.planner import IOIFPlanner


@dataclass(frozen=True, slots=True)
class RepatchResult:
    preserved_node_ids: tuple[str, ...]
    invalidated_node_ids: tuple[str, ...]
    added_node_ids: tuple[str, ...]
    next_state: IOIFState


async def apply_redirect(
    kernel: IOIFKernel,
    planner: IOIFPlanner,
    instruction: str,
    *,
    available_actions: Mapping[BackendType, frozenset[str]],
    invalidate_roots: Sequence[str] = (),
    workspace_listing: Sequence[str] = (),
    source: SteeringSource = SteeringSource.UI,
) -> RepatchResult:
    """Hot-repatch remaining unexecuted DAG nodes while preserving all `done` work."""
    state = kernel.runtime_state

    event = SteeringEvent(source=source, kind=SteeringKind.REDIRECT, payload=instruction)
    await kernel.enqueue_steering(event)

    if kernel.current_state in {IOIFState.EXECUTING, IOIFState.PAUSED}:
        await kernel.transition(IOIFState.STEERING, reason=instruction)

    done_nodes = [n for n in state.plan_dag if n.status == NodeStatus.DONE]
    done_ids = [n.id for n in done_nodes]

    # If no explicit roots passed, invalidate all pending/running nodes.
    roots = (
        list(invalidate_roots)
        if invalidate_roots
        else [
            n.id
            for n in state.plan_dag
            if n.status in {NodeStatus.PENDING, NodeStatus.RUNNING, NodeStatus.FAILED}
        ]
    )
    invalidated_ids = await kernel.invalidate_subgraph(roots) if roots else []

    new_nodes, usage = await planner.plan(
        state.task_brief,
        available_actions=available_actions,
        workspace_listing=workspace_listing,
        completed_node_ids=done_ids,
        steering_note=instruction,
    )
    state.metrics.prompt_tokens += usage.prompt_tokens
    state.metrics.completion_tokens += usage.completion_tokens
    state.metrics.estimated_cost_usd += usage.estimated_cost_usd

    # Keep all completed nodes; filter out any duplicates echoed by planner.
    done_id_set = set(done_ids)
    filtered_new: list[ActionNode] = [n for n in new_nodes if n.id not in done_id_set]
    merged = [*done_nodes, *filtered_new]
    validate_dag(merged)
    await kernel.set_plan(merged)

    next_state = IOIFState.PLAN_PENDING if kernel.needs_plan_approval() else IOIFState.EXECUTING
    await kernel.transition(next_state, reason="Redirect DAG repatched")

    return RepatchResult(
        preserved_node_ids=tuple(done_ids),
        invalidated_node_ids=tuple(invalidated_ids),
        added_node_ids=tuple(n.id for n in filtered_new),
        next_state=next_state,
    )
