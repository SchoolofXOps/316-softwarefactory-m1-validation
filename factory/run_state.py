#!/usr/bin/env python3
"""run_state.py: what happened in this run, read from the files each round leaves behind.

The workflow keeps one small file per round in a folder OUTSIDE the checkout, where neither the
agent nor its patch can write:
  exec-N.json    the agent's execution file, slimmed (see `slim`)
  check-N.json   did the agent report an error?          written by `check-agent`
  paths-N.json   did the diff stay inside the allowlist? written by changed_paths.py
  gates-N.json   did the workflow's checks pass?         written by run_gates.py
  gates-N.txt    the checks' output (the part that failed is quoted in the escalation comment)

Subcommands
  check-agent --exec-file F --round N --out-dir D
      Read the action's execution file for round N. Save a slim copy as exec-N.json and the verdict
      as check-N.json. Exit 1 when the agent reported an error: `is_error` true, an error subtype,
      or no result at all. The log gets only a known word for the error. The agent's own words go
      into check-N.json, which leaves the job only if outbox.py's scan passes it.
  decide --out-dir D --round N [--github-output FILE]
      Name the outcome of the whole build from round N, which the WORKFLOW names (the last agent
      step that ran). Round N's agent check, path check and gate files are all required, and the
      gates must have run on the tree the path check judged. Files of other rounds are ignored.
      The outputs hold the outcome, the round and the tree. Free text goes to outcome.txt, which
      outbox.py scans before anything is posted.
        agent_error     the agent reported an error
        path_violation  the diff touched something outside the allowlist
        no_change       the checks passed but nothing changed, so nothing was built
        pr_ready        the checks passed
        gates_failed    the checks still failed after the last round
        incomplete      a file of round N is missing or does not match the others

Why slim the execution file: the full file is the whole conversation, with every tool result. It
can hold file contents and command output, and a workflow artifact is readable by anyone who can
read the repository. The slim copy keeps numbers, true/false values and words from a fixed list. It
holds no text the agent wrote, so nothing the agent read can travel in it as text.

Standard library only.
"""

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import evidence  # noqa: E402
from safe_text import defuse, printable  # noqa: E402

TEXT_LIMIT = 2500
KEEP_SUBTYPES = {"init", "hook_started", "hook_response", "permission_denied"}
WORDS = {
    "success", "error_max_turns", "error_during_execution", "error_max_budget_usd",
    "completed", "max_turns", "PreToolUse", "PostToolUse", "Stop", "SessionStart",
    "Read", "Edit", "Write", "Glob", "Grep", "Bash", "Skill", "WebFetch", "WebSearch",
}  # fmt: skip
TREE = re.compile(r"[0-9a-f]{40}")
UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")


def word(value):
    """A known word, None for nothing, or `other`. Never the text itself."""
    if not value:
        return None
    return value if isinstance(value, str) and value in WORDS else "other"


def number(value):
    return value if type(value) in (int, float) else None


def slim(messages):
    kept = []
    for message in messages:
        kind, subtype = message.get("type"), message.get("subtype")
        if kind == "system" and subtype in KEEP_SUBTYPES:
            copy = {"type": kind, "subtype": subtype}
            if subtype in ("hook_started", "hook_response"):
                copy["hook_event"] = word(message.get("hook_event"))
                copy["exit_code"] = number(message.get("exit_code"))
                if evidence.hook_blocked(message):
                    copy["output"] = json.dumps({"decision": "block"})
            kept.append(copy)
        elif kind == "result":
            session = str(message.get("session_id") or "")
            copy = {
                "type": kind,
                "subtype": word(subtype),
                "terminal_reason": word(message.get("terminal_reason")),
                "is_error": bool(message.get("is_error")),
                "session_id": session if UUID.fullmatch(session) else None,
            }
            for name in ("num_turns", "duration_ms", "total_cost_usd"):
                copy[name] = number(message.get(name))
            denials = message.get("permission_denials")
            if isinstance(denials, list):
                copy["permission_denials"] = [
                    {"tool_name": word(d.get("tool_name"))} for d in denials if isinstance(d, dict)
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
        is_error = bool(result.get("is_error")) or str(subtype).startswith("error")
        subtype = word(subtype) or ""
        text = str(result.get("result") or "").strip()
        if is_error and not text:
            # Seen with --max-turns: the result field is empty, only subtype and
            # terminal_reason say what happened.
            reason = word(result.get("terminal_reason"))
            text = f"The agent stopped with subtype {subtype or 'unknown'}" + (
                f" (terminal reason: {reason})." if reason else "."
            )
            if "max_turns" in subtype or reason == "max_turns":
                text += " It reached the turn limit before it finished."
        record = {
            "is_error": is_error,
            "subtype": subtype or None,
            "terminal_reason": word(result.get("terminal_reason")),
            "result": cut(text, 1500),
        }
    (out / f"check-{round_no}.json").write_text(json.dumps(record))
    if record["is_error"]:
        shown = f"subtype={record['subtype']} " if record.get("subtype") else ""
        return False, f"The agent reported an error ({shown}round {round_no})."
    return True, "The agent finished without reporting an error."


def failing_gate_text(folder, round_no):
    path = Path(folder) / f"gates-{round_no}.txt"
    try:
        text = path.read_text()
    except OSError:
        return "The checks failed; no output was recorded."
    sections = re.split(r"(?m)^(?==== )", text)
    failed = [s.strip() for s in sections if s.startswith("=== FAIL")]
    return cut("\n\n".join(failed) or text)


def decide(folder, expected_round):
    """The outcome of `expected_round`. Files of any other round are not looked at."""
    folder, last = Path(folder), expected_round
    check = load(folder / f"check-{last}.json")
    paths = load(folder / f"paths-{last}.json")
    gates = load(folder / f"gates-{last}.json")
    base = {"rounds_used": last, "tree": ""}
    if not any(isinstance(record, dict) for record in (check, paths, gates)):
        return {**base, "outcome": "incomplete", "text": f"Round {last} left no files."}
    if not isinstance(check, dict) or check.get("is_error") is not False:
        text = (check or {}).get("result") or "The agent step left no result."
        return {**base, "outcome": "agent_error", "text": cut(text)}
    if not isinstance(paths, dict) or type(paths.get("ok")) is not bool:
        return {**base, "outcome": "incomplete", "text": "The path check did not run."}
    if not paths["ok"]:
        lines = [
            f"- {printable(v['path'])}: {printable(v['reason'])}"
            for v in paths.get("violations", [])
        ]
        return {**base, "outcome": "path_violation", "text": cut("\n".join(lines))}
    if not isinstance(gates, dict) or type(gates.get("passed")) is not bool:
        return {**base, "outcome": "incomplete", "text": "The checks did not run."}
    tree = paths.get("tree")
    if gates.get("round") != last or not TREE.fullmatch(str(tree)) or gates.get("tree") != tree:
        text = "The checks did not run on the files that the path check judged."
        return {**base, "outcome": "incomplete", "text": text}
    base["tree"] = tree
    if gates["passed"]:
        if not paths.get("changed"):
            return {**base, "outcome": "no_change", "text": "The agent changed no files."}
        return {**base, "outcome": "pr_ready", "text": ""}
    return {**base, "outcome": "gates_failed", "text": failing_gate_text(folder, last)}


def write_github_output(path, result):
    """Structured values only. The text goes through outbox.py, which scans it."""
    with open(path, "a", encoding="utf-8") as handle:
        for name in ("outcome", "rounds_used", "tree"):
            handle.write(f"{name}={result[name]}\n")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_check = sub.add_parser("check-agent")
    p_check.add_argument("--exec-file", default="")
    p_check.add_argument("--round", type=int, required=True)
    p_check.add_argument("--out-dir", required=True)
    p_decide = sub.add_parser("decide")
    p_decide.add_argument("--out-dir", required=True)
    p_decide.add_argument("--round", type=int, required=True)
    p_decide.add_argument("--github-output")
    args = parser.parse_args(argv)

    if args.cmd == "check-agent":
        ok, text = check_agent(args.exec_file, args.round, args.out_dir)
        print(defuse(text))
        return 0 if ok else 1
    result = decide(args.out_dir, args.round)
    Path(args.out_dir, "outcome.txt").write_text(result["text"])
    print(json.dumps({k: v for k, v in result.items() if k != "text"}))
    if args.github_output:
        write_github_output(args.github_output, result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
