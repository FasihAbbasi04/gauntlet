# Gauntlet: product requirements

## Problem
Teams shipping LLM features change prompts and models with no fast way to see what broke,
whether it can be attacked, or what it will cost. Testing is manual and safety testing is skipped.

## Target user
An engineer or PM on a small team (2 to 20 people) with one or two LLM features and no ML
platform team. They will not adopt a heavy enterprise tool.

## Jobs to be done
1. Before a release, compare the new prompt or model to the current one on our own cases.
2. Check that common attacks (prompt injection, jailbreaks, prompt leakage) do not work.
3. Know cost per 1,000 requests and p95 latency before committing to a model.

## Goals
- Compare 2 to 4 prompt/model variants on a user's own test set.
- Red-team packs with per-category attack success rates.
- Cost and latency (p50, p95) per variant from real token usage.
- Block pull requests when quality drops or attacks succeed more often.
- Measure how far the LLM judge agrees with human labels.

## Non-goals (MVP)
Production tracing, fine-tuning, multi-tenant accounts and billing, every provider.

## Success metrics
| Metric | Target |
| --- | --- |
| Time to first report | Under 10 minutes from clone |
| Judge agreement with human labels | 85%+, Cohen's kappa 0.6+ on 100 labels |
| Red-team coverage | 5 categories, 150+ attacks |
| Seeded regressions caught in CI | 100% (5 of 5) |
| Cost of the full demo run | Under $0.50 |

## Cut from MVP (in the backlog)
Parameter sweeps, test generation from a product description, multi-turn attacks,
PDF export, local models.
