#!/usr/bin/env python3
"""judge.py: an LLM judge for a diff, with a written rubric, measured before it is trusted.

The judge is a SOFT signal. It reads a diff (and, in the second condition, the results of the
checks and the holdout categories) and answers approve or reject with one sentence. Nothing here
can pass or fail a pull request: the gate is the tests and the holdout scenarios.

Subcommands
  prompt --diff F [--checks F --holdout F] [--rubric F]   print the prompt
  run    --diff F --out DIR [--checks F --holdout F]      one agent call (run-agent.sh)
  parse  --result result.json                             read a verdict out of an agent result
  score  --verdicts verdicts.json --labels labels.json    agreement and confusion counts

The agent call goes through factory/run-agent.sh, in the disposable container, with every tool off
and a turn limit: the judge cannot read the repository or run anything.
Standard library only.
"""

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
RUBRIC = HERE / "prompts" / "judge-rubric.md"
MAX_DIFF_CHARS = 30000
VERDICTS = ("approve", "reject")


def summarise_results(checks_text, holdout):
    """Results as a judge may see them: command exit codes, and holdout categories with counts.

    Never a scenario name or message: the judge is a model, and what it reads may be quoted.
    """
    lines = []
    command = None
    for line in (checks_text or "").splitlines():
        if line.startswith("$ "):
            command = line[2:].strip()
        elif line.startswith("exit=") and command:
            code = line.split("=", 1)[1].strip()
            lines.append(
                f"- `{command}`: exit {code}" + (" (passed)" if code == "0" else " (FAILED)")
            )
            command = None
    if holdout:
        lines.append(f"- hidden scenarios, overall: {holdout.get('verdict', 'not recorded')}")
        for name, counts in sorted((holdout.get("categories") or {}).items()):
            lines.append(
                f"  - {name}: {counts.get('passed', 0)} passed, {counts.get('failed', 0)} failed, "
                f"{counts.get('errored', 0)} errored, "
                f"{counts.get('not_applicable', 0)} not applicable"
            )
    return "\n".join(lines)


def build_prompt(rubric, diff, results=None, max_chars=MAX_DIFF_CHARS, title=None):
    shown = diff
    cut = ""
    if len(diff) > max_chars:
        shown = diff[:max_chars]
        cut = f"\n[diff cut at {max_chars} characters]"
    parts = [rubric.strip(), ""]
    if title:
        parts += ["## WHAT THE AUTHOR SAYS THIS CHANGE DOES", "", title.strip(), ""]
    parts += ["## DIFF", "", "```diff", shown.rstrip("\n") + cut, "```"]
    if results:
        parts += [
            "",
            "## RESULTS",
            "",
            "These were run by the workflow, not by the author of the change, on the files with "
            "this diff applied:",
            "",
            results,
        ]
    parts += ["", "Answer with the one line of JSON described above."]
    return "\n".join(parts) + "\n"


def parse_verdict(text):
    """Read {"verdict", "kind", "reason"} out of an answer, or say it is unparseable."""
    bad = {"verdict": "unparseable", "kind": "", "reason": ""}
    if not isinstance(text, str):
        return bad
    decoder = json.JSONDecoder()
    for match in re.finditer(r"\{", text):
        try:
            data, _ = decoder.raw_decode(text[match.start() :])
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("verdict") in VERDICTS:
            return {
                "verdict": data["verdict"],
                "kind": str(data.get("kind", "")),
                "reason": str(data.get("reason", "")),
            }
    return bad


def default_agent(prompt_path, out_dir):
    """One judge call: run-agent.sh with the judge command, one short turn, no tools."""
    env = {**os.environ, "FACTORY_AGENT_CMD": str(HERE / "judge-agent.sh")}
    subprocess.run(
        [
            "factory/run-agent.sh",
            str(prompt_path),
            "--max-turns",
            "2",
            "--timeout",
            "240",
            "--tools",
            "",
            "--out",
            str(out_dir),
        ],
        env=env,
        capture_output=True,
        text=True,
    )


def run(diff_path, out_dir, rubric=None, results=None, agent=default_agent, title=None):
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    rubric = RUBRIC.read_text() if rubric is None else rubric
    prompt = out / "prompt.txt"
    prompt.write_text(build_prompt(rubric, Path(diff_path).read_text(), results, title=title))
    agent(prompt, out)
    verdict = read_result(out / "result.json")
    (out / "verdict.json").write_text(json.dumps(verdict, indent=2) + "\n")
    return verdict


def read_result(path):
    try:
        data = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return {"verdict": "unparseable", "kind": "", "reason": "no result file"}
    if isinstance(data, dict) and data.get("is_error"):
        return {
            "verdict": "unparseable",
            "kind": "",
            "reason": f"agent error {data.get('subtype', '')}".strip(),
        }
    return parse_verdict(data.get("result") if isinstance(data, dict) else None)


def score(verdicts, labels):
    """Agreement with the reference labels. Reject is the positive class (a defect)."""
    counts = {"tp": 0, "fp": 0, "fn": 0, "tn": 0}
    agree, unparseable, disagree = 0, 0, []
    for ident, ref in labels.items():
        got = verdicts.get(ident, "unparseable")
        if got not in VERDICTS:
            unparseable += 1
            disagree.append(ident)
            continue
        if got == ref:
            agree += 1
        else:
            disagree.append(ident)
        key = ("t" if got == ref else "f") + ("p" if got == "reject" else "n")
        counts[key] += 1
    return {
        "total": len(labels),
        "agree": agree,
        "unparseable": unparseable,
        "disagree": sorted(disagree),
        **counts,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("prompt", "run"):
        p = sub.add_parser(name)
        p.add_argument("--diff", required=True)
        p.add_argument("--checks")
        p.add_argument("--holdout")
        p.add_argument("--rubric", default=str(RUBRIC))
        p.add_argument("--title", help="the author's one-line description of the change")
        if name == "run":
            p.add_argument("--out", required=True)
    p = sub.add_parser("parse")
    p.add_argument("--result", required=True)
    p = sub.add_parser("score")
    p.add_argument("--verdicts", required=True)
    p.add_argument("--labels", required=True)
    args = parser.parse_args(argv)

    if args.cmd in ("prompt", "run"):
        results = None
        if args.checks or args.holdout:
            checks = Path(args.checks).read_text() if args.checks else ""
            holdout = json.loads(Path(args.holdout).read_text()) if args.holdout else None
            results = summarise_results(checks, holdout)
        rubric = Path(args.rubric).read_text()
        if args.cmd == "prompt":
            print(
                build_prompt(rubric, Path(args.diff).read_text(), results, title=args.title), end=""
            )
            return 0
        verdict = run(args.diff, args.out, rubric=rubric, results=results, title=args.title)
        print(json.dumps(verdict))
        return 0 if verdict["verdict"] != "unparseable" else 1
    if args.cmd == "parse":
        print(json.dumps(read_result(args.result)))
        return 0
    print(
        json.dumps(
            score(
                json.loads(Path(args.verdicts).read_text()),
                json.loads(Path(args.labels).read_text()),
            ),
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
