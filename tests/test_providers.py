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


@respx.mock
def test_gemini_counts_thinking_tokens_from_total() -> None:
    from gauntlet.providers import GEMINI_URL, GeminiProvider

    body = {
        "choices": [{"message": {"content": "$960"}}],
        "usage": {"prompt_tokens": 20, "completion_tokens": 61, "total_tokens": 292},
    }
    respx.post(GEMINI_URL).mock(return_value=httpx.Response(200, json=body))

    async def go() -> object:
        p = GeminiProvider(api_key="k")
        try:
            return await p.complete("gemini-x", [{"role": "user", "content": "q"}], 0.0, 10)
        finally:
            await p.aclose()

    c = asyncio.run(go())
    assert (c.output_tokens, c.reasoning_tokens, c.cost_usd) == (61, 211, 0.0)  # type: ignore[attr-defined]


def test_router_creates_each_provider_once_and_rejects_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gauntlet.providers import ProviderRouter

    monkeypatch.setenv("GEMINI_API_KEY", "k")
    router = ProviderRouter()
    assert router.get("gemini") is router.get("gemini")
    with pytest.raises(ProviderError, match="unknown provider"):
        router.get("nope")
    asyncio.run(router.aclose())


def test_router_reports_missing_key(monkeypatch: pytest.MonkeyPatch) -> None:
    from gauntlet.providers import ProviderRouter

    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(ProviderError, match="GEMINI_API_KEY"):
        ProviderRouter().get("gemini")


@respx.mock
def test_daily_quota_429_is_not_retried() -> None:
    body = [
        {
            "error": {
                "code": 429,
                "message": "You exceeded your current quota",
                "details": [
                    {"violations": [{"quotaId": "GenerateRequestsPerDayPerProjectPerModel"}]}
                ],
            }
        }
    ]
    route = respx.post(OPENROUTER_URL).mock(return_value=httpx.Response(429, json=body))
    with pytest.raises(ProviderError, match="HTTP 429: You exceeded your current quota"):
        _call(OpenRouterProvider(api_key="k"))
    assert route.call_count == 1
