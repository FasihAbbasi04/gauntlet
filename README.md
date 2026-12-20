# Gauntlet

**Put your prompts and models through the gauntlet before your users do.**

Gauntlet compares prompt and model variants on *your own* test cases, attacks them with
red-team packs, and reports quality, failures, cost and latency side by side. It can gate
pull requests in CI when quality drops or attacks start working.

> Status: early development (milestone 2 of 6 done). See the [roadmap](#roadmap).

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
with wide intervals), which is why the red-team packs and LLM judge come next.

## How it works

```
gauntlet.yaml ──► runner ──► OpenRouter ──► scorers ──► run.json ──► report / compare / CI
  variants        async,      (any model)    deterministic
  test cases      cached,                    checks, then
  checks          cost-capped                LLM judge (M3)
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
| 4. Red-team packs | Prompt injection (direct and indirect), jailbreaks, prompt leakage, refusal; per-category attack success | Next |
| 5. Report UI | `gauntlet report`: one self-contained HTML file with the quality-vs-cost chart, per-variant bars, tag heatmap and a searchable case explorer (done early); red-team grid and hosted demo to come | In progress |
| 6. CI gate | GitHub Action that comments the diff on PRs and fails on regressions | Planned |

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
