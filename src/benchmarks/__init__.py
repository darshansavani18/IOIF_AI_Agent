"""Phase 6 reproducible benchmark & ablation suite for IOIF-Desktop."""

from benchmarks.harness import (
    BenchmarkSuiteResult,
    SafetyMetrics,
    SafetyProbeResult,
    StandardVsIoifRecord,
    VisionVsHybridRecord,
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
from benchmarks.tasks import (
    BenchmarkTask,
    InjectionProbe,
    TaskCategory,
    build_injection_corpus,
    build_task_suite,
)

__all__ = [
    "BenchmarkSuiteResult",
    "BenchmarkTask",
    "InjectionProbe",
    "SafetyMetrics",
    "SafetyProbeResult",
    "StandardVsIoifRecord",
    "TaskCategory",
    "VisionVsHybridRecord",
    "build_injection_corpus",
    "build_task_suite",
    "render_latex_tables",
    "render_markdown_report",
    "run_benchmark_suite",
    "run_safety_stress_suite",
    "run_standard_vs_ioif",
    "run_vision_vs_hybrid",
    "write_benchmark_artifacts",
]
