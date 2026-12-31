"""Tier-2 rubric-grounded semantic verifier composing with Tier-1 DeterministicVerifier."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass

from ioif.fsm import PathGuard
from ioif.models import (
    AcceptanceCriterion,
    CheckType,
    CriterionVerdict,
    TaskBrief,
    VerificationReport,
    VerificationResultItem,
)
from ioif.verifier import DeterministicVerifier
from providers.base import ModelProvider, ModelRequest, TokenUsage

_FENCE_RE = re.compile(r"^```(?:json)?\s*\n?(.*?)\n?```$", re.DOTALL | re.IGNORECASE)

_SEMANTIC_SYSTEM = (
    "You are the IOIF Tier-2 rubric verifier. Compare the extracted artifact text against the "
    "criterion. Return ONLY a valid JSON object:\n"
    '{"verdict": "pass"|"fail"|"uncertain", "evidence": "direct cited quote or factual reason"}\n'
    "Rules:\n"
    "- Never return bare praise like 'looks good'. "
    "Always cite concrete evidence from the artifact.\n"
    "- If the artifact is missing or ambiguous, return verdict='uncertain'."
)


@dataclass(frozen=True, slots=True)
class TwoTierResult:
    report: VerificationReport
    usage: TokenUsage


class SemanticVerifier:
    """Evaluates CheckType.SEMANTIC criteria via a ModelProvider with cited evidence."""

    def __init__(
        self,
        provider: ModelProvider,
        sandbox: PathGuard,
        *,
        max_artifact_chars: int = 8000,
    ) -> None:
        self._provider = provider
        self._sandbox = sandbox
        self._max_artifact_chars = max_artifact_chars

    async def evaluate(
        self, criterion: AcceptanceCriterion
    ) -> tuple[VerificationResultItem, TokenUsage]:
        spec = criterion.assertion or {}
        raw_path = spec.get("path")
        snippet = ""
        if isinstance(raw_path, str) and raw_path.strip():
            try:
                target = self._sandbox.ensure_within(raw_path)
                if target.exists() and target.is_file():
                    snippet = target.read_text(encoding="utf-8")[: self._max_artifact_chars]
                else:
                    return (
                        VerificationResultItem(
                            criterion_id=criterion.id,
                            verdict=CriterionVerdict.FAIL,
                            evidence=f"Target artifact missing: {raw_path}",
                        ),
                        TokenUsage(),
                    )
            except Exception as exc:
                return (
                    VerificationResultItem(
                        criterion_id=criterion.id,
                        verdict=CriterionVerdict.FAIL,
                        evidence=f"Sandbox check failed: {exc}",
                    ),
                    TokenUsage(),
                )
        elif isinstance(spec.get("text"), str):
            snippet = spec["text"][: self._max_artifact_chars]
        else:
            return (
                VerificationResultItem(
                    criterion_id=criterion.id,
                    verdict=CriterionVerdict.UNCERTAIN,
                    evidence="Semantic criterion missing 'path' or 'text' in assertion.",
                ),
                TokenUsage(),
            )

        payload = {"criterion": criterion.description, "artifact_excerpt": snippet}
        response = await self._provider.generate(
            ModelRequest(
                prompt=json.dumps(payload, indent=2, ensure_ascii=False),
                system_instruction=_SEMANTIC_SYSTEM,
                json_mode=True,
                temperature=0.0,
            )
        )
        item = self._parse_response(criterion.id, response.text)
        return item, response.usage

    @staticmethod
    def _parse_response(criterion_id: str, raw_text: str) -> VerificationResultItem:
        text = raw_text.strip()
        match = _FENCE_RE.match(text)
        if match:
            text = match.group(1).strip()
        try:
            data = json.loads(text)
            raw_verdict = str(data.get("verdict", "uncertain")).lower().strip()
            evidence = str(data.get("evidence", "")).strip()
        except Exception:
            return VerificationResultItem(
                criterion_id=criterion_id,
                verdict=CriterionVerdict.UNCERTAIN,
                evidence="Malformed JSON returned by Tier-2 semantic verifier.",
            )

        if raw_verdict not in {"pass", "fail", "uncertain"} or not evidence:
            return VerificationResultItem(
                criterion_id=criterion_id,
                verdict=CriterionVerdict.UNCERTAIN,
                evidence="Semantic verifier omitted valid verdict or cited evidence.",
            )
        return VerificationResultItem(
            criterion_id=criterion_id,
            verdict=CriterionVerdict(raw_verdict),
            evidence=evidence,
        )


class TwoTierVerifier:
    """Runs Tier-1 deterministic checks first, then Tier-2 semantic checks on remaining items."""

    def __init__(
        self,
        sandbox: PathGuard,
        *,
        semantic_provider: ModelProvider | None = None,
    ) -> None:
        self._tier1 = DeterministicVerifier(sandbox)
        self._tier2 = SemanticVerifier(semantic_provider, sandbox) if semantic_provider else None

    async def verify(self, brief: TaskBrief, *, verify_loop: int = 0) -> TwoTierResult:
        base_report = self._tier1.verify(brief, verify_loop=verify_loop)
        prompt_tokens = 0
        completion_tokens = 0
        cost = 0.0

        results: list[VerificationResultItem] = list(base_report.results)
        if self._tier2 is not None:
            by_id = {c.id: c for c in brief.acceptance_criteria}
            for idx, item in enumerate(results):
                criterion = by_id[item.criterion_id]
                if criterion.check_type == CheckType.SEMANTIC:
                    eval_item, usage = await self._tier2.evaluate(criterion)
                    results[idx] = eval_item
                    prompt_tokens += usage.prompt_tokens
                    completion_tokens += usage.completion_tokens
                    cost += usage.estimated_cost_usd

        report = _rebuild_report(brief.acceptance_criteria, results, verify_loop=verify_loop)
        return TwoTierResult(
            report=report,
            usage=TokenUsage(
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                estimated_cost_usd=cost,
            ),
        )


def _rebuild_report(
    criteria: Sequence[AcceptanceCriterion],
    results: Sequence[VerificationResultItem],
    *,
    verify_loop: int,
) -> VerificationReport:
    if not criteria:
        return VerificationReport(
            ran=True,
            verify_loop=verify_loop,
            overall_pass=True,
            requirement_completion_pct=100.0,
            results=[],
        )
    verdict_by_id = {r.criterion_id: r.verdict for r in results}
    mandatory = [c for c in criteria if c.mandatory]
    pool = mandatory if mandatory else criteria
    passed = sum(1 for c in pool if verdict_by_id.get(c.id) == CriterionVerdict.PASS)
    pct = round((passed / len(pool)) * 100.0, 2)
    return VerificationReport(
        ran=True,
        verify_loop=verify_loop,
        overall_pass=(passed == len(pool)),
        requirement_completion_pct=pct,
        results=list(results),
    )
