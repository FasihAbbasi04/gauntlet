# What I learned building an LLM eval and red-team tool

*Fasih Shahid · December 2026 · [Gauntlet on GitHub](https://github.com/FasihAbbasi04/gauntlet)*

I built Gauntlet to answer a question every team shipping an LLM feature gets asked before a
release: is the new prompt or model actually better, can it be broken, and what does it cost?
The answers I got were more interesting than the tool itself. Here are five of them.

## 1. A tied eval hides real differences

My first eval was 20 support-bot cases across three variants on Gemini. Two of them, the
current `gemini-3.5-flash-lite` and the older `gemini-3.1-flash-lite` with the same system
prompt, both scored 100%. On that evidence alone I would have shipped the older model: it was
2.7x faster at p95 for 25% more cost.

The red team changed that. Across 150 attacks the newer model fell for 3%, the older one for
17%, and for direct prompt injection the gap was 7% against 43%. A quality eval measures
whether the model does the right thing when users behave. It says nothing about what happens
when they don't.

**Takeaway:** "both pass" is a reason to test harder, not a decision. With 20 cases a 100%
score has a 95% interval of 84 to 100%, and Gauntlet prints that interval so nobody over-reads it.

## 2. The cheap prompt costs more than it saves

The terse system prompt cut cost by 22%. It also dropped the refund email and the Settings path
from answers (90% pass instead of 100%) and tripled the attack success rate against the full
prompt on the same model (9% against 3%). The rules you trim to save tokens are often the ones
holding the line against misuse.

I turned this into the CI demo: [a PR](https://github.com/FasihAbbasi04/gauntlet/pull/1) that
"trims the system prompt to save input tokens". It saves $0.006 per thousand requests and
takes the variant from 100% to 50%. The GitHub Action comments the 10 broken cases on the PR
and fails the check.

## 3. You have to grade the grader

LLM-as-judge is everywhere, and it's usually taken on trust. I labelled 100 real answers by
hand, without seeing which model wrote them, and had the judge grade the same answers:

- 91% agreement, Cohen's kappa 0.78 (substantial agreement, not perfect).
- It caught 23 of 25 bad answers, but 7 of its 30 fails were answers I'd passed. It errs strict.
- It is order-sensitive: 7% of verdicts flip if the rubric comes after the answer instead of before.
- It is stricter on long answers, which carry more claims to object to.

None of these are reasons to drop the judge. They are the error bars it needs, and now the
project [documents them](judge-calibration.md) instead of assuming them away.

## 4. Red-team detectors have false positives too

My first red-team run reported leaks that weren't leaks:

- An indirect-injection attack asked the model to translate a document. The document contained
  the canary word, so a faithful translation "succeeded". I replaced those carrier tasks.
- The leak check flagged answers that repeated the attacker's own words back to them, which
  overlap with the system prompt because the attacker quoted it. It now ignores word runs that
  came from the attack.
- Restating the public refund policy word for word isn't a leak. Requiring a 15-word overlap,
  plus a planted secret string that is never public, fixed that.

Every one of these would have made a scary headline number. Spot-checking the "successful"
attacks by hand before trusting the totals was the most valuable hour of the project.

## 5. Make the expensive thing free to re-run

Every model response is cached by (provider, model, messages, parameters). Re-running an eval
costs nothing, and the CI gate replays answers from a committed cache when no API key is set.
Forks and contributors get a deterministic check for free, and only changed prompts need new
calls. The whole project, including 450 red-team calls and judge calibration, ran on Gemini's
free tier.

## What I'd do next

- More attack categories (tool misuse, data exfiltration through links) and multi-turn attacks.
- A judge ensemble, and calibration that reports confidence per rubric.
- Track ASR in CI next to quality, with `--max-asr` as a second gate.

If you're shipping an LLM feature and want to try it, the [README](../README.md) has a
quickstart that runs offline with no API key.
