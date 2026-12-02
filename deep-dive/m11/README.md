# Module 11 deep dive: measuring honestly

Material for the Part 2 page. Every number below is from a run in `recorded-run/` (the lab's assets folder) or from a page named next to it.

## 1. Anatomy of one run as a trace

`recorded-run/01-laptop-telemetry-run/trace.txt` is one ticket, read with `factory/telemetry.py trace`:

- one `claude_code.interaction` span for the prompt, 38.6 s;
- seven `claude_code.llm_request` spans, each with its own token counts and `stop_reason` (`tool_use` five times, `end_turn` twice);
- seven `claude_code.tool` spans. Five have a `claude_code.tool.execution` child; two have only `claude_code.tool.blocked_on_user`: the tool list refused those two Bash calls before they ran;
- the one slow step was a tool, not the model: a Bash execution of 8.6 s (the test run), against 1.1 to 2.7 s per model request.

Three things a trace shows that the run's result message does not:

- **Turns are not model requests.** The CLI reported 9 turns for 7 model requests (laptop) and 7 turns for 4 (Actions). Count requests from the spans or the `api_request` events when you budget.
- **A killed run has no root span.** In `02-laptop-repeated-error/trace.txt` the spans hang under nothing: the interaction span is written when the interaction ends, and the wrapper killed it first. A trace viewer shows such a run as fragments; the run record still has its tokens, from the stream.
- **Cache reads dominate.** 148,358 of the 160,407 tokens of the laptop run were cache reads (92 %). Each request re-reads the conversation so far, so a long run grows faster than its turn count. This is why the lab's ceilings count all tokens, cache reads included: a loop that re-reads a large context is exactly what a ceiling is for.

## 2. What a subscription lets you attribute, and what it does not

- The CLI's cost is "Estimated cost in USD" (the vendor's monitoring page, `cost_usd`; https://code.claude.com/docs/en/monitoring-usage). In the laptop run the telemetry's `api_request` costs added up to exactly the result message's `total_cost_usd` (0.0706658): the same estimate, reported twice. It is not a bill, and it does not tell you how much of your plan's allowance the run used.
- What you can attribute reliably is **tokens and time per ticket**, because the run record ties them to a ticket, a commit and an outcome. That is enough for "usage per merged pull request" and for comparing two harnesses.
- In the gateway run (`08-gateway-stub/`) the same request was 0.008 by the CLI's estimate and 0.02 by the gateway's ledger, with made-up prices. Two meters disagree whenever their price tables differ. **The meter that enforces the budget must be the one outside the agent.**
- Metrics need care: the CLI's counters are delta counters (`aggregationTemporality` 1 in `telemetry/metrics.jsonl`). Read through the collector's Prometheus page, the cache-read counter showed 93,104 where the five deltas in the file add up to 148,358. Totals came out right from the events, the spans and the run record. The OpenTelemetry variable `OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE=cumulative` is the usual remedy; it was not tried here.

## 3. Why the stop controls must sit outside the model

The repeated-error ticket (`02-laptop-repeated-error/prompt.md`) told the agent to retry up to five times. A model that follows instructions keeps going; a model in a confused state keeps going too. The wrapper counted three identical tool errors and killed the container 12 s in, while the agent was already asking for a fourth try. Nothing the model could say changed that decision, because the wrapper reads the CLI's stream, not the model's opinion.

Where each control acted, measured:

| Control | Recorded | Latency or overshoot |
|---|---|---|
| Kill switch before a call | `03-laptop-kill-switch/before-the-run.txt` | refused in under a second, no container |
| Kill switch during a call | `03-laptop-kill-switch/during-the-run.txt` | 2 s from the file appearing to the wrapper returning |
| Usage ceiling during a call | `04-.../ceiling-during-the-run.txt` | 41,899 tokens against a 40,000 ceiling: checked every 2 s, and a response arrives whole |
| Gateway run budget | `08-gateway-stub/prove-budgets.json` | 0.06 spent against 0.05: checked before each request, against what was spent so far |
| Circuit breaker | `04-.../breaker-reset-and-task-ceiling.txt` | refused the call after three stopped calls in a row |

Every control that reads spend after the fact overshoots by up to one unit of work (a response, a request). Set ceilings with that margin in mind, and put a hard stop that does not depend on the model (the timeout, the container) underneath them.

The agent CLI also has its own budget flag: its help says `--max-budget-usd <amount>`, "Maximum dollar amount to spend on API calls (only works with --print)" (`claude --help` in the agent image). It runs in the same process as the agent loop and reads the same client-side estimate; the lab's controls are in a different process, and the gateway's in a different machine.

## 4. Counter-metrics: keeping a headline number honest

`counter_metrics.py` reads two scorecards and flags a headline that improved while the number it can be traded against got worse:

| Headline improves | Counter that would expose it |
|---|---|
| gate first-pass yield up | reverts within 7 days up (easier gates, worse changes) |
| lead time, ticket to merge down | factory review wait near zero (merging without reading), or reverts up |
| usage per merged pull request down | gate first-pass yield down (cheaper runs that fail more) |
| rework rounds down | reverts within 30 days up |

Pull request counts and tokens spent are activity, not outcome. The recording's scorecard (`recorded-run/07-scorecard/report.txt`) shows why sample size matters: two merged factory pull requests, so every per-merge number is a small sample, and every merge younger than 7 days, so the revert rates cannot be computed yet. The scorecard says "no data" and "small sample" instead of a number.

## 5. Judging a harness change with the model held fixed

A change to the prompt, the hooks, the tool list or the turn limit is judged on the same tickets, before and after, with the same model. `harness_compare.py --before A.jsonl --after B.jsonl` pairs the ledger lines by task, refuses when the model id field differs (it never prints the id), and reports how many tasks the change fixed and broke, with an exact sign test. Two fixed out of two is p = 0.5: a hint, not a finding. Run each ticket more than once on each side before you believe a difference, because the same ticket can pass and fail on the same harness.

## 6. The OpenTelemetry GenAI conventions are still moving

The GenAI semantic conventions now live in their own repository (https://github.com/open-telemetry/semantic-conventions-genai); the page on opentelemetry.io says "This page has moved and is no longer maintained in this repository." The spans document there says "**Status**: Development" and names attributes such as `gen_ai.operation.name`, `gen_ai.provider.name` and `gen_ai.response.model` (https://raw.githubusercontent.com/open-telemetry/semantic-conventions-genai/main/docs/gen-ai/gen-ai-spans.md).

The agent CLI's own spans, in the recorded runs, use `gen_ai.system` and its own token names (`input_tokens`, `cache_read_tokens`), not the convention's. What to do while both move:

- keep one mapping from the vendor's names to your run record, in one file (`factory/telemetry.py`), and test it against a real run's files (`factory/tests/fixtures/telemetry-run/`);
- keep an allow-list, so a renamed or new field is dropped until you choose it;
- keep the run record in your own schema (`factory-run-record/1`), so the scorecard does not change when the vendor's names do.

## Files

| File | What it does |
|---|---|
| `harness_compare.py` | before and after a harness change, same model, per task |
| `counter_metrics.py` | flags a headline that improved while its counter got worse |
| `tests/test_deep_dive_m11.py` | tests for both |
