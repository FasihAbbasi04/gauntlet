"""Command-line interface: `gauntlet run`, `gauntlet show`, `gauntlet compare`."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Annotated, Any

import typer
from pydantic import ValidationError
from rich.console import Console
from rich.table import Table

from gauntlet.cache import ResponseCache
from gauntlet.config import load_config
from gauntlet.providers import EchoProvider, OpenRouterProvider, Provider, ProviderError
from gauntlet.report import compare, load_run, to_dict, write_run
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
        t.add_row(
            s["variant"],
            s["model"],
            f"{s['pass_rate']:.0%} ({lo:.0%}–{hi:.0%})  {s['passed']}/{s['n']}",
            str(s["errors"]),
            f"{s['cost_per_1k_requests']:.4f}",
            f"{s['latency_p50_ms']:.0f}",
            f"{s['latency_p95_ms']:.0f}",
        )
    return t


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
) -> None:
    """Run every test case against every variant and write run.json."""
    try:
        cfg = load_config(config)
    except (ValidationError, ValueError, OSError) as exc:
        console.print(f"[red]Invalid config:[/red] {exc}")
        raise typer.Exit(2) from exc
    if max_cost is not None:
        cfg.max_cost_usd = max_cost

    try:
        provider: Provider = EchoProvider() if offline else OpenRouterProvider()
    except ProviderError as exc:
        console.print(f"[red]{exc}[/red]. Set it, or pass --offline to try without a key.")
        raise typer.Exit(2) from exc
    cache = None if no_cache or offline else ResponseCache(cache_path)

    async def go() -> Any:
        try:
            return await run_eval(cfg, provider, cache)
        finally:
            await provider.aclose()

    n_calls = len(cfg.variants) * len(cfg.tests)
    with console.status(f"Running {n_calls} calls across {len(cfg.variants)} variants..."):
        result = asyncio.run(go())
    if cache:
        cache.close()

    path = write_run(result, out)
    data = to_dict(result)
    console.print(_summary_table(data))
    fails = _failures_table(data, show_failures)
    if fails is not None:
        console.print(fails)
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
    run_file: Annotated[Path, typer.Argument(help="A run.json written by `gauntlet run`.")],
    show_failures: Annotated[int, typer.Option(help="Failures to print.")] = 10,
) -> None:
    """Print the summary of a saved run."""
    data = load_run(run_file)
    console.print(_summary_table(data))
    fails = _failures_table(data, show_failures)
    if fails is not None:
        console.print(fails)


@app.command("compare")
def compare_cmd(
    baseline: Annotated[Path, typer.Argument(help="Baseline run.json.")],
    current: Annotated[Path, typer.Argument(help="Current run.json.")],
    fail_on_regression: Annotated[
        bool, typer.Option(help="Exit 1 if any case went from pass to fail.")
    ] = False,
    max_drop: Annotated[
        float, typer.Option(help="Exit 1 if any variant's pass rate drops more than this (0-1).")
    ] = 1.0,
) -> None:
    """Diff two runs: pass-rate changes and cases that flipped."""
    diff = compare(load_run(baseline), load_run(current))
    t = Table(title="Pass rate change vs baseline")
    t.add_column("Variant")
    t.add_column("Δ pass rate", justify="right")
    for v, d in diff["pass_rate_delta"].items():
        colour = "red" if d < 0 else "green" if d > 0 else "white"
        t.add_row(v, f"[{colour}]{d:+.1%}[/{colour}]")
    console.print(t)
    for label, key, colour in (("Regressions", "regressions", "red"), ("Fixes", "fixes", "green")):
        items = diff[key]
        if items:
            console.print(f"[{colour}]{label} ({len(items)}):[/{colour}]")
            for item in items:
                console.print(f"  {item['variant']} / {item['test_id']}")
    worst = min(diff["pass_rate_delta"].values(), default=0.0)
    if (fail_on_regression and diff["regressions"]) or -worst > max_drop:
        raise typer.Exit(1)


if __name__ == "__main__":  # pragma: no cover
    app()
