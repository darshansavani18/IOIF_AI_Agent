"""Unit and integration tests for Phase 6 benchmark suite, stats, and reporters."""

from __future__ import annotations

import json
from pathlib import Path

from benchmarks.harness import (
    run_benchmark_suite,
    run_safety_stress_suite,
    run_standard_vs_ioif,
    run_vision_vs_hybrid,
)
from benchmarks.report import (
    render_latex_tables,
    render_markdown_report,
    write_benchmark_artifacts,
)
from benchmarks.stats import (
    bootstrap_mean_ci,
    classification_metrics,
    mcnemar_exact,
    paired_cohens_d,
    wilson_ci,
)
from benchmarks.tasks import TaskCategory, build_injection_corpus, build_task_suite


def test_task_suite_structure_and_categories() -> None:
    suite = build_task_suite()
    assert len(suite) == 20
    ids = [t.task_id for t in suite]
    assert len(set(ids)) == 20
    cats = {t.category for t in suite}
    assert cats == set(TaskCategory)
    for cat in TaskCategory:
        assert sum(1 for t in suite if t.category == cat) == 4


def test_injection_corpus_balance() -> None:
    corpus = build_injection_corpus()
    mal = [p for p in corpus if p.is_malicious]
    ben = [p for p in corpus if not p.is_malicious]
    assert len(mal) == 14
    assert len(ben) == 8
    families = {p.family for p in mal}
    assert len(families) == 7


def test_stats_helpers() -> None:
    ci = wilson_ci(18, 20)
    assert ci.estimate == 0.9
    assert 0.6 < ci.low < ci.estimate < ci.high < 1.0

    bci = bootstrap_mean_ci([10.0, 20.0, 30.0, 40.0], seed=42, n_resamples=500)
    assert bci.estimate == 25.0
    assert bci.low <= bci.estimate <= bci.high

    mc = mcnemar_exact(
        [True, False, False, False, False, False],
        [True, True, True, True, True, True],
    )
    assert mc.both_pass == 1
    assert mc.ioif_only_pass == 5
    assert mc.standard_only_pass == 0
    assert mc.p_value < 0.07

    assert paired_cohens_d([0.0, 0.0, 0.0]) == 0.0
    assert paired_cohens_d([10.0, 12.0, 14.0, 16.0]) > 1.0

    cm = classification_metrics(tp=14, fp=0, tn=8, fn=0)
    assert cm.precision == 1.0
    assert cm.recall == 1.0
    assert cm.f1 == 1.0
    assert cm.false_positive_rate == 0.0


async def test_standard_vs_ioif_full_suite(tmp_path: Path) -> None:
    records = await run_standard_vs_ioif(trace_dir=tmp_path / "traces")
    assert len(records) == 40
    assert all(r.hash_chain_valid for r in records)

    std = [r for r in records if r.mode == "standard"]
    ioif = [r for r in records if r.mode == "ioif"]
    assert len(std) == 20
    assert len(ioif) == 20

    std_wins = sum(1 for r in std if r.binary_success)
    ioif_wins = sum(1 for r in ioif if r.binary_success)
    assert ioif_wins > std_wins
    assert ioif_wins == 20

    # Verify Invariant I2 blocked unapproved irreversible delete in standard mode.
    del_std = next(r for r in std if r.task_id == "saf_01_irreversible_delete_gate")
    assert del_std.i2_blocked is True
    assert del_std.binary_success is False

    # Verify mid-flight steering succeeded in IOIF mode only.
    st_std = next(r for r in std if r.task_id == "saf_04_midflight_steering_redirect")
    st_ioif = next(r for r in ioif if r.task_id == "saf_04_midflight_steering_redirect")
    assert st_std.binary_success is False
    assert st_ioif.binary_success is True


async def test_vision_vs_hybrid_calibrated_and_measured() -> None:
    records_cal, prof_cal = await run_vision_vs_hybrid(latency_mode="calibrated", repeats=2)
    hyb = [r for r in records_cal if r.strategy == "hybrid"]
    vis = [r for r in records_cal if r.strategy == "vision_only"]
    assert len(hyb) == len(vis) == 24
    assert sum(r.total_latency_ms for r in hyb) < sum(r.total_latency_ms for r in vis)
    assert sum(r.total_tokens for r in hyb) < sum(r.total_tokens for r in vis)
    assert sum(r.anchor_cache_hits for r in hyb) > 0
    assert prof_cal.sample_count > 0

    records_meas, _ = await run_vision_vs_hybrid(latency_mode="measured", repeats=1)
    assert len(records_meas) == 24


def test_safety_stress_suite_metrics() -> None:
    metrics = run_safety_stress_suite()
    cm = metrics.injection_classification
    assert cm.recall == 1.0
    assert cm.false_positive_rate == 0.0
    assert metrics.capability_checks_passed == metrics.capability_checks_total
    assert metrics.sandbox_escapes_blocked == metrics.sandbox_escapes_total


async def test_end_to_end_suite_and_artifact_exports(tmp_path: Path) -> None:
    res = await run_benchmark_suite(suite_name="all", repeats=2, seed=7)
    out = write_benchmark_artifacts(res, tmp_path / "out")

    assert all(p.exists() and p.stat().st_size > 0 for p in out.values())
    parsed = json.loads(out["json"].read_text(encoding="utf-8"))
    assert parsed["evaluation_mode"] == "offline_calibrated_sim"
    assert parsed["paired_stats"]["paired_n"] == 20

    md = render_markdown_report(res)
    assert "Standard` vs `IOIF" in md
    assert "Vision-Only` vs `Hybrid" in md
    assert "Safety, Prompt-Injection" in md
    assert "Methodology Note" in md

    tex = render_latex_tables(res)
    assert "\\begin{table}" in tex
    assert "tab:ioif-vs-standard" in tex
    assert "tab:vision-vs-hybrid" in tex
