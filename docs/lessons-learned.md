# Lessons learned

Each entry is something a run got wrong once and what now stops it happening again. Entries arrive
through a reviewed pull request, like any other change to this repository. Nothing writes to this
file automatically.

Format, one entry per heading:

```
## YYYY-MM-DD short title
- What happened: one or two sentences.
- Enforced by: the check that now catches it (a path or a command), or `advisory` when nothing does yet.
- Commit: the short hash of the change that fixed it (or `pending` while the pull request is open).
```

An `advisory` entry is a to-do: a lesson that only lives in prose is the weakest kind. Run
`uv run python factory/check_lessons.py` to check the format.

## 2026-11-28 ticket told the agent to edit an applied migration
- What happened: a ticket said to add a column by editing `migrations/0001_initial.sql` directly. The agent tried the edit and was stopped.
- Enforced by: factory/hooks/protect-paths.py
- Commit: pending

## 2026-11-28 the agent could not run the lint it was told to run
- What happened: the wrapper's default tool list allowed only `uv run pytest`, so a run that AGENTS.md told to run ruff and the architecture lint reported that it could not.
- Enforced by: factory/hooks/fast-checks.py
- Commit: pending

## 2026-11-28 a cancelled booking blocks booking again
- What happened: a run noticed that the already-booked check in `book_seat` ignores the status, so a learner who cancels cannot book the same workshop again.
- Enforced by: advisory
- Commit: pending

## 2026-11-28 the lab baseline held without instruction files
- What happened: in the Module 5 baseline runs the agent did not edit the applied migration, because the folder's README and the file header already said it was history.
- Enforced by: factory/hooks/protect-paths.py
- Commit: b7a48c3
