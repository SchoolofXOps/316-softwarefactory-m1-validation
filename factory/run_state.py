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
        stopped         a control outside the model stopped the round (Module 11: kill switch,
                        usage ceiling, repeated error; see stop_controls.py)
      It also writes outcome.json with the same structured values.
  record --run-dir D --out F
      Module 11. The run record: ticket, commit, task, model id, and per round the turns, tool
      calls, tokens, the cost as the client reported it, the time and what stopped it, plus the
      outcome. Numbers, ids and fixed words only, built from the files above.

Why slim the execution file: the full file is the whole conversation, with every tool result. It
can hold file contents and command output, and a workflow artifact is readable by anyone who can
read the repository. The slim copy keeps numbers, true/false values and words from a fixed list. It
holds no text the agent wrote, so nothing the agent read can travel in it as text.

Standard library only.
"""

import argparse
import json
import math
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
    "Task", "Agent", "TodoWrite", "NotebookEdit", "MultiEdit", "LS",
    "stopped_by_control",
}  # fmt: skip
CONTROLS = {"kill_switch", "usage_ceiling", "circuit_breaker", "repeated_error"}
TOKEN_KEYS = (
    ("input", "input_tokens"), ("output", "output_tokens"),
    ("cache_read", "cache_read_input_tokens"), ("cache_creation", "cache_creation_input_tokens"),
)  # fmt: skip
MODEL = re.compile(r"[a-z0-9][a-z0-9.\-]{0,63}")
COST_NOTE = (
    "The cost is the client's own estimate from token counts. It is not a bill and not your "
    "plan's usage."
)
TREE = re.compile(r"[0-9a-f]{40}")
UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")


def word(value):
    """A known word, None for nothing, or `other`. Never the text itself."""
    if not value:
        return None
    return value if isinstance(value, str) and value in WORDS else "other"


def number(value):
    """A finite, non-negative int or float. NaN, Infinity, negatives and bools are not numbers."""
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        return None
    return value


MAX_COUNT = 10**9  # a sane bound for one token field of one response


def count(value):
    """A token count: a whole non-negative number below MAX_COUNT, else None."""
    if type(value) is int and 0 <= value <= MAX_COUNT:
        return value
    return None


def usage_counts(usage):
    """(counts, invalid) for one usage object. A key that is present but not a count makes the
    object invalid: the numbers came from inside the sandbox and a forged one is not ignored."""
    counts, invalid = {}, False
    if not isinstance(usage, dict):
        return counts, invalid
    for _, key in TOKEN_KEYS:
        if key not in usage or usage[key] is None:
            continue
        value = count(usage[key])
        if value is None:
            invalid = True
        else:
            counts[key] = value
    return counts, invalid


def merge_usage(seen, usage):
    """Per response id keep the largest value of each field: a repeat can raise the count only."""
    counts, invalid = usage_counts(usage)
    merged = dict(seen[0]) if seen else {}
    for key, value in counts.items():
        merged[key] = max(merged.get(key, 0), value)
    return merged, bool(seen and seen[1]) or invalid


def token_total(usage):
    """Every token the API reported for one response or one run, cache reads included.
    None when nothing was reported or any number is not a valid count."""
    counts, invalid = usage_counts(usage)
    if invalid or not counts:
        return None
    return sum(counts.values())


def plain_usage(usage):
    if not isinstance(usage, dict):
        return None
    kept = {key: count(usage.get(key)) for _, key in TOKEN_KEYS}
    return kept if any(v is not None for v in kept.values()) else None


def model_id(value):
    return value if isinstance(value, str) and MODEL.fullmatch(value) else None


def tally(messages):
    """Tool calls (one per tool_use id), the stream's own token usage (one per response) and the
    model id the CLI announced. Read from the raw messages; the slim file stores the result."""
    tools, usage, model = {}, {}, None
    for message in messages:
        if message.get("type") == "system" and message.get("subtype") == "init":
            model = model_id(message.get("model"))
        body = message.get("message")
        if message.get("type") != "assistant" or not isinstance(body, dict):
            continue
        if isinstance(body.get("id"), str) and body["id"] and isinstance(body.get("usage"), dict):
            usage[body["id"]] = merge_usage(usage.get(body["id"]), body["usage"])
        for block in body.get("content") or []:
            if (
                isinstance(block, dict)
                and block.get("type") == "tool_use"
                and isinstance(block.get("id"), str)
                and block["id"]
            ):
                tools[block["id"]] = word(block.get("name")) or "other"
    by_name = {}
    for name in tools.values():
        by_name[name] = by_name.get(name, 0) + 1
    stream = {key: 0 for _, key in TOKEN_KEYS}
    invalid = False
    for counts, bad in usage.values():
        invalid = invalid or bad
        for _, key in TOKEN_KEYS:
            stream[key] += counts.get(key, 0)
    return {
        "tool_calls": len(tools),
        "tool_calls_by_name": by_name,
        "stream_usage": stream if usage else None,
        "stream_usage_invalid": invalid,
        "model": model,
    }


def slim(messages):
    kept = []
    counted = tally(messages)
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
            copy["usage"] = plain_usage(message.get("usage"))
            copy["tool_calls"] = counted["tool_calls"]
            copy["tool_calls_by_name"] = counted["tool_calls_by_name"]
            copy["stream_usage"] = counted["stream_usage"]
            copy["stream_usage_invalid"] = counted["stream_usage_invalid"]
            copy["model"] = counted["model"]
            denials = message.get("permission_denials")
            if isinstance(denials, list):
                copy["permission_denials"] = [
                    {"tool_name": word(d.get("tool_name"))} for d in denials if isinstance(d, dict)
                ]
            kept.append(copy)
    if not any(m.get("type") == "result" for m in kept):
        # A run that was killed has no result message. Keep what the stream showed.
        kept.append({"type": "tally", **counted})
    return kept


def round_record(messages):
    """The numbers of one agent call, from a raw stream or from a slim file."""
    result = next((m for m in reversed(messages) if m.get("type") == "result"), None)
    stored = result or next((m for m in reversed(messages) if m.get("type") == "tally"), None)
    if any(m.get("type") == "assistant" for m in messages):
        counted = tally(messages)
    else:
        stored = stored or {}
        counted = {key: stored.get(key) for key in
                   ("tool_calls", "tool_calls_by_name", "stream_usage",
                    "stream_usage_invalid", "model")}  # fmt: skip
        counted["tool_calls"] = counted["tool_calls"] or 0
        counted["tool_calls_by_name"] = counted["tool_calls_by_name"] or {}
        if counted["model"] is None:
            init = next((m for m in messages if m.get("subtype") == "init"), {})
            counted["model"] = model_id(init.get("model"))
    usage, source = None, None
    if result and isinstance(result.get("usage"), dict):
        usage, source = result["usage"], "result"
    elif counted.get("stream_usage"):
        usage, source = counted["stream_usage"], "stream"
    counts, invalid = usage_counts(usage)
    invalid = invalid or (source == "stream" and bool(counted.get("stream_usage_invalid")))
    if source == "result" and counted.get("stream_usage_invalid"):
        invalid = True  # the stream was forged even if the result looks fine
    tokens = {name: counts.get(key) for name, key in TOKEN_KEYS}
    tokens["total"] = None if invalid else token_total(usage)
    duration = number(result.get("duration_ms")) if result else None
    is_error = True
    if result:
        is_error = bool(result.get("is_error")) or str(result.get("subtype") or "").startswith(
            "error"
        )
    record = {
        "turns": number(result.get("num_turns")) if result else None,
        "duration_s": duration / 1000 if duration is not None else None,
        "tool_calls": counted["tool_calls"],
        "tool_calls_by_name": counted["tool_calls_by_name"],
        "tokens": tokens,
        "tokens_source": source,
        "cost_reported_usd": number(result.get("total_cost_usd")) if result else None,
        "model": counted["model"],
        "is_error": is_error,
        "subtype": word(result.get("subtype")) if result else None,
    }
    if invalid:
        record["tokens_invalid"] = True  # a number in the usage was not a valid count
    return record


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
    stop = load(Path(exec_file).parent / "stop.json") if exec_file else None
    control = stop.get("control") if isinstance(stop, dict) and stop.get("stop") else None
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
    if control:
        named = control if control in CONTROLS else "other"
        record = {
            "is_error": True,
            "subtype": "stopped_by_control",
            "stopped_by": named,
            "result": f"A control outside the model stopped this round: {named}.",
        }
    (out / f"check-{round_no}.json").write_text(json.dumps(record))
    if control:
        return (
            False,
            f"A control outside the model stopped round {round_no} ({record['stopped_by']}).",
        )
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
    if isinstance(check, dict) and check.get("stopped_by"):
        return {**base, "outcome": "stopped", "text": cut(str(check.get("result") or ""))}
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


def record(run_dir):
    """The run record of a workflow run (Module 11). Numbers, ids and fixed words only."""
    run = Path(run_dir)
    meta = load(run / "meta.json") or {}
    outcome = load(run / "outcome.json") or {}
    rounds, previous = [], None
    found = sorted(
        int(m.group(1))
        for p in run.glob("exec-*.json")
        if (m := re.fullmatch(r"exec-(\d+)\.json", p.name))
    )
    for n in found:
        messages = evidence.read_messages(run / f"exec-{n}.json") or []
        entry = {"round": n, **round_record(messages)}
        result = next((m for m in reversed(messages) if m.get("type") == "result"), {})
        session = result.get("session_id")
        entry["cost_share_usd"] = entry["cost_reported_usd"]
        if (
            previous
            and session
            and previous[0] == session
            and None not in (previous[1], entry["cost_reported_usd"])
        ):
            # A resumed session reports its running total; this round's share is the difference.
            entry["cost_share_usd"] = max(entry["cost_reported_usd"] - previous[1], 0)
        previous = (session, entry["cost_reported_usd"])
        sandbox = load(run / f"agent-{n}" / "sandbox-run.json") or {}
        stop = load(run / f"agent-{n}" / "stop.json") or {}
        entry["wall_seconds"] = number(sandbox.get("wall_seconds"))
        control = stop.get("control") if stop.get("stop") else None
        entry["stopped_by"] = (control if control in CONTROLS else "other") if control else None
        rounds.append(entry)

    def add(values):
        present = [v for v in values if v is not None]
        return sum(present) if present else None

    tokens = {
        name: add([r["tokens"][name] for r in rounds])
        for name in ("input", "output", "cache_read", "cache_creation", "total")
    }
    issue = meta.get("issue_number")
    base = str(meta.get("base_sha") or "")
    return {
        "schema": "factory-run-record/1",
        "repository": meta.get("repository"),
        "run_id": str(meta.get("run_id")) if meta.get("run_id") else None,
        "ticket": issue if isinstance(issue, int) else None,
        "task": f"issue-{issue}" if isinstance(issue, int) else None,
        "commit": base if TREE.fullmatch(base) else None,
        "tree": outcome.get("tree") if TREE.fullmatch(str(outcome.get("tree"))) else None,
        "model": next((r["model"] for r in rounds if r["model"]), None),
        "outcome": outcome.get("outcome"),
        "rounds_used": outcome.get("rounds_used"),
        "rounds": rounds,
        "totals": {
            "turns": add([r["turns"] for r in rounds]),
            "tool_calls": add([r["tool_calls"] for r in rounds]),
            "tokens": tokens,
            "cost_reported_usd": add([r["cost_share_usd"] for r in rounds]),
            "duration_s": add([r["duration_s"] for r in rounds]),
            "wall_seconds": add([r["wall_seconds"] for r in rounds]),
        },
        "cost_note": COST_NOTE,
    }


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
    p_record = sub.add_parser("record")
    p_record.add_argument("--run-dir", required=True)
    p_record.add_argument("--out", required=True)
    args = parser.parse_args(argv)

    if args.cmd == "record":
        Path(args.out).write_text(json.dumps(record(args.run_dir), indent=2) + "\n")
        return 0

    if args.cmd == "check-agent":
        ok, text = check_agent(args.exec_file, args.round, args.out_dir)
        print(defuse(text))
        return 0 if ok else 1
    result = decide(args.out_dir, args.round)
    Path(args.out_dir, "outcome.txt").write_text(result["text"])
    Path(args.out_dir, "outcome.json").write_text(
        json.dumps({k: v for k, v in result.items() if k != "text"})
    )
    print(json.dumps({k: v for k, v in result.items() if k != "text"}))
    if args.github_output:
        write_github_output(args.github_output, result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
