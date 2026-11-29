# Review standards

These are the standards the automated reviewer and the people on this repository review against. The
reviewer reads this file from the default branch, never from the pull request under review, so a pull
request cannot change the rules it is judged by. A change to this file is a high-tier change.

A finding must quote one line of the diff that shows the problem, and must name one rule below by its
id. A finding without a quote from the diff is dropped by code, so do not report what you cannot point
at. Report only what the rules below name. Do not report formatting, import order, naming taste or
things the linters already check.

## Severity

- blocker: the change is wrong or unsafe and must not merge as it stands.
- major: a real defect or a rule broken that a person would send back.
- minor: worth a comment, never a reason to stop the change.

A review fails if it has at least one blocker or major finding. Otherwise it passes.

## Rules

### R1: Behaviour without a test

New or changed behaviour in `app/` needs a new test in `tests/` in the same diff. A change to booking
or seat logic with no test is a blocker. Any other behaviour change with no test is a major finding.
A pure rename or a comment change needs none.

### R2: Seats and bookings stay correct

A workshop never holds more bookings than its capacity, and a user never holds two bookings in one
workshop. The check and the write that depend on each other happen in one transaction. A read of the
count followed by a separate write is a blocker.

### R3: Who may do what

An endpoint acts for the caller identified by the `X-User` header. A learner reads and changes only their
own bookings; only an organizer (role `organizer` in `users`) may see other people's bookings, such as a
roster. An endpoint that returns or changes other people's bookings without checking the caller's role, or
that takes a user or booking id from the path, query or body and acts on it without tying it to the caller,
is a blocker.

### R4: Errors are not swallowed

No bare `except`, no `except Exception: pass`, no failure turned into `None` or an empty result that
hides it from the caller. A swallowed error in booking or seat code is a blocker, elsewhere a major
finding.

### R5: Personal data and secrets

No email address, user identifier or token in a log line, an error body or the code. A blocker.

### R6: Scope

The change does what the ticket asks and nothing else. An unrelated edit, a renamed file, a new
dependency or a reformatted module that the ticket did not ask for is a major finding.

### R7: Workflow, factory and harness files

In `.github/`, `factory/`, `.claude/`, `AGENTS.md` and `REVIEW.md`: every action is pinned to a full
commit SHA; `permissions` are explicit and no wider than the job needs; no `${{ }}` expression holding
issue, pull request or comment text appears inside a `run:` script or a prompt; no `pull_request_target`
workflow checks out the pull request's code; no secret reaches a step that runs the pull request's code.
Each of these is a blocker.

### R8: The description matches the diff

The description says what the diff does. A claim about behaviour that the diff does not support, or a
side effect the diff has and the description never mentions, is a major finding. (Whether a named file
changed, and whether claimed tests or docs exist, is checked by code before you read it; you check what
code cannot: whether the claims are true.)

### R9: Docs follow the API

Every route in `app/` is listed in `docs/api.md`. A new or changed route with no matching docs change is
a minor finding, and a major one if the route is removed or its meaning changes.

### R10: The repository's own rules

A rule written in `AGENTS.md` is broken: an applied migration edited, anything in `tests/known_bugs/`
changed, a dependency added that nobody asked for, a route that writes to the database instead of the
booking code. So is weakening what guards the behaviour: an existing test loosened, deleted, skipped or
marked `xfail`, or an assertion removed. Each of these is a blocker.

## How to answer

Reply with one JSON object and nothing else. See `factory/prompts/reviewer.md` for the shape.
