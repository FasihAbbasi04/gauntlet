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


@dataclass(frozen=True)
class Completion:
    text: str
    input_tokens: int
    output_tokens: int
    cost_usd: float
    latency_ms: float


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


class OpenRouterProvider:
    """OpenAI-compatible chat completions via OpenRouter, with retries on 429/5xx."""

    def __init__(
        self,
        api_key: str | None = None,
        base_url: str = OPENROUTER_URL,
        timeout_s: float = 60.0,
        max_retries: int = 4,
    ) -> None:
        key = api_key or os.environ.get("OPENROUTER_API_KEY")
        if not key:
            raise ProviderError("OPENROUTER_API_KEY is not set")
        self._url = base_url
        self._max_retries = max_retries
        self._client = httpx.AsyncClient(
            timeout=timeout_s,
            headers={
                "Authorization": f"Bearer {key}",
                "X-Title": "gauntlet",
            },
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
                last_error = f"HTTP {resp.status_code}: {resp.text[:200]}"
                if resp.status_code not in (408, 429) and resp.status_code < 500:
                    break
            if attempt < self._max_retries:
                await asyncio.sleep(min(2**attempt, 20) + random.random())
        raise ProviderError(last_error)

    async def aclose(self) -> None:
        await self._client.aclose()


def _parse_completion(data: dict[str, object], latency_ms: float) -> Completion:
    try:
        choices = data["choices"]
        assert isinstance(choices, list)
        text = choices[0]["message"]["content"] or ""
    except (KeyError, IndexError, TypeError, AssertionError) as exc:
        raise ProviderError(f"unexpected response shape: {str(data)[:200]}") from exc
    usage = data.get("usage") or {}
    assert isinstance(usage, dict)
    return Completion(
        text=str(text),
        input_tokens=int(usage.get("prompt_tokens") or 0),
        output_tokens=int(usage.get("completion_tokens") or 0),
        cost_usd=float(usage.get("cost") or 0.0),
        latency_ms=latency_ms,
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
