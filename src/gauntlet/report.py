"""Serialize runs to run.json (the report UI's input) and compare runs."""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from typing import Any

from gauntlet import __version__
from gauntlet.metrics import summarize
from gauntlet.runner import RunResult

SCHEMA_VERSION = 1


def to_dict(run: RunResult) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "gauntlet_version": __version__,
        "description": run.config.description,
        "started_at": run.started_at,
        "duration_s": round(run.duration_s, 3),
        "spent_usd": run.spent_usd,
        "budget_exceeded": run.budget_exceeded,
        "variants": [v.model_dump() for v in run.config.variants],
        "summary": [asdict(s) for s in summarize(run)],
        "results": [
            {
                **{k: v for k, v in asdict(r).items() if k != "checks"},
                "passed": r.passed,
                "checks": [asdict(c) for c in r.checks],
            }
            for r in run.results
        ],
    }


def write_run(run: RunResult, path: str | Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(to_dict(run), indent=2, ensure_ascii=False), encoding="utf-8")
    return path


def load_run(path: str | Path) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(Path(path).read_text(encoding="utf-8"))
    if data.get("schema_version") != SCHEMA_VERSION:
        raise ValueError(f"unsupported run schema: {data.get('schema_version')}")
    return data


def compare(baseline: dict[str, Any], current: dict[str, Any]) -> dict[str, Any]:
    """Per-variant pass-rate deltas and the test cases that flipped between runs."""

    def index(run: dict[str, Any]) -> dict[tuple[str, str], bool]:
        return {(r["variant"], r["test_id"]): bool(r["passed"]) for r in run["results"]}

    base, cur = index(baseline), index(current)
    regressions = sorted(k for k in cur if k in base and base[k] and not cur[k])
    fixes = sorted(k for k in cur if k in base and not base[k] and cur[k])
    base_rates = {s["variant"]: s["pass_rate"] for s in baseline["summary"]}
    deltas = {
        s["variant"]: s["pass_rate"] - base_rates[s["variant"]]
        for s in current["summary"]
        if s["variant"] in base_rates
    }
    return {
        "pass_rate_delta": deltas,
        "regressions": [{"variant": v, "test_id": t} for v, t in regressions],
        "fixes": [{"variant": v, "test_id": t} for v, t in fixes],
    }
