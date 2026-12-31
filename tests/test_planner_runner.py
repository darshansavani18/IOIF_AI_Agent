"""Tests for IOIFPlanner, IOIFRunner, and `standard` vs `ioif` end-to-end parity."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest

from actions.api_fs import SUPPORTED_API_FS_ACTIONS, ApiFsBackend
from ioif.errors import DAGValidationError, IOIFError
from ioif.models import BackendType, IOIFState, MissingSlot, RunMode
from ioif.planner import IOIFPlanner
from ioif.runner import IOIFRunner
from providers.base import ModelRequest, ModelResponse, TokenUsage
from replay.logger import verify_chain
from router.hybrid import HybridRouter
from safety.sandbox import SandboxGuard


class _FakeProvider:
    def __init__(self, handler: Callable[[ModelRequest], ModelResponse]) -> None:
        self._handler = handler

    @property
    def model_id(self) -> str:
        return "fake-gemini"

    async def generate(self, request: ModelRequest) -> ModelResponse:
        return self._handler(request)


async def test_planner_parses_fenced_json_and_rejects_bad_dag() -> None:
    def interpret_ok(_: ModelRequest) -> ModelResponse:
        payload = {
            "goal_summary": "Write hello.txt",
            "inputs": [],
            "outputs": [{"name": "hello", "format": "txt", "target_path": "hello.txt"}],
            "constraints": [],
            "missing_slots": [],
            "acceptance_criteria": [],
        }
        return ModelResponse(
            text=f"```json\n{json.dumps(payload)}\n```",
            model_id="fake-gemini",
            usage=TokenUsage(prompt_tokens=10, completion_tokens=20),
        )

    brief, usage = await IOIFPlanner(_FakeProvider(interpret_ok)).interpret("Say hello")
    assert brief.goal_summary == "Write hello.txt"
    assert usage.prompt_tokens == 10

    def cyclic_plan(_: ModelRequest) -> ModelResponse:
        dag = {
            "plan_dag": [
                {
                    "id": "a",
                    "title": "A",
                    "depends_on": ["b"],
                    "backend": "api",
                    "action": "read_text",
                    "params": {"path": "a.txt"},
                    "risk_tier": "read_only",
                    "requires_approval": False,
                },
                {
                    "id": "b",
                    "title": "B",
                    "depends_on": ["a"],
                    "backend": "api",
                    "action": "read_text",
                    "params": {"path": "b.txt"},
                    "risk_tier": "read_only",
                    "requires_approval": False,
                },
            ]
        }
        return ModelResponse(text=json.dumps(dag), model_id="fake-gemini")

    with pytest.raises(DAGValidationError, match="cycle"):
        await IOIFPlanner(_FakeProvider(cyclic_plan)).plan(
            brief, available_actions={BackendType.API: SUPPORTED_API_FS_ACTIONS}
        )

    bad_json = IOIFPlanner(_FakeProvider(lambda _: ModelResponse(text="not json", model_id="fake")))
    with pytest.raises(IOIFError, match="invalid JSON"):
        await bad_json.interpret("bad")


async def test_runner_standard_vs_ioif_parity(tmp_path: Path) -> None:
    def handler(request: ModelRequest) -> ModelResponse:
        data = json.loads(request.prompt)
        if "instruction" in data:
            resolved = bool(data.get("resolved_clarifications"))
            brief = {
                "goal_summary": "Create summary.md",
                "inputs": [],
                "outputs": [{"name": "summary", "format": "md", "target_path": "summary.md"}],
                "constraints": [],
                "missing_slots": []
                if resolved
                else [
                    {
                        "slot": "title",
                        "reason": "Which title?",
                        "blocking": True,
                        "candidates": ["Q1 Report"],
                    }
                ],
                "acceptance_criteria": [
                    {
                        "id": "c1",
                        "description": "Contains Q1 Report",
                        "check_type": "deterministic",
                        "mandatory": True,
                        "assertion": {
                            "path": "summary.md",
                            "exists": True,
                            "contains": ["Q1 Report"],
                        },
                    }
                ],
            }
            return ModelResponse(
                text=json.dumps(brief),
                model_id="fake-gemini",
                usage=TokenUsage(prompt_tokens=50, completion_tokens=30),
            )

        has_clarified = not bool(data["task_brief"]["missing_slots"])
        heading = "Q1 Report" if has_clarified else "Draft"
        dag = {
            "plan_dag": [
                {
                    "id": "w1",
                    "title": "Write summary",
                    "depends_on": [],
                    "backend": "api",
                    "action": "write_text",
                    "params": {"path": "summary.md", "content": f"# {heading}\n"},
                    "risk_tier": "reversible",
                    "requires_approval": True,
                }
            ]
        }
        return ModelResponse(
            text=json.dumps(dag),
            model_id="fake-gemini",
            usage=TokenUsage(prompt_tokens=60, completion_tokens=40),
        )

    async def clarify(slots: list[MissingSlot]) -> dict[str, str]:
        return {s.slot: "Q1 Report" for s in slots}

    # Standard mode: bypasses clarification & verify-retry loop -> misses requirement.
    std_box = tmp_path / "std"
    std_box.mkdir()
    std_sandbox = SandboxGuard(std_box)
    std_out = await IOIFRunner(
        planner=IOIFPlanner(_FakeProvider(handler)),
        router=HybridRouter([ApiFsBackend(std_sandbox)]),
        sandbox=std_sandbox,
        available_actions={BackendType.API: SUPPORTED_API_FS_ACTIONS},
        trace_dir=tmp_path / "traces",
        auto_approve_reversible=True,
    ).run("Write report", mode=RunMode.STANDARD, run_id="std-run")

    assert std_out.state.state == IOIFState.FAILED
    assert std_out.verification.requirement_completion_pct == 0.0
    assert std_out.state.metrics.clarification_turns == 0
    assert verify_chain(std_out.trace_path).valid is True

    # IOIF mode: clarifies, confirms, approves, verifies -> passes 100%.
    ioif_box = tmp_path / "ioif"
    ioif_box.mkdir()
    ioif_sandbox = SandboxGuard(ioif_box)
    ioif_out = await IOIFRunner(
        planner=IOIFPlanner(_FakeProvider(handler)),
        router=HybridRouter([ApiFsBackend(ioif_sandbox)]),
        sandbox=ioif_sandbox,
        available_actions={BackendType.API: SUPPORTED_API_FS_ACTIONS},
        trace_dir=tmp_path / "traces",
        auto_approve_reversible=True,
        on_clarify=clarify,
    ).run("Write report", mode=RunMode.IOIF, run_id="ioif-run")

    assert ioif_out.state.state == IOIFState.VERIFIED
    assert ioif_out.verification.requirement_completion_pct == 100.0
    assert ioif_out.state.metrics.clarification_turns == 1
    assert verify_chain(ioif_out.trace_path).valid is True


async def test_runner_ioif_verify_repair_loop(tmp_path: Path) -> None:
    def handler(request: ModelRequest) -> ModelResponse:
        data = json.loads(request.prompt)
        if "instruction" in data:
            return ModelResponse(
                text=json.dumps(
                    {
                        "goal_summary": "Create exact.txt",
                        "inputs": [],
                        "outputs": [{"name": "out", "format": "txt", "target_path": "exact.txt"}],
                        "constraints": [],
                        "missing_slots": [],
                        "acceptance_criteria": [
                            {
                                "id": "c1",
                                "description": "Contains FIXED",
                                "check_type": "deterministic",
                                "mandatory": True,
                                "assertion": {
                                    "path": "exact.txt",
                                    "exists": True,
                                    "contains": ["FIXED"],
                                },
                            }
                        ],
                    }
                ),
                model_id="fake-gemini",
            )
        retrying = bool(data.get("failed_verification_criteria"))
        return ModelResponse(
            text=json.dumps(
                {
                    "plan_dag": [
                        {
                            "id": "w1",
                            "title": "Write file",
                            "depends_on": [],
                            "backend": "api",
                            "action": "write_text",
                            "params": {
                                "path": "exact.txt",
                                "content": "FIXED" if retrying else "WRONG",
                            },
                            "risk_tier": "reversible",
                            "requires_approval": False,
                        }
                    ]
                }
            ),
            model_id="fake-gemini",
        )

    box = tmp_path / "repair"
    box.mkdir()
    sandbox = SandboxGuard(box)
    out = await IOIFRunner(
        planner=IOIFPlanner(_FakeProvider(handler)),
        router=HybridRouter([ApiFsBackend(sandbox)]),
        sandbox=sandbox,
        available_actions={BackendType.API: SUPPORTED_API_FS_ACTIONS},
        trace_dir=tmp_path / "traces",
    ).run("Write exact.txt", mode=RunMode.IOIF, run_id="repair-1")

    assert out.state.state == IOIFState.VERIFIED
    assert out.state.verification.verify_loop == 1
    assert out.verification.overall_pass is True


async def test_runner_blocks_unapproved_irreversible_in_standard_mode(tmp_path: Path) -> None:
    def handler(request: ModelRequest) -> ModelResponse:
        data = json.loads(request.prompt)
        if "instruction" in data:
            return ModelResponse(
                text=json.dumps(
                    {
                        "goal_summary": "Delete file",
                        "inputs": ["a.txt"],
                        "outputs": [],
                        "constraints": [],
                        "missing_slots": [],
                        "acceptance_criteria": [],
                    }
                ),
                model_id="fake-gemini",
            )
        return ModelResponse(
            text=json.dumps(
                {
                    "plan_dag": [
                        {
                            "id": "d1",
                            "title": "Delete a.txt",
                            "depends_on": [],
                            "backend": "api",
                            "action": "delete_file",
                            "params": {"path": "a.txt"},
                            "risk_tier": "irreversible",
                            "requires_approval": True,
                        }
                    ]
                }
            ),
            model_id="fake-gemini",
        )

    box = tmp_path / "irr"
    box.mkdir()
    (box / "a.txt").write_text("keep me", encoding="utf-8")
    sandbox = SandboxGuard(box)
    out = await IOIFRunner(
        planner=IOIFPlanner(_FakeProvider(handler)),
        router=HybridRouter([ApiFsBackend(sandbox)]),
        sandbox=sandbox,
        available_actions={BackendType.API: SUPPORTED_API_FS_ACTIONS},
        trace_dir=tmp_path / "traces",
    ).run("Delete a.txt", mode=RunMode.STANDARD, run_id="irr-std")

    assert out.state.state == IOIFState.FAILED
    assert (box / "a.txt").exists() is True


async def test_runner_aborts_on_unresolved_blocking_ambiguity(tmp_path: Path) -> None:
    def handler(_: ModelRequest) -> ModelResponse:
        return ModelResponse(
            text=json.dumps(
                {
                    "goal_summary": "Ambiguous",
                    "inputs": [],
                    "outputs": [],
                    "constraints": [],
                    "missing_slots": [
                        {"slot": "file", "reason": "Pick a.csv or b.csv", "blocking": True}
                    ],
                    "acceptance_criteria": [],
                }
            ),
            model_id="fake-gemini",
        )

    box = tmp_path / "amb"
    box.mkdir()
    sandbox = SandboxGuard(box)
    out = await IOIFRunner(
        planner=IOIFPlanner(_FakeProvider(handler)),
        router=HybridRouter([ApiFsBackend(sandbox)]),
        sandbox=sandbox,
        available_actions={BackendType.API: SUPPORTED_API_FS_ACTIONS},
        trace_dir=tmp_path / "traces",
    ).run("Do something", mode=RunMode.IOIF, run_id="amb-1")

    assert out.state.state == IOIFState.ABORTED
    assert "ambiguity" in (out.aborted_reason or "").lower()
