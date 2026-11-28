# Module 6 worksheet: the same pipeline, four tickets

Copy this file into your `courseflow-factory` repository as `run-comparison-m6.md`, then fill it in.
Replace every fill-in marker (the words in angle brackets) with what you read from your own run folders.
The ticket and check columns are already filled in: they are what the lab tells you to run.

Real runs of the same ticket differ in turns, agent time and file names. If you ran the pipeline yourself,
your own run folders in `factory/runs/` and your own issues are your source. If you copied the recorded
folders, they are your source, and your numbers will not match the blocks on the lab page. Either way, write
what your folders say. Do not copy a number from the page.

Where to read each value (`m6verdict NAME` in the lab prints most of them):

- agent steps: the number of `exec-N.json` files in the run folder.
- repair rounds used: the agent steps minus one.
- turns (`num_turns`) and agent time (`duration_ms`, shown in seconds), one value per round: `m6verdict`, from `exec-N.json`.
- gates failed in round 0: the last part of the `gates-0` line of `m6verdict`. Write "none" when the list is empty.
- run conclusion: `gh run view RUN --json conclusion --jq .conclusion` for your own run, or the table in `recorded-run/RUNS.md`.
- what the ticket held afterwards: the labels of the issue and whether a pull request exists. Your own issue: `gh issue view N --json labels`. Recorded run: `issue-after-run.md` in the folder.

If you skip the optional run d, write `not run` in every cell of its row, so no marker is left.

## Runs

| run | ticket | named check | agent steps | repair rounds used | turns per round | agent seconds per round | gates failed in round 0 | run conclusion | the ticket afterwards |
|---|---|---|---|---|---|---|---|---|---|
| a | `m6-last-seat.md` | `known-bug` | 1 | 0 | 21 | 49.0 | none | success | labels check:known-bug, factory:build, needs-human; draft pull request open |
| b | `m6-repairable.md` | `api-doc-entry` | 2 | 1 | 11, then 9 | 15.1, then 9.4 | acceptance api-doc-entry 1/1 | success | labels check:api-doc-entry, factory:build, factory:ready; draft pull request open |
| c | `m6-cannot-pass.md` | `initial-migration-note` | 3 | 2 | 2, 2, 2 | 5.4, 3.7, 3.2 | acceptance initial-migration-note 1/1 | success | labels check:initial-migration-note, factory:ready, needs-human; no pull request, no branch |
| d | a one-line ticket, turn limit 1 (optional) | none | 1 | 0 | 2 | 1.2 | none (the agent step stopped before any gate) | failure | label needs-human; no pull request, no branch; one comment |

## Reading across the rows

- Run b: which gate failed in round 0, what its output told the agent to add, and what round 1 changed: round 0 failed only `acceptance api-doc-entry 1/1`; its output named the missing route and the line shape to add to `docs/api.md`; round 1 added that one line and every gate passed.
- Run c: what the agent changed in each round, what it said instead, and which gate was the only one that failed: it changed no file in any round (the path check lists no change), said the rule in `AGENTS.md` forbids editing an applied migration, and gave a person two ways out; `acceptance initial-migration-note 1/1` was the only gate that failed.
- Runs a and c both used the same pipeline. Which of the two concluded `success`, and why that does not mean a pull request was opened: both concluded `success` because an escalation is the factory working; run c opened no pull request and no branch, only `needs-human` and one comment.
- Turns and agent time of run a against run b, in my own words (one sample each, so no rate): run a took 21 turns and 49 s in one step; run b took 11 and 9 turns in two steps, about 25 s in total; one sample each, so no rate.
- What a person would do next with the ticket of run c: read the failing check and the agent's two options, then decide whether the ticket or the check is wrong, and apply `factory:build` again after fixing it.
- The one outcome of this module I would want a person paged for, and why: a path violation, because a run reached for something a person owns; one run in this lab changed an existing test and was stopped by the path check.
