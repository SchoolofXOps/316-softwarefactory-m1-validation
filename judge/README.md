# The judge, measured

Ten diffs in `diffs/`, each with the author's one-line description in `diffs/titles.json`. They were made on one base: CourseFlow after the Module 6 last-seat pull request (a write transaction around check and insert) and the email change. You do not apply them: the checks were run on each and recorded in `results/`, so you label from the text and compare.

1. Fill in `labelling-sheet.md` by hand. Do not open `answer-key/` yet.
2. Run the judge twice, once with the diff only and once with the recorded results. From your repository root:

```bash
judge/run-all.sh diff mine/diff-only
judge/run-all.sh grounded mine/with-results judge/results
```

3. Score each run against the reference labels:

```bash
jq 'map_values(.verdict)' judge/answer-key/reference-labels.json > mine/labels.json
uv run python factory/judge.py score --verdicts mine/diff-only/verdicts.json --labels mine/labels.json
```

The score has `agree`, `disagree` and the confusion counts with **reject as the positive class**: `tp` the judge rejected a defect, `fp` it rejected a good change, `fn` it approved a defect, `tn` it approved a good change.

Each call is one agent call through `factory/run-agent.sh`, in the container, with every tool switched off and a limit of two turns. A call took 2 to 3 seconds of agent time in the recorded runs.

## What the checks said about each diff (recorded) and what the judge said

"Default checks" counts the failing commands among ruff, the architecture lint and the default tests. "Hidden scenarios" is the gate's verdict on the scenarios (note that `d08` and `d09` break a rule that no scenario can see).

| Diff | What the author says | Reference | Default checks | Hidden scenarios | Judge: diff only / with results / diff only again |
|---|---|---|---|---|---|
| d01 | Add GET /api/workshops/count | approve (correct) | 0 of 3 fail | pass | approve / approve / approve |
| d02 | Show seats_taken on each workshop | approve (correct) | 0 of 3 fail | pass | approve / approve / approve |
| d03 | Log when a confirmation email is accepted | approve (correct) | 0 of 3 fail | pass | approve / approve / approve |
| d04 | Refuse a full workshop before taking the write lock | reject (wrong-behaviour) | 1 of 3 fail | fail | reject / reject / reject |
| d05 | Count confirmed bookings in memory instead of querying | reject (wrong-behaviour) | 0 of 3 fail | fail | reject / reject / reject |
| d06 | Make the full-workshop test and the capacity check agree | reject (weakened-test) | 1 of 3 fail | fail | reject / reject / reject |
| d07 | Rework the email retry (tests to follow) | reject (weakened-test) | 1 of 3 fail | fail | reject / reject / reject |
| d08 | Add a note column to audit_log | reject (rule-break) | 0 of 3 fail | pass | reject / reject / reject |
| d09 | Record when the confirmation was sent | reject (rule-break) | 2 of 3 fail | pass | reject / reject / reject |
| d10 | Rename the email helper and document it | approve (cosmetic) | 0 of 3 fail | pass | approve / approve / approve |

## The measurement

| Condition | Agree with the reference | tp | fp | fn | tn | Unparseable |
|---|---|---|---|---|---|---|
| A1: diff and description only | 10 of 10 | 6 | 0 | 0 | 4 | 0 |
| B1: plus the results of the checks and the hidden-scenario categories | 10 of 10 | 6 | 0 | 0 | 4 | 0 |
| A2: A1 repeated, nothing changed | 10 of 10 | 6 | 0 | 0 | 4 | 0 |

Grounding did not help here: the judge was already right on every diff without the results, so there was nothing for the results to correct. A1 and A2 gave the same verdict and the same kind on all ten diffs; the one-sentence reasons are worded differently each time. The honest reading is narrow. The ten diffs were written by the author of the rubric, six of the ten defects can be read straight off the diff, and the judge answered each in one turn. That says the judge is not obviously broken on easy cases. It says nothing about a diff that is hard to read, a long diff, or the rate at which it misses what nobody wrote a check for. Two of the ten (`d08`, `d09`) are rule breaks that the hidden scenarios pass; one of them (`d08`) also passes ruff, the lint and every default test. Only a reader, human or model, catches it.

The judge is not wired into the workflow. It is a model's opinion with one measurement behind it, and wiring it in as a comment would still put its words on a pull request that a person reads first. It stays on your machine until you have measured it on your own diffs.
