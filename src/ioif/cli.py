"""CLI runner for side-by-side `standard` vs `ioif` sandboxed experiments."""

from __future__ import annotations

import argparse
import asyncio
import json
import shutil
import tempfile
from pathlib import Path

from actions.api_fs import SUPPORTED_API_FS_ACTIONS, ApiFsBackend
from ioif.models import BackendType, MissingSlot, RunMode
from ioif.planner import IOIFPlanner
from ioif.runner import IOIFRunner, RunOutcome
from providers.base import ModelProvider, ModelRequest, ModelResponse, TokenUsage
from providers.env import load_dotenv_file
from providers.gemini import GeminiProvider
from replay.logger import verify_chain
from router.hybrid import HybridRouter
from safety.sandbox import SandboxGuard


class _OfflineDemoProvider:
    """Deterministic zero-key demo provider highlighting `standard` vs `ioif` behavior."""

    @property
    def model_id(self) -> str:
        return "offline-demo-v0"

    async def generate(self, request: ModelRequest) -> ModelResponse:
        data = json.loads(request.prompt)
        if "instruction" in data:
            resolved = bool(data.get("resolved_clarifications"))
            brief = {
                "goal_summary": "Summarize dummy CSV into summary.md",
                "inputs": ["sales.csv"],
                "outputs": [{"name": "summary", "format": "md", "target_path": "summary.md"}],
                "constraints": ["Include total row count"],
                "missing_slots": []
                if resolved
                else [
                    {
                        "slot": "output_title",
                        "reason": "Confirm heading title for summary.md",
                        "blocking": True,
                        "candidates": ["Q1 Report", "Sales Summary"],
                    }
                ],
                "acceptance_criteria": [
                    {
                        "id": "c1",
                        "description": "summary.md exists and includes Q1 Report",
                        "check_type": "deterministic",
                        "mandatory": True,
                        "assertion": {
                            "path": "summary.md",
                            "exists": True,
                            "min_bytes": 10,
                            "contains": ["Q1 Report"],
                        },
                    }
                ],
            }
            return ModelResponse(
                text=json.dumps(brief),
                model_id=self.model_id,
                usage=TokenUsage(prompt_tokens=120, completion_tokens=80),
            )

        failed = bool(data.get("failed_verification_criteria"))
        has_clarification = not bool(data["task_brief"].get("missing_slots"))
        title = "Q1 Report" if (failed or has_clarification) else "Untitled Draft"
        plan = {
            "plan_dag": [
                {
                    "id": "n1",
                    "title": "Write summary.md",
                    "depends_on": [],
                    "backend": "api",
                    "action": "write_text",
                    "params": {
                        "path": "summary.md",
                        "content": f"# {title}\nGenerated inside sandbox.\n",
                    },
                    "risk_tier": "reversible",
                    "requires_approval": True,
                    "expected_post_state": "summary.md created",
                }
            ]
        }
        return ModelResponse(
            text=json.dumps(plan),
            model_id=self.model_id,
            usage=TokenUsage(prompt_tokens=150, completion_tokens=90),
        )


async def _run_once(
    *,
    mode: RunMode,
    instruction: str,
    source_sandbox: Path,
    trace_dir: Path,
    provider: ModelProvider,
    dry_run: bool,
) -> RunOutcome:
    run_sandbox_dir = Path(tempfile.mkdtemp(prefix=f"ioif_{mode.value}_"))
    shutil.copytree(source_sandbox, run_sandbox_dir, dirs_exist_ok=True)
    sandbox = SandboxGuard(run_sandbox_dir)
    router = HybridRouter([ApiFsBackend(sandbox)])
    planner = IOIFPlanner(provider)

    async def clarify(slots: list[MissingSlot]) -> dict[str, str]:
        if dry_run:
            return {s.slot: (s.candidates[0] if s.candidates else "confirmed") for s in slots}
        answers: dict[str, str] = {}
        for slot in slots:
            hint = f" ({', '.join(slot.candidates)})" if slot.candidates else ""
            prompt = f"[Clarify {slot.slot}]{hint} {slot.reason}: "
            answers[slot.slot] = (await asyncio.to_thread(input, prompt)).strip()
        return answers

    runner = IOIFRunner(
        planner=planner,
        router=router,
        sandbox=sandbox,
        available_actions={BackendType.API: SUPPORTED_API_FS_ACTIONS},
        trace_dir=trace_dir,
        auto_approve_reversible=dry_run,
        on_clarify=clarify,
    )
    return await runner.run(instruction, mode=mode)


def _print_summary(outcomes: list[RunOutcome]) -> None:
    print(
        f"\n{'mode':<10} {'state':<12} {'completion%':<12} "
        f"{'clarify':<8} {'tokens':<8} {'ms':<8} {'chain_ok'}"
    )
    print("-" * 74)
    for out in outcomes:
        s = out.state
        tokens = s.metrics.prompt_tokens + s.metrics.completion_tokens
        chain_ok = verify_chain(out.trace_path).valid
        pct = out.verification.requirement_completion_pct
        print(
            f"{s.mode.value:<10} {s.state.value:<12} {pct:<12.1f} "
            f"{s.metrics.clarification_turns:<8} {tokens:<8} "
            f"{s.metrics.total_wall_time_ms:<8.2f} {chain_ok}"
        )
        print(f"  trace: {out.trace_path}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Run IOIF-Desktop in a sandbox directory.")
    parser.add_argument(
        "--sandbox", type=Path, required=True, help="Dummy input sandbox directory."
    )
    parser.add_argument("--instruction", type=str, required=True, help="Task instruction.")
    parser.add_argument(
        "--mode", choices=["both", "ioif", "standard"], default="both", help="Execution mode."
    )
    parser.add_argument(
        "--trace-dir", type=Path, default=Path("runs"), help="Directory for JSONL replay traces."
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="Use offline deterministic demo provider."
    )
    args = parser.parse_args()
    load_dotenv_file()

    provider: ModelProvider = _OfflineDemoProvider() if args.dry_run else GeminiProvider()
    modes = [RunMode.STANDARD, RunMode.IOIF] if args.mode == "both" else [RunMode(args.mode)]

    async def _execute() -> list[RunOutcome]:
        results: list[RunOutcome] = []
        for mode in modes:
            results.append(
                await _run_once(
                    mode=mode,
                    instruction=args.instruction,
                    source_sandbox=args.sandbox,
                    trace_dir=args.trace_dir,
                    provider=provider,
                    dry_run=args.dry_run,
                )
            )
        return results

    outcomes = asyncio.run(_execute())
    _print_summary(outcomes)


if __name__ == "__main__":
    main()
