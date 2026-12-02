#!/usr/bin/env python3
"""status_text.py: the words the factory writes on a ticket, one message per outcome.

Each message says what happened, what was and was not left behind, where the evidence is, and what
a person does next. Text that came from the agent or from a command (a failing test's output, the
agent's own error) is only ever placed inside a code fence, with a fence longer than any run of
backticks inside it, so it cannot become a link, a mention or a heading on the ticket.

Usage:  uv run python factory/status_text.py --kind KIND --run-url URL
        [--rounds-used N] [--text-file F] [--reason TEXT] [--pr-url URL]
Kinds:  refused filtered escalated path_violation no_change agent_error cancelled timed_out
        failed push_failed pr_opened holdout_failed gate_unavailable wip_limit
        stopped factory_stopped (Module 11: a control outside the model stopped the run, or the
        kill switch or circuit breaker kept it from starting)
Exit:   0 text printed, 2 usage error.
Standard library only.
"""

import argparse
import re
import sys

MAX_ROUNDS = 2
RETRY = (
    "To try again, fix what is described above, then apply `factory:build` to the ticket again. "
    "The label was taken off so that applying it starts a fresh run."
)
RETRY_AS_IS = (
    "To run it again, apply `factory:build` to the ticket again. The label was taken off so "
    "that applying it starts a fresh run."
)
LEFT_BEHIND = "No pull request was opened and no branch was pushed."


def fenced(text):
    text = (text or "").strip() or "(nothing recorded)"
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}text\n{text}\n{fence}"


def rounds_phrase(rounds_used):
    n = rounds_used if isinstance(rounds_used, int) else MAX_ROUNDS
    return f"{n} repair round{'s' if n != 1 else ''}"


def compose(kind, run_url, rounds_used=None, text="", reason="", pr_url=""):
    run = f"Run: {run_url}"
    where = (
        "The job summary on the run page has the evidence block. The attempt's changes and the "
        "check output are in the run's `factory-run` artifact for 7 days."
    )
    messages = {
        "refused": (
            "**Not started.** The build label was not accepted.\n\n"
            f"{reason}\n\n{LEFT_BEHIND} The label `factory:build` was taken off."
        ),
        "filtered": (
            "**Not started.** The ticket text was stopped by the pre-check, before any agent "
            "read it. It matched:\n\n"
            f"{reason}\n\n"
            "The pre-check is a tripwire for obvious markers, not a defence, and it can be "
            "wrong. A person reads the ticket and decides. "
            f"{LEFT_BEHIND} The ticket now has `needs-human` and `factory:build` was taken off."
        ),
        "escalated": (
            "**Stopped after "
            f"{rounds_phrase(rounds_used)} and handed to a person.** The workflow's own checks "
            "still fail, so the agent's work was not offered as a pull request. "
            f"{LEFT_BEHIND}\n\nWhat failed after the last round:\n\n{fenced(text)}\n\n"
            f"{where}\n\nThe ticket now has `needs-human` and `factory:build` was taken off. "
            f"{RETRY}"
        ),
        "path_violation": (
            "**Stopped: the change reached outside what a run may touch.** "
            f"{LEFT_BEHIND}\n\n{fenced(text)}\n\n"
            "Changes outside `app/`, `docs/`, new tests and new migrations are made by a "
            f"person.\n\n{where}\n\nThe ticket now has `needs-human`. {RETRY}"
        ),
        "no_change": (
            "**Stopped: the agent changed no files**, so there is nothing to review. "
            f"{LEFT_BEHIND}\n\n{where}\n\n{RETRY_AS_IS}"
        ),
        "agent_error": (
            "**Stopped: the agent reported an error.** This is a fault in the run, not a "
            f"judgement on the ticket. {LEFT_BEHIND}\n\nWhat the agent reported:\n\n"
            f"{fenced(text)}\n\n{RETRY_AS_IS}"
        ),
        "cancelled": (
            f"**The run was cancelled.** {LEFT_BEHIND} Nothing is half done: there is no "
            f"branch to clean up.\n\n{RETRY_AS_IS}"
        ),
        "timed_out": (
            "**The run hit its time limit and was stopped.** "
            f"{LEFT_BEHIND}\n\nThe limit is a repository setting "
            f"(`FACTORY_BUILD_TIMEOUT_MINUTES`). {RETRY_AS_IS}"
        ),
        "failed": (
            "**The run failed before it could finish.** "
            f"{LEFT_BEHIND}\n\nThe run page shows which step failed.\n\n{RETRY_AS_IS}"
        ),
        "push_failed": (
            "**The checks passed but the branch could not be pushed or the pull request could "
            "not be opened.** No pull request was opened by this run, and a branch this run had "
            f"pushed was removed again.\n\n{fenced(text)}\n\n"
            "A common cause is a branch named `factory/issue-N` that already exists from an "
            "earlier run whose pull request was closed. Delete that branch, or check that "
            f"Actions may create pull requests. {RETRY_AS_IS}"
        ),
        "holdout_failed": (
            "**Stopped: the holdout scenarios did not pass, so no pull request was opened.** "
            "The agent's work passed the workflow's own checks. A separate gate then ran "
            "scenarios the agent could not read against exactly that change. "
            f"{LEFT_BEHIND}\n\n{fenced(text)}\n\n"
            "There was no repair round for this: each round of feedback would teach the next "
            "patch the scenarios. A person decides what happens next.\n\n"
            f"{where}\n\nThe ticket now has `needs-human` and `factory:build` was taken off. "
            f"{RETRY}"
        ),
        "gate_unavailable": (
            "**Stopped: the holdout gate could not run.** The agent's work passed the "
            "workflow's own checks, but the gate that runs the hidden scenarios failed to "
            "start or to finish, and a change is never offered without it. "
            f"{LEFT_BEHIND}\n\nThe run page shows which step of the `evaluate` job failed. "
            "This is a fault in the run, not a judgement on the ticket.\n\n"
            f"{RETRY_AS_IS}"
        ),
        "wip_limit": (
            "**Not started: the review queue is full.** "
            f"{' '.join(reason.split())}\n\n"
            "Reviewers are the constraint, so the factory does not start another build while this "
            "many of its pull requests wait for a person. "
            f"{LEFT_BEHIND}\n\nReview, merge or close one of the open factory pull requests, "
            "then apply `factory:build` again. The label was taken off so that applying it starts "
            "a fresh run."
        ),
        "stopped": (
            "**Stopped by a control outside the model.** The wrapper stopped the agent's "
            "container; the model was not asked. The control:\n\n"
            f"{fenced(text)}\n\n"
            "The run record (`run-record.json`) and `stop.json` in the run's artifact give the "
            "numbers: tokens against the ceiling, or how many times the same error came back. "
            f"{LEFT_BEHIND}\n\n{RETRY_AS_IS}"
        ),
        "factory_stopped": (
            "**Not started: the factory is stopped.** "
            f"{' '.join(reason.split())}\n\n"
            "This is the kill switch or the circuit breaker, not a judgement on the ticket. To "
            "start again: set the repository variable `FACTORY_KILL_SWITCH` to `off` (or delete "
            "it), or remove `factory/STOP` from the default branch. The breaker closes when a "
            "person pushes a fix to the default branch, or after a build succeeds. "
            f"{LEFT_BEHIND} Apply `factory:build` again once it is started."
        ),
        "pr_opened": (
            f"**A draft pull request is open:** {pr_url}\n\n"
            "The workflow ran its own checks on it and they passed; the evidence block in the "
            "pull request says which. An automated review was requested for it: its verdict, "
            "and the merge policy's outcome, appear on the pull request. It is a draft until a "
            "person reads it. This workflow never merges."
        ),
    }
    return f"{messages[kind]}\n\n{run}\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--kind", required=True)
    parser.add_argument("--run-url", required=True)
    parser.add_argument("--rounds-used", type=int)
    parser.add_argument("--text-file")
    parser.add_argument("--reason", default="")
    parser.add_argument("--pr-url", default="")
    args = parser.parse_args(argv)
    text = ""
    if args.text_file:
        try:
            with open(args.text_file, encoding="utf-8") as handle:
                text = handle.read()
        except OSError:
            text = ""
    try:
        print(
            compose(args.kind, args.run_url, args.rounds_used, text, args.reason, args.pr_url),
            end="",
        )
    except KeyError:
        print(f"status_text: unknown kind '{args.kind}'", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
