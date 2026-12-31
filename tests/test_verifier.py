"""Tests for Tier-1 DeterministicVerifier."""

from __future__ import annotations

import json
from pathlib import Path

from ioif.models import AcceptanceCriterion, CheckType, CriterionVerdict, TaskBrief
from ioif.verifier import DeterministicVerifier
from safety.sandbox import SandboxGuard


def test_verifier_passes_all_deterministic_assertions(
    sandbox_dir: Path, sandbox_guard: SandboxGuard
) -> None:
    (sandbox_dir / "report.md").write_text("# Q1 Summary\nRevenue: 500\n", encoding="utf-8")
    (sandbox_dir / "meta.json").write_text(
        json.dumps({"quarter": "Q1", "total": 500}), encoding="utf-8"
    )
    (sandbox_dir / "rows.csv").write_text("id,name\n1,a\n2,b\n", encoding="utf-8")

    brief = TaskBrief(
        goal_summary="Verify artifacts",
        acceptance_criteria=[
            AcceptanceCriterion(
                id="md",
                description="Markdown checks",
                check_type=CheckType.DETERMINISTIC,
                mandatory=True,
                assertion={
                    "path": "report.md",
                    "exists": True,
                    "extension": ".md",
                    "min_bytes": 5,
                    "max_bytes": 1000,
                    "contains": ["Q1 Summary", "500"],
                    "not_contains": ["ERROR"],
                    "regex": r"Revenue:\s+\d+",
                },
            ),
            AcceptanceCriterion(
                id="json",
                description="JSON keys check",
                check_type=CheckType.DETERMINISTIC,
                mandatory=True,
                assertion={"path": "meta.json", "json_keys": ["quarter", "total"]},
            ),
            AcceptanceCriterion(
                id="csv",
                description="CSV check",
                check_type=CheckType.DETERMINISTIC,
                mandatory=True,
                assertion={"path": "rows.csv", "csv_columns": ["id", "name"], "min_csv_rows": 2},
            ),
        ],
    )
    report = DeterministicVerifier(sandbox_guard).verify(brief)
    assert report.ran is True
    assert report.overall_pass is True
    assert report.requirement_completion_pct == 100.0
    assert all(r.verdict == CriterionVerdict.PASS for r in report.results)


def test_verifier_flags_failures_and_semantic_uncertain(
    sandbox_dir: Path, sandbox_guard: SandboxGuard
) -> None:
    (sandbox_dir / "bad.txt").write_text("draft ERROR", encoding="utf-8")
    brief = TaskBrief(
        goal_summary="Verify failing and uncertain",
        acceptance_criteria=[
            AcceptanceCriterion(
                id="c_fail",
                description="Must not contain ERROR",
                check_type=CheckType.DETERMINISTIC,
                mandatory=True,
                assertion={"path": "bad.txt", "not_contains": "ERROR", "contains": "Final"},
            ),
            AcceptanceCriterion(
                id="c_escape",
                description="Escape attempt",
                check_type=CheckType.DETERMINISTIC,
                mandatory=True,
                assertion={"path": "../outside.txt", "exists": True},
            ),
            AcceptanceCriterion(
                id="c_sem",
                description="Tone is executive-friendly",
                check_type=CheckType.SEMANTIC,
                mandatory=False,
            ),
        ],
    )
    report = DeterministicVerifier(sandbox_guard).verify(brief)
    assert report.overall_pass is False
    assert report.requirement_completion_pct == 0.0
    by_id = {r.criterion_id: r for r in report.results}
    assert by_id["c_fail"].verdict == CriterionVerdict.FAIL
    assert by_id["c_escape"].verdict == CriterionVerdict.FAIL
    assert by_id["c_sem"].verdict == CriterionVerdict.UNCERTAIN
