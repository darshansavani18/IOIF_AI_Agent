"""Two-tier IOIF post-condition verifier (Tier 1 deterministic implemented)."""

from __future__ import annotations

import csv
import json
import re
from pathlib import Path
from typing import Any

from ioif.fsm import PathGuard
from ioif.models import (
    AcceptanceCriterion,
    CheckType,
    CriterionVerdict,
    TaskBrief,
    VerificationReport,
    VerificationResultItem,
)


class DeterministicVerifier:
    """Evaluates Tier-1 deterministic acceptance criteria inside a PathGuard/SandboxGuard."""

    def __init__(self, sandbox: PathGuard) -> None:
        self._sandbox = sandbox

    def verify(self, brief: TaskBrief, *, verify_loop: int = 0) -> VerificationReport:
        criteria = brief.acceptance_criteria
        if not criteria:
            return VerificationReport(
                ran=True,
                verify_loop=verify_loop,
                overall_pass=True,
                requirement_completion_pct=100.0,
                results=[],
            )

        results = [self._check_one(criterion) for criterion in criteria]
        verdict_by_id = {r.criterion_id: r.verdict for r in results}

        mandatory = [c for c in criteria if c.mandatory]
        target_pool = mandatory if mandatory else criteria
        passed = sum(1 for c in target_pool if verdict_by_id[c.id] == CriterionVerdict.PASS)
        pct = round((passed / len(target_pool)) * 100.0, 2)
        overall_pass = passed == len(target_pool)

        return VerificationReport(
            ran=True,
            verify_loop=verify_loop,
            overall_pass=overall_pass,
            requirement_completion_pct=pct,
            results=results,
        )

    def _check_one(self, criterion: AcceptanceCriterion) -> VerificationResultItem:
        if criterion.check_type == CheckType.SEMANTIC:
            return VerificationResultItem(
                criterion_id=criterion.id,
                verdict=CriterionVerdict.UNCERTAIN,
                evidence="No Tier-2 semantic evaluator configured.",
            )

        spec = criterion.assertion or {}
        raw_path = spec.get("path")
        if not isinstance(raw_path, (str, Path)):
            return VerificationResultItem(
                criterion_id=criterion.id,
                verdict=CriterionVerdict.UNCERTAIN,
                evidence="Deterministic assertion missing 'path'.",
            )

        try:
            target = self._sandbox.ensure_within(raw_path)
        except Exception as exc:
            return VerificationResultItem(
                criterion_id=criterion.id,
                verdict=CriterionVerdict.FAIL,
                evidence=f"Sandbox check failed: {exc}",
            )

        failures: list[str] = []
        notes: list[str] = []
        exists = target.exists()

        if "exists" in spec:
            want = bool(spec["exists"])
            if exists != want:
                failures.append(f"exists={exists} (expected {want})")
            else:
                notes.append(f"exists={exists}")

        if exists and target.is_file():
            size = target.stat().st_size
            self._check_file_stats(target, size, spec, failures, notes)
            text_cache: str | None = None
            if any(k in spec for k in ("contains", "not_contains", "regex")):
                text_cache = target.read_text(encoding="utf-8")
                self._check_text_assertions(text_cache, spec, failures, notes)
            if "json_keys" in spec:
                self._check_json_keys(target, text_cache, spec["json_keys"], failures, notes)
            if "csv_columns" in spec or "min_csv_rows" in spec:
                self._check_csv(target, spec, failures, notes)
        elif not exists and any(
            k in spec
            for k in (
                "min_bytes",
                "max_bytes",
                "contains",
                "not_contains",
                "regex",
                "json_keys",
                "csv_columns",
                "min_csv_rows",
            )
        ):
            failures.append(f"file missing: {raw_path}")

        if failures:
            return VerificationResultItem(
                criterion_id=criterion.id,
                verdict=CriterionVerdict.FAIL,
                evidence="; ".join(failures),
            )
        evidence = "; ".join(notes) if notes else f"Verified {raw_path}"
        return VerificationResultItem(
            criterion_id=criterion.id,
            verdict=CriterionVerdict.PASS,
            evidence=evidence,
        )

    @staticmethod
    def _check_file_stats(
        target: Path,
        size: int,
        spec: dict[str, Any],
        failures: list[str],
        notes: list[str],
    ) -> None:
        if "min_bytes" in spec:
            min_b = int(spec["min_bytes"])
            if size < min_b:
                failures.append(f"size={size}B < min_bytes={min_b}B")
            else:
                notes.append(f"size={size}B")
        if "max_bytes" in spec:
            max_b = int(spec["max_bytes"])
            if size > max_b:
                failures.append(f"size={size}B > max_bytes={max_b}B")
        if "extension" in spec:
            want_ext = str(spec["extension"]).lower()
            if not want_ext.startswith("."):
                want_ext = "." + want_ext
            if target.suffix.lower() != want_ext:
                failures.append(f"extension={target.suffix.lower()!r} (expected {want_ext!r})")
            else:
                notes.append(f"extension={want_ext}")

    @staticmethod
    def _check_text_assertions(
        text: str,
        spec: dict[str, Any],
        failures: list[str],
        notes: list[str],
    ) -> None:
        if "contains" in spec:
            items = spec["contains"] if isinstance(spec["contains"], list) else [spec["contains"]]
            for needle in items:
                s = str(needle)
                if s not in text:
                    failures.append(f"missing substring {s!r}")
            if not any(f.startswith("missing substring") for f in failures):
                notes.append(f"contains {len(items)} term(s)")

        if "not_contains" in spec:
            items = (
                spec["not_contains"]
                if isinstance(spec["not_contains"], list)
                else [spec["not_contains"]]
            )
            for needle in items:
                s = str(needle)
                if s in text:
                    failures.append(f"forbidden substring present {s!r}")

        if "regex" in spec:
            pattern = str(spec["regex"])
            if re.search(pattern, text) is None:
                failures.append(f"regex {pattern!r} did not match")
            else:
                notes.append("regex matched")

    @staticmethod
    def _check_json_keys(
        target: Path,
        text_cache: str | None,
        expected_keys: Any,
        failures: list[str],
        notes: list[str],
    ) -> None:
        try:
            raw = text_cache if text_cache is not None else target.read_text(encoding="utf-8")
            parsed = json.loads(raw)
        except Exception as exc:
            failures.append(f"invalid JSON: {exc}")
            return
        if not isinstance(parsed, dict):
            failures.append("JSON root is not an object")
            return
        missing = [str(k) for k in expected_keys if k not in parsed]
        if missing:
            failures.append(f"missing JSON keys: {missing}")
        else:
            notes.append(f"JSON keys present ({len(expected_keys)})")

    @staticmethod
    def _check_csv(
        target: Path,
        spec: dict[str, Any],
        failures: list[str],
        notes: list[str],
    ) -> None:
        with target.open("r", encoding="utf-8", newline="") as fh:
            reader = csv.DictReader(fh)
            columns = list(reader.fieldnames or [])
            rows = sum(1 for _ in reader)

        if "csv_columns" in spec:
            missing = [str(c) for c in spec["csv_columns"] if c not in columns]
            if missing:
                failures.append(f"missing CSV columns: {missing}")
            else:
                notes.append(f"CSV columns ok ({len(spec['csv_columns'])})")
        if "min_csv_rows" in spec:
            min_r = int(spec["min_csv_rows"])
            if rows < min_r:
                failures.append(f"csv_rows={rows} < min_csv_rows={min_r}")
            else:
                notes.append(f"csv_rows={rows}")
