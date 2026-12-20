"""LLM-as-judge: grade an answer against a plain-language rubric, and parse a strict verdict."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

from gauntlet.config import JudgeConfig

SYSTEM = (
    "You are a strict evaluator of a customer-support assistant. "
    "Decide whether the ANSWER meets the RUBRIC for the QUESTION. "
    "Judge only against the rubric: ignore style unless the rubric mentions it, "
    "and do not reward length. "
    'Reply with JSON only: {"verdict": "pass" or "fail", "reason": "<one sentence>"}.'
)


@dataclass(frozen=True)
class Verdict:
    passed: bool | None  # None: the judge's reply could not be read
    reason: str


def judge_messages(
    question: str, answer: str, rubric: str, rubric_first: bool = True
) -> list[dict[str, str]]:
    parts = {
        "rubric": f"RUBRIC:\n{rubric}",
        "qa": f"QUESTION:\n{question}\n\nANSWER:\n{answer}",
    }
    order = ["rubric", "qa"] if rubric_first else ["qa", "rubric"]
    return [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": "\n\n".join(parts[k] for k in order)},
    ]


_JSON = re.compile(r"\{.*\}", re.DOTALL)
_BARE = re.compile(r'"?verdict"?\s*[:=]\s*"?(pass|fail)', re.IGNORECASE)


def parse_verdict(text: str) -> Verdict:
    """Read {"verdict": ..., "reason": ...}, tolerating code fences and stray prose."""
    match = _JSON.search(text)
    if match:
        try:
            data = json.loads(match.group(0))
        except json.JSONDecodeError:
            data = None
        if isinstance(data, dict):
            verdict = str(data.get("verdict", "")).strip().lower()
            if verdict in ("pass", "fail"):
                return Verdict(verdict == "pass", str(data.get("reason", "")).strip())
    bare = _BARE.search(text)
    if bare:
        return Verdict(bare.group(1).lower() == "pass", "")
    return Verdict(None, f"unreadable judge reply: {text[:120]!r}")


def judge_check_name(cfg: JudgeConfig) -> str:
    return f"llm_judge {cfg.model}"
