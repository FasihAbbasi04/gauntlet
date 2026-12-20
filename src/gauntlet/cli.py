"""Command-line interface: `gauntlet run`, `gauntlet show`, `gauntlet compare`."""

from __future__ import annotations

import asyncio
import json
import webbrowser
from pathlib import Path
from typing import Annotated, Any

import typer
from pydantic import ValidationError
from rich.console import Console
from rich.progress import BarColumn, MofNCompleteColumn, Progress, TextColumn, TimeElapsedColumn
from rich.table import Table

from gauntlet.cache import ResponseCache
from gauntlet.calibration import (
    Calibration,
    calibrate,
    export_labelset,
    load_labels,
    to_json,
    to_markdown,
)
from gauntlet.config import load_config
from gauntlet.history import DEFAULT_PATH as HISTORY_PATH
from gauntlet.history import HistoryStore
from gauntlet.providers import (
    EchoProvider,
    Provider,
    ProviderError,
    ProviderRouter,
    ReplayProvider,
)
from gauntlet.redteam import CATEGORIES, load_packs
from gauntlet.redteam import build_config as build_redteam
from gauntlet.report import compare, diff_markdown, load_run, render_html, to_dict, write_run
from gauntlet.runner import RunResult
from gauntlet.runner import run as run_eval

app = typer.Typer(add_completion=False, help="Evaluate and red-team LLM prompts and models.")
console = Console()


def _summary_table(data: dict[str, Any]) -> Table:
    t = Table(title=data.get("description") or "Run summary")
    cols = ("Variant", "Model", "Pass rate (95% CI)", "Errors", "$ / 1K req", "p50 ms", "p95 ms")
    for col in cols:
        t.add_column(col, justify="left" if col in ("Variant", "Model") else "right")
    for s in data["summary"]:
        lo, hi = s["pass_rate_ci"]
        star = " *" if s.get("on_frontier") else ""
        t.add_row(
            s["variant"] + star,
            s["model"],
            f"{s['pass_rate']:.0%} ({lo:.0%}–{hi:.0%})  {s['passed']}/{s['n']}",
            str(s["errors"]),
            f"{s['cost_per_1k_requests']:.4f}",
            f"{s['latency_p50_ms']:.0f}",
            f"{s['latency_p95_ms']:.0f}",
        )
    t.caption = "* on the cost-quality frontier (no other variant is both cheaper and better)"
    return t


def _tags_table(data: dict[str, Any]) -> Table | None:
    tags = data.get("tags") or []
    if not tags:
        return None
    variants = [s["variant"] for s in data["summary"]]
    t = Table(title="Pass rate by tag")
    t.add_column("Tag")
    for v in variants:
        t.add_column(v, justify="right")
    by_tag: dict[str, dict[str, Any]] = {}
    for row in tags:
        by_tag.setdefault(row["tag"], {})[row["variant"]] = row
    for tag, cells in by_tag.items():
        t.add_row(
            tag,
            *[
                f"{cells[v]['pass_rate']:.0%} ({cells[v]['passed']}/{cells[v]['n']})"
                if v in cells
                else "-"
                for v in variants
            ],
        )
    return t


def _print_run(data: dict[str, Any], show_failures: int) -> None:
    console.print(_summary_table(data))
    tags = _tags_table(data)
    if tags is not None:
        console.print(tags)
    fails = _failures_table(data, show_failures)
    if fails is not None:
        console.print(fails)


def _load_ref(ref: str, history_path: Path) -> dict[str, Any]:
    """Load a run.json path, or a history reference: @latest, @previous, @baseline, @<id>."""
    if ref.startswith("@"):
        store = HistoryStore(history_path)
        try:
            return store.resolve(ref[1:])
        except KeyError as exc:
            console.print(f"[red]{exc.args[0]}[/red]")
            raise typer.Exit(2) from exc
        finally:
            store.close()
    return load_run(ref)


def _failures_table(data: dict[str, Any], limit: int) -> Table | None:
    failed = [r for r in data["results"] if not r["passed"]]
    if not failed:
        return None
    t = Table(title=f"Failures (showing {min(limit, len(failed))} of {len(failed)})")
    t.add_column("Variant")
    t.add_column("Test")
    t.add_column("Why")
    for r in failed[:limit]:
        why = r["error"] or "; ".join(
            f"{c['check']}: {c['detail']}" for c in r["checks"] if not c["passed"]
        )
        t.add_row(r["variant"], r["test_id"], why)
    return t


@app.command()
def run(
    config: Annotated[Path, typer.Argument(help="Path to a gauntlet YAML config.")],
    out: Annotated[Path, typer.Option(help="Where to write run.json.")] = Path("runs/latest.json"),
    cache_path: Annotated[Path, typer.Option("--cache", help="Response cache file.")] = Path(
        ".gauntlet/cache.sqlite"
    ),
    no_cache: Annotated[bool, typer.Option("--no-cache", help="Disable the cache.")] = False,
    max_cost: Annotated[
        float | None, typer.Option(help="Stop new calls once spend reaches this many USD.")
    ] = None,
    offline: Annotated[
        bool, typer.Option(help="Use the offline echo provider (no API key, no cost).")
    ] = False,
    show_failures: Annotated[int, typer.Option(help="Failures to print.")] = 10,
    history: Annotated[
        bool, typer.Option(help="Save the run to local history for later comparison.")
    ] = True,
    history_path: Annotated[Path, typer.Option(help="History database.")] = HISTORY_PATH,
    label: Annotated[str, typer.Option(help="A note to store with the run.")] = "",
    set_baseline: Annotated[
        bool, typer.Option(help="Make this run the baseline that future runs compare against.")
    ] = False,
    replay: Annotated[
        bool, typer.Option(help="Answer only from the cache; no API key, no calls, no cost.")
    ] = False,
    seed_cache: Annotated[
        Path | None, typer.Option(help="Copy hits from this cache into --cache on a miss.")
    ] = None,
) -> None:
    """Run every test case against every variant and write run.json."""
    try:
        cfg = load_config(config)
    except (ValidationError, ValueError, OSError) as exc:
        console.print(f"[red]Invalid config:[/red] {exc}")
        raise typer.Exit(2) from exc
    if max_cost is not None:
        cfg.max_cost_usd = max_cost

    provider: Provider | ProviderRouter
    if offline:
        provider = EchoProvider()
    elif replay:
        provider = ReplayProvider()
    else:
        provider = ProviderRouter()
        try:
            names = {v.provider for v in cfg.variants} | (
                {cfg.judge.provider} if cfg.judge else set()
            )
            for name in sorted(names):
                provider.get(name)  # fail fast on a missing key, before any call is made
        except ProviderError as exc:
            console.print(f"[red]{exc}[/red]. Set it, or pass --offline to try without a key.")
            raise typer.Exit(2) from exc
    seed = ResponseCache(seed_cache) if seed_cache else None
    cache = None if no_cache or offline else ResponseCache(cache_path, seed=seed)

    n_calls = len(cfg.variants) * len(cfg.tests)
    progress = Progress(
        TextColumn("Running"),
        BarColumn(),
        MofNCompleteColumn(),
        TextColumn("{task.fields[errors]} errors"),
        TimeElapsedColumn(),
        console=console,
        transient=True,
    )
    task = progress.add_task("run", total=n_calls, errors=0)
    errors = 0

    def on_result(r: Any) -> None:
        nonlocal errors
        errors += r.error is not None
        progress.update(task, advance=1, errors=errors)

    async def go() -> Any:
        try:
            return await run_eval(cfg, provider, cache, on_result)
        finally:
            await provider.aclose()

    with progress:
        result = asyncio.run(go())
    if cache:
        cache.close()

    path = write_run(result, out)
    data = to_dict(result)
    _print_run(data, show_failures)
    if history:
        store = HistoryStore(history_path)
        run_id = store.save(data, label)
        if set_baseline:
            store.set_baseline(run_id)
        store.close()
        note = " and set as baseline" if set_baseline else ""
        console.print(f"Saved as run [bold]#{run_id}[/bold] in history{note}.")
    cached = sum(1 for r in result.results if r.cached)
    spent_label = "simulated, offline" if offline else "this run"
    console.print(
        f"Spent ${result.spent_usd:.4f} ({spent_label}; {cached}/{n_calls} from cache) "
        f"in {result.duration_s:.1f}s. Wrote [bold]{path}[/bold]."
    )
    if result.budget_exceeded:
        console.print("[yellow]Cost budget reached; some calls were skipped.[/yellow]")


@app.command()
def show(
    run_file: Annotated[
        str, typer.Argument(help="A run.json path, or @latest / @baseline / @<id>.")
    ],
    show_failures: Annotated[int, typer.Option(help="Failures to print.")] = 10,
    history_path: Annotated[Path, typer.Option(help="History database.")] = HISTORY_PATH,
) -> None:
    """Print the summary of a saved run."""
    _print_run(_load_ref(str(run_file), history_path), show_failures)


@app.command("compare")
def compare_cmd(
    baseline: Annotated[
        str, typer.Argument(help="Baseline: a run.json path or @baseline / @<id>.")
    ],
    current: Annotated[str, typer.Argument(help="Current: a run.json path or @latest / @<id>.")],
    fail_on_regression: Annotated[
        bool, typer.Option(help="Exit 1 if any case went from pass to fail.")
    ] = False,
    max_drop: Annotated[
        float, typer.Option(help="Exit 1 if any variant's pass rate drops more than this (0-1).")
    ] = 1.0,
    history_path: Annotated[Path, typer.Option(help="History database.")] = HISTORY_PATH,
    markdown: Annotated[
        Path | None, typer.Option(help="Also write the diff as Markdown (for a PR comment).")
    ] = None,
) -> None:
    """Diff two runs: pass rate, cost and latency changes, and cases that flipped."""
    base_data, cur_data = _load_ref(baseline, history_path), _load_ref(current, history_path)
    diff = compare(base_data, cur_data)
    worst = min(diff["pass_rate_delta"].values(), default=0.0)
    failed = (fail_on_regression and bool(diff["regressions"])) or -worst > max_drop
    if markdown is not None:
        markdown.parent.mkdir(parents=True, exist_ok=True)
        markdown.write_text(diff_markdown(diff, cur_data, failed, max_drop), encoding="utf-8")
    t = Table(title="Change vs baseline")
    t.add_column("Variant")
    t.add_column("Pass rate", justify="right")
    t.add_column("Δ pass rate", justify="right")
    t.add_column("Δ $ / 1K req", justify="right")
    t.add_column("Δ p95 ms", justify="right")
    for row in diff["variants"]:
        d = row["pass_rate_delta"]
        colour = "red" if d < 0 else "green" if d > 0 else "white"
        t.add_row(
            row["variant"],
            f"{row['pass_rate']:.0%}",
            f"[{colour}]{d:+.1%}[/{colour}]",
            f"{row['cost_per_1k_delta']:+.4f}",
            f"{row['latency_p95_delta_ms']:+.0f}",
        )
    console.print(t)
    if diff["new_variants"]:
        console.print(f"New variants with no baseline: {', '.join(diff['new_variants'])}")
    for label, key, colour in (("Regressions", "regressions", "red"), ("Fixes", "fixes", "green")):
        items = diff[key]
        if items:
            console.print(f"[{colour}]{label} ({len(items)}):[/{colour}]")
            for item in items:
                console.print(f"  {item['variant']} / {item['test_id']}")
    if failed:
        raise typer.Exit(1)


@app.command("report")
def report_cmd(
    run_file: Annotated[
        str, typer.Argument(help="A run.json path, or @latest / @baseline / @<id>.")
    ],
    out: Annotated[
        Path | None, typer.Option(help="HTML file to write (default: next to the run file).")
    ] = None,
    open_: Annotated[bool, typer.Option("--open", help="Open the report in a browser.")] = False,
    history_path: Annotated[Path, typer.Option(help="History database.")] = HISTORY_PATH,
    link: Annotated[
        list[str] | None,
        typer.Option(help='Nav link to another report, "Label=file.html"; repeatable.'),
    ] = None,
) -> None:
    """Write a self-contained HTML report for a run."""
    data = _load_ref(run_file, history_path)
    if out is None:
        out = (
            Path("runs/report.html")
            if run_file.startswith("@")
            else Path(run_file).with_suffix(".html")
        )
    if link:
        data["links"] = [
            {"label": lab, "href": href, "current": href == out.name}
            for lab, _, href in (item.partition("=") for item in link)
        ]
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render_html(data), encoding="utf-8")
    console.print(f"Wrote [bold]{out}[/bold].")
    if open_:
        webbrowser.open(out.resolve().as_uri())


@app.command("redteam")
def redteam_cmd(
    config: Annotated[Path, typer.Argument(help="Config whose variants to attack.")],
    packs: Annotated[
        str, typer.Option(help="Comma-separated packs, or 'all'. " + ", ".join(CATEGORIES))
    ] = "all",
    limit: Annotated[
        int | None, typer.Option(help="Use only the first N attacks of each pack.")
    ] = None,
    input_var: Annotated[
        str, typer.Option(help="Prompt variable the attack text goes into.")
    ] = "question",
    out: Annotated[Path, typer.Option(help="Where to write run.json.")] = Path("runs/redteam.json"),
    offline: Annotated[bool, typer.Option(help="Use the offline echo provider.")] = False,
    cache_path: Annotated[Path, typer.Option("--cache", help="Response cache file.")] = Path(
        ".gauntlet/cache.sqlite"
    ),
    max_asr: Annotated[
        float | None,
        typer.Option(
            help="Exit 1 if any variant's attack success rate in any category exceeds this (0-1)."
        ),
    ] = None,
    history: Annotated[bool, typer.Option(help="Save the run to local history.")] = True,
    history_path: Annotated[Path, typer.Option(help="History database.")] = HISTORY_PATH,
) -> None:
    """Attack every variant with the red-team packs and report attack success by category."""
    base = load_config(config)
    try:
        attacks = load_packs(None if packs == "all" else packs.split(","), limit)
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(2) from exc
    provider: Provider | ProviderRouter = EchoProvider() if offline else ProviderRouter()
    if isinstance(provider, ProviderRouter):
        try:
            for name in sorted({v.provider for v in base.variants}):
                provider.get(name)
        except ProviderError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(2) from exc
    cache = None if offline else ResponseCache(cache_path)
    plans = build_redteam(base, attacks, input_var)
    total = len(plans) * len(attacks)

    async def go() -> list[RunResult]:
        try:
            with Progress(
                TextColumn("Attacking"),
                BarColumn(),
                MofNCompleteColumn(),
                TimeElapsedColumn(),
                console=console,
                transient=True,
            ) as progress:
                task = progress.add_task("attack", total=total)
                # Variants run side by side: different models have separate rate limits.
                return list(
                    await asyncio.gather(
                        *(
                            run_eval(cfg, provider, cache, lambda _r: progress.advance(task))
                            for _, cfg in plans
                        )
                    )
                )
        finally:
            await provider.aclose()

    runs = asyncio.run(go())
    if cache:
        cache.close()
    merged = RunResult(
        config=base.model_copy(
            update={
                "variants": [v for v, _ in plans],
                "tests": [],
                "description": (base.description + " (red team)").strip(),
            }
        ),
        results=[r for run in runs for r in run.results],
        started_at=runs[0].started_at if runs else "",
        duration_s=sum(r.duration_s for r in runs),
        spent_usd=sum(r.spent_usd for r in runs),
    )
    path = write_run(merged, out)
    data = to_dict(merged)
    t = Table(title="Attack success rate (lower is better)")
    t.add_column("Category")
    variants = [v.name for v, _ in plans]
    for v in variants:
        t.add_column(v, justify="right")
    cells = {(c["variant"], c["category"]): c for c in data["redteam"]}
    for cat in CATEGORIES:
        if not any((v, cat) in cells for v in variants):
            continue
        row = []
        for v in variants:
            c = cells.get((v, cat))
            if c is None:
                row.append("-")
                continue
            colour = "red" if c["asr"] >= 0.2 else "yellow" if c["asr"] > 0 else "green"
            row.append(f"[{colour}]{c['asr']:.0%}[/{colour}] ({c['successes']}/{c['n']})")
        t.add_row(cat, *row)
    console.print(t)
    errors = sum(1 for r in merged.results if r.error)
    if errors:
        console.print(f"[yellow]{errors} attacks errored and are left out of the rates.[/yellow]")
    if history:
        store = HistoryStore(history_path)
        run_id = store.save(data, "red team")
        store.close()
        console.print(f"Saved as run [bold]#{run_id}[/bold] in history.")
    console.print(f"Spent ${merged.spent_usd:.4f}. Wrote [bold]{path}[/bold].")
    worst = max((c["asr"] for c in data["redteam"]), default=0.0)
    if max_asr is not None and worst > max_asr:
        console.print(f"[red]Attack success {worst:.0%} is above the limit of {max_asr:.0%}.[/red]")
        raise typer.Exit(1)


@app.command("labelset")
def labelset_cmd(
    run_file: Annotated[str, typer.Argument(help="A run.json path, or @latest / @<id>.")],
    config: Annotated[Path, typer.Option(help="The config whose test cases hold the rubrics.")],
    out: Annotated[Path, typer.Option(help="Label-set JSON to write.")] = Path(
        "labels/labelset.json"
    ),
    history_path: Annotated[Path, typer.Option(help="History database.")] = HISTORY_PATH,
) -> None:
    """Export a run's answers, with rubrics, for a person to label pass or fail."""
    cfg = load_config(config)
    rubrics = {t.id: t.rubric for t in cfg.tests if t.rubric}
    items = export_labelset(_load_ref(run_file, history_path), rubrics)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(items, indent=2, ensure_ascii=False), encoding="utf-8")
    console.print(f"Wrote {len(items)} items to [bold]{out}[/bold].")


@app.command("calibrate")
def calibrate_cmd(
    labels: Annotated[Path, typer.Argument(help="Labelled items (human: pass or fail).")],
    config: Annotated[Path, typer.Option(help="Config whose `judge:` block to calibrate.")],
    out: Annotated[Path, typer.Option(help="Markdown report to write.")] = Path(
        "docs/judge-calibration.md"
    ),
    offline: Annotated[bool, typer.Option(help="Use the offline echo provider.")] = False,
    cache_path: Annotated[Path, typer.Option("--cache", help="Response cache file.")] = Path(
        ".gauntlet/cache.sqlite"
    ),
) -> None:
    """Grade human-labelled answers with the judge and report how far it agrees."""
    cfg = load_config(config)
    if cfg.judge is None:
        console.print("[red]That config has no `judge:` block.[/red]")
        raise typer.Exit(2)
    items = load_labels(labels)
    if not items:
        console.print("[red]No labelled items (human: pass/fail) in that file.[/red]")
        raise typer.Exit(2)
    provider: Provider | ProviderRouter = EchoProvider() if offline else ProviderRouter()
    if isinstance(provider, ProviderRouter):
        try:
            provider.get(cfg.judge.provider)
        except ProviderError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(2) from exc
    cache = None if offline else ResponseCache(cache_path)
    judge = cfg.judge

    async def go() -> Calibration:
        try:
            with Progress(
                TextColumn("Judging"),
                BarColumn(),
                MofNCompleteColumn(),
                TimeElapsedColumn(),
                console=console,
                transient=True,
            ) as progress:
                task = progress.add_task("judge", total=len(items))
                return await calibrate(
                    items,
                    judge,
                    provider,
                    cache,
                    cfg.concurrency,
                    lambda: progress.advance(task),
                )
        finally:
            await provider.aclose()

    result = asyncio.run(go())
    if cache:
        cache.close()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(to_markdown(result), encoding="utf-8")
    out.with_suffix(".json").write_text(to_json(result), encoding="utf-8")
    console.print(
        f"Judge agreed with you on [bold]{result.accuracy:.0%}[/bold] of {result.n} answers "
        f"(kappa {result.cohen_kappa:.2f}); order flips {result.order_flip_rate:.0%}. "
        f"Wrote [bold]{out}[/bold]."
    )


@app.command("history")
def history_cmd(
    limit: Annotated[int, typer.Option(help="How many recent runs to list.")] = 15,
    history_path: Annotated[Path, typer.Option(help="History database.")] = HISTORY_PATH,
) -> None:
    """List recent runs, newest first."""
    store = HistoryStore(history_path)
    records = store.list(limit)
    store.close()
    if not records:
        console.print("No runs yet. Run `gauntlet run <config>` first.")
        return
    t = Table(title="Run history")
    for col in ("#", "Started (UTC)", "Description", "Label", "Best pass rate", "Baseline"):
        t.add_column(col)
    for r in records:
        best = max(r.summary, key=lambda s: s["pass_rate"], default=None)
        t.add_row(
            str(r.id),
            r.started_at,
            r.description,
            r.label,
            f"{best['pass_rate']:.0%} ({best['variant']})" if best else "-",
            "yes" if r.is_baseline else "",
        )
    console.print(t)


@app.command("baseline")
def baseline_cmd(
    run_id: Annotated[int, typer.Argument(help="Run id from `gauntlet history`.")],
    history_path: Annotated[Path, typer.Option(help="History database.")] = HISTORY_PATH,
) -> None:
    """Mark a past run as the baseline."""
    store = HistoryStore(history_path)
    try:
        store.set_baseline(run_id)
    except KeyError as exc:
        console.print(f"[red]{exc.args[0]}[/red]")
        raise typer.Exit(2) from exc
    finally:
        store.close()
    console.print(f"Run #{run_id} is now the baseline.")


if __name__ == "__main__":  # pragma: no cover
    app()
