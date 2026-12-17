from __future__ import annotations

import asyncio

import httpx
import pytest
import respx

from gauntlet.providers import OPENROUTER_URL, OpenRouterProvider, ProviderError

OK = {
    "choices": [{"message": {"content": "hello"}}],
    "usage": {"prompt_tokens": 12, "completion_tokens": 3, "cost": 0.00042},
}


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fast(_: float) -> None:
        return None

    monkeypatch.setattr("gauntlet.providers.asyncio.sleep", fast)


def _call(provider: OpenRouterProvider) -> object:
    async def go() -> object:
        try:
            return await provider.complete("m", [{"role": "user", "content": "hi"}], 0.0, 10)
        finally:
            await provider.aclose()

    return asyncio.run(go())


def test_missing_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    with pytest.raises(ProviderError, match="OPENROUTER_API_KEY"):
        OpenRouterProvider()


@respx.mock
def test_parses_usage_and_cost() -> None:
    route = respx.post(OPENROUTER_URL).mock(return_value=httpx.Response(200, json=OK))
    c = _call(OpenRouterProvider(api_key="k"))
    assert route.calls.last.request.headers["authorization"] == "Bearer k"
    assert (c.text, c.input_tokens, c.output_tokens, c.cost_usd) == ("hello", 12, 3, 0.00042)  # type: ignore[attr-defined]


@respx.mock
def test_retries_on_429_then_succeeds() -> None:
    route = respx.post(OPENROUTER_URL).mock(
        side_effect=[httpx.Response(429, text="slow down"), httpx.Response(200, json=OK)]
    )
    _call(OpenRouterProvider(api_key="k"))
    assert route.call_count == 2


@respx.mock
def test_does_not_retry_on_400() -> None:
    route = respx.post(OPENROUTER_URL).mock(return_value=httpx.Response(400, text="bad model"))
    with pytest.raises(ProviderError, match="HTTP 400: bad model"):
        _call(OpenRouterProvider(api_key="k"))
    assert route.call_count == 1


@respx.mock
def test_gives_up_after_max_retries() -> None:
    route = respx.post(OPENROUTER_URL).mock(return_value=httpx.Response(503))
    with pytest.raises(ProviderError, match="HTTP 503"):
        _call(OpenRouterProvider(api_key="k", max_retries=2))
    assert route.call_count == 3
