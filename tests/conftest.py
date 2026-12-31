"""Shared pytest fixtures for IOIF-Desktop Phase 1.2 tests."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from ioif.models import (
    DEFAULT_SCHEMA_PATH,
    ActionNode,
    BackendType,
    RiskTier,
    RunMode,
    RuntimeState,
    TaskBrief,
)
from safety.sandbox import SandboxGuard


@pytest.fixture
def schema_path() -> Path:
    return DEFAULT_SCHEMA_PATH


@pytest.fixture
def sandbox_dir(tmp_path: Path) -> Path:
    root = tmp_path / "sandbox"
    root.mkdir()
    return root


@pytest.fixture
def sandbox_guard(sandbox_dir: Path) -> SandboxGuard:
    return SandboxGuard(sandbox_dir)


def make_node(
    node_id: str = "n1",
    *,
    depends_on: list[str] | None = None,
    backend: BackendType = BackendType.API,
    risk_tier: RiskTier = RiskTier.READ_ONLY,
    requires_approval: bool = False,
    approved: bool = False,
    params: dict[str, Any] | None = None,
    max_retries: int = 2,
) -> ActionNode:
    return ActionNode(
        id=node_id,
        title=f"Action {node_id}",
        depends_on=depends_on or [],
        backend=backend,
        action="noop",
        params=params or {},
        risk_tier=risk_tier,
        requires_approval=requires_approval,
        approved=approved,
        max_retries=max_retries,
    )


def make_runtime_state(
    *,
    mode: RunMode = RunMode.IOIF,
    run_id: str = "run-001",
    sandbox_root: Path | None = None,
    task_brief: TaskBrief | None = None,
    plan_dag: list[ActionNode] | None = None,
) -> RuntimeState:
    return RuntimeState(
        run_id=run_id,
        mode=mode,
        raw_instruction="Summarize Q1 sales CSV into report.md",
        model_id="gemini-2.5-flash",
        sandbox_root=str(sandbox_root) if sandbox_root else None,
        task_brief=task_brief or TaskBrief(goal_summary="Summarize Q1 sales"),
        plan_dag=plan_dag or [],
    )
