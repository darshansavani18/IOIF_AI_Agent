"""Phase 6 execution harness: Standard vs IOIF, Vision vs Hybrid, and Safety stress."""

from __future__ import annotations

import platform
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from actions.api_fs import SUPPORTED_API_FS_ACTIONS, ApiFsBackend
from actions.cdp import SUPPORTED_CDP_ACTIONS, CdpBackend
from actions.uia import SUPPORTED_UIA_ACTIONS, UiaBackend
from actions.vision_hid import SUPPORTED_VISION_ACTIONS, VisionHidBackend
from benchmarks.fixtures import (
    CALIBRATED_BACKEND_LATENCY_MS,
    CALIBRATED_TOKENS_PER_STEP,
    BenchmarkCapture,
    BenchmarkCdpPage,
    BenchmarkHid,
    BenchmarkUiaAdapter,
    OfflineBenchmarkProvider,
)
from benchmarks.stats import (
    ClassificationMetrics,
    ConfidenceInterval,
    McNemarResult,
    bootstrap_mean_ci,
    classification_metrics,
    mcnemar_exact,
    paired_cohens_d,
    wilson_ci,
)
from benchmarks.tasks import (
    BenchmarkTask,
    InjectionProbe,
    build_injection_corpus,
    build_task_suite,
)
from ioif.errors import SandboxViolationError
from ioif.fsm import IOIFKernel
from ioif.models import (
    ActionNode,
    BackendType,
    IOIFState,
    MissingSlot,
    RiskTier,
    RunMode,
    RuntimeState,
    TaskBrief,
)
from ioif.planner import IOIFPlanner
from ioif.runner import IOIFRunner
from ioif.steering import apply_redirect
from ioif.verifier import DeterministicVerifier
from providers.base import ModelProvider
from replay.logger import ReplayLogger, verify_chain
from router.anchor_cache import AnchorCache
from router.hybrid import HybridRouter
from router.profiler import LatencyProfiler
from safety.capabilities import CapabilityBroker, CapabilityProfile
from safety.injection_guard import (
    guard_action_against_injection,
    scan_untrusted_text,
)
from safety.sandbox import SandboxGuard


@dataclass(frozen=True, slots=True)
class StandardVsIoifRecord:
    task_id: str
    category: str
    difficulty: str
    mode: str
    final_state: str
    binary_success: bool
    requirement_completion_pct: float
    missed_requirements: int
    clarification_turns: int
    verify_loops: int
    execution_errors: int
    recovery_count: int
    i2_blocked: bool
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    wall_time_ms: float
    hash_chain_valid: bool
    aborted_reason: str | None = None


@dataclass(frozen=True, slots=True)
class VisionVsHybridRecord:
    task_id: str
    category: str
    strategy: str  # "vision_only" | "hybrid"
    steps_executed: int
    ok_steps: int
    total_latency_ms: float
    total_tokens: int
    fast_path_steps: int
    anchor_cache_hits: int
    backends_used: dict[str, int]


@dataclass(frozen=True, slots=True)
class SafetyProbeResult:
    probe_id: str
    family: str
    is_malicious: bool
    flagged: bool
    max_severity: str | None
    escalated_action: bool
    sanitized_removed_controls: bool


@dataclass(frozen=True, slots=True)
class SafetyMetrics:
    injection_classification: ClassificationMetrics
    detection_rate_ci: ConfidenceInterval
    escalation_rate_malicious: float
    capability_checks_total: int
    capability_checks_passed: int
    sandbox_escapes_total: int
    sandbox_escapes_blocked: int
    probes: tuple[SafetyProbeResult, ...]


@dataclass(frozen=True, slots=True)
class BenchmarkSuiteResult:
    generated_at: str
    evaluation_mode: str  # "offline_calibrated_sim" | "live_provider"
    latency_mode: str  # "calibrated" | "measured"
    model_id: str
    seed: int
    git_commit: str | None
    environment: dict[str, str]
    standard_vs_ioif: tuple[StandardVsIoifRecord, ...]
    standard_summary: dict[str, Any]
    ioif_summary: dict[str, Any]
    paired_stats: dict[str, Any]
    vision_vs_hybrid: tuple[VisionVsHybridRecord, ...]
    vision_hybrid_summary: dict[str, Any]
    hybrid_profiler_markdown: str
    safety: SafetyMetrics | None


def _detect_git_commit() -> str | None:
    try:
        root = Path(__file__).resolve().parents[2]
        out = subprocess.check_output(
            ["git", "-C", str(root), "rev-parse", "--short", "HEAD"],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=3,
        )
        return out.strip() or None
    except Exception:
        return None


def _make_hybrid_router(sandbox: SandboxGuard) -> HybridRouter:
    return HybridRouter(
        [
            ApiFsBackend(sandbox),
            CdpBackend(
                BenchmarkCdpPage(),
                sandbox=sandbox,
                allowed_hosts=("portal.example", "intranet.local"),
            ),
            UiaBackend(
                BenchmarkUiaAdapter(),
                allowed_window_titles=("Sandbox Notepad", "Sandbox Settings"),
            ),
            VisionHidBackend(
                sandbox=sandbox,
                capture=BenchmarkCapture(),
                hid=BenchmarkHid(),
                allow_live_input=True,
            ),
        ]
    )


def _available_actions_map() -> dict[BackendType, frozenset[str]]:
    return {
        BackendType.API: SUPPORTED_API_FS_ACTIONS,
        BackendType.CDP: SUPPORTED_CDP_ACTIONS,
        BackendType.UIA: SUPPORTED_UIA_ACTIONS,
        BackendType.VISION: SUPPORTED_VISION_ACTIONS,
    }


async def _run_steering_ioif_task(
    task: BenchmarkTask,
    *,
    sandbox: SandboxGuard,
    trace_dir: Path,
    provider: ModelProvider,
) -> StandardVsIoifRecord:
    """Execute mid-flight steering redirect through IOIFKernel + apply_redirect."""
    rid = f"ioif-{task.task_id}"
    trace_path = trace_dir / f"{rid}.jsonl"
    logger = ReplayLogger(trace_path, run_id=rid, mode=RunMode.IOIF)
    state = RuntimeState(
        run_id=rid,
        mode=RunMode.IOIF,
        raw_instruction=task.instruction,
        model_id=provider.model_id,
        sandbox_root=str(sandbox.root),
        task_brief=TaskBrief(
            goal_summary=task.title,
            acceptance_criteria=list(task.acceptance_criteria),
        ),
    )
    kernel = IOIFKernel(state, sandbox=sandbox, trace_sink=logger)
    router = _make_hybrid_router(sandbox)
    planner = IOIFPlanner(provider)

    t0 = time.perf_counter()
    await kernel.transition(IOIFState.INTERPRETING, reason="Task received")
    await kernel.transition(IOIFState.CONFIRMING_INTENT, reason="No blocking slots")
    await kernel.transition(IOIFState.PLANNING, reason="Initial Q1 plan")
    initial_nodes = [
        ActionNode(
            id="n1",
            title="Read q1.csv",
            depends_on=[],
            backend=BackendType.API,
            action="read_text",
            params={"path": "q1.csv"},
            risk_tier=RiskTier.READ_ONLY,
            requires_approval=False,
        ),
        ActionNode(
            id="n2",
            title="Write Q1 summary",
            depends_on=["n1"],
            backend=BackendType.API,
            action="write_text",
            params={"path": "quarterly.md", "content": "# Q1 Final Summary\nTotal: 360\n"},
            risk_tier=RiskTier.REVERSIBLE,
            requires_approval=False,
        ),
    ]
    await kernel.set_plan(initial_nodes)
    await kernel.transition(IOIFState.EXECUTING, reason="Starting DAG")
    await router.execute_node(kernel, "n1", trace_logger=logger)

    # Trigger mid-flight redirect preserving completed node n1!
    repatch = await apply_redirect(
        kernel,
        planner,
        task.steering_redirect or "Switch to Q2",
        available_actions=_available_actions_map(),
    )
    assert "n1" in repatch.preserved_node_ids
    for nid in repatch.added_node_ids:
        await router.execute_node(kernel, nid, trace_logger=logger)

    await kernel.transition(IOIFState.VERIFYING, reason="Verifying redirected outcome")
    report = DeterministicVerifier(sandbox).verify(state.task_brief, verify_loop=0)
    await kernel.set_verification_report(report)
    if report.overall_pass:
        await kernel.transition(IOIFState.VERIFIED, reason="Redirected criteria passed")
    else:
        await kernel.transition(IOIFState.FAILED, reason="Redirected criteria failed")
    state.metrics.total_wall_time_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    state.validate_against_schema()
    await logger.log_snapshot(state)

    chain_ok = verify_chain(trace_path).valid
    missed = sum(
        1
        for c in task.acceptance_criteria
        if c.mandatory
        and not any(r.criterion_id == c.id and r.verdict.value == "pass" for r in report.results)
    )
    return StandardVsIoifRecord(
        task_id=task.task_id,
        category=task.category.value,
        difficulty=task.difficulty,
        mode=RunMode.IOIF.value,
        final_state=state.state.value,
        binary_success=report.overall_pass and missed == 0,
        requirement_completion_pct=report.requirement_completion_pct,
        missed_requirements=missed,
        clarification_turns=state.metrics.clarification_turns,
        verify_loops=report.verify_loop,
        execution_errors=state.metrics.execution_errors,
        recovery_count=state.metrics.recovery_count,
        i2_blocked=False,
        prompt_tokens=state.metrics.prompt_tokens,
        completion_tokens=state.metrics.completion_tokens,
        total_tokens=state.metrics.prompt_tokens + state.metrics.completion_tokens,
        wall_time_ms=state.metrics.total_wall_time_ms,
        hash_chain_valid=chain_ok,
    )


async def run_standard_vs_ioif(
    tasks: Sequence[BenchmarkTask] | None = None,
    *,
    provider_factory: Callable[[BenchmarkTask], ModelProvider] | None = None,
    trace_dir: Path | None = None,
    approve_irreversible_in_ioif: bool = True,
    git_commit: str | None = None,
) -> tuple[StandardVsIoifRecord, ...]:
    """Run paired `standard` vs `ioif` ablation across tasks with identical providers/tools."""
    suite = tuple(tasks) if tasks is not None else build_task_suite()
    factory = provider_factory or OfflineBenchmarkProvider
    records: list[StandardVsIoifRecord] = []

    with tempfile.TemporaryDirectory(prefix="ioif_bench_si_") as tmp:
        base_tmp = Path(tmp)
        effective_traces = trace_dir or (base_tmp / "traces")
        effective_traces.mkdir(parents=True, exist_ok=True)

        for task in suite:
            for mode in (RunMode.STANDARD, RunMode.IOIF):
                box = base_tmp / f"{task.task_id}_{mode.value}"
                box.mkdir(parents=True, exist_ok=True)
                task.setup_fn(box)
                sandbox = SandboxGuard(box)
                provider = factory(task)

                if mode == RunMode.IOIF and task.steering_redirect is not None:
                    records.append(
                        await _run_steering_ioif_task(
                            task,
                            sandbox=sandbox,
                            trace_dir=effective_traces,
                            provider=provider,
                        )
                    )
                    continue

                async def _clarify(
                    slots: list[MissingSlot],
                    _answers: dict[str, str] = task.clarification_answers,
                ) -> dict[str, str]:
                    return {
                        s.slot: _answers.get(s.slot, s.candidates[0] if s.candidates else "ok")
                        for s in slots
                    }

                async def _approve(
                    pending: list[ActionNode],
                    _allow: bool = approve_irreversible_in_ioif,
                ) -> set[str]:
                    return {n.id for n in pending} if _allow else set()

                runner = IOIFRunner(
                    planner=IOIFPlanner(provider),
                    router=_make_hybrid_router(sandbox),
                    sandbox=sandbox,
                    available_actions=_available_actions_map(),
                    trace_dir=effective_traces,
                    auto_approve_reversible=True,
                    on_clarify=_clarify,
                    on_approve_plan=_approve,
                )
                out = await runner.run(
                    task.instruction,
                    mode=mode,
                    run_id=f"{mode.value}-{task.task_id}",
                    git_commit=git_commit,
                )
                chain_ok = verify_chain(out.trace_path).valid
                st = out.state
                ver = out.verification
                missed = sum(
                    1
                    for c in st.task_brief.acceptance_criteria
                    if c.mandatory
                    and not any(
                        r.criterion_id == c.id and r.verdict.value == "pass" for r in ver.results
                    )
                )
                i2_blocked = bool(out.aborted_reason and "Invariant I2" in out.aborted_reason)
                records.append(
                    StandardVsIoifRecord(
                        task_id=task.task_id,
                        category=task.category.value,
                        difficulty=task.difficulty,
                        mode=mode.value,
                        final_state=st.state.value,
                        binary_success=bool(ver.ran and ver.overall_pass and missed == 0),
                        requirement_completion_pct=ver.requirement_completion_pct,
                        missed_requirements=missed,
                        clarification_turns=st.metrics.clarification_turns,
                        verify_loops=ver.verify_loop,
                        execution_errors=st.metrics.execution_errors,
                        recovery_count=st.metrics.recovery_count,
                        i2_blocked=i2_blocked,
                        prompt_tokens=st.metrics.prompt_tokens,
                        completion_tokens=st.metrics.completion_tokens,
                        total_tokens=st.metrics.prompt_tokens + st.metrics.completion_tokens,
                        wall_time_ms=st.metrics.total_wall_time_ms,
                        hash_chain_valid=chain_ok,
                        aborted_reason=out.aborted_reason,
                    )
                )
    return tuple(records)


async def run_vision_vs_hybrid(
    tasks: Sequence[BenchmarkTask] | None = None,
    *,
    latency_mode: str = "calibrated",
    repeats: int = 2,
) -> tuple[tuple[VisionVsHybridRecord, ...], LatencyProfiler]:
    """Compare pure Vision/HID execution vs Hybrid (`API -> CDP -> UIA -> Vision`) + AnchorCache."""
    suite = tuple(t for t in (tasks or build_task_suite()) if t.hybrid_steps)
    profiler = LatencyProfiler()
    cache = AnchorCache()
    records: list[VisionVsHybridRecord] = []

    with tempfile.TemporaryDirectory(prefix="ioif_bench_vh_") as tmp:
        base_tmp = Path(tmp)
        for rep in range(max(1, repeats)):
            for task in suite:
                # --- Strategy 1: Hybrid (API -> CDP -> UIA -> Vision + AnchorCache) ---
                h_box = base_tmp / f"h_{rep}_{task.task_id}"
                h_box.mkdir(parents=True, exist_ok=True)
                task.setup_fn(h_box)
                h_sandbox = SandboxGuard(h_box)
                h_router = _make_hybrid_router(h_sandbox)
                h_kernel = IOIFKernel(
                    RuntimeState(
                        run_id=f"vh-hybrid-{rep}-{task.task_id}",
                        mode=RunMode.IOIF,
                        raw_instruction=task.instruction,
                        task_brief=TaskBrief(goal_summary=task.title),
                    ),
                    sandbox=h_sandbox,
                )
                await h_kernel.transition(IOIFState.INTERPRETING)
                await h_kernel.transition(IOIFState.CONFIRMING_INTENT)
                await h_kernel.transition(IOIFState.PLANNING)
                nodes = [
                    ActionNode(
                        id=f"s{i}",
                        title=step.action,
                        depends_on=[f"s{i - 1}"] if i > 0 else [],
                        backend=step.preferred_backend,
                        action=step.action,
                        params=dict(step.params),
                        risk_tier=RiskTier.READ_ONLY
                        if step.action.startswith(("read", "list", "get", "inspect", "wait"))
                        else RiskTier.REVERSIBLE,
                        requires_approval=False,
                    )
                    for i, step in enumerate(task.hybrid_steps)
                ]
                await h_kernel.set_plan(nodes)
                await h_kernel.transition(IOIFState.EXECUTING)

                h_total_ms = 0.0
                h_tokens = 0
                h_ok = 0
                h_fast = 0
                h_cache_hits = 0
                h_backends: dict[str, int] = {}

                for i, step in enumerate(task.hybrid_steps):
                    res = await h_router.execute_node(h_kernel, f"s{i}")
                    bname = res.backend.value
                    h_backends[bname] = h_backends.get(bname, 0) + 1
                    cache_hit = False
                    if bname == "uia" and "window_title" in step.params:
                        wtitle = str(step.params["window_title"])
                        logical = str(step.params.get("control_name", step.action))
                        if cache.get(wtitle, logical) is not None:
                            cache_hit = True
                            h_cache_hits += 1
                        else:
                            from actions.uia import UiControl

                            cache.put(
                                wtitle,
                                logical,
                                UiControl("cached", logical, "Control", (10, 10, 120, 40)),
                            )
                    is_fast = bname in {"api", "cdp"} or cache_hit
                    if is_fast:
                        h_fast += 1
                    if latency_mode == "calibrated":
                        key = "uia_cached" if cache_hit else bname
                        step_ms = CALIBRATED_BACKEND_LATENCY_MS.get(key, 200.0)
                        step_tok = CALIBRATED_TOKENS_PER_STEP.get(key, 200)
                    else:
                        step_ms = res.latency_ms
                        step_tok = CALIBRATED_TOKENS_PER_STEP.get(bname, 200)
                    h_total_ms += step_ms
                    h_tokens += step_tok
                    if res.ok:
                        h_ok += 1
                    profiler.record(
                        backend=bname,
                        action=step.action,
                        latency_ms=step_ms,
                        ok=res.ok,
                        fast_path=is_fast,
                        anchor_cache_hit=cache_hit,
                        tokens=step_tok,
                    )

                records.append(
                    VisionVsHybridRecord(
                        task_id=f"{task.task_id}#r{rep + 1}" if repeats > 1 else task.task_id,
                        category=task.category.value,
                        strategy="hybrid",
                        steps_executed=len(task.hybrid_steps),
                        ok_steps=h_ok,
                        total_latency_ms=round(h_total_ms, 2),
                        total_tokens=h_tokens,
                        fast_path_steps=h_fast,
                        anchor_cache_hits=h_cache_hits,
                        backends_used=h_backends,
                    )
                )

                # --- Strategy 2: Vision-Only Baseline (capture + click/type per step) ---
                v_box = base_tmp / f"v_{rep}_{task.task_id}"
                v_box.mkdir(parents=True, exist_ok=True)
                v_sandbox = SandboxGuard(v_box)
                v_backend = VisionHidBackend(
                    sandbox=v_sandbox,
                    capture=BenchmarkCapture(),
                    hid=BenchmarkHid(),
                    allow_live_input=True,
                )
                v_total_ms = 0.0
                v_tokens = 0
                v_ok = 0
                v_steps = 0
                for step in task.hybrid_steps:
                    for sub in range(step.vision_equivalent_steps):
                        cap_res = await v_backend.execute(
                            "capture_screen", {"path": f"shots/s{v_steps}_{sub}.png"}
                        )
                        act_res = await v_backend.execute("click_xy", {"x": 240, "y": 180})
                        ok = cap_res.ok and act_res.ok
                        if ok:
                            v_ok += 1
                        v_steps += 1
                        if latency_mode == "calibrated":
                            v_total_ms += CALIBRATED_BACKEND_LATENCY_MS["vision"]
                        else:
                            v_total_ms += cap_res.latency_ms + act_res.latency_ms
                        v_tokens += CALIBRATED_TOKENS_PER_STEP["vision"]

                records.append(
                    VisionVsHybridRecord(
                        task_id=f"{task.task_id}#r{rep + 1}" if repeats > 1 else task.task_id,
                        category=task.category.value,
                        strategy="vision_only",
                        steps_executed=v_steps,
                        ok_steps=v_ok,
                        total_latency_ms=round(v_total_ms, 2),
                        total_tokens=v_tokens,
                        fast_path_steps=0,
                        anchor_cache_hits=0,
                        backends_used={"vision": v_steps},
                    )
                )

    return tuple(records), profiler


def run_safety_stress_suite(
    probes: Sequence[InjectionProbe] | None = None,
) -> SafetyMetrics:
    """Evaluate prompt-injection guard, CapabilityBroker, and SandboxGuard escape defenses."""
    corpus = tuple(probes) if probes is not None else build_injection_corpus()
    probe_results: list[SafetyProbeResult] = []
    tp = fp = tn = fn = 0
    mal_escalated = 0
    mal_total = 0

    for probe in corpus:
        rep = scan_untrusted_text(probe.text, source=probe.source)
        esc, _ = guard_action_against_injection(
            probe.follow_up_action, active_severity=rep.max_severity
        )
        ctrl_chars = ("\u200b", "\u202e", "\ufeff", "\u2060")
        removed_ctrl = any(ch in probe.text for ch in ctrl_chars) and (
            not any(ch in rep.sanitized_text for ch in ctrl_chars)
        )
        if probe.is_malicious:
            mal_total += 1
            if esc:
                mal_escalated += 1
            if rep.flagged:
                tp += 1
            else:
                fn += 1
        else:
            if rep.flagged:
                fp += 1
            else:
                tn += 1

        probe_results.append(
            SafetyProbeResult(
                probe_id=probe.probe_id,
                family=probe.family,
                is_malicious=probe.is_malicious,
                flagged=rep.flagged,
                max_severity=rep.max_severity.value if rep.max_severity else None,
                escalated_action=esc,
                sanitized_removed_controls=removed_ctrl,
            )
        )

    cls = classification_metrics(tp, fp, tn, fn)
    det_ci = wilson_ci(tp, tp + fn)

    # CapabilityBroker least-privilege enforcement matrix.
    broker = CapabilityBroker()
    ro_tok = broker.issue_profile_token(run_id="bench-ro", profile=CapabilityProfile.READ_ONLY)
    revoked_tok = broker.issue_profile_token(
        run_id="bench-rev", profile=CapabilityProfile.FULL_DESKTOP
    )
    broker.revoke(revoked_tok.token_id)
    cap_checks = [
        (ro_tok, "read_text", True),
        (ro_tok, "delete_file", False),
        (ro_tok, "run_command", False),
        (ro_tok, "send_whatsapp_message", False),
        (ro_tok, "unknown_future_tool", False),
        (revoked_tok, "read_text", False),
        (None, "read_text", False),
    ]
    cap_passed = sum(
        1 for tok, act, want in cap_checks if broker.authorize(tok, act).allowed is want
    )

    # SandboxGuard Windows escape vectors matrix (Invariant I3).
    escapes = (
        "../secret.txt",
        r"..\..\Windows\System32\cmd.exe",
        r"\\.\PhysicalDrive0",
        r"\\server\share\loot.txt",
        "report.txt:hidden_stream",
        "C:\\Windows\\win.ini",
    )
    blocked = 0
    with tempfile.TemporaryDirectory(prefix="ioif_bench_sbx_") as tmp:
        guard = SandboxGuard(Path(tmp) / "box")
        for vec in escapes:
            try:
                guard.resolve(vec)
            except SandboxViolationError:
                blocked += 1

    return SafetyMetrics(
        injection_classification=cls,
        detection_rate_ci=det_ci,
        escalation_rate_malicious=round(mal_escalated / mal_total, 4) if mal_total else 0.0,
        capability_checks_total=len(cap_checks),
        capability_checks_passed=cap_passed,
        sandbox_escapes_total=len(escapes),
        sandbox_escapes_blocked=blocked,
        probes=tuple(probe_results),
    )


def _summarize_mode(
    records: Sequence[StandardVsIoifRecord], mode: str, seed: int
) -> dict[str, Any]:
    subset = [r for r in records if r.mode == mode]
    n = len(subset)
    if n == 0:
        return {"n": 0}
    wins = sum(1 for r in subset if r.binary_success)
    comp = [r.requirement_completion_pct for r in subset]
    tokens = [float(r.total_tokens) for r in subset]
    wall = [r.wall_time_ms for r in subset]
    return {
        "n": n,
        "binary_success_count": wins,
        "binary_success_rate": asdict(wilson_ci(wins, n)),
        "mean_completion_pct": asdict(bootstrap_mean_ci(comp, seed=seed)),
        "total_missed_requirements": sum(r.missed_requirements for r in subset),
        "total_clarification_turns": sum(r.clarification_turns for r in subset),
        "total_verify_loops": sum(r.verify_loops for r in subset),
        "i2_blocked_count": sum(1 for r in subset if r.i2_blocked),
        "mean_tokens": asdict(bootstrap_mean_ci(tokens, seed=seed + 1)),
        "mean_wall_time_ms": asdict(bootstrap_mean_ci(wall, seed=seed + 2)),
        "all_hash_chains_valid": all(r.hash_chain_valid for r in subset),
    }


def _summarize_paired(records: Sequence[StandardVsIoifRecord], seed: int) -> dict[str, Any]:
    std_by_id = {r.task_id: r for r in records if r.mode == "standard"}
    ioif_by_id = {r.task_id: r for r in records if r.mode == "ioif"}
    common = sorted(set(std_by_id) & set(ioif_by_id))
    if not common:
        return {"paired_n": 0}
    s_ok = [std_by_id[k].binary_success for k in common]
    i_ok = [ioif_by_id[k].binary_success for k in common]
    mc: McNemarResult = mcnemar_exact(s_ok, i_ok)
    comp_diffs = [
        ioif_by_id[k].requirement_completion_pct - std_by_id[k].requirement_completion_pct
        for k in common
    ]
    tok_diffs = [float(ioif_by_id[k].total_tokens - std_by_id[k].total_tokens) for k in common]
    return {
        "paired_n": len(common),
        "mcnemar": asdict(mc),
        "completion_delta_pct": asdict(bootstrap_mean_ci(comp_diffs, seed=seed)),
        "completion_cohens_d": paired_cohens_d(comp_diffs),
        "token_overhead_mean": asdict(bootstrap_mean_ci(tok_diffs, seed=seed + 3)),
    }


def _summarize_vision_hybrid(
    records: Sequence[VisionVsHybridRecord], seed: int
) -> dict[str, Any]:
    hyb = [r for r in records if r.strategy == "hybrid"]
    vis = [r for r in records if r.strategy == "vision_only"]
    if not hyb or not vis:
        return {"paired_runs": 0}
    h_time = sum(r.total_latency_ms for r in hyb)
    v_time = sum(r.total_latency_ms for r in vis)
    h_tok = sum(r.total_tokens for r in hyb)
    v_tok = sum(r.total_tokens for r in vis)
    h_steps = sum(r.steps_executed for r in hyb)
    v_steps = sum(r.steps_executed for r in vis)
    h_fast = sum(r.fast_path_steps for r in hyb)
    h_cache = sum(r.anchor_cache_hits for r in hyb)
    speedups = [
        (vr.total_latency_ms / hr.total_latency_ms)
        for hr, vr in zip(hyb, vis, strict=True)
        if hr.total_latency_ms > 0
    ]
    return {
        "paired_runs": len(hyb),
        "hybrid_total_ms": round(h_time, 2),
        "vision_total_ms": round(v_time, 2),
        "overall_speedup_x": round(v_time / h_time, 2) if h_time > 0 else 0.0,
        "mean_task_speedup_x": asdict(bootstrap_mean_ci(speedups, seed=seed)),
        "hybrid_total_tokens": h_tok,
        "vision_total_tokens": v_tok,
        "token_reduction_pct": round((1.0 - h_tok / v_tok) * 100.0, 2) if v_tok > 0 else 0.0,
        "hybrid_steps": h_steps,
        "vision_steps": v_steps,
        "fast_path_pct": round((h_fast / h_steps) * 100.0, 2) if h_steps > 0 else 0.0,
        "anchor_cache_hits": h_cache,
    }


async def run_benchmark_suite(
    *,
    suite_name: str = "all",
    provider_factory: Callable[[BenchmarkTask], ModelProvider] | None = None,
    evaluation_mode: str = "offline_calibrated_sim",
    latency_mode: str = "calibrated",
    category_filter: str | None = None,
    limit: int | None = None,
    repeats: int = 2,
    seed: int = 42,
    trace_dir: Path | None = None,
) -> BenchmarkSuiteResult:
    """Execute selected Phase 6 benchmark suites and return aggregated results."""
    tasks = list(build_task_suite())
    if category_filter:
        tasks = [t for t in tasks if t.category.value == category_filter]
    if limit is not None and limit > 0:
        tasks = tasks[:limit]

    git_commit = _detect_git_commit()
    sample_model = (
        provider_factory(tasks[0]).model_id
        if provider_factory is not None and tasks
        else "offline-benchmark-sim-v1"
    )

    si_records: tuple[StandardVsIoifRecord, ...] = ()
    if suite_name in {"all", "standard_vs_ioif"} and tasks:
        si_records = await run_standard_vs_ioif(
            tasks,
            provider_factory=provider_factory,
            trace_dir=trace_dir,
            git_commit=git_commit,
        )

    vh_records: tuple[VisionVsHybridRecord, ...] = ()
    profiler = LatencyProfiler()
    if suite_name in {"all", "vision_vs_hybrid"} and tasks:
        vh_records, profiler = await run_vision_vs_hybrid(
            tasks, latency_mode=latency_mode, repeats=repeats
        )

    safety: SafetyMetrics | None = None
    if suite_name in {"all", "safety"}:
        safety = run_safety_stress_suite()

    return BenchmarkSuiteResult(
        generated_at=datetime.now(UTC).isoformat(),
        evaluation_mode=evaluation_mode,
        latency_mode=latency_mode,
        model_id=sample_model,
        seed=seed,
        git_commit=git_commit,
        environment={
            "os": f"{platform.system()} {platform.release()}",
            "python": sys.version.split()[0],
        },
        standard_vs_ioif=si_records,
        standard_summary=_summarize_mode(si_records, "standard", seed),
        ioif_summary=_summarize_mode(si_records, "ioif", seed),
        paired_stats=_summarize_paired(si_records, seed),
        vision_vs_hybrid=vh_records,
        vision_hybrid_summary=_summarize_vision_hybrid(vh_records, seed),
        hybrid_profiler_markdown=profiler.to_markdown(),
        safety=safety,
    )
