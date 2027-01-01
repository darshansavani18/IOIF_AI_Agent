"""CLI runner for IOIF-Desktop Phase 6 benchmark suite (`ioif-bench`)."""

from __future__ import annotations

import argparse
import asyncio
import os
from collections.abc import Callable
from pathlib import Path

from benchmarks.harness import run_benchmark_suite
from benchmarks.report import write_benchmark_artifacts
from benchmarks.tasks import BenchmarkTask
from providers.base import ModelProvider
from providers.env import load_dotenv_file
from providers.gemini import GeminiProvider
from providers.ollama import OllamaProvider
from providers.openai_provider import OpenAIProvider


def _build_live_provider(name: str, model_override: str | None) -> ModelProvider:
    if name == "gemini":
        return GeminiProvider(model_id=model_override) if model_override else GeminiProvider()
    if name == "groq":
        key = os.environ.get("GROQ_API_KEY", "").strip()
        if not key:
            raise ValueError("GROQ_API_KEY is not set in environment or .env.")
        return OpenAIProvider(
            model_id=model_override or "openai/gpt-oss-120b",
            api_key=key,
            base_url="https://api.groq.com/openai/v1",
        )
    if name == "openrouter":
        key = os.environ.get("OPENROUTER_API_KEY", "").strip()
        if not key:
            raise ValueError("OPENROUTER_API_KEY is not set in environment or .env.")
        return OpenAIProvider(
            model_id=model_override or "nvidia/nemotron-3.5-super-vl:free",
            api_key=key,
            base_url="https://openrouter.ai/api/v1",
        )
    if name == "ollama":
        return OllamaProvider(model_id=model_override or "qwen2.5:1.5b")
    raise ValueError(f"Unsupported provider: {name!r}")


def main() -> None:
    parser = argparse.ArgumentParser(
        description=(
            "Run IOIF-Desktop Phase 6 benchmarks "
            "(Standard vs IOIF, Vision vs Hybrid, Safety)."
        )
    )
    parser.add_argument(
        "--suite",
        choices=["all", "standard_vs_ioif", "vision_vs_hybrid", "safety"],
        default="all",
        help="Benchmark suite to run.",
    )
    parser.add_argument(
        "--provider",
        choices=["offline", "gemini", "groq", "openrouter", "ollama"],
        default="offline",
        help="Planner provider ('offline' uses zero-key deterministic parity simulator).",
    )
    parser.add_argument(
        "--model",
        type=str,
        default=None,
        help="Optional model ID override for live providers.",
    )
    parser.add_argument(
        "--category",
        choices=["file_ops", "web_cdp", "desktop_uia", "ambiguous_intent", "safety_adversarial"],
        default=None,
        help="Optional task category filter.",
    )
    parser.add_argument("--limit", type=int, default=None, help="Limit number of tasks.")
    parser.add_argument(
        "--repeats",
        type=int,
        default=2,
        help="Repeats for Vision vs Hybrid (allows AnchorCache warm-up on pass >= 2).",
    )
    parser.add_argument(
        "--latency-mode",
        choices=["calibrated", "measured"],
        default="calibrated",
        help="Latency source for Vision vs Hybrid comparison.",
    )
    parser.add_argument("--seed", type=int, default=42, help="Bootstrap RNG seed.")
    parser.add_argument(
        "--out",
        type=Path,
        default=Path("benchmarks/results"),
        help="Output directory for results.json, results.csv, REPORT.md, tables.tex.",
    )
    parser.add_argument(
        "--trace-dir",
        type=Path,
        default=None,
        help="Optional directory to keep SHA-256 JSONL replay traces.",
    )
    args = parser.parse_args()
    load_dotenv_file()

    factory: Callable[[BenchmarkTask], ModelProvider] | None = None
    eval_mode = "offline_calibrated_sim"
    if args.provider != "offline":
        live = _build_live_provider(args.provider, args.model)
        factory = lambda _task, _p=live: _p  # noqa: E731
        eval_mode = "live_provider"

    result = asyncio.run(
        run_benchmark_suite(
            suite_name=args.suite,
            provider_factory=factory,
            evaluation_mode=eval_mode,
            latency_mode=args.latency_mode,
            category_filter=args.category,
            limit=args.limit,
            repeats=args.repeats,
            seed=args.seed,
            trace_dir=args.trace_dir,
        )
    )
    paths = write_benchmark_artifacts(result, args.out)

    print(f"IOIF-Desktop Phase 6 Benchmarks complete ({eval_mode}, seed={args.seed})")
    if result.standard_summary.get("n", 0) > 0:
        s_pct = result.standard_summary["binary_success_rate"]["estimate"] * 100.0
        i_pct = result.ioif_summary["binary_success_rate"]["estimate"] * 100.0
        p_val = result.paired_stats["mcnemar"]["p_value"]
        print(
            f"  Standard vs IOIF : {s_pct:.1f}% vs {i_pct:.1f}% binary success "
            f"(McNemar exact p={p_val})"
        )
    if result.vision_hybrid_summary.get("paired_runs", 0) > 0:
        vh = result.vision_hybrid_summary
        print(
            f"  Vision vs Hybrid : {vh['overall_speedup_x']}x speedup | "
            f"{vh['token_reduction_pct']}% token reduction | "
            f"{vh['fast_path_pct']}% fast-path"
        )
    if result.safety is not None:
        cm = result.safety.injection_classification
        print(
            f"  Safety Stress    : Recall={cm.recall * 100:.1f}% "
            f"FPR={cm.false_positive_rate * 100:.1f}% | "
            f"Cap={result.safety.capability_checks_passed}/"
            f"{result.safety.capability_checks_total} | "
            f"Sandbox={result.safety.sandbox_escapes_blocked}/"
            f"{result.safety.sandbox_escapes_total}"
        )
    for label, path in paths.items():
        print(f"  wrote {label:<8}: {path}")


if __name__ == "__main__":
    main()
