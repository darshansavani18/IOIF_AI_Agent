"""UI-agnostic snapshot contract shared by PySide6 or Tauri/React floating HUDs."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from ioif.models import NodeStatus, RiskTier, RuntimeState


@dataclass(frozen=True, slots=True)
class HighlightBox:
    left: int
    top: int
    right: int
    bottom: int
    label: str = ""
    risk_tier: str = RiskTier.READ_ONLY.value

    @property
    def width(self) -> int:
        return max(0, self.right - self.left)

    @property
    def height(self) -> int:
        return max(0, self.bottom - self.top)


@dataclass(frozen=True, slots=True)
class HudSnapshot:
    run_id: str
    mode: str
    state: str
    goal_summary: str
    active_node_id: str | None
    active_node_title: str | None
    completed_count: int
    total_nodes: int
    progress_pct: float
    pending_approval_ids: tuple[str, ...]
    has_irreversible_pending: bool
    verification_pct: float
    clarification_turns: int
    user_interventions: int
    barge_in_latency_ms: float | None
    last_transcript: str = ""
    highlight_box: HighlightBox | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def build_hud_snapshot(
    runtime_state: RuntimeState,
    *,
    highlight_box: HighlightBox | None = None,
    last_transcript: str = "",
) -> HudSnapshot:
    """Project live RuntimeState into a lightweight, JSON-serializable HUD payload."""
    dag = runtime_state.plan_dag
    total = len(dag)
    done = sum(1 for n in dag if n.status in {NodeStatus.DONE, NodeStatus.SKIPPED})
    progress_pct = round((done / total) * 100.0, 1) if total else 0.0

    running = next((n for n in dag if n.status == NodeStatus.RUNNING), None)
    pending_approvals = [
        n
        for n in dag
        if n.requires_approval
        and not n.approved
        and n.status not in {NodeStatus.DONE, NodeStatus.SKIPPED, NodeStatus.INVALIDATED}
    ]

    return HudSnapshot(
        run_id=runtime_state.run_id,
        mode=runtime_state.mode.value,
        state=runtime_state.state.value,
        goal_summary=runtime_state.task_brief.goal_summary,
        active_node_id=running.id if running else None,
        active_node_title=running.title if running else None,
        completed_count=done,
        total_nodes=total,
        progress_pct=progress_pct,
        pending_approval_ids=tuple(n.id for n in pending_approvals),
        has_irreversible_pending=any(
            n.risk_tier == RiskTier.IRREVERSIBLE for n in pending_approvals
        ),
        verification_pct=runtime_state.verification.requirement_completion_pct,
        clarification_turns=runtime_state.metrics.clarification_turns,
        user_interventions=runtime_state.metrics.user_interventions,
        barge_in_latency_ms=runtime_state.metrics.barge_in_latency_ms,
        last_transcript=last_transcript,
        highlight_box=highlight_box,
    )
