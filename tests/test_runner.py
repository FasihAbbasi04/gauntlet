from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from gauntlet.cache import ResponseCache
from gauntlet.metrics import percentile, summarize, wilson_interval
from gauntlet.providers import Completion, EchoProvider, ProviderError
from gauntlet.runner import TemplateError, render, run

from .conftest import make_config

ANSWERS = {"m/good": "Plus is $4. Refunds within 30 days.", "m/bad": "I don't know."}


def test_render_fills_double_braces_and_keeps_json() -> None:
    assert render('Say {{x}} as {"k": 1}', {"x": "hi"}) == 'Say hi as {"k": 1}'


def test_render_missing_variable() -> None:
    with pytest.raises(TemplateError, match="'y'"):
        render("{{ y }}", {})


def test_run_scores_each_variant() -> None:
    result = asyncio.run(run(make_config(), EchoProvider(ANSWERS)))
    summary = {s.variant: s for s in summarize(result)}
    assert summary["good"].pass_rate == 1.0
    assert summary["bad"].pass_rate == 0.0
    assert summary["good"].n == 2
    assert result.spent_usd > 0


def test_missing_var_is_a_case_error_not_a_crash() -> None:
    cfg = make_config(tests=[{"id": "t1", "vars": {}}])
    result = asyncio.run(run(cfg, EchoProvider(ANSWERS)))
    assert all(r.error and "missing variable" in r.error for r in result.results)
    assert summarize(result)[0].errors == 1


def test_cache_makes_second_run_free(tmp_path: Path) -> None:
    cache = ResponseCache(tmp_path / "c.sqlite")
    first = asyncio.run(run(make_config(), EchoProvider(ANSWERS), cache))
    second = asyncio.run(run(make_config(), EchoProvider(ANSWERS), cache))
    assert first.spent_usd > 0
    assert second.spent_usd == 0
    assert all(r.cached for r in second.results)
    assert [r.output for r in first.results] == [r.output for r in second.results]


def test_budget_stops_new_calls() -> None:
    cfg = make_config(concurrency=1, max_cost_usd=1e-9)
    result = asyncio.run(run(cfg, EchoProvider(ANSWERS)))
    skipped = [r for r in result.results if r.error and "budget" in r.error]
    assert result.budget_exceeded
    assert len(skipped) == len(result.results) - 1


class FailingProvider:
    async def complete(self, *args: object, **kwargs: object) -> Completion:
        raise ProviderError("HTTP 500")

    async def aclose(self) -> None:
        return None


def test_provider_errors_are_recorded() -> None:
    result = asyncio.run(run(make_config(), FailingProvider()))
    assert all(r.error == "provider error: HTTP 500" for r in result.results)
    assert not any(r.passed for r in result.results)


def test_percentile() -> None:
    assert percentile([], 95) == 0.0
    assert percentile([7.0], 95) == 7.0
    assert percentile([1, 2, 3, 4, 5], 50) == 3
    assert percentile(list(range(1, 101)), 95) == pytest.approx(95.05)


def test_wilson_interval_bounds() -> None:
    lo, hi = wilson_interval(10, 10)
    assert hi == 1.0 and 0.6 < lo < 0.75
    assert wilson_interval(0, 0) == (0.0, 0.0)


def test_price_uses_variant_prices_and_bills_thinking_as_output() -> None:
    from gauntlet.config import Variant
    from gauntlet.runner import price

    c = Completion(
        "x", input_tokens=1000, output_tokens=100, cost_usd=0.5, latency_ms=1, reasoning_tokens=900
    )
    reported = Variant(name="a", model="m", prompt="p")
    priced = Variant(
        name="b", model="m", prompt="p", input_price_per_mtok=1.5, output_price_per_mtok=9.0
    )
    assert price(reported, c) == 0.5
    assert price(priced, c) == pytest.approx((1000 * 1.5 + 1000 * 9.0) / 1e6)
