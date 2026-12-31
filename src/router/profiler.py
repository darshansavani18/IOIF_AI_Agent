"""Per-backend latency, token, and fast-path profiler for Phase 5/6 benchmarks."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True, slots=True)
class StepTimingSample:
    backend: str
    action: str
    latency_ms: float
    ok: bool
    fast_path: bool = False
    anchor_cache_hit: bool = False
    tokens: int = 0


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return round(sorted_vals[0], 2)
    rank = (pct / 100.0) * (len(sorted_vals) - 1)
    lo = math.floor(rank)
    hi = math.ceil(rank)
    if lo == hi:
        return round(sorted_vals[lo], 2)
    frac = rank - lo
    return round(sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * frac, 2)


@dataclass
class LatencyProfiler:
    """Aggregates backend timings, success rates, and speed-up metrics."""

    _samples: list[StepTimingSample] = field(default_factory=list)

    def record(
        self,
        *,
        backend: str,
        action: str,
        latency_ms: float,
        ok: bool,
        fast_path: bool = False,
        anchor_cache_hit: bool = False,
        tokens: int = 0,
    ) -> None:
        self._samples.append(
            StepTimingSample(
                backend=backend,
                action=action,
                latency_ms=max(0.0, float(latency_ms)),
                ok=ok,
                fast_path=fast_path,
                anchor_cache_hit=anchor_cache_hit,
                tokens=max(0, int(tokens)),
            )
        )

    @property
    def sample_count(self) -> int:
        return len(self._samples)

    def backend_stats(self) -> dict[str, dict[str, Any]]:
        grouped: dict[str, list[StepTimingSample]] = {}
        for s in self._samples:
            grouped.setdefault(s.backend, []).append(s)

        out: dict[str, dict[str, Any]] = {}
        for backend, items in sorted(grouped.items()):
            lats = sorted(i.latency_ms for i in items)
            ok_count = sum(1 for i in items if i.ok)
            out[backend] = {
                "count": len(items),
                "ok_rate": round(ok_count / len(items), 4),
                "mean_ms": round(sum(lats) / len(lats), 2),
                "p50_ms": _percentile(lats, 50.0),
                "p95_ms": _percentile(lats, 95.0),
                "max_ms": round(lats[-1], 2),
                "total_tokens": sum(i.tokens for i in items),
            }
        return out

    def summary(self) -> dict[str, Any]:
        total = len(self._samples)
        if total == 0:
            return {
                "total_steps": 0,
                "ok_rate": 0.0,
                "fast_path_rate": 0.0,
                "anchor_cache_hit_rate": 0.0,
                "p50_ms": 0.0,
                "p95_ms": 0.0,
                "total_tokens": 0,
                "per_backend": {},
            }
        all_lats = sorted(s.latency_ms for s in self._samples)
        ok_count = sum(1 for s in self._samples if s.ok)
        fp_count = sum(1 for s in self._samples if s.fast_path)
        cache_count = sum(1 for s in self._samples if s.anchor_cache_hit)
        return {
            "total_steps": total,
            "ok_rate": round(ok_count / total, 4),
            "fast_path_rate": round(fp_count / total, 4),
            "anchor_cache_hit_rate": round(cache_count / total, 4),
            "p50_ms": _percentile(all_lats, 50.0),
            "p95_ms": _percentile(all_lats, 95.0),
            "total_tokens": sum(s.tokens for s in self._samples),
            "per_backend": self.backend_stats(),
        }

    def to_markdown(self) -> str:
        s = self.summary()
        lines = [
            "### Latency & Grounding Profile",
            f"- Steps: `{s['total_steps']}` | OK: `{s['ok_rate'] * 100:.1f}%` | "
            f"Fast-Path: `{s['fast_path_rate'] * 100:.1f}%` | "
            f"p50: `{s['p50_ms']} ms` | p95: `{s['p95_ms']} ms`",
            "",
            "| Backend | Steps | OK % | Mean ms | p50 ms | p95 ms | Tokens |",
            "|---|---:|---:|---:|---:|---:|---:|",
        ]
        for backend, b in s["per_backend"].items():
            lines.append(
                f"| `{backend}` | {b['count']} | {b['ok_rate'] * 100:.1f}% | "
                f"{b['mean_ms']} | {b['p50_ms']} | {b['p95_ms']} | {b['total_tokens']} |"
            )
        return "\n".join(lines)
