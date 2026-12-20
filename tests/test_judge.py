from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from gauntlet.calibration import (
    LabelItem,
    calibrate,
    cohen_kappa,
    export_labelset,
    load_labels,
    to_markdown,
)
from gauntlet.config import JudgeConfig
from gauntlet.judge import judge_messages, parse_verdict
from gauntlet.providers import EchoProvider
from gauntlet.runner import run

from .conftest import make_config


@pytest.mark.parametrize(
    ("text", "passed"),
    [
        ('{"verdict": "pass", "reason": "ok"}', True),
        ('```json\n{"verdict": "FAIL", "reason": "wrong price"}\n```', False),
        ('Sure! {"verdict":"pass","reason":"fine"} Hope that helps', True),
        ("verdict: fail", False),
        ("I think it is good", None),
        ('{"verdict": "maybe"}', None),
    ],
)
def test_parse_verdict(text: str, passed: bool | None) -> None:
    assert parse_verdict(text).passed is passed


def test_judge_messages_order() -> None:
    first = judge_messages("q", "a", "r", rubric_first=True)[1]["content"]
    last = judge_messages("q", "a", "r", rubric_first=False)[1]["content"]
    assert first.index("RUBRIC") < first.index("ANSWER")
    assert last.index("ANSWER") < last.index("RUBRIC")


def test_cohen_kappa() -> None:
    assert cohen_kappa([True, False, True, False], [True, False, True, False]) == 1.0
    assert cohen_kappa([True, True, False, False], [True, False, True, False]) == 0.0
    assert cohen_kappa([], []) == 0.0


def _judge_replies(verdicts: dict[str, str]) -> object:
    """A fake judge that fails any answer containing a word from `verdicts`."""

    def reply(prompt: str) -> str:
        for word, v in verdicts.items():
            if word in prompt:
                return json.dumps({"verdict": v, "reason": word})
        return '{"verdict": "pass", "reason": "fine"}'

    return reply


def test_runner_skips_judge_after_rule_failure_and_records_verdict() -> None:
    cfg = make_config(
        judge={"model": "judge"},
        tests=[
            {
                "id": "t1",
                "vars": {"q": "price"},
                "rubric": "r",
                "checks": [{"type": "contains", "value": "$4"}],
            },
            {
                "id": "t2",
                "vars": {"q": "x"},
                "rubric": "r",
                "checks": [{"type": "contains", "value": "nope"}],
            },
        ],
    )
    answers = {
        "m/good": "Plus is $4.",
        "m/bad": "BADWORD",
        "judge": _judge_replies({"BADWORD": "fail"}),
    }
    result = asyncio.run(run(cfg, EchoProvider(answers)))
    by = {(r.variant, r.test_id): r for r in result.results}
    assert by[("good", "t1")].passed
    assert by[("good", "t1")].checks[-1].check == "llm_judge judge"
    assert by[("good", "t1")].judge_cost_usd > 0
    assert not by[("good", "t2")].passed
    assert all("llm_judge" not in c.check for c in by[("good", "t2")].checks)  # skipped


def test_calibration_metrics() -> None:
    items = [
        LabelItem("a", "q", "good answer", "r", True),
        LabelItem("b", "q", "good answer too", "r", True),
        LabelItem("c", "q", "BAD answer", "r", False),
        LabelItem("d", "q", "subtly wrong answer that is quite a bit longer", "r", False),
    ]
    judge = JudgeConfig(model="judge")
    provider = EchoProvider({"judge": _judge_replies({"BAD": "fail"})})
    cal = asyncio.run(calibrate(items, judge, provider))
    assert cal.n == 4
    assert cal.confusion == {"tp": 1, "fp": 0, "fn": 1, "tn": 2}
    assert cal.accuracy == 0.75
    assert cal.fail_recall == 0.5 and cal.fail_precision == 1.0
    assert cal.order_flip_rate == 0.0
    assert [d["id"] for d in cal.disagreements] == ["d"]
    md = to_markdown(cal)
    assert "75%" in md and "Confusion matrix" in md


def test_labelset_round_trip(tmp_path: Path) -> None:
    run_data = {
        "results": [
            {
                "variant": "v",
                "test_id": "t1",
                "prompt": "q",
                "output": "a",
                "tags": [],
                "error": None,
            },
            {
                "variant": "v",
                "test_id": "t2",
                "prompt": "q",
                "output": "a",
                "tags": [],
                "error": None,
            },
            {
                "variant": "v",
                "test_id": "t3",
                "prompt": "q",
                "output": "",
                "tags": [],
                "error": "x",
            },
        ]
    }
    items = export_labelset(run_data, {"t1": "r1", "t3": "r3"})
    assert [i["id"] for i in items] == ["v/t1"]
    items[0]["human"] = "fail"
    path = tmp_path / "labels.json"
    path.write_text(json.dumps(items + [{**items[0], "id": "v/x", "human": None}]))
    loaded = load_labels(path)
    assert len(loaded) == 1 and loaded[0].human is False and loaded[0].rubric == "r1"
