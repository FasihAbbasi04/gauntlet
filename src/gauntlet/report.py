"""Serialize runs to run.json (the report UI's input) and compare runs."""

from __future__ import annotations

import json
from dataclasses import asdict
from importlib.resources import files
from pathlib import Path
from typing import Any

from gauntlet import __version__
from gauntlet.metrics import summarize, summarize_tags
from gauntlet.redteam import attack_success
from gauntlet.runner import RunResult

SCHEMA_VERSION = 1


def to_dict(run: RunResult) -> dict[str, Any]:
    results = [
        {
            **{k: v for k, v in asdict(r).items() if k != "checks"},
            "passed": r.passed,
            "checks": [asdict(c) for c in r.checks],
        }
        for r in run.results
    ]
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
        "tags": [asdict(t) for t in summarize_tags(run)],
        "redteam": attack_success(results),
        "results": results,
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
    base_summary = {s["variant"]: s for s in baseline["summary"]}
    deltas: dict[str, float] = {}
    variants: list[dict[str, Any]] = []
    for s in current["summary"]:
        b = base_summary.get(s["variant"])
        if b is None:
            continue
        deltas[s["variant"]] = s["pass_rate"] - b["pass_rate"]
        variants.append(
            {
                "variant": s["variant"],
                "pass_rate": s["pass_rate"],
                "pass_rate_delta": s["pass_rate"] - b["pass_rate"],
                "cost_per_1k_delta": s.get("cost_per_1k_requests", 0.0)
                - b.get("cost_per_1k_requests", 0.0),
                "latency_p95_delta_ms": s.get("latency_p95_ms", 0.0) - b.get("latency_p95_ms", 0.0),
            }
        )
    return {
        "pass_rate_delta": deltas,
        "variants": variants,
        "new_variants": sorted(
            s["variant"] for s in current["summary"] if s["variant"] not in base_summary
        ),
        "regressions": [{"variant": v, "test_id": t} for v, t in regressions],
        "fixes": [{"variant": v, "test_id": t} for v, t in fixes],
    }


_PLACEHOLDER = "/*__GAUNTLET_DATA__*/"


def render_html(data: dict[str, Any]) -> str:
    """A self-contained HTML report: the template with the run's JSON inlined."""
    template = files("gauntlet").joinpath("report_template.html").read_text(encoding="utf-8")
    # Escape "<" so model output can never close the <script> tag that holds the data.
    payload = json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")
    return template.replace(_PLACEHOLDER, payload)
