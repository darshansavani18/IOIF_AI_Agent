"""Async LLM interpreter & DAG planner speaking the IOIF schema contract."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from typing import Any

from ioif.errors import IOIFError
from ioif.fsm import validate_dag
from ioif.models import (
    ActionNode,
    BackendType,
    ClarificationTurn,
    TaskBrief,
    VerificationResultItem,
)
from providers.base import ModelProvider, ModelRequest, TokenUsage

_FENCE_RE = re.compile(r"^```(?:json)?\s*\n?(.*?)\n?```$", re.DOTALL | re.IGNORECASE)

_INTERPRET_SYSTEM = (
    "You are the IOIF intent interpreter for a sandboxed Windows desktop agent. "
    "Return ONLY a single valid JSON object matching this TaskBrief shape:\n"
    "{\n"
    '  "goal_summary": "string",\n'
    '  "inputs": ["relative/path"],\n'
    '  "outputs": [\n'
    '    {"name": "string", "format": "md|csv|json|txt", "target_path": "relative/path"}\n'
    "  ],\n"
    '  "constraints": ["string"],\n'
    '  "missing_slots": [\n'
    '    {"slot": "string", "reason": "string", "blocking": true|false, "candidates": ["..."]}\n'
    "  ],\n"
    '  "acceptance_criteria": [\n'
    '    {"id": "c1", "description": "string", "check_type": "deterministic|semantic", '
    '"mandatory": true, "assertion": {"path": "relative/path", "exists": true, '
    '"min_bytes": 1, "contains": ["..."]}}\n'
    "  ]\n"
    "}\n"
    "Rules:\n"
    "- Mark a missing_slot as blocking=true ONLY when target file, destination path, "
    "or destructive target is genuinely ambiguous.\n"
    "- Prefer deterministic acceptance_criteria using relative paths inside the sandbox.\n"
    "- Never output paths outside the sandbox (no '..', no drive letters)."
)

_PLAN_SYSTEM = (
    "You are the IOIF slow-path DAG planner for a sandboxed Windows desktop agent. "
    "Return ONLY a single valid JSON object with key 'plan_dag' containing a list of "
    "ActionNode objects:\n"
    "{\n"
    '  "plan_dag": [\n'
    "    {\n"
    '      "id": "n1",\n'
    '      "title": "short step title",\n'
    '      "depends_on": [],\n'
    '      "backend": "api|cdp|uia|vision",\n'
    '      "action": "supported_action_name",\n'
    '      "params": {"path": "relative/path"},\n'
    '      "risk_tier": "read_only|reversible|irreversible",\n'
    '      "requires_approval": false,\n'
    '      "expected_post_state": "string",\n'
    '      "rollback_hint": null,\n'
    '      "max_retries": 2\n'
    "    }\n"
    "  ]\n"
    "}\n"
    "Rules:\n"
    "- Prefer backend priority: api -> cdp -> uia -> vision.\n"
    "- Use ONLY actions listed under available_actions.\n"
    "- Set risk_tier='irreversible' for delete/destructive actions (requires_approval=true).\n"
    "- All file paths MUST be relative paths inside the sandbox "
    "(no '..', no absolute system paths).\n"
    "- Ensure depends_on forms a valid acyclic DAG."
)


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    text = raw_text.strip()
    match = _FENCE_RE.match(text)
    if match:
        text = match.group(1).strip()
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise IOIFError(f"Model returned invalid JSON: {exc}") from exc
    if not isinstance(parsed, dict):
        raise IOIFError(f"Expected JSON object from model, got {type(parsed).__name__}.")
    return parsed


class IOIFPlanner:
    """Wraps any ModelProvider to emit validated TaskBrief and ActionNode DAG objects."""

    def __init__(self, provider: ModelProvider, *, temperature: float = 0.0) -> None:
        self._provider = provider
        self._temperature = temperature

    @property
    def model_id(self) -> str:
        return self._provider.model_id

    async def interpret(
        self,
        raw_instruction: str,
        *,
        workspace_listing: Sequence[str] = (),
        clarifications: Sequence[ClarificationTurn] = (),
    ) -> tuple[TaskBrief, TokenUsage]:
        payload: dict[str, Any] = {
            "instruction": raw_instruction,
            "workspace_files": list(workspace_listing),
            "resolved_clarifications": [
                {"slot": c.slot, "question": c.question, "answer": c.answer}
                for c in clarifications
                if c.resolved
            ],
        }
        response = await self._provider.generate(
            ModelRequest(
                prompt=json.dumps(payload, indent=2, ensure_ascii=False),
                system_instruction=_INTERPRET_SYSTEM,
                json_mode=True,
                temperature=self._temperature,
            )
        )
        data = _extract_json_object(response.text)
        try:
            brief = TaskBrief.model_validate(data)
        except Exception as exc:
            raise IOIFError(f"Model TaskBrief failed validation: {exc}") from exc
        return brief, response.usage

    async def plan(
        self,
        brief: TaskBrief,
        *,
        available_actions: Mapping[BackendType, frozenset[str]],
        workspace_listing: Sequence[str] = (),
        failed_criteria: Sequence[VerificationResultItem] = (),
        completed_node_ids: Sequence[str] = (),
        steering_note: str | None = None,
    ) -> tuple[list[ActionNode], TokenUsage]:
        payload: dict[str, Any] = {
            "task_brief": brief.model_dump(mode="json", exclude_none=True),
            "available_actions": {
                backend.value: sorted(actions) for backend, actions in available_actions.items()
            },
            "workspace_files": list(workspace_listing),
        }
        if failed_criteria:
            payload["failed_verification_criteria"] = [
                r.model_dump(mode="json") for r in failed_criteria
            ]
        if completed_node_ids:
            payload["already_completed_node_ids"] = list(completed_node_ids)
        if steering_note:
            payload["steering_note"] = steering_note

        response = await self._provider.generate(
            ModelRequest(
                prompt=json.dumps(payload, indent=2, ensure_ascii=False),
                system_instruction=_PLAN_SYSTEM,
                json_mode=True,
                temperature=self._temperature,
            )
        )
        data = _extract_json_object(response.text)
        raw_nodes = data.get("plan_dag")
        if not isinstance(raw_nodes, list):
            raise IOIFError("Planner response JSON must include a 'plan_dag' list.")
        try:
            nodes = [ActionNode.model_validate(item) for item in raw_nodes]
        except Exception as exc:
            raise IOIFError(f"Model ActionNode failed validation: {exc}") from exc
        validate_dag(nodes, known_ids=completed_node_ids)
        return nodes, response.usage
