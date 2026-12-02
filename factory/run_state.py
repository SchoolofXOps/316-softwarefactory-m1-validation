#!/usr/bin/env python3
"""run_state.py: what happened in this run, read from the files each round leaves behind.

The workflow keeps one small file per round in `.factory-run/`:
  exec-N.json    the agent's execution file, slimmed (see `slim`)
  check-N.json   did the agent report an error?          written by `check-agent`
  paths-N.json   did the diff stay inside the allowlist? written by changed_paths.py
  gates-N.json   did the workflow's checks pass?         written by run_gates.py
  gates-N.txt    the checks' output (the part that failed is quoted in the escalation comment)

Subcommands
  check-agent --exec-file F --round N --out-dir D
      Read the action's execution file for round N. Save a slim copy as exec-N.json and the verdict
      as check-N.json. Exit 1 (and print the agent's own words) when the agent reported an error:
      `is_error` true, an error subtype, or no result at all. The action's step output hides
      these words by default, so this is where they are printed.
  decide --out-dir D [--github-output FILE]
      Name the outcome of the whole build, from the highest round that left files:
        agent_error     the agent reported an error
        path_violation  the diff touched something outside the allowlist
        no_change       the checks passed but nothing changed, so nothing was built
        pr_ready        the checks passed
        gates_failed    the checks still failed after the last round
        incomplete      no usable files (the run stopped before it recorded anything)

Why slim the execution file: the full file is the whole conversation, with every tool result. It
can hold file contents and command output, and a workflow artifact is readable by anyone who can
read the repository. The slim copy keeps what the evidence block needs and nothing else: the
session start message (tools, skills), the hook events, and the final result.

Standard library only.
"""

import argparse
import json
import re
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from safe_text import defuse  # noqa: E402

TEXT_LIMIT = 2500
KEEP_SUBTYPES = {"init", "hook_started", "hook_response", "permission_denied"}


def slim(messages):
    kept = []
    for message in messages:
        kind = message.get("type")
        if kind == "system" and message.get("subtype") in KEEP_SUBTYPES:
            kept.append(message)
        elif kind == "result":
            copy = dict(message)
            denials = copy.get("permission_denials")
            if isinstance(denials, list):
                copy["permission_denials"] = [
                    {"tool_name": d.get("tool_name")} for d in denials if isinstance(d, dict)
                ]
            kept.append(copy)
    return kept


def cut(text, limit=TEXT_LIMIT):
    text = text.strip()
    if len(text) <= limit:
        return text
    return text[-limit:] + f"\n[earlier output cut, showing the last {limit} characters]"


def load(path):
    try:
        data = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None
    return data


def check_agent(exec_file, round_no, out_dir):
    """Return (ok, text). Writes exec-N.json and check-N.json into out_dir."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import evidence

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    messages = evidence.read_messages(exec_file) if exec_file else None
    result = None
    if messages:
        result = next((m for m in reversed(messages) if m.get("type") == "result"), None)
        (out / f"exec-{round_no}.json").write_text(json.dumps(slim(messages)))
    if result is None:
        record = {
            "is_error": True,
            "subtype": None,
            "result": "The action wrote no result. The agent step failed before it finished.",
        }
    else:
        subtype = result.get("subtype") or ""
        is_error = bool(result.get("is_error")) or subtype.startswith("error")
        text = str(result.get("result") or "").strip()
        if is_error and not text:
            # Seen with --max-turns: the result field is empty, only subtype and
            # terminal_reason say what happened.
            reason = result.get("terminal_reason")
            text = f"The agent stopped with subtype {subtype or 'unknown'}" + (
                f" (terminal reason: {reason})." if reason else "."
            )
            if "max_turns" in subtype or reason == "max_turns":
                text += " It reached the turn limit before it finished."
        record = {
            "is_error": is_error,
            "subtype": subtype or None,
            "terminal_reason": result.get("terminal_reason"),
            "result": cut(text, 1500),
        }
    (out / f"check-{round_no}.json").write_text(json.dumps(record))
    if record["is_error"]:
        shown = f"subtype={record['subtype']} " if record.get("subtype") else ""
        return False, f"The agent reported an error ({shown}round {round_no}):\n{record['result']}"
    return True, "The agent finished without reporting an error."


def rounds_in(folder):
    found = set()
    for path in Path(folder).iterdir():
        match = re.fullmatch(r"(?:exec|check|paths|gates)-(\d+)\.(?:json|txt)", path.name)
        if match:
            found.add(int(match.group(1)))
    return sorted(found)


def failing_gate_text(folder, round_no):
    path = Path(folder) / f"gates-{round_no}.txt"
    try:
        text = path.read_text()
    except OSError:
        return "The checks failed; no output was recorded."
    sections = re.split(r"(?m)^(?==== )", text)
    failed = [s.strip() for s in sections if s.startswith("=== FAIL")]
    return cut("\n\n".join(failed) or text)


def decide(folder):
    folder = Path(folder)
    rounds = rounds_in(folder) if folder.is_dir() else []
    if not rounds:
        return {"outcome": "incomplete", "rounds_used": None, "text": "No round left any files."}
    last = rounds[-1]
    check = load(folder / f"check-{last}.json")
    paths = load(folder / f"paths-{last}.json")
    gates = load(folder / f"gates-{last}.json")
    base = {"rounds_used": last}
    if check is None or check.get("is_error"):
        text = (check or {}).get("result") or "The agent step left no result."
        return {**base, "outcome": "agent_error", "text": cut(text)}
    if paths is not None and not paths.get("ok", True):
        lines = [f"- {v['path']}: {v['reason']}" for v in paths.get("violations", [])]
        return {**base, "outcome": "path_violation", "text": cut("\n".join(lines))}
    if gates is None:
        return {**base, "outcome": "incomplete", "text": "The checks did not run."}
    if gates.get("passed"):
        if paths is not None and paths.get("changed") == []:
            return {**base, "outcome": "no_change", "text": "The agent changed no files."}
        return {**base, "outcome": "pr_ready", "text": ""}
    return {**base, "outcome": "gates_failed", "text": failing_gate_text(folder, last)}


def write_github_output(path, result):
    delimiter = f"EOF_{uuid.uuid4().hex}"
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(f"outcome={result['outcome']}\n")
        rounds = "" if result["rounds_used"] is None else result["rounds_used"]
        handle.write(f"rounds_used={rounds}\n")
        handle.write(f"text<<{delimiter}\n{result['text']}\n{delimiter}\n")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_check = sub.add_parser("check-agent")
    p_check.add_argument("--exec-file", default="")
    p_check.add_argument("--round", type=int, required=True)
    p_check.add_argument("--out-dir", required=True)
    p_decide = sub.add_parser("decide")
    p_decide.add_argument("--out-dir", required=True)
    p_decide.add_argument("--github-output")
    args = parser.parse_args(argv)

    if args.cmd == "check-agent":
        ok, text = check_agent(args.exec_file, args.round, args.out_dir)
        print(defuse(text))
        return 0 if ok else 1
    result = decide(args.out_dir)
    print(json.dumps(result))
    if args.github_output:
        write_github_output(args.github_output, result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
