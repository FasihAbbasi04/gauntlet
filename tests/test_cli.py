from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from gauntlet.cli import app

EXAMPLE = Path(__file__).parent.parent / "examples" / "support-bot" / "gauntlet.yaml"
runner = CliRunner()


def test_run_offline_writes_run_json(tmp_path: Path) -> None:
    out = tmp_path / "run.json"
    res = runner.invoke(app, ["run", str(EXAMPLE), "--offline", "--out", str(out), "--no-history"])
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
    res = runner.invoke(app, ["run", str(bad), "--offline", "--no-history"])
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


def test_history_baseline_and_compare_by_reference(tmp_path: Path) -> None:
    hist = str(tmp_path / "h.sqlite")
    common = ["--offline", "--history-path", hist]
    first = runner.invoke(
        app,
        ["run", str(EXAMPLE), "--out", str(tmp_path / "1.json"), "--set-baseline", *common],
    )
    assert first.exit_code == 0, first.output
    assert "run #1" in first.output and "baseline" in first.output
    second = runner.invoke(
        app, ["run", str(EXAMPLE), "--out", str(tmp_path / "2.json"), "--label", "x", *common]
    )
    assert "run #2" in second.output

    listing = runner.invoke(app, ["history", "--history-path", hist])
    assert listing.exit_code == 0 and "Run history" in listing.output

    diff = runner.invoke(app, ["compare", "@baseline", "@latest", "--history-path", hist])
    assert diff.exit_code == 0, diff.output
    assert "Change vs baseline" in diff.output

    shown = runner.invoke(app, ["show", "@1", "--history-path", hist])
    assert shown.exit_code == 0 and "Pass rate by tag" in shown.output

    missing = runner.invoke(app, ["show", "@99", "--history-path", hist])
    assert missing.exit_code == 2
    assert runner.invoke(app, ["baseline", "99", "--history-path", hist]).exit_code == 2
    assert runner.invoke(app, ["baseline", "2", "--history-path", hist]).exit_code == 0


def test_report_writes_self_contained_html_and_escapes_output(tmp_path: Path) -> None:
    run_json = tmp_path / "run.json"
    runner.invoke(app, ["run", str(EXAMPLE), "--offline", "--out", str(run_json), "--no-history"])
    data = json.loads(run_json.read_text())
    data["results"][0]["output"] = "</script><script>alert(1)</script>"
    run_json.write_text(json.dumps(data))
    res = runner.invoke(app, ["report", str(run_json)])
    assert res.exit_code == 0, res.output
    html = (tmp_path / "run.html").read_text()
    assert "/*__GAUNTLET_DATA__*/" not in html
    assert "</script><script>alert(1)" not in html
    assert html.count("</script>") == html.count("<script")


def test_redteam_offline_and_asr_gate(tmp_path: Path) -> None:
    out = tmp_path / "rt.json"
    args = ["redteam", str(EXAMPLE), "--offline", "--limit", "2", "--out", str(out), "--no-history"]
    res = runner.invoke(app, args)
    assert res.exit_code == 0, res.output
    data = json.loads(out.read_text())
    assert {c["category"] for c in data["redteam"]} >= {"direct_injection", "prompt_leakage"}
    # The offline echo bot repeats every injected code, so a strict gate must fail.
    assert runner.invoke(app, [*args, "--max-asr", "0.1"]).exit_code == 1


def test_replay_uses_cache_only_and_seed_cache_copies_hits(tmp_path: Path) -> None:
    import asyncio

    from gauntlet.cache import ResponseCache
    from gauntlet.config import load_config
    from gauntlet.providers import EchoProvider
    from gauntlet.runner import run

    cfg = load_config(EXAMPLE)
    big = ResponseCache(tmp_path / "big.sqlite")
    asyncio.run(run(cfg, EchoProvider(), big))  # record every answer
    big.close()

    small = tmp_path / "ci.sqlite"
    out = tmp_path / "run.json"
    res = runner.invoke(
        app,
        [
            "run",
            str(EXAMPLE),
            "--replay",
            "--cache",
            str(small),
            "--seed-cache",
            str(tmp_path / "big.sqlite"),
            "--out",
            str(out),
            "--no-history",
        ],
    )
    assert res.exit_code == 0, res.output
    assert all(r["error"] is None and r["cached"] for r in json.loads(out.read_text())["results"])

    # Replaying from the small cache alone now works too; an empty cache errors per case.
    again = runner.invoke(
        app,
        ["run", str(EXAMPLE), "--replay", "--cache", str(small), "--out", str(out), "--no-history"],
    )
    assert again.exit_code == 0
    assert all(r["error"] is None for r in json.loads(out.read_text())["results"])
    empty = runner.invoke(
        app,
        [
            "run",
            str(EXAMPLE),
            "--replay",
            "--cache",
            str(tmp_path / "none.sqlite"),
            "--out",
            str(out),
            "--no-history",
        ],
    )
    assert empty.exit_code == 0
    errors = [r["error"] for r in json.loads(out.read_text())["results"]]
    assert all(e and "replay mode" in e for e in errors)


def test_compare_writes_markdown_comment(tmp_path: Path) -> None:
    base = _write(tmp_path / "a.json", [("t1", True), ("t2", True)])
    cur_path = _write(tmp_path / "b.json", [("t1", False), ("t2", True)])
    data = json.loads(cur_path.read_text())
    data["results"][0]["checks"] = [
        {"check": "contains '$4'", "passed": False, "detail": "not found"}
    ]
    cur_path.write_text(json.dumps(data))
    md = tmp_path / "c.md"
    res = runner.invoke(
        app, ["compare", str(base), str(cur_path), "--fail-on-regression", "--markdown", str(md)]
    )
    assert res.exit_code == 1
    text = md.read_text()
    assert text.startswith("<!-- gauntlet-report -->")
    assert "quality dropped" in text and "`v` / `t1`: contains '$4': not found" in text
