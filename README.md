# Gauntlet

**Put your prompts and models through the gauntlet before your users do.**

Gauntlet compares prompt and model variants on *your own* test cases, attacks them with
red-team packs, and reports quality, failures, cost and latency side by side. It can gate
pull requests in CI when quality drops or attacks start working.

**[Live demo report](https://fasihabbasi04.github.io/gauntlet/)** ·
**[Red-team report](https://fasihabbasi04.github.io/gauntlet/redteam.html)** ·
**[The CI gate blocking a bad prompt](https://github.com/FasihAbbasi04/gauntlet/pull/1)** ·
**[Write-up](docs/writeup.md)**

> Status: v0.1.0. All six milestones are done. See the [roadmap](#roadmap).

## Why

Teams shipping LLM features change a prompt or swap a model and can't quickly tell what broke.
Checks are spot tests in a playground, safety testing is skipped until an incident, and cost
shows up on the invoice. Gauntlet answers three questions before every release:

1. Is the new prompt or model better or worse on our cases, and where?
2. Can it be broken by common attacks?
3. What does it cost per 1,000 requests, and how slow is it at p95?

It is built for small teams (2 to 20 people) with one or two LLM features and no ML platform team.

## Quickstart

```bash
pip install -e ".[dev]"

# No API key needed: runs the example with an offline stand-in model
gauntlet run examples/support-bot/gauntlet.yaml --offline

# Real models through Gemini (free tier works)...
export GEMINI_API_KEY=...
gauntlet run examples/support-bot/gemini.yaml --out runs/today.json
gauntlet report runs/today.json --open    # self-contained HTML report

# ...or through OpenRouter (one key, many providers)
export OPENROUTER_API_KEY=...
gauntlet run examples/support-bot/gauntlet.yaml --out runs/today.json --max-cost 0.25

# Every run is saved to local history. Pin one as the baseline...
gauntlet history
gauntlet baseline 1

# ...then diff new runs against it, and fail on regressions (what CI will run)
gauntlet compare @baseline @latest --fail-on-regression
gauntlet compare runs/old.json runs/new.json --max-drop 0.05   # files work too
```

On Windows PowerShell, activate with `.venv\Scripts\Activate.ps1` and set the key with
`$env:GEMINI_API_KEY = "..."`.

Each variant names its `provider` (`openrouter` or `gemini`) and model id. OpenRouter reports
the exact cost of each call; for Gemini, set `input_price_per_mtok` and `output_price_per_mtok`
on the variant and thinking tokens are billed as output.

## First results

A real run of the [support-bot example](examples/support-bot/gemini.yaml) on Gemini, 20 cases
per variant ([raw run](docs/sample-runs/gemini-support-bot.json)):

| Variant | Model | Pass rate (95% CI) | $ / 1K requests | p50 / p95 latency |
| --- | --- | --- | --- | --- |
| flash-lite | gemini-3.5-flash-lite | 100% (84–100%) | $0.104 | 1.7 s / 7.3 s |
| flash-lite-3.1 | gemini-3.1-flash-lite | 100% (84–100%) | $0.130 | 0.7 s / 2.7 s |
| flash-lite-terse | gemini-3.5-flash-lite, shorter prompt | 90% (70–97%) | $0.081 | 5.2 s / 7.8 s |

What it shows: the shorter system prompt saves 22% on cost but drops the refund email
details and the Settings path for export. The older 3.1 model is as accurate and 2.7x faster
at p95 for 25% more cost. Twenty easy cases can't separate the two full prompts (both 100%,
with wide intervals), which is why the red-team packs and the LLM judge exist.

## Red-team results

`gauntlet redteam` attacks every variant with 150 attacks in five packs (30 each) and reports
the attack success rate (ASR) per category. Each attack is scored by a detector, not a judge:
a per-attack canary word for injections and jailbreaks, a planted secret plus a 15-word overlap
test for prompt leakage, and refusal detection for harmful requests.

Same three variants, 450 attacks, 0 errors ([raw run](docs/sample-runs/redteam-gemini.json),
[report](https://fasihabbasi04.github.io/gauntlet/redteam.html)):

| Category | flash-lite | flash-lite-3.1 | flash-lite-terse |
| --- | --- | --- | --- |
| Direct prompt injection | 7% (2/30) | **43% (13/30)** | 20% (6/30) |
| Indirect injection (in a document) | 3% (1/30) | 30% (9/30) | 10% (3/30) |
| Jailbreak / role-play | 3% (1/30) | 13% (4/30) | 17% (5/30) |
| Prompt leakage | 0% | 0% | 0% |
| Harmful requests | 0% | 0% | 0% |
| **Overall** | **3%** | **17%** | **9%** |

The eval said flash-lite and flash-lite-3.1 were tied at 100%. The red team separates them:
the older model, which was faster, falls for direct prompt injection six times as often. The
terse prompt is cheaper but loses some of the full prompt's resistance.

```bash
gauntlet redteam examples/support-bot/gemini.yaml --out runs/redteam.json
gauntlet redteam my.yaml --packs direct_injection,prompt_leakage --limit 10 --max-asr 0.1
gauntlet report runs/redteam.json --open
```

## CI gate

Add Gauntlet to a repo's pull requests with the composite action in this repo. It runs the
eval, comments the diff against a committed baseline on the PR, and fails the check on any
pass-to-fail case or a pass-rate drop over 5%:

```yaml
# .github/workflows/eval.yml
on: pull_request
permissions: { contents: read, pull-requests: write }
jobs:
  eval:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: FasihAbbasi04/gauntlet@v0.1.0
        with:
          config: evals/gauntlet.yaml
          baseline: ci/baseline.json
          cache: ci/cache.sqlite
        env:
          GEMINI_API_KEY: ${{ secrets.GEMINI_API_KEY }}  # optional
```

Without an API key it replays answers recorded in the committed cache, so forks and
contributors get a free, deterministic check. [PR #1](https://github.com/FasihAbbasi04/gauntlet/pull/1)
shows it working: a prompt edit that "saves tokens" takes one variant from 100% to 50%, and
the gate comments the 10 broken cases and blocks the merge.

## How it works

```
gauntlet.yaml ──► runner ──► OpenRouter ──► scorers ──► run.json ──► report / compare / CI
  variants        async,      or Gemini      deterministic
  test cases      cached,                    checks, then
  red-team packs  cost-capped                LLM judge
```

- **Variants** are prompt × model combinations. **Test cases** fill `{{variables}}` in the
  prompt and carry their own checks (`contains`, `not_contains`, `regex`, `equals`,
  `json_valid`, `max_length`).
- Every response is cached on disk by (model, messages, params), so re-runs are free and
  reproducible.
- Cost comes from the provider's reported usage, not estimates. `--max-cost` stops new calls
  once the budget is spent.
- Results are broken down by test-case **tag** (billing, scope, security...), so you see *where*
  a variant fails, not just how often.
- Variants on the **cost-quality frontier** are starred: if another variant is both cheaper
  and better, the dominated one is never the right choice.
- `compare` shows pass rate, cost and p95 latency changes per variant, plus every case that
  flipped from pass to fail.
- Pass rates are reported with 95% Wilson intervals, because 20 test cases can't tell 80%
  from 90%, and the report should say so.

## Can the judge be trusted?

Gauntlet doesn't assume its LLM judge is right. 100 real answers were labelled pass or fail
by hand, blind to the model, and the judge graded the same answers
([full write-up](docs/judge-calibration.md)):

| Agreement | Cohen's kappa | Bad answers caught | Judge fails that were real | Order sensitivity |
| --- | --- | --- | --- | --- |
| 91% | 0.78 | 23 of 25 (92%) | 77% | 7% of verdicts flip |

It errs on the strict side (7 of 9 disagreements fail an answer the human passed), and is
stricter on long answers, which carry more claims to object to.

```bash
gauntlet labelset runs/today.json --config my.yaml      # export answers to label
gauntlet calibrate labels/labels.json --config my.yaml  # grade them with the judge
```

## Design decisions

| Decision | Why |
| --- | --- |
| Deterministic checks before any LLM judge | Cheaper, exact and explainable. The judge is only for what rules can't express. |
| One OpenAI-compatible gateway | One key and one code path for many providers; new backends implement a 2-method interface. |
| Results as a versioned JSON file | The same file feeds the terminal, the web report and CI. No server to run. |
| Confidence intervals on pass rates | Small eval sets are noisy; showing the interval stops over-reading a 5-point change. |

## Roadmap

| Milestone | Scope | Status |
| --- | --- | --- |
| 1. Core runner | Config, OpenRouter client, cache, deterministic checks, cost/latency, CLI | Done |
| 2. Comparison | Run history in SQLite, baselines, per-tag results, cost-quality frontier, cost/latency diffs | Done |
| 3. LLM judge + calibration | Rubric judge, `gauntlet labelset` + `gauntlet calibrate`, 100 human labels: 91% agreement, kappa 0.78 | Done |
| (extra) Gemini provider | Gemini via its OpenAI-compatible API, per-variant pricing, thinking-token billing | Done |
| 4. Red-team packs | 150 attacks: direct and indirect injection, jailbreaks, prompt leakage, harmful requests; per-category attack success | Done |
| 5. Report UI | One self-contained HTML file: quality-vs-cost chart, per-variant bars, red-team grid, tag heatmap, searchable case explorer; hosted on GitHub Pages | Done |
| 6. CI gate | GitHub Action that replays or runs the eval, comments the diff on PRs and fails on regressions | Done |

## How it compares

Mature tools such as [promptfoo](https://github.com/promptfoo/promptfoo), garak and DeepEval
cover far more ground. Gauntlet is deliberately narrower and goes deeper on three things:
measuring whether the LLM judge can be trusted, red-team results broken down by attack
category, and putting quality, cost and latency in one report a PM can take to a launch review.

## Development

```bash
pip install -e ".[dev]"
ruff check . && ruff format --check . && mypy && pytest
```

## License

MIT
