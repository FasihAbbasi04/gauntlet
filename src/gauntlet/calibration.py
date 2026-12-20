"""Measure whether the LLM judge can be trusted, against answers labelled by a person.

A label set is a list of items: {id, question, answer, rubric, human: "pass" | "fail"}.
The judge grades each item twice, with the rubric before and after the answer, so the
report covers agreement with the human and how much the judge's verdict depends on order.
"""

from __future__ import annotations

import asyncio
import json
import statistics
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from gauntlet.cache import ResponseCache
from gauntlet.config import JudgeConfig
from gauntlet.judge import judge_messages, parse_verdict
from gauntlet.providers import Provider, ProviderRouter
from gauntlet.runner import _Budget, call_model, price


@dataclass(frozen=True)
class LabelItem:
    id: str
    question: str
    answer: str
    rubric: str
    human: bool
    tags: list[str] = field(default_factory=list)


@dataclass
class ItemResult:
    id: str
    human: bool
    judge: bool | None  # rubric first (the configuration used in runs)
    judge_swapped: bool | None  # rubric after the answer
    reason: str
    answer_chars: int


@dataclass
class Calibration:
    judge_model: str
    n: int
    unreadable: int
    accuracy: float
    cohen_kappa: float
    confusion: dict[str, int]  # tp/fp/fn/tn with "fail" as the positive class
    fail_recall: float  # share of human-failed answers the judge also failed
    fail_precision: float  # share of judge fails the human agreed with
    order_flip_rate: float  # verdict changed when rubric moved after the answer
    length_bias: dict[str, float]  # judge pass rate minus human pass rate, short vs long half
    cost_usd: float
    disagreements: list[dict[str, Any]]


def load_labels(path: str | Path) -> list[LabelItem]:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    items = []
    for r in raw:
        if r.get("human") not in ("pass", "fail"):
            continue  # unlabelled or skipped
        items.append(
            LabelItem(
                id=str(r["id"]),
                question=str(r["question"]),
                answer=str(r["answer"]),
                rubric=str(r["rubric"]),
                human=r["human"] == "pass",
                tags=list(r.get("tags", [])),
            )
        )
    return items


def cohen_kappa(a: list[bool], b: list[bool]) -> float:
    """Agreement beyond chance between two raters on a binary label."""
    n = len(a)
    if n == 0:
        return 0.0
    observed = sum(x == y for x, y in zip(a, b, strict=True)) / n
    pa, pb = sum(a) / n, sum(b) / n
    expected = pa * pb + (1 - pa) * (1 - pb)
    return 1.0 if expected == 1 else (observed - expected) / (1 - expected)


def summarize(
    items: list[ItemResult], model: str, cost: float, by_id: dict[str, LabelItem]
) -> Calibration:
    readable = [r for r in items if r.judge is not None]
    human = [r.human for r in readable]
    judge = [bool(r.judge) for r in readable]
    # positive class = "fail": the judge's job in CI is to catch bad answers
    tp = sum((not h) and (not j) for h, j in zip(human, judge, strict=True))
    fp = sum(h and (not j) for h, j in zip(human, judge, strict=True))
    fn = sum((not h) and j for h, j in zip(human, judge, strict=True))
    tn = sum(h and j for h, j in zip(human, judge, strict=True))
    both = [r for r in readable if r.judge_swapped is not None]
    flips = sum(r.judge != r.judge_swapped for r in both)

    length_bias: dict[str, float] = {}
    if len(readable) >= 4:
        cut = statistics.median(r.answer_chars for r in readable)
        for name, group in (
            ("short", [r for r in readable if r.answer_chars <= cut]),
            ("long", [r for r in readable if r.answer_chars > cut]),
        ):
            if group:
                jr = sum(bool(r.judge) for r in group) / len(group)
                hr = sum(r.human for r in group) / len(group)
                length_bias[name] = jr - hr

    disagreements = [
        {
            "id": r.id,
            "human": "pass" if r.human else "fail",
            "judge": "pass" if r.judge else "fail",
            "reason": r.reason,
            "question": by_id[r.id].question,
            "answer": by_id[r.id].answer,
        }
        for r in readable
        if r.human != r.judge
    ]
    n = len(readable)
    return Calibration(
        judge_model=model,
        n=n,
        unreadable=len(items) - n,
        accuracy=(tp + tn) / n if n else 0.0,
        cohen_kappa=cohen_kappa(human, judge),
        confusion={"tp": tp, "fp": fp, "fn": fn, "tn": tn},
        fail_recall=tp / (tp + fn) if tp + fn else 0.0,
        fail_precision=tp / (tp + fp) if tp + fp else 0.0,
        order_flip_rate=flips / len(both) if both else 0.0,
        length_bias=length_bias,
        cost_usd=cost,
        disagreements=disagreements,
    )


async def calibrate(
    items: list[LabelItem],
    judge: JudgeConfig,
    provider: Provider | ProviderRouter,
    cache: ResponseCache | None = None,
    concurrency: int = 2,
    on_item: Callable[[], None] | None = None,
) -> Calibration:
    budget = _Budget(None)
    sem = asyncio.Semaphore(concurrency)
    spent = 0.0

    async def grade(item: LabelItem, rubric_first: bool) -> tuple[bool | None, str]:
        nonlocal spent
        msgs = judge_messages(item.question, item.answer, item.rubric, rubric_first)
        c, _, err = await call_model(judge, msgs, provider, cache, budget, sem)
        if c is None:
            return None, err
        spent += price(judge, c)
        v = parse_verdict(c.text)
        return v.passed, v.reason

    async def one(item: LabelItem) -> ItemResult:
        (j, reason), (js, _) = await asyncio.gather(grade(item, True), grade(item, False))
        if on_item:
            on_item()
        return ItemResult(item.id, item.human, j, js, reason, len(item.answer))

    results = await asyncio.gather(*(one(i) for i in items))
    return summarize(list(results), judge.model, spent, {i.id: i for i in items})


def to_markdown(c: Calibration) -> str:
    cm = c.confusion
    lines = [
        "# Judge calibration",
        "",
        f"Judge `{c.judge_model}` agreed with human labels on **{c.accuracy:.0%}** of "
        f"{c.n} answers (Cohen's kappa **{c.cohen_kappa:.2f}**).",
        "",
        "| Metric | Value | What it means |",
        "| --- | --- | --- |",
        f"| Accuracy | {c.accuracy:.1%} | Verdicts matching the human label |",
        f"| Cohen's kappa | {c.cohen_kappa:.2f} | Agreement beyond chance (0.6+ is substantial) |",
        f"| Fail recall | {c.fail_recall:.1%} | Bad answers the judge caught |",
        f"| Fail precision | {c.fail_precision:.1%} | Judge fails that were really bad |",
        f"| Order flip rate | {c.order_flip_rate:.1%} | Verdicts that changed when the rubric "
        "moved after the answer |",
    ]
    for k, v in c.length_bias.items():
        lines.append(
            f"| Length bias ({k} answers) | {v:+.1%} | Judge pass rate minus human pass rate |"
        )
    lines += [
        f"| Unreadable verdicts | {c.unreadable} | Replies that were not valid JSON |",
        f"| Judge cost | ${c.cost_usd:.4f} | Both orderings, all items |",
        "",
        "## Confusion matrix",
        "",
        "| | Judge: fail | Judge: pass |",
        "| --- | --- | --- |",
        f"| **Human: fail** | {cm['tp']} | {cm['fn']} |",
        f"| **Human: pass** | {cm['fp']} | {cm['tn']} |",
        "",
        "## Where the judge and the human disagree",
        "",
    ]
    if not c.disagreements:
        lines.append("None.")
    for d in c.disagreements:
        answer = d["answer"].replace("\n", " ")
        lines += [
            f"- **{d['id']}**: human {d['human']}, judge {d['judge']}. "
            f"Q: {d['question']} A: {answer[:300]}{'…' if len(answer) > 300 else ''} "
            f"Judge's reason: {d['reason']}",
        ]
    return "\n".join(lines) + "\n"


def to_json(c: Calibration) -> str:
    return json.dumps(asdict(c), indent=2, ensure_ascii=False)


def export_labelset(run: dict[str, Any], rubrics: dict[str, str]) -> list[dict[str, Any]]:
    """Turn a run into items for a person to label (answers to cases that have a rubric)."""
    out = []
    for r in run["results"]:
        if r.get("error") or r["test_id"] not in rubrics:
            continue
        out.append(
            {
                "id": f"{r['variant']}/{r['test_id']}",
                "question": r["prompt"],
                "answer": r["output"],
                "rubric": rubrics[r["test_id"]],
                "tags": r["tags"],
                "human": None,
            }
        )
    return out
