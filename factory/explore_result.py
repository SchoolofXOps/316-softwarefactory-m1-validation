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
  parse   the agent's reply -> a result. Exactly one label from LABELS. Anything else, or no
          usable reply, is `needs-human`. Text is cut to a length, workflow commands are defused,
          named files must exist in the repository and stay inside it.
  labels  the labels the trusted step adds: the result's label and `explored`. Never
          `factory:build`: whether to build is a person's decision.
  render  the comment: fixed words around the scanned result.

Usage:
  explore_result.py gate   --issue-json FILE --role ROLE        prints {"go", "reason"}
  explore_result.py parse  --reply FILE --repo-root DIR --out FILE
  explore_result.py labels --result FILE                        prints one label per line
  explore_result.py render --result FILE --run-url URL
Exit: 0, or 2 on a usage error. Standard library only.
"""

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from safe_text import defuse  # noqa: E402

LABELS = {"easy", "needs-human", "not-a-bug"}
EXPLORED = "explored"
SOURCES = {"source:monitor", "source:feedback"}
FACTORY = "source:factory"
WRITERS = {"write", "maintain", "admin"}
MAX_TEXT = 1200
MAX_EVIDENCE = 6
MAX_FILES = 10
MARKER = "<!-- factory-explore -->"
FENCE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.S)

MEANING = {
    "easy": "the claim holds and the fix looks small and contained. A person can add "
    "`factory:build` to send it to the factory.",
    "needs-human": "a person should look first: the claim holds but the fix is not small or not "
    "clear, or the explore run could not tell.",
    "not-a-bug": "the code does what the ticket says it should, or the cause is outside the code. "
    "A person confirms and closes the ticket.",
}


def gate(issue, role):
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
    return {"go": True, "reason": "a new ticket from a ticket source"}


def _clean(text, limit=MAX_TEXT):
    return defuse(str(text).replace("\r", ""))[:limit].strip()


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


def unusable(why):
    return {"usable": False, "label": "needs-human", "reproduced": None, "summary": why,
            "evidence": [], "files": []}  # fmt: skip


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
    return {
        "usable": True,
        "label": label,
        "reproduced": data["reproduced"],
        "summary": _clean(summary),
        "evidence": [_clean(e, 400) for e in evidence if e.strip()][:MAX_EVIDENCE],
        "files": _files(files, root),
    }


def labels_to_add(result):
    label = result.get("label")
    return [label if label in LABELS else "needs-human", EXPLORED]


def render(result, run_url):
    lines = [MARKER, f"**Explore: `{labels_to_add(result)[0]}`**", ""]
    if not result.get("usable"):
        lines += [result.get("summary") or "The explore run gave no usable answer.", "",
                  f"A person reads the ticket. Run: {run_url}"]  # fmt: skip
        return "\n".join(lines) + "\n"
    reproduced = {True: "yes", False: "no"}.get(result.get("reproduced"), "unknown")
    lines += [f"Reproduced: {reproduced}", "", result["summary"], ""]
    if result["evidence"]:
        lines.append("Evidence:")
        lines += [f"- {e}" for e in result["evidence"]]
        lines.append("")
    if result["files"]:
        lines.append("Files: " + ", ".join(f"`{f}`" for f in result["files"]))
        lines.append("")
    lines += [
        f"What `{result['label']}` means: {MEANING[result['label']]}",
        "",
        "The explore run read the code in a sandbox and changed nothing. This label was written by "
        "a trusted step from its answer; nothing is built until a person decides. "
        f"Run: {run_url}",
    ]
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("gate")
    g.add_argument("--issue-json", required=True)
    g.add_argument("--role", default="")
    p = sub.add_parser("parse")
    p.add_argument("--reply", required=True)
    p.add_argument("--repo-root", required=True)
    p.add_argument("--out", required=True)
    labels = sub.add_parser("labels")
    labels.add_argument("--result", required=True)
    r = sub.add_parser("render")
    r.add_argument("--result", required=True)
    r.add_argument("--run-url", default="")
    args = parser.parse_args(argv)
    try:
        if args.cmd == "gate":
            print(json.dumps(gate(json.loads(Path(args.issue_json).read_text()), args.role)))
        elif args.cmd == "parse":
            path = Path(args.reply)
            reply = path.read_text(errors="replace") if path.is_file() else ""
            result = parse(reply, args.repo_root)
            Path(args.out).write_text(json.dumps(result, indent=2) + "\n")
            print(json.dumps({"usable": result["usable"], "label": result["label"]}))
        elif args.cmd == "labels":
            print("\n".join(labels_to_add(json.loads(Path(args.result).read_text()))))
        else:
            result = json.loads(Path(args.result).read_text())
            print(render(result, args.run_url), end="")
    except (OSError, ValueError) as error:
        print(f"explore_result: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
