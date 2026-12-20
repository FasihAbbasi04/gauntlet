"""Run every test case against every variant, concurrently, with caching and a cost cap."""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from gauntlet.cache import ResponseCache, cache_key
from gauntlet.config import ModelSpec, RunConfig, TestCase, Variant
from gauntlet.judge import judge_check_name, judge_messages, parse_verdict
from gauntlet.providers import Completion, Provider, ProviderError, ProviderRouter
from gauntlet.scorers import CheckResult, run_check

_VAR = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")


class TemplateError(ValueError):
    pass


def render(template: str, variables: dict[str, Any]) -> str:
    """Fill `{{name}}` placeholders. Single braces are left alone so JSON examples are safe."""

    def sub(m: re.Match[str]) -> str:
        key = m.group(1)
        if key not in variables:
            raise TemplateError(f"missing variable {key!r}")
        return str(variables[key])

    return _VAR.sub(sub, template)


@dataclass
class CaseResult:
    test_id: str
    variant: str
    tags: list[str]
    prompt: str
    output: str = ""
    checks: list[CheckResult] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0
    cost_usd: float = 0.0
    judge_cost_usd: float = 0.0
    judge_reason: str = ""
    latency_ms: float = 0.0
    cached: bool = False
    error: str | None = None

    @property
    def passed(self) -> bool:
        return self.error is None and all(c.passed for c in self.checks)


@dataclass
class RunResult:
    config: RunConfig
    results: list[CaseResult]
    started_at: str
    duration_s: float
    spent_usd: float
    budget_exceeded: bool = False


class _Budget:
    def __init__(self, limit: float | None) -> None:
        self.limit = limit
        self.spent = 0.0
        self.exceeded = False

    def allow(self) -> bool:
        if self.limit is not None and self.spent >= self.limit:
            self.exceeded = True
            return False
        return True


def price(variant: ModelSpec, c: Completion) -> float:
    """Cost of a call: the provider's reported cost, or the variant's prices if it sets them."""
    if variant.input_price_per_mtok is None and variant.output_price_per_mtok is None:
        return c.cost_usd
    pin = variant.input_price_per_mtok or 0.0
    pout = variant.output_price_per_mtok or 0.0
    return (c.input_tokens * pin + (c.output_tokens + c.reasoning_tokens) * pout) / 1_000_000


def _messages(variant: Variant, prompt: str) -> list[dict[str, str]]:
    msgs: list[dict[str, str]] = []
    if variant.system:
        msgs.append({"role": "system", "content": variant.system})
    msgs.append({"role": "user", "content": prompt})
    return msgs


async def _run_one(
    variant: Variant,
    test: TestCase,
    config: RunConfig,
    provider: Provider | ProviderRouter,
    cache: ResponseCache | None,
    budget: _Budget,
    sem: asyncio.Semaphore,
) -> CaseResult:
    result = CaseResult(test_id=test.id, variant=variant.name, tags=test.tags, prompt="")
    try:
        result.prompt = render(variant.prompt, test.vars)
    except TemplateError as exc:
        result.error = str(exc)
        return result

    messages = _messages(variant, result.prompt)
    completion, cached, error = await call_model(variant, messages, provider, cache, budget, sem)
    if completion is None:
        result.error = error
        return result
    result.cached = cached

    result.output = completion.text
    result.input_tokens = completion.input_tokens
    result.output_tokens = completion.output_tokens
    result.reasoning_tokens = completion.reasoning_tokens
    result.cost_usd = price(variant, completion)
    result.latency_ms = completion.latency_ms
    result.checks = [run_check(c, completion.text) for c in [*config.default_checks, *test.checks]]

    judge = config.judge
    if judge and test.rubric:
        name = judge_check_name(judge)
        if not judge.always and not all(c.passed for c in result.checks):
            return result  # already failed on a rule; skip the paid opinion
        jm = judge_messages(result.prompt, completion.text, test.rubric, judge.rubric_first)
        jc, _, jerr = await call_model(judge, jm, provider, cache, budget, sem)
        if jc is None:
            result.checks.append(CheckResult(name, False, f"judge error: {jerr}"))
            return result
        result.judge_cost_usd = price(judge, jc)
        verdict = parse_verdict(jc.text)
        result.judge_reason = verdict.reason
        result.checks.append(CheckResult(name, bool(verdict.passed), verdict.reason))
    return result


async def call_model(
    spec: ModelSpec,
    messages: list[dict[str, str]],
    provider: Provider | ProviderRouter,
    cache: ResponseCache | None,
    budget: _Budget,
    sem: asyncio.Semaphore,
) -> tuple[Completion | None, bool, str]:
    """Call a model through the cache and budget. Returns (completion, cached, error)."""
    key = cache_key(spec.model, messages, spec.temperature, spec.max_tokens, spec.provider)
    hit = cache.get(key) if cache else None
    if hit is not None:
        return hit, True, ""
    async with sem:
        if not budget.allow():
            return None, False, "skipped: cost budget reached"
        try:
            p = provider.get(spec.provider) if isinstance(provider, ProviderRouter) else provider
            completion = await p.complete(spec.model, messages, spec.temperature, spec.max_tokens)
        except ProviderError as exc:
            return None, False, f"provider error: {exc}"
    budget.spent += price(spec, completion)
    if cache:
        cache.put(key, completion)
    return completion, False, ""


async def run(
    config: RunConfig,
    provider: Provider | ProviderRouter,
    cache: ResponseCache | None = None,
    on_result: Callable[[CaseResult], None] | None = None,
) -> RunResult:
    started = datetime.now(UTC).isoformat(timespec="seconds")
    t0 = time.perf_counter()
    budget = _Budget(config.max_cost_usd)
    sem = asyncio.Semaphore(max(1, config.concurrency))

    async def tracked(v: Variant, t: TestCase) -> CaseResult:
        r = await _run_one(v, t, config, provider, cache, budget, sem)
        if on_result:
            on_result(r)
        return r

    results = await asyncio.gather(*(tracked(v, t) for v in config.variants for t in config.tests))
    return RunResult(
        config=config,
        results=list(results),
        started_at=started,
        duration_s=time.perf_counter() - t0,
        spent_usd=budget.spent,
        budget_exceeded=budget.exceeded,
    )
