"""Tests for Phase 3: Tier-2 SemanticVerifier, Dual-Speed AnchorCache, and DAG repatching."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

from actions.api_fs import SUPPORTED_API_FS_ACTIONS
from actions.uia import UiControl
from conftest import make_node, make_runtime_state
from ioif.fsm import IOIFKernel
from ioif.models import (
    AcceptanceCriterion,
    BackendType,
    CheckType,
    CriterionVerdict,
    IOIFState,
    NodeStatus,
    RunMode,
    TaskBrief,
)
from ioif.planner import IOIFPlanner
from ioif.semantic_verifier import TwoTierVerifier
from ioif.steering import apply_redirect
from providers.base import ModelRequest, ModelResponse, TokenUsage
from router.anchor_cache import AnchorCache
from safety.sandbox import SandboxGuard


class _FakeProvider:
    def __init__(self, handler: Callable[[ModelRequest], ModelResponse]) -> None:
        self._handler = handler

    @property
    def model_id(self) -> str:
        return "fake-gemini-p3"

    async def generate(self, request: ModelRequest) -> ModelResponse:
        return self._handler(request)


async def test_two_tier_verifier_semantic_pass_and_evidence_guard(sandbox_dir: Path) -> None:
    (sandbox_dir / "summary.md").write_text(
        "# Q1 Executive Summary\nRevenue grew 18% QoQ.\n", encoding="utf-8"
    )
    sandbox = SandboxGuard(sandbox_dir)
    brief = TaskBrief(
        goal_summary="Write executive summary",
        acceptance_criteria=[
            AcceptanceCriterion(
                id="det1",
                description="File exists",
                check_type=CheckType.DETERMINISTIC,
                mandatory=True,
                assertion={"path": "summary.md", "exists": True, "min_bytes": 10},
            ),
            AcceptanceCriterion(
                id="sem1",
                description="Mentions growth percentage",
                check_type=CheckType.SEMANTIC,
                mandatory=True,
                assertion={"path": "summary.md"},
            ),
            AcceptanceCriterion(
                id="sem_empty",
                description="Tone check",
                check_type=CheckType.SEMANTIC,
                mandatory=False,
                assertion={"path": "summary.md"},
            ),
        ],
    )

    def judge(req: ModelRequest) -> ModelResponse:
        payload = json.loads(req.prompt)
        if "growth" in payload["criterion"]:
            return ModelResponse(
                text=json.dumps({"verdict": "pass", "evidence": "Revenue grew 18% QoQ."}),
                model_id="fake-gemini-p3",
                usage=TokenUsage(prompt_tokens=20, completion_tokens=10),
            )
        # Empty evidence must be downgraded to UNCERTAIN (never bare "looks good").
        return ModelResponse(
            text=json.dumps({"verdict": "pass", "evidence": ""}),
            model_id="fake-gemini-p3",
        )

    res = await TwoTierVerifier(sandbox, semantic_provider=_FakeProvider(judge)).verify(brief)
    by_id = {r.criterion_id: r for r in res.report.results}
    assert res.report.overall_pass is True
    assert res.report.requirement_completion_pct == 100.0
    assert by_id["det1"].verdict == CriterionVerdict.PASS
    assert by_id["sem1"].verdict == CriterionVerdict.PASS
    assert by_id["sem_empty"].verdict == CriterionVerdict.UNCERTAIN
    assert res.usage.prompt_tokens == 20


def test_anchor_cache_hit_rate_invalidation_and_persistence(tmp_path: Path) -> None:
    cache = AnchorCache()
    ctrl = UiControl(
        control_id="btn_save",
        name="Save",
        control_type="Button",
        bounds=(10, 20, 90, 50),
    )
    assert cache.get("Notepad", "save_button") is None
    cache.put("Notepad", "save_button", ctrl)

    hit = cache.get("notepad", "SAVE_BUTTON")
    assert hit is not None and hit.control_id == "btn_save" and hit.hit_count == 1
    assert cache.hit_rate == 50.0

    cache_file = tmp_path / "anchors.json"
    cache.save_json(cache_file)

    reloaded = AnchorCache()
    assert reloaded.load_json(cache_file) == 1
    assert reloaded.get("Notepad", "save_button") is not None
    assert reloaded.invalidate("Notepad") == 1
    assert len(reloaded) == 0


async def test_apply_redirect_preserves_done_and_routes_approval() -> None:
    state = make_runtime_state(mode=RunMode.IOIF)
    kernel = IOIFKernel(state)
    n1 = make_node("n1")
    n2 = make_node("n2", depends_on=["n1"])
    await kernel.set_plan([n1, n2])
    await kernel.transition(IOIFState.INTERPRETING)
    await kernel.transition(IOIFState.CONFIRMING_INTENT)
    await kernel.transition(IOIFState.PLANNING)
    await kernel.transition(IOIFState.EXECUTING)

    await kernel.authorize_node_execution("n1")
    await kernel.record_node_outcome("n1", status=NodeStatus.DONE)

    def replan(req: ModelRequest) -> ModelResponse:
        payload = json.loads(req.prompt)
        assert payload["already_completed_node_ids"] == ["n1"]
        assert payload["steering_note"] == "Switch output to Q2 and approve"
        return ModelResponse(
            text=json.dumps(
                {
                    "plan_dag": [
                        # Planner echoes n1 (must be preserved, not duplicated).
                        {
                            "id": "n1",
                            "title": "Done step",
                            "depends_on": [],
                            "backend": "api",
                            "action": "read_text",
                            "params": {"path": "a.txt"},
                            "risk_tier": "read_only",
                            "requires_approval": False,
                        },
                        {
                            "id": "n2_q2",
                            "title": "Write Q2 summary",
                            "depends_on": ["n1"],
                            "backend": "api",
                            "action": "write_text",
                            "params": {"path": "q2.md", "content": "# Q2"},
                            "risk_tier": "reversible",
                            "requires_approval": True,
                        },
                    ]
                }
            ),
            model_id="fake-gemini-p3",
            usage=TokenUsage(prompt_tokens=30, completion_tokens=20),
        )

    res = await apply_redirect(
        kernel,
        IOIFPlanner(_FakeProvider(replan)),
        "Switch output to Q2 and approve",
        available_actions={BackendType.API: SUPPORTED_API_FS_ACTIONS},
    )
    assert res.preserved_node_ids == ("n1",)
    assert res.invalidated_node_ids == ("n2",)
    assert res.added_node_ids == ("n2_q2",)
    assert res.next_state == IOIFState.PLAN_PENDING
    assert kernel.current_state == IOIFState.PLAN_PENDING
    assert [n.id for n in state.plan_dag] == ["n1", "n2_q2"]
    assert state.plan_dag[0].status == NodeStatus.DONE
    assert state.metrics.prompt_tokens == 30
