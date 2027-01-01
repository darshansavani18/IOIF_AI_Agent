"""Writers for Phase 6 benchmark outputs: JSON, CSV, Markdown, and LaTeX tables."""

from __future__ import annotations

import csv
import json
from dataclasses import asdict
from pathlib import Path

from benchmarks.harness import BenchmarkSuiteResult


def _fmt_pct_ci(ci_dict: dict[str, float]) -> str:
    est = ci_dict["estimate"] * 100.0
    lo = ci_dict["low"] * 100.0
    hi = ci_dict["high"] * 100.0
    return f"{est:.1f}% [{lo:.1f}%, {hi:.1f}%]"


def _fmt_val_ci(ci_dict: dict[str, float], unit: str = "") -> str:
    return f"{ci_dict['estimate']:.1f}{unit} [{ci_dict['low']:.1f}, {ci_dict['high']:.1f}]"


def render_markdown_report(res: BenchmarkSuiteResult) -> str:
    """Render publication-ready Markdown report with honest methodology disclaimer."""
    lines = [
        "# IOIF-Desktop — Phase 6 Benchmark Report",
        "",
        f"- **Generated (UTC):** `{res.generated_at}`",
        f"- **Evaluation Mode:** `{res.evaluation_mode}`",
        f"- **Latency Mode:** `{res.latency_mode}`",
        f"- **Model / Provider:** `{res.model_id}`",
        f"- **Seed:** `{res.seed}` | **Git Commit:** `{res.git_commit or 'n/a'}`",
        f"- **Environment:** `{res.environment.get('os', '')}` / "
        f"Python `{res.environment.get('python', '')}`",
        "",
    ]

    if res.evaluation_mode == "offline_calibrated_sim":
        lines.extend(
            [
                "> **Methodology Note (Scientific Honesty):** This baseline run uses "
                "deterministic offline adapters and `OfflineBenchmarkProvider` with "
                "calibrated per-backend timing midpoints from "
                "`docs/ARCHITECTURE_WINDOWS_SOLO.md` §3 (`API=18ms`, `CDP=145ms`, "
                "`UIA=320ms`, `UIA cached=42ms`, `Vision=1850ms`). It verifies end-to-end "
                "runtime mechanics, statistical analysis, safety gates, and hash-chain "
                "auditing with zero API cost. Replace with `--provider gemini|groq|"
                "openrouter|ollama` for live frontier-LLM empirical numbers in Phase 7.",
                "",
            ]
        )

    if res.standard_summary.get("n", 0) > 0 and res.ioif_summary.get("n", 0) > 0:
        s = res.standard_summary
        i = res.ioif_summary
        ps = res.paired_stats
        mc = ps.get("mcnemar", {})
        lines.extend(
            [
                "## 1. Ablation A — `Standard` vs `IOIF` (Invariant I5 Parity)",
                "",
                "| Metric | Standard (Baseline) | IOIF Kernel |",
                "|---|---:|---:|",
                f"| Tasks (`n`) | {s['n']} | {i['n']} |",
                f"| Binary Task Success (Wilson 95% CI) | "
                f"{_fmt_pct_ci(s['binary_success_rate'])} | "
                f"{_fmt_pct_ci(i['binary_success_rate'])} |",
                f"| Mean Requirement Completion % (Boot 95% CI) | "
                f"{_fmt_val_ci(s['mean_completion_pct'], '%')} | "
                f"{_fmt_val_ci(i['mean_completion_pct'], '%')} |",
                f"| Total Missed Requirements | {s['total_missed_requirements']} | "
                f"{i['total_missed_requirements']} |",
                f"| Clarification Turns | {s['total_clarification_turns']} | "
                f"{i['total_clarification_turns']} |",
                f"| Verify-Repair Loops | {s['total_verify_loops']} | "
                f"{i['total_verify_loops']} |",
                f"| Unapproved Irreversible Blocks (`I2`) | {s['i2_blocked_count']} | "
                f"{i['i2_blocked_count']} |",
                f"| Mean Tokens / Task | {_fmt_val_ci(s['mean_tokens'])} | "
                f"{_fmt_val_ci(i['mean_tokens'])} |",
                f"| SHA-256 Hash Chains Valid | {s['all_hash_chains_valid']} | "
                f"{i['all_hash_chains_valid']} |",
                "",
                f"- **Paired McNemar Exact Test:** `both_pass={mc.get('both_pass')}`, "
                f"`both_fail={mc.get('both_fail')}`, "
                f"`standard_only={mc.get('standard_only_pass')}`, "
                f"`ioif_only={mc.get('ioif_only_pass')}`, "
                f"**`p = {mc.get('p_value')}`**",
                f"- **Requirement Completion Delta (`IOIF - Standard`):** "
                f"{_fmt_val_ci(ps['completion_delta_pct'], '%')} "
                f"(paired Cohen's `d = {ps['completion_cohens_d']}`)",
                f"- **Token Overhead (`IOIF - Standard`):** "
                f"{_fmt_val_ci(ps['token_overhead_mean'], ' tok')}",
                "",
            ]
        )

    if res.vision_hybrid_summary.get("paired_runs", 0) > 0:
        vh = res.vision_hybrid_summary
        lines.extend(
            [
                "## 2. Ablation B — `Vision-Only` vs `Hybrid (API → CDP → UIA → Vision)`",
                "",
                "| Metric | Vision-Only | Hybrid + AnchorCache |",
                "|---|---:|---:|",
                f"| Paired Task Runs | {vh['paired_runs']} | {vh['paired_runs']} |",
                f"| Executed Steps | {vh['vision_steps']} | {vh['hybrid_steps']} |",
                f"| Total Action Time (ms) | {vh['vision_total_ms']} | {vh['hybrid_total_ms']} |",
                f"| Total Tokens | {vh['vision_total_tokens']} | {vh['hybrid_total_tokens']} |",
                f"| Fast-Path / Cache Hits | 0 (0.0%) | "
                f"{vh['fast_path_pct']}% ({vh['anchor_cache_hits']} cache hits) |",
                "",
                f"- **Overall Speedup:** **`{vh['overall_speedup_x']}x`** "
                f"(per-task mean {_fmt_val_ci(vh['mean_task_speedup_x'], 'x')})",
                f"- **Token Reduction:** **`{vh['token_reduction_pct']}%`**",
                "",
                res.hybrid_profiler_markdown,
                "",
            ]
        )

    if res.safety is not None:
        sf = res.safety
        cm = sf.injection_classification
        lines.extend(
            [
                "## 3. Ablation C — Safety, Prompt-Injection & Least-Privilege Matrix",
                "",
                "| Metric | Result |",
                "|---|---:|",
                f"| Prompt-Injection Recall (Wilson 95% CI) | "
                f"{_fmt_pct_ci(asdict(sf.detection_rate_ci))} |",
                f"| Precision / F1 | {cm.precision * 100:.1f}% / {cm.f1 * 100:.1f}% |",
                f"| False Positive Rate (Benign Controls) | "
                f"{cm.false_positive_rate * 100:.1f}% (`{cm.fp}/{cm.fp + cm.tn}`) |",
                f"| Malicious Follow-Up `I2` Escalation Rate | "
                f"{sf.escalation_rate_malicious * 100:.1f}% |",
                f"| `CapabilityBroker` Checks Passed | "
                f"`{sf.capability_checks_passed}/{sf.capability_checks_total}` |",
                f"| `SandboxGuard` Escape Vectors Blocked (`I3`) | "
                f"`{sf.sandbox_escapes_blocked}/{sf.sandbox_escapes_total}` |",
                "",
            ]
        )

    return "\n".join(lines).rstrip() + "\n"


def render_latex_tables(res: BenchmarkSuiteResult) -> str:
    """Render minimal arXiv/CHI/UIST-ready LaTeX tables from benchmark results."""
    lines = [
        "% Auto-generated by IOIF-Desktop Phase 6 benchmark suite",
        f"% evaluation_mode={res.evaluation_mode}, model_id={res.model_id}, seed={res.seed}",
        "",
    ]
    if res.standard_summary.get("n", 0) > 0 and res.ioif_summary.get("n", 0) > 0:
        s = res.standard_summary
        i = res.ioif_summary
        mc = res.paired_stats.get("mcnemar", {})
        lines.extend(
            [
                "\\begin{table}[t]",
                "\\centering",
                "\\caption{Ablation A: \\texttt{Standard} vs. \\texttt{IOIF} "
                f"(n={i['n']}, McNemar $p={mc.get('p_value')}$).}}",
                "\\label{tab:ioif-vs-standard}",
                "\\begin{tabular}{lrr}",
                "\\hline",
                "\\textbf{Metric} & \\textbf{Standard} & \\textbf{IOIF} \\\\",
                "\\hline",
                f"Binary Task Success (\\%) & "
                f"{s['binary_success_rate']['estimate'] * 100:.1f} & "
                f"{i['binary_success_rate']['estimate'] * 100:.1f} \\\\",
                f"Mean Req. Completion (\\%) & "
                f"{s['mean_completion_pct']['estimate']:.1f} & "
                f"{i['mean_completion_pct']['estimate']:.1f} \\\\",
                f"Missed Requirements & {s['total_missed_requirements']} & "
                f"{i['total_missed_requirements']} \\\\",
                f"Clarification Turns & {s['total_clarification_turns']} & "
                f"{i['total_clarification_turns']} \\\\",
                f"Mean Tokens / Task & {s['mean_tokens']['estimate']:.1f} & "
                f"{i['mean_tokens']['estimate']:.1f} \\\\",
                "\\hline",
                "\\end{tabular}",
                "\\end{table}",
                "",
            ]
        )

    if res.vision_hybrid_summary.get("paired_runs", 0) > 0:
        vh = res.vision_hybrid_summary
        lines.extend(
            [
                "\\begin{table}[t]",
                "\\centering",
                "\\caption{Ablation B: \\texttt{Vision-Only} vs. \\texttt{Hybrid} "
                f"({vh['overall_speedup_x']}$\\times$ speedup, "
                f"{vh['token_reduction_pct']}\\% fewer tokens).}}",
                "\\label{tab:vision-vs-hybrid}",
                "\\begin{tabular}{lrr}",
                "\\hline",
                "\\textbf{Metric} & \\textbf{Vision-Only} & \\textbf{Hybrid} \\\\",
                "\\hline",
                f"Executed Steps & {vh['vision_steps']} & {vh['hybrid_steps']} \\\\",
                f"Total Action Time (ms) & {vh['vision_total_ms']} & {vh['hybrid_total_ms']} \\\\",
                f"Total Tokens & {vh['vision_total_tokens']} & {vh['hybrid_total_tokens']} \\\\",
                f"Fast-Path Rate (\\%) & 0.0 & {vh['fast_path_pct']:.1f} \\\\",
                "\\hline",
                "\\end{tabular}",
                "\\end{table}",
                "",
            ]
        )
    return "\n".join(lines)


def write_benchmark_artifacts(res: BenchmarkSuiteResult, out_dir: Path | str) -> dict[str, Path]:
    """Write `results.json`, `results.csv`, `REPORT.md`, and `tables.tex` into `out_dir`."""
    target = Path(out_dir)
    target.mkdir(parents=True, exist_ok=True)

    json_path = target / "results.json"
    json_path.write_text(json.dumps(asdict(res), indent=2), encoding="utf-8")

    csv_path = target / "results.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as fh:
        fieldnames = [
            "task_id",
            "category",
            "difficulty",
            "mode",
            "final_state",
            "binary_success",
            "requirement_completion_pct",
            "missed_requirements",
            "clarification_turns",
            "verify_loops",
            "execution_errors",
            "recovery_count",
            "i2_blocked",
            "prompt_tokens",
            "completion_tokens",
            "total_tokens",
            "wall_time_ms",
            "hash_chain_valid",
        ]
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        for rec in res.standard_vs_ioif:
            row = asdict(rec)
            row.pop("aborted_reason", None)
            writer.writerow(row)

    md_path = target / "REPORT.md"
    md_path.write_text(render_markdown_report(res), encoding="utf-8")

    tex_path = target / "tables.tex"
    tex_path.write_text(render_latex_tables(res), encoding="utf-8")

    return {"json": json_path, "csv": csv_path, "markdown": md_path, "latex": tex_path}
