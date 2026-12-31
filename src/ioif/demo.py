"""Interactive zero-key showcase demo covering Phases 1-4 inside a temporary dummy sandbox."""

from __future__ import annotations

import asyncio
import json
import tempfile
from pathlib import Path

from actions.api_fs import SUPPORTED_API_FS_ACTIONS, ApiFsBackend
from actions.uia import UiControl
from ioif.cli import _OfflineDemoProvider
from ioif.errors import InvariantViolationError, SandboxViolationError
from ioif.fsm import IOIFKernel
from ioif.models import (
    ActionNode,
    BackendType,
    IOIFState,
    MissingSlot,
    NodeStatus,
    RiskTier,
    RunMode,
    RuntimeState,
    TaskBrief,
)
from ioif.planner import IOIFPlanner
from ioif.runner import IOIFRunner
from ioif.steering import apply_redirect
from overlay.hotkey import KillSwitchBridge
from overlay.hud_state import HighlightBox, build_hud_snapshot
from overlay.voice import VoiceSteeringController
from perception.diff import diff_ui_trees
from providers.base import ModelRequest, ModelResponse
from replay.logger import verify_chain
from router.anchor_cache import AnchorCache
from router.hybrid import HybridRouter
from safety.sandbox import SandboxGuard


async def _demo_standard_vs_ioif(base_tmp: Path) -> None:
    print("\n=== DEMO 1: Standard vs IOIF Parity (Phases 1.2 + 2.1) ===")
    provider = _OfflineDemoProvider()
    trace_dir = base_tmp / "traces"

    for mode in (RunMode.STANDARD, RunMode.IOIF):
        box = base_tmp / f"box_{mode.value}"
        box.mkdir(parents=True, exist_ok=True)
        (box / "sales.csv").write_text("region,amount\nWest,100\nEast,200\n", encoding="utf-8")
        sandbox = SandboxGuard(box)

        async def _clarify(slots: list[MissingSlot]) -> dict[str, str]:
            return {s.slot: (s.candidates[0] if s.candidates else "ok") for s in slots}

        out = await IOIFRunner(
            planner=IOIFPlanner(provider),
            router=HybridRouter([ApiFsBackend(sandbox)]),
            sandbox=sandbox,
            available_actions={BackendType.API: SUPPORTED_API_FS_ACTIONS},
            trace_dir=trace_dir,
            auto_approve_reversible=True,
            on_clarify=_clarify,
        ).run("Summarize sales.csv into summary.md", mode=mode, run_id=f"demo-{mode.value}")

        chain_ok = verify_chain(out.trace_path).valid
        tokens = out.state.metrics.prompt_tokens + out.state.metrics.completion_tokens
        pct = out.verification.requirement_completion_pct
        print(
            f"  mode={mode.value:<8} | state={out.state.state.value:<9} "
            f"| completion={pct:5.1f}% | clarify={out.state.metrics.clarification_turns} "
            f"| tokens={tokens} | hash_chain_valid={chain_ok}"
        )


async def _demo_safety_guards(base_tmp: Path) -> None:
    print("\n=== DEMO 2: SandboxGuard & Irreversible Gate I2 (Safety) ===")
    box = base_tmp / "safe_box"
    box.mkdir(parents=True, exist_ok=True)
    guard = SandboxGuard(box)
    for attack in ("../secret.txt", r"\\.\PhysicalDrive0", "report.txt:hidden_stream"):
        try:
            guard.resolve(attack)
            print(f"  UNEXPECTED ALLOW: {attack}")
        except SandboxViolationError:
            print(f"  BLOCKED (I3 SandboxGuard): {attack}")

    state = RuntimeState(
        run_id="demo-i2",
        mode=RunMode.STANDARD,
        raw_instruction="Delete dummy.txt",
        task_brief=TaskBrief(goal_summary="Delete dummy"),
    )
    kernel = IOIFKernel(state, sandbox=guard)
    await kernel.set_plan(
        [
            ActionNode(
                id="del1",
                title="Delete dummy.txt",
                depends_on=[],
                backend=BackendType.API,
                action="delete_file",
                params={"path": "dummy.txt"},
                risk_tier=RiskTier.IRREVERSIBLE,
                requires_approval=False,  # auto-forced True by I2!
            )
        ]
    )
    await kernel.transition(IOIFState.INTERPRETING)
    await kernel.transition(IOIFState.PLANNING)
    await kernel.transition(IOIFState.EXECUTING)
    try:
        await kernel.authorize_node_execution("del1")
    except InvariantViolationError as exc:
        print(f"  BLOCKED (I2 Irreversible Gate): {exc}")


async def _demo_voice_repatch_cache_and_kill_switch() -> None:
    print("\n=== DEMO 3: Voice Barge-In, Repatch, AnchorCache, Diff & Kill-Switch (Phases 3-4) ===")

    class _SpeechVad:
        def is_speech(self, pcm_frame: bytes) -> bool:
            return True

    class _FixedAsr:
        async def transcribe(self, audio_bytes: bytes) -> str:
            return "Use Q2 spreadsheet instead"

    class _RepatchProvider:
        @property
        def model_id(self) -> str:
            return "offline-repatch-demo"

        async def generate(self, request: ModelRequest) -> ModelResponse:
            dag = {
                "plan_dag": [
                    {
                        "id": "n2_q2",
                        "title": "Summarize Q2 spreadsheet",
                        "depends_on": ["n1"],
                        "backend": "api",
                        "action": "write_text",
                        "params": {"path": "q2.md", "content": "# Q2"},
                        "risk_tier": "reversible",
                        "requires_approval": False,
                    }
                ]
            }
            return ModelResponse(text=json.dumps(dag), model_id=self.model_id)

    state = RuntimeState(
        run_id="demo-p34",
        mode=RunMode.IOIF,
        raw_instruction="Prepare quarterly report",
        task_brief=TaskBrief(goal_summary="Prepare quarterly report"),
    )
    kernel = IOIFKernel(state)
    await kernel.set_plan(
        [
            ActionNode(
                id="n1",
                title="Load CSV",
                depends_on=[],
                backend=BackendType.API,
                action="read_text",
                params={"path": "sales.csv"},
                risk_tier=RiskTier.READ_ONLY,
                requires_approval=False,
            ),
            ActionNode(
                id="n2",
                title="Summarize Q1",
                depends_on=["n1"],
                backend=BackendType.API,
                action="write_text",
                params={"path": "q1.md", "content": "# Q1"},
                risk_tier=RiskTier.REVERSIBLE,
                requires_approval=False,
            ),
        ]
    )
    await kernel.transition(IOIFState.INTERPRETING)
    await kernel.transition(IOIFState.CONFIRMING_INTENT)
    await kernel.transition(IOIFState.PLANNING)
    await kernel.transition(IOIFState.EXECUTING)
    await kernel.authorize_node_execution("n1")
    await kernel.record_node_outcome("n1", status=NodeStatus.DONE, latency_ms=4.2)

    voice = VoiceSteeringController(vad=_SpeechVad(), transcriber=_FixedAsr())
    ev = await voice.handle_audio_chunk(kernel, b"PCM_BYTES")
    repatch = await apply_redirect(
        kernel,
        IOIFPlanner(_RepatchProvider()),
        ev.payload or "" if ev else "",
        available_actions={BackendType.API: SUPPORTED_API_FS_ACTIONS},
    )
    print(
        f"  Voice interrupt: {ev.kind.value if ev else None} | "
        f"barge_in_latency_ms={state.metrics.barge_in_latency_ms}"
    )
    print(
        f"  DAG repatched  : preserved={repatch.preserved_node_ids}, "
        f"invalidated={repatch.invalidated_node_ids}, added={repatch.added_node_ids}"
    )

    # AnchorCache + UIA tree diff
    c1 = UiControl(control_id="b1", name="Save", control_type="Button", bounds=(10, 10, 80, 40))
    c2 = UiControl(control_id="b2", name="Export", control_type="Button", bounds=(90, 10, 170, 40))
    cache = AnchorCache()
    cache.put("Sandbox Notepad", "save_btn", c1)
    _ = cache.get("Sandbox Notepad", "save_btn")
    diff = diff_ui_trees([c1], [c1, c2])
    print(f"  Dual-Speed     : anchor_hit_rate={cache.hit_rate}%, added_controls={len(diff.added)}")

    # HUD snapshot + Global Kill-Switch
    snap = build_hud_snapshot(
        state,
        highlight_box=HighlightBox(10, 10, 80, 40, label="Save", risk_tier="reversible"),
        last_transcript=voice.last_transcript,
    )
    print(f"  HUD Snapshot   : state={snap.state}, progress={snap.progress_pct}%")

    end_state = await KillSwitchBridge(kernel, rollback=True).trigger("Demo hotkey Ctrl+Shift+Esc")
    print(f"  Kill-Switch    : halted cleanly into state={end_state.value}")


async def run_showcase() -> None:
    print("================================================================")
    print("  IOIF-Desktop — Offline 4-Phase Live Showcase (Dummy Sandbox)")
    print("================================================================")
    with tempfile.TemporaryDirectory(prefix="ioif_showcase_") as tmp:
        base_tmp = Path(tmp)
        await _demo_standard_vs_ioif(base_tmp)
        await _demo_safety_guards(base_tmp)
    await _demo_voice_repatch_cache_and_kill_switch()
    print("\nShowcase complete! All runs used synthetic temp data only.\n")


def main() -> None:
    asyncio.run(run_showcase())


if __name__ == "__main__":
    main()
