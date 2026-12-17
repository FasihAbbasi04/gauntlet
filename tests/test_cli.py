from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from gauntlet.cli import app

EXAMPLE = Path(__file__).parent.parent / "examples" / "support-bot" / "gauntlet.yaml"
runner = CliRunner()


def test_run_offline_writes_run_json(tmp_path: Path) -> None:
    out = tmp_path / "run.json"
    res = runner.invoke(app, ["run", str(EXAMPLE), "--offline", "--out", str(out)])
    assert res.exit_code == 0, res.output
    data = json.loads(out.read_text())
    assert data["schema_version"] == 1
    assert len(data["results"]) == 60
    assert {s["variant"] for s in data["summary"]} == {
        "baseline-small",
        "baseline-open",
        "terse-small",
    }


def test_invalid_config_exits_2(tmp_path: Path) -> None:
    bad = tmp_path / "bad.yaml"
    bad.write_text("variants: []\ntests: []\n")
    res = runner.invoke(app, ["run", str(bad), "--offline"])
    assert res.exit_code == 2


def _write(path: Path, results: list[tuple[str, bool]]) -> Path:
    n = len(results)
    passed = sum(p for _, p in results)
    path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "summary": [{"variant": "v", "pass_rate": passed / n}],
                "results": [{"variant": "v", "test_id": t, "passed": p} for t, p in results],
            }
        )
    )
    return path


def test_compare_flags_regressions(tmp_path: Path) -> None:
    base = _write(tmp_path / "a.json", [("t1", True), ("t2", False)])
    cur = _write(tmp_path / "b.json", [("t1", False), ("t2", True)])
    ok = runner.invoke(app, ["compare", str(base), str(cur)])
    assert ok.exit_code == 0
    assert "v / t1" in ok.output and "v / t2" in ok.output
    gated = runner.invoke(app, ["compare", str(base), str(cur), "--fail-on-regression"])
    assert gated.exit_code == 1


def test_compare_max_drop(tmp_path: Path) -> None:
    base = _write(tmp_path / "a.json", [("t1", True), ("t2", True)])
    cur = _write(tmp_path / "b.json", [("t1", True), ("t2", False)])
    assert runner.invoke(app, ["compare", str(base), str(cur), "--max-drop", "0.6"]).exit_code == 0
    assert runner.invoke(app, ["compare", str(base), str(cur), "--max-drop", "0.1"]).exit_code == 1
