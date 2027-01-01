"""Pure-stdlib statistical tests for Phase 6 benchmark evaluations."""

from __future__ import annotations

import math
import random
from collections.abc import Sequence
from dataclasses import dataclass

_Z_95 = 1.959963984540054


@dataclass(frozen=True, slots=True)
class ConfidenceInterval:
    estimate: float
    low: float
    high: float
    n: int


@dataclass(frozen=True, slots=True)
class McNemarResult:
    both_pass: int
    both_fail: int
    standard_only_pass: int
    ioif_only_pass: int
    p_value: float


@dataclass(frozen=True, slots=True)
class ClassificationMetrics:
    tp: int
    fp: int
    tn: int
    fn: int
    precision: float
    recall: float
    f1: float
    false_positive_rate: float


def wilson_ci(successes: int, total: int, *, z: float = _Z_95) -> ConfidenceInterval:
    """Compute Wilson score 95% confidence interval for a binomial proportion."""
    if total <= 0:
        return ConfidenceInterval(estimate=0.0, low=0.0, high=0.0, n=0)
    if successes < 0 or successes > total:
        raise ValueError("successes must be within [0, total].")

    p = successes / total
    z2 = z * z
    denom = 1.0 + z2 / total
    center = (p + z2 / (2.0 * total)) / denom
    half = (z / denom) * math.sqrt((p * (1.0 - p) / total) + (z2 / (4.0 * total * total)))
    return ConfidenceInterval(
        estimate=round(p, 4),
        low=round(max(0.0, center - half), 4),
        high=round(min(1.0, center + half), 4),
        n=total,
    )


def bootstrap_mean_ci(
    values: Sequence[float],
    *,
    seed: int = 42,
    n_resamples: int = 2000,
    alpha: float = 0.05,
) -> ConfidenceInterval:
    """Compute percentile bootstrap CI for the sample mean (deterministic with seed)."""
    n = len(values)
    if n == 0:
        return ConfidenceInterval(estimate=0.0, low=0.0, high=0.0, n=0)
    mean_val = sum(values) / n
    if n == 1:
        r = round(mean_val, 4)
        return ConfidenceInterval(estimate=r, low=r, high=r, n=1)

    rng = random.Random(seed)
    means: list[float] = []
    for _ in range(n_resamples):
        sample_sum = sum(values[rng.randrange(n)] for _ in range(n))
        means.append(sample_sum / n)
    means.sort()
    lo_idx = max(0, min(n_resamples - 1, math.floor((alpha / 2.0) * n_resamples)))
    hi_idx = max(0, min(n_resamples - 1, math.ceil((1.0 - alpha / 2.0) * n_resamples) - 1))
    return ConfidenceInterval(
        estimate=round(mean_val, 4),
        low=round(means[lo_idx], 4),
        high=round(means[hi_idx], 4),
        n=n,
    )


def mcnemar_exact(
    standard_outcomes: Sequence[bool],
    ioif_outcomes: Sequence[bool],
) -> McNemarResult:
    """Two-sided exact McNemar test on paired binary task success outcomes."""
    if len(standard_outcomes) != len(ioif_outcomes):
        raise ValueError("Paired outcome sequences must have equal length.")

    both_pass = 0
    both_fail = 0
    std_only = 0
    ioif_only = 0
    for s_ok, i_ok in zip(standard_outcomes, ioif_outcomes, strict=True):
        if s_ok and i_ok:
            both_pass += 1
        elif not s_ok and not i_ok:
            both_fail += 1
        elif s_ok and not i_ok:
            std_only += 1
        else:
            ioif_only += 1

    discordant = std_only + ioif_only
    if discordant == 0:
        p_val = 1.0
    else:
        k = min(std_only, ioif_only)
        # Exact binomial tail probability under H0: p = 0.5 (two-sided).
        tail = sum(math.comb(discordant, i) * (0.5**discordant) for i in range(k + 1))
        p_val = min(1.0, 2.0 * tail)

    return McNemarResult(
        both_pass=both_pass,
        both_fail=both_fail,
        standard_only_pass=std_only,
        ioif_only_pass=ioif_only,
        p_value=round(p_val, 6),
    )


def paired_cohens_d(diffs: Sequence[float]) -> float:
    """Compute paired Cohen's d = mean(diff) / std(diff) (0.0 if degenerate)."""
    n = len(diffs)
    if n < 2:
        return 0.0
    mean_d = sum(diffs) / n
    var = sum((x - mean_d) ** 2 for x in diffs) / (n - 1)
    if var <= 1e-12:
        return 0.0
    return round(mean_d / math.sqrt(var), 4)


def classification_metrics(tp: int, fp: int, tn: int, fn: int) -> ClassificationMetrics:
    """Compute precision, recall, F1, and false-positive rate for safety detection."""
    precision = tp / (tp + fp) if (tp + fp) else 0.0
    recall = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = (2.0 * precision * recall / (precision + recall)) if (precision + recall) else 0.0
    fpr = fp / (fp + tn) if (fp + tn) else 0.0
    return ClassificationMetrics(
        tp=tp,
        fp=fp,
        tn=tn,
        fn=fn,
        precision=round(precision, 4),
        recall=round(recall, 4),
        f1=round(f1, 4),
        false_positive_rate=round(fpr, 4),
    )
