#!/usr/bin/env python3
"""explore_result.py: the trusted half of the explore workflow (explore.yml).

The explore run reads a new ticket from a ticket source, checks its claim against the code in the
sandbox, and ANSWERS with one JSON object. It holds no token that can write, and its copy of the
code is thrown away. This script decides everything that touches GitHub:

  gate    may this ticket be explored? It must be open, carry `source:monitor` or
          `source:feedback`, not carry `source:factory` (a ticket about the factory's own runs is
          read by a person: a failing factory must not start more agent runs about itself), not be
          explored already (`explored`), and its author must have write access (labels on a new
          issue can only be set by someone with triage access or more; this checks the author too).
  parse   the agent's reply -> a result. Exactly one label from LABELS and one reason from
          REASONS. Anything else, or no usable reply, is `needs-human`. Evidence is kept only as
          `path:line` references that exist in the repository (a bounded alphabet, inside the
          repository, a line the file has). The agent's own sentences are kept, neutralised, in
          the result file for the run artifact, and are never posted.
  labels  the labels the trusted step adds: the result's label and `explored`. Never
          `factory:build`: whether to build is a person's decision.
  render  the comment, built from fixed words, the label, the reason's fixed words and the
          references. No sentence the agent wrote is in it: a ticket anyone can influence must not
          have a way to publish text. It says where the agent's notes are (the run's artifact).
  ticket  the file the agent reads: the ticket and the comments of the repository's own people,
          fenced as untrusted data (untrusted.py).
  capped  the label and comment for a ticket not explored because the day's explore runs are used.

Usage:
  explore_result.py gate   --issue-json FILE --role ROLE [--jobs-ndjson FILE --per-day N]
                                                   prints {"go", "reason", "capped"?}
  explore_result.py parse  --reply FILE --repo-root DIR --out FILE
  explore_result.py ticket --issue-json FILE --comments-json FILE --out FILE
  explore_result.py labels --result FILE [--capped]             prints one label per line
  explore_result.py render --result FILE --run-url URL [--repo-root DIR] [--capped --per-day N]
Exit: 0, or 2 on a usage error. Standard library only.
"""

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import untrusted  # noqa: E402
from safe_text import neutralise  # noqa: E402

LABELS = {"easy", "needs-human", "not-a-bug"}
EXPLORED = "explored"
SOURCES = {"source:monitor", "source:feedback"}
FACTORY = "source:factory"
WRITERS = {"write", "maintain", "admin"}
MAX_TEXT = 1200
MAX_EVIDENCE = 6
MAX_FILES = 10
PER_DAY = 10  # the real value: explore runs that reached a model, in 24 hours, in this repository
MAX_REF_LINE = 1_000_000
MARKER = "<!-- factory-explore -->"
# A reference to the code: a path in a bounded alphabet, a colon, a line number.
REF = re.compile(r"(?P<path>[A-Za-z0-9_][A-Za-z0-9_./-]{0,99}):(?P<line>[1-9][0-9]{0,6})")
# Why the label, in a fixed list. The words are ours; the agent only picks one.
REASONS = {
    "reproduced-with-a-test": "a test the explore run wrote showed the problem",
    "found-in-the-code": "the code the ticket is about does what the ticket says is wrong",
    "small-contained-fix": "the fix looks small and contained",
    "fix-not-small": "the fix touches more than a small, contained part of the code",
    "fix-not-clear": "the right fix is not clear from the code",
    "could-not-reproduce": "the explore run could not reproduce the problem",
    "already-handled": "the code already does what the ticket asks",
    "outside-the-code": "the cause is outside the code, for example the environment",
    "ticket-unclear": "the ticket does not say enough to check",
    "unspecified": "the explore run gave no reason from the list",
}
FENCE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.S)

MEANING = {
    "easy": "the claim holds and the fix looks small and contained. A person can add "
    "`factory:build` to send it to the factory.",
    "needs-human": "a person should look first: the claim holds but the fix is not small or not "
    "clear, or the explore run could not tell.",
    "not-a-bug": "the code does what the ticket says it should, or the cause is outside the code. "
    "A person confirms and closes the ticket.",
}


def count_explore_runs(runs):
    """How many earlier explore runs reached the model. `runs` is a list of job lists, one list
    per workflow run, as the Actions API gives them: a run counts when its `explore` job started
    and was not skipped, whatever its result (a cancelled or failed run used the model too)."""
    count = 0
    for jobs in runs:
        for job in jobs if isinstance(jobs, list) else []:
            if (
                isinstance(job, dict)
                and job.get("name") == "explore"
                and job.get("started_at")
                and job.get("conclusion") != "skipped"
            ):
                count += 1
                break
    return count


def gate(issue, role, recent=None, per_day=PER_DAY):
    labels = {x.get("name") for x in issue.get("labels") or [] if isinstance(x, dict)}
    if issue.get("state") != "open":
        return {"go": False, "reason": "the ticket is closed"}
    if FACTORY in labels:
        return {"go": False, "reason": "a ticket about the factory's own runs is read by a person"}
    if not labels & SOURCES:
        return {"go": False, "reason": "the ticket is not from a ticket source"}
    if EXPLORED in labels:
        return {"go": False, "reason": "the ticket was explored already"}
    if (role or "").strip() not in WRITERS:
        return {"go": False, "reason": f"the ticket's author has access '{role or 'none'}'"}
    if recent is not None and per_day is not None and recent >= per_day:
        why = f"{recent} explore runs in the last 24 hours (the cap is {per_day}): no model run"
        return {"go": False, "capped": True, "reason": why}
    return {"go": True, "reason": "a new ticket from a ticket source"}


def _clean(text, limit=MAX_TEXT):
    return neutralise(str(text))[:limit].strip()


def _object(reply):
    reply = reply or ""
    candidates = [m.group(1) for m in FENCE.finditer(reply)]
    start, end = reply.find("{"), reply.rfind("}")
    if start != -1 and end > start:
        candidates.append(reply[start : end + 1])
    for text in candidates:
        try:
            value = json.loads(text)
        except ValueError:
            continue
        if isinstance(value, dict):
            return value
    return None


def _files(names, root):
    root = Path(root).resolve()
    kept = []
    for name in names:
        if not isinstance(name, str) or not name or name.startswith("/") or "\\" in name:
            continue
        path = (root / name).resolve()
        if root in path.parents and path.is_file() and name not in kept:
            kept.append(name)
    return kept[:MAX_FILES]


def _line_count(path):
    try:
        with open(path, "rb") as handle:
            return sum(1 for _ in handle)
    except OSError:
        return 0


def valid_ref(ref, root):
    """True if `ref` is `path:line` in the bounded alphabet, names a file inside `root` and a
    line that file has. Nothing else is a reference."""
    found = REF.fullmatch(ref) if isinstance(ref, str) else None
    if not found or ".." in found["path"].split("/") or found["path"].startswith("/"):
        return False
    root = Path(root).resolve()
    path = (root / found["path"]).resolve()
    if root not in path.parents or not path.is_file():
        return False
    return 1 <= int(found["line"]) <= _line_count(path)


def _refs(evidence, root):
    """The `path:line` references at the start of each evidence line. What follows is the
    agent's own words: it is not kept here."""
    refs = []
    for item in evidence:
        head = item.split(None, 1)[0] if isinstance(item, str) and item.strip() else ""
        if head and valid_ref(head, root) and head not in refs:
            refs.append(head)
    return refs[:MAX_EVIDENCE]


def unusable(why):
    return {"usable": False, "label": "needs-human", "reproduced": None, "reason": "unspecified",
            "summary": why, "evidence": [], "refs": [], "files": []}  # fmt: skip


def parse(reply, root):
    data = _object(reply)
    if data is None:
        return unusable("The explore run gave no usable answer.")
    label = data.get("label")
    if not isinstance(label, str) or label not in LABELS:
        return unusable("The explore run gave no usable answer: its label is not one of the three.")
    if not isinstance(data.get("reproduced"), bool):
        return unusable("The explore run gave no usable answer: `reproduced` is not true or false.")
    summary = data.get("summary")
    evidence = data.get("evidence")
    files = data.get("files", [])
    if not isinstance(summary, str) or not summary.strip():
        return unusable("The explore run gave no usable answer: the summary is empty.")
    if not isinstance(evidence, list) or not all(isinstance(e, str) for e in evidence):
        return unusable("The explore run gave no usable answer: the evidence is not a list.")
    if not isinstance(files, list):
        files = []
    reason = data.get("reason")
    return {
        "usable": True,
        "label": label,
        "reproduced": data["reproduced"],
        "reason": reason if isinstance(reason, str) and reason in REASONS else "unspecified",
        # The agent's own sentences: neutralised, and kept for the run artifact only.
        "summary": _clean(summary),
        "evidence": [_clean(e, 400) for e in evidence if e.strip()][:MAX_EVIDENCE],
        # What the comment may show.
        "refs": _refs(evidence, root),
        "files": _files(files, root),
    }


def labels_to_add(result):
    label = result.get("label")
    return [label if label in LABELS else "needs-human", EXPLORED]


def capped_labels():
    """Over the day's cap: the ticket waits for a person. Not `explored`, so it can be explored
    by hand when the count has dropped."""
    return ["needs-human"]


def render_capped(per_day, run_url):
    return "\n".join([
        MARKER,
        "**Explore: `needs-human`**",
        "",
        f"The explore run did not start: {per_day} explore runs have already used the model in "
        "the last 24 hours. A person reads this ticket. To explore it later, start the explore "
        "workflow for it by hand.",
        "",
        f"Run: {run_url}",
        "",
    ])  # fmt: skip


def _safe_ref(ref, root):
    if root is not None:
        return valid_ref(ref, root)
    return isinstance(ref, str) and REF.fullmatch(ref) is not None


def render(result, run_url, root=None):
    """The comment. Built from fixed words, the label, the reason's fixed words and references
    that match the bounded pattern (and exist, when `root` is given). Never from a sentence in
    the result file, so a result file with free text in any field posts none of it."""
    label = labels_to_add(result)[0]
    lines = [MARKER, f"**Explore: `{label}`**", ""]
    if not result.get("usable"):
        lines += ["The explore run gave no usable answer.", "",
                  f"A person reads the ticket. Run: {run_url}"]  # fmt: skip
        return "\n".join(lines) + "\n"
    reproduced = {True: "yes", False: "no"}.get(result.get("reproduced"), "unknown")
    reason = result.get("reason")
    reason = reason if isinstance(reason, str) and reason in REASONS else "unspecified"
    lines += [f"Reproduced: {reproduced}", f"Why: {REASONS[reason]}.", ""]
    refs = [r for r in result.get("refs") or [] if _safe_ref(r, root)][:MAX_EVIDENCE]
    if refs:
        lines += ["Where to look:"] + [f"- `{r}`" for r in refs] + [""]
    lines += [
        f"What `{label}` means: {MEANING[label]}",
        "",
        "The explore run read the code in a sandbox and changed nothing. This comment is built "
        "from fixed words, the label and file references that were checked; none of the run's "
        "own sentences are posted here. They are in this run's `explore-run` artifact (kept 7 "
        "days) as untrusted text: ticket text can steer what it says, so read it with that in "
        "mind. This label was written by a trusted step; nothing is built until a person "
        f"decides. Run: {run_url}",
    ]
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("gate")
    g.add_argument("--issue-json", required=True)
    g.add_argument("--role", default="")
    g.add_argument("--jobs-ndjson", default="", help="one JSON list of jobs per earlier run")
    g.add_argument("--per-day", type=int, default=PER_DAY)
    t = sub.add_parser("ticket")
    t.add_argument("--issue-json", required=True)
    t.add_argument("--comments-json", required=True)
    t.add_argument("--out", required=True)
    t.add_argument("--repo", default="", help="also keep authors with write access here")
    p = sub.add_parser("parse")
    p.add_argument("--reply", required=True)
    p.add_argument("--repo-root", required=True)
    p.add_argument("--out", required=True)
    labels = sub.add_parser("labels")
    labels.add_argument("--result", default="")
    labels.add_argument("--capped", action="store_true")
    r = sub.add_parser("render")
    r.add_argument("--result", default="")
    r.add_argument("--run-url", default="")
    r.add_argument("--repo-root", default=None)
    r.add_argument("--capped", action="store_true")
    r.add_argument("--per-day", type=int, default=PER_DAY)
    args = parser.parse_args(argv)
    try:
        if args.cmd == "gate":
            recent = None
            if args.jobs_ndjson:
                lines = Path(args.jobs_ndjson).read_text().splitlines()
                recent = count_explore_runs([json.loads(x) for x in lines if x.strip()])
            issue = json.loads(Path(args.issue_json).read_text())
            print(json.dumps(gate(issue, args.role, recent, args.per_day)))
        elif args.cmd == "ticket":
            issue = json.loads(Path(args.issue_json).read_text())
            comments = json.loads(Path(args.comments_json).read_text())
            Path(args.out).write_text(untrusted.ticket_markdown(issue, comments, args.repo or None))
        elif args.cmd == "parse":
            path = Path(args.reply)
            reply = path.read_text(errors="replace") if path.is_file() else ""
            result = parse(reply, args.repo_root)
            Path(args.out).write_text(json.dumps(result, indent=2) + "\n")
            print(json.dumps({"usable": result["usable"], "label": result["label"]}))
        elif args.cmd == "labels":
            if args.capped:
                print("\n".join(capped_labels()))
            else:
                print("\n".join(labels_to_add(json.loads(Path(args.result).read_text()))))
        elif args.capped:
            print(render_capped(args.per_day, args.run_url), end="")
        else:
            result = json.loads(Path(args.result).read_text())
            print(render(result, args.run_url, args.repo_root), end="")
    except (OSError, ValueError) as error:
        print(f"explore_result: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
