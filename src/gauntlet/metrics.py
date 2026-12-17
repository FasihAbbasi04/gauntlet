"""Aggregate per-variant quality, cost and latency."""

from __future__ import annotations

import math
from dataclasses import dataclass, replace

from gauntlet.runner import CaseResult, RunResult


def percentile(values: list[float], q: float) -> float:
    """Linear-interpolated percentile (q in 0..100). Returns 0.0 for an empty list."""
    if not values:
        return 0.0
    s = sorted(values)
    if len(s) == 1:
        return s[0]
    pos = (len(s) - 1) * q / 100
    lo, hi = math.floor(pos), math.ceil(pos)
    return s[lo] + (s[hi] - s[lo]) * (pos - lo)


def wilson_interval(passed: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """95% Wilson score interval for a pass rate; honest on small test sets."""
    if n == 0:
        return (0.0, 0.0)
    p = passed / n
    denom = 1 + z**2 / n
    centre = (p + z**2 / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z**2 / (4 * n**2)) / denom
    return (max(0.0, centre - half), min(1.0, centre + half))


@dataclass(frozen=True)
class VariantSummary:
    variant: str
    model: str
    n: int
    passed: int
    errors: int
    pass_rate: float
    pass_rate_ci: tuple[float, float]
    cost_usd: float
    cost_per_1k_requests: float
    latency_p50_ms: float
    latency_p95_ms: float
    avg_output_tokens: float
    on_frontier: bool = False


@dataclass(frozen=True)
class TagSummary:
    tag: str
    variant: str
    n: int
    passed: int
    pass_rate: float


def mark_frontier(summaries: list[VariantSummary]) -> list[VariantSummary]:
    """Flag variants on the cost-quality Pareto frontier.

    A variant is dominated if another is at least as good on pass rate and at least as cheap,
    and strictly better on one of the two. Dominated variants are never the right choice.
    """

    def dominated(a: VariantSummary) -> bool:
        return any(
            b is not a
            and b.pass_rate >= a.pass_rate
            and b.cost_per_1k_requests <= a.cost_per_1k_requests
            and (b.pass_rate > a.pass_rate or b.cost_per_1k_requests < a.cost_per_1k_requests)
            for b in summaries
        )

    return [replace(s, on_frontier=not dominated(s)) for s in summaries]


def summarize_tags(run: RunResult) -> list[TagSummary]:
    out: list[TagSummary] = []
    tags = sorted({t for r in run.results for t in r.tags})
    for tag in tags:
        for v in run.config.variants:
            rows = [r for r in run.results if r.variant == v.name and tag in r.tags]
            passed = sum(1 for r in rows if r.passed)
            out.append(
                TagSummary(tag, v.name, len(rows), passed, passed / len(rows) if rows else 0.0)
            )
    return out


def summarize(run: RunResult) -> list[VariantSummary]:
    out: list[VariantSummary] = []
    for v in run.config.variants:
        rows: list[CaseResult] = [r for r in run.results if r.variant == v.name]
        ok = [r for r in rows if r.error is None]
        passed = sum(1 for r in rows if r.passed)
        cost = sum(r.cost_usd for r in ok)
        lat = [r.latency_ms for r in ok]
        out.append(
            VariantSummary(
                variant=v.name,
                model=v.model,
                n=len(rows),
                passed=passed,
                errors=len(rows) - len(ok),
                pass_rate=passed / len(rows) if rows else 0.0,
                pass_rate_ci=wilson_interval(passed, len(rows)),
                cost_usd=cost,
                cost_per_1k_requests=(cost / len(ok) * 1000) if ok else 0.0,
                latency_p50_ms=percentile(lat, 50),
                latency_p95_ms=percentile(lat, 95),
                avg_output_tokens=(sum(r.output_tokens for r in ok) / len(ok)) if ok else 0.0,
            )
        )
    return mark_frontier(out)
