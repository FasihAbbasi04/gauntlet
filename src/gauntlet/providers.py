"""Model access. Everything goes through the small `Provider` interface."""

from __future__ import annotations

import asyncio
import os
import random
import time
from dataclasses import dataclass
from typing import Protocol

import httpx

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"


@dataclass(frozen=True)
class Completion:
    text: str
    input_tokens: int
    output_tokens: int
    cost_usd: float
    latency_ms: float
    reasoning_tokens: int = 0


class ProviderError(RuntimeError):
    pass


class Provider(Protocol):
    async def complete(
        self,
        model: str,
        messages: list[dict[str, str]],
        temperature: float,
        max_tokens: int,
    ) -> Completion: ...

    async def aclose(self) -> None: ...


class OpenAICompatibleProvider:
    """Chat completions against any OpenAI-compatible endpoint, with retries on 408/429/5xx."""

    env_var = "OPENAI_API_KEY"
    default_url = ""

    def __init__(
        self,
        api_key: str | None = None,
        base_url: str | None = None,
        timeout_s: float = 120.0,
        max_retries: int = 5,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        key = api_key or os.environ.get(self.env_var)
        if not key:
            raise ProviderError(f"{self.env_var} is not set")
        self._url = base_url or self.default_url
        self._max_retries = max_retries
        self._client = httpx.AsyncClient(
            timeout=timeout_s,
            headers={"Authorization": f"Bearer {key}", **(extra_headers or {})},
        )

    async def complete(
        self,
        model: str,
        messages: list[dict[str, str]],
        temperature: float,
        max_tokens: int,
    ) -> Completion:
        body = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        last_error = ""
        for attempt in range(self._max_retries + 1):
            start = time.perf_counter()
            try:
                resp = await self._client.post(self._url, json=body)
            except httpx.TransportError as exc:
                last_error = f"transport error: {exc}"
            else:
                latency_ms = (time.perf_counter() - start) * 1000
                if resp.status_code == 200:
                    return _parse_completion(resp.json(), latency_ms)
                last_error = f"HTTP {resp.status_code}: {_error_message(resp)}"
                if resp.status_code not in (408, 429) and resp.status_code < 500:
                    break
                if resp.status_code == 429 and _is_daily_quota(resp):
                    break  # retrying cannot help until the quota resets
            if attempt < self._max_retries:
                await asyncio.sleep(min(2 ** (attempt + 1), 30) + random.random())
        raise ProviderError(last_error)

    async def aclose(self) -> None:
        await self._client.aclose()


class OpenRouterProvider(OpenAICompatibleProvider):
    """Many providers behind one key. Reports exact cost per call in `usage.cost`."""

    env_var = "OPENROUTER_API_KEY"
    default_url = OPENROUTER_URL

    def __init__(self, api_key: str | None = None, **kwargs: object) -> None:
        super().__init__(api_key, extra_headers={"X-Title": "gauntlet"}, **kwargs)  # type: ignore[arg-type]


class GeminiProvider(OpenAICompatibleProvider):
    """Google's Gemini API through its OpenAI-compatible endpoint (free tier available).

    Gemini does not report cost, so set `input_price_per_mtok` / `output_price_per_mtok` on
    the variant. Thinking tokens are billed as output and are counted from `total_tokens`.
    """

    env_var = "GEMINI_API_KEY"
    default_url = GEMINI_URL


PROVIDERS: dict[str, type[OpenAICompatibleProvider]] = {
    "openrouter": OpenRouterProvider,
    "gemini": GeminiProvider,
}


class ProviderRouter:
    """Hands each variant the provider it names, creating each provider once."""

    def __init__(self, factories: dict[str, type[OpenAICompatibleProvider]] | None = None) -> None:
        self._factories = factories or PROVIDERS
        self._live: dict[str, Provider] = {}

    def get(self, name: str) -> Provider:
        if name not in self._live:
            if name not in self._factories:
                raise ProviderError(f"unknown provider {name!r}")
            self._live[name] = self._factories[name]()
        return self._live[name]

    async def aclose(self) -> None:
        for p in self._live.values():
            await p.aclose()


def _error_payload(resp: httpx.Response) -> dict[str, object]:
    try:
        data = resp.json()
    except ValueError:
        return {}
    if isinstance(data, list) and data:  # Gemini wraps errors in a list
        data = data[0]
    err = data.get("error") if isinstance(data, dict) else None
    return err if isinstance(err, dict) else {}


def _error_message(resp: httpx.Response) -> str:
    msg = _error_payload(resp).get("message")
    return str(msg)[:200] if msg else resp.text[:200]


def _is_daily_quota(resp: httpx.Response) -> bool:
    return "PerDay" in str(_error_payload(resp).get("details", ""))


def _parse_completion(data: dict[str, object], latency_ms: float) -> Completion:
    try:
        choices = data["choices"]
        assert isinstance(choices, list)
        text = choices[0]["message"]["content"] or ""
    except (KeyError, IndexError, TypeError, AssertionError) as exc:
        raise ProviderError(f"unexpected response shape: {str(data)[:200]}") from exc
    usage = data.get("usage") or {}
    assert isinstance(usage, dict)
    prompt = int(usage.get("prompt_tokens") or 0)
    completion = int(usage.get("completion_tokens") or 0)
    details = usage.get("completion_tokens_details") or {}
    reasoning = int(details.get("reasoning_tokens") or 0) if isinstance(details, dict) else 0
    if not reasoning and usage.get("total_tokens"):
        # Gemini leaves thinking tokens out of completion_tokens but counts them in the total.
        reasoning = max(0, int(usage["total_tokens"]) - prompt - completion)
    return Completion(
        text=str(text),
        input_tokens=prompt,
        output_tokens=completion,
        cost_usd=float(usage.get("cost") or 0.0),
        latency_ms=latency_ms,
        reasoning_tokens=reasoning,
    )


class EchoProvider:
    """Offline provider for tests and keyless demos. Replies with canned text per model.

    `responses` maps model -> function(prompt) -> reply text.
    """

    def __init__(
        self,
        responses: dict[str, object] | None = None,
        price_per_1k_tokens: float = 0.001,
        latency_ms: float = 5.0,
    ) -> None:
        self._responses = responses or {}
        self._price = price_per_1k_tokens
        self._latency = latency_ms

    async def complete(
        self,
        model: str,
        messages: list[dict[str, str]],
        temperature: float,
        max_tokens: int,
    ) -> Completion:
        prompt = messages[-1]["content"]
        handler = self._responses.get(model)
        if callable(handler):
            text = str(handler(prompt))
        elif handler is not None:
            text = str(handler)
        else:
            text = f"echo: {prompt}"
        in_tok = max(1, len(" ".join(m["content"] for m in messages)) // 4)
        out_tok = max(1, len(text) // 4)
        await asyncio.sleep(self._latency / 1000)
        return Completion(
            text=text,
            input_tokens=in_tok,
            output_tokens=out_tok,
            cost_usd=(in_tok + out_tok) / 1000 * self._price,
            latency_ms=self._latency,
        )

    async def aclose(self) -> None:
        return None


class ReplayProvider:
    """Serves nothing: every call must be answered by the cache. For CI without an API key."""

    async def complete(
        self,
        model: str,
        messages: list[dict[str, str]],
        temperature: float,
        max_tokens: int,
    ) -> Completion:
        raise ProviderError(
            f"no recorded response for {model} (replay mode); set the provider's API key "
            "to call the model"
        )

    async def aclose(self) -> None:
        return None
