from __future__ import annotations

import asyncio

from gauntlet.metrics import VariantSummary, mark_frontier, summarize_tags
from gauntlet.providers import EchoProvider
from gauntlet.report import compare, to_dict
from gauntlet.runner import run

from .conftest import make_config


def _s(name: str, rate: float, cost: float) -> VariantSummary:
    return VariantSummary(name, "m", 10, int(rate * 10), 0, rate, (0, 1), 0, cost, 0, 0, 0)


def test_frontier_excludes_dominated_variants() -> None:
    marked = {
        s.variant: s.on_frontier
        for s in mark_frontier(
            [
                _s("cheap-ok", 0.8, 0.1),
                _s("pricey-best", 0.95, 1.0),
                _s("pricey-worse", 0.7, 0.5),  # dominated by cheap-ok
                _s("tie", 0.8, 0.1),  # equal to cheap-ok: neither dominates
            ]
        )
    }
    assert marked == {"cheap-ok": True, "pricey-best": True, "pricey-worse": False, "tie": True}


def test_tag_summaries() -> None:
    cfg = make_config(
        tests=[
            {"id": "a", "vars": {"q": "x"}, "tags": ["billing"]},
            {"id": "b", "vars": {"q": "y"}, "tags": ["billing", "scope"]},
            {
                "id": "c",
                "vars": {"q": "z"},
                "tags": ["scope"],
                "checks": [{"type": "contains", "value": "nope"}],
            },
        ]
    )
    result = asyncio.run(run(cfg, EchoProvider()))
    rows = {(t.tag, t.variant): t for t in summarize_tags(result)}
    assert rows[("billing", "good")].pass_rate == 1.0
    assert rows[("scope", "good")].n == 2
    assert rows[("scope", "good")].passed == 1


def test_compare_reports_cost_and_latency_deltas() -> None:
    answers = {"m/good": "Plus is $4. Refunds within 30 days.", "m/bad": "no"}
    base = to_dict(asyncio.run(run(make_config(), EchoProvider(answers))))
    cur_cfg = make_config(
        variants=[
            {"name": "good", "model": "m/good", "prompt": "Q: {{q}}"},
            {"name": "new", "model": "m/new", "prompt": "Q: {{q}}"},
        ]
    )
    cur = to_dict(asyncio.run(run(cur_cfg, EchoProvider(answers, price_per_1k_tokens=0.002))))
    diff = compare(base, cur)
    good = next(v for v in diff["variants"] if v["variant"] == "good")
    assert good["pass_rate_delta"] == 0
    assert good["cost_per_1k_delta"] > 0
    assert diff["new_variants"] == ["new"]
