#!/usr/bin/env python3
"""evidence.py: build the evidence block for a pull request, an issue comment and a job summary.

Input is a run folder (default `.factory-run/`) that the workflow fills in:
  meta.json             facts the workflow knows: run id and URL, issue, base and head commit...
  exec-N.json           the agent's execution file for attempt N (0 = first, 1 and 2 = repairs)
  gates-N.json          what run_gates.py recorded after attempt N

Rule for every value: it comes from one of those files or it reads "not recorded". Nothing is
estimated here, guessed, or filled in from memory. The only calculation is adding up per-round
numbers that are all present.

Two kinds of statement sit side by side and the block labels which is which:
  - recorded by the workflow: commits, gate commands and exit codes, turns, time
  - claimed by the agent: its closing summary, quoted in a fence as a claim. Only a file that still
    holds that text shows one. Since Module 9 the saved record has no text from the agent (see
    `slim` in run_state.py), so the block the pipeline posts holds recorded values only.

Usage:  uv run python factory/evidence.py --run-dir DIR --out FILE
Exit:   0 written, 2 usage error.
Standard library only.
"""

import argparse
import json
import re
import sys
from pathlib import Path

MARKER = "<!-- factory-evidence -->"
NOT_RECORDED = "not recorded"
CLAIM_LIMIT = 3000


def cell(value):
    """Make a value safe inside a markdown table cell."""
    return str(value).replace("\r", " ").replace("\n", " ").replace("|", "\\|")


def read_messages(path):
    """Return the list of messages in an execution file, or None if it cannot be read.

    The action writes a JSON list. A single object and JSON lines are accepted too, so the same
    code reads a recorded stream from a laptop run.
    """
    try:
        text = Path(path).read_text()
    except OSError:
        return None
    try:
        data = json.loads(text)
    except ValueError:
        data = None
    if isinstance(data, list):
        return [m for m in data if isinstance(m, dict)]
    if isinstance(data, dict):
        return [data]
    lines = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except ValueError:
            return None
        if isinstance(item, dict):
            lines.append(item)
    return lines or None


def _block_decision(text):
    try:
        return json.loads(text).get("decision") == "block"
    except (ValueError, AttributeError, TypeError):
        return False


def hook_blocked(message):
    return message.get("hook_event") == "Stop" and _block_decision(
        message.get("stdout") or message.get("output") or ""
    )


def summarise_round(messages):
    result = next((m for m in reversed(messages) if m.get("type") == "result"), None)
    hooks_started = [m for m in messages if m.get("subtype") in {"hook_started", "hook_response"}]
    responses = [m for m in messages if m.get("subtype") == "hook_response"]
    pretool = sum(
        1 for m in responses if m.get("hook_event") == "PreToolUse" and m.get("exit_code") == 2
    )
    stop = sum(1 for m in responses if hook_blocked(m))
    duration = result.get("duration_ms") if result else None
    denials = result.get("permission_denials") if result else None
    return {
        "turns": result.get("num_turns") if result else None,
        "seconds": duration / 1000 if isinstance(duration, (int, float)) else None,
        "cost_usd": result.get("total_cost_usd") if result else None,
        "session_id": result.get("session_id") if result else None,
        "denials": len(denials) if isinstance(denials, list) else None,
        "is_error": (
            bool(result.get("is_error")) or str(result.get("subtype") or "").startswith("error")
            if result
            else None
        ),
        "subtype": result.get("subtype") if result else None,
        "terminal_reason": result.get("terminal_reason") if result else None,
        "claim": result.get("result") if result else None,
        "hooks_visible": bool(hooks_started),
        "pretool_blocks": pretool,
        "stop_blocks": stop,
    }


def fmt(value, template="{}"):
    return NOT_RECORDED if value is None else template.format(value)


def total(values):
    present = [v for v in values if v is not None]
    return sum(present) if present else None


def fence_for(text):
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    return "`" * max(3, longest + 1)


def load_json(path):
    try:
        data = json.loads(Path(path).read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def build(run_dir):
    run = Path(run_dir)
    meta = load_json(run / "meta.json")

    exec_by_round, gates_by_round = {}, {}
    for path in run.glob("exec-*.json"):
        match = re.fullmatch(r"exec-(\d+)\.json", path.name)
        messages = read_messages(path) if match else None
        if match and messages is not None:
            exec_by_round[int(match.group(1))] = summarise_round(messages)
    for path in run.glob("gates-*.json"):
        match = re.fullmatch(r"gates-(\d+)\.json", path.name)
        record = load_json(path) if match else {}
        if match and record:
            gates_by_round[int(match.group(1))] = record

    rounds = sorted(set(exec_by_round) | set(gates_by_round))
    max_rounds = meta.get("max_rounds", 2)
    used = max(rounds) if rounds else None

    def meta_value(key):
        value = meta.get(key)
        return NOT_RECORDED if value in (None, "") else value

    issue = meta.get("issue_number")
    issue_cell = NOT_RECORDED
    if issue is not None:
        issue_cell = f"#{issue}" + (f" ({meta['issue_url']})" if meta.get("issue_url") else "")
    run_cell = NOT_RECORDED
    if meta.get("run_id"):
        run_cell = f"{meta['run_id']}" + (f" ({meta['run_url']})" if meta.get("run_url") else "")
    last_gates = gates_by_round.get(max(gates_by_round)) if gates_by_round else None
    if last_gates is None:
        passed_cell = NOT_RECORDED
    else:
        passed_cell = "yes" if last_gates.get("passed") else "no"
    if used is None:
        repair_cell = NOT_RECORDED
    else:
        repair_cell = f"{used} of {max_rounds}" + (
            " (all rounds used)" if used >= max_rounds else ""
        )

    lines = [MARKER, "## Factory evidence", ""]
    lines += ["| Item | Value |", "|---|---|"]
    lines += [
        f"| Issue | {cell(issue_cell)} |",
        f"| Workflow run | {cell(run_cell)} |",
        f"| Base commit | {cell(meta_value('base_sha'))} |",
        f"| Commit | {cell(meta_value('head_sha'))} |",
        f"| Branch | {cell(meta_value('branch'))} |",
        f"| Acceptance check named by the ticket | {cell(meta_value('acceptance'))} |",
        f"| Repair rounds used | {cell(repair_cell)} |",
        f"| Gates passed after the last round | {passed_cell} |",
        "",
    ]

    lines += ["### Gates (run by the workflow, not by the agent)", ""]
    if not gates_by_round:
        lines += [NOT_RECORDED, ""]
    else:
        lines += ["| Round | Gate | Command | Result |", "|---|---|---|---|"]
        for round_no in sorted(gates_by_round):
            for gate in gates_by_round[round_no].get("gates", []):
                code = gate.get("exit_code")
                if code is None:
                    result = NOT_RECORDED
                else:
                    result = "PASS" if code == 0 else f"FAIL (exit {code})"
                lines.append(
                    f"| {round_no} | {cell(gate.get('name', NOT_RECORDED))} | "
                    f"`{cell(gate.get('command', NOT_RECORDED))}` | {result} |"
                )
        lines.append("")

    lines += ["### Agent attempts", ""]
    if not exec_by_round:
        lines += [NOT_RECORDED, ""]
    else:
        lines += [
            "| Round | Turns | Agent time (s) | Cost, client-side estimate (USD) | "
            "Permission denials | Hook blocks |",
            "|---|---|---|---|---|---|",
        ]
        rs = [exec_by_round[n] for n in sorted(exec_by_round)]
        for r in rs:
            r["cost_share"] = r["cost_usd"]
        resumed = False
        for before, after in zip(rs, rs[1:], strict=False):
            same = before["session_id"] and before["session_id"] == after["session_id"]
            if same and None not in (before["cost_usd"], after["cost_usd"]):
                # A resumed round reports the cost of the whole session so far. Its own share
                # is the difference. (num_turns and duration_ms are already per round.)
                after["cost_share"] = max(after["cost_usd"] - before["cost_usd"], 0)
                resumed = True
        for round_no in sorted(exec_by_round):
            r = exec_by_round[round_no]
            if r["hooks_visible"]:
                hooks = f"pretool {r['pretool_blocks']}, stop {r['stop_blocks']}"
            else:
                hooks = "not visible (no hook events in the file)"
            lines.append(
                f"| {round_no} | {fmt(r['turns'])} | {fmt(r['seconds'], '{:.1f}')} | "
                f"{fmt(r['cost_share'], '{:.2f}')} | {fmt(r['denials'])} | {hooks} |"
            )
        t_turns, t_secs, t_cost, t_den = (
            total([r["turns"] for r in rs]),
            total([r["seconds"] for r in rs]),
            total([r["cost_share"] for r in rs]),
            total([r["denials"] for r in rs]),
        )
        lines.append(
            f"| Total | {fmt(t_turns)} | {fmt(t_secs, '{:.1f}')} | {fmt(t_cost, '{:.2f}')} | "
            f"{fmt(t_den)} | |"
        )
        lines += [
            "",
            "The cost is the client's own estimate from token counts. It is not a bill and not "
            "your plan's usage."
            + (
                " A round that resumed an earlier session reports that session's running total, "
                "so the table shows each round's share of it."
                if resumed
                else ""
            ),
            "",
        ]

    errors = [(n, r) for n, r in sorted(exec_by_round.items()) if r["is_error"]]
    claims = [(n, r) for n, r in sorted(exec_by_round.items()) if r["claim"]]
    for round_no, r in errors:
        claim = str(r["claim"] or NOT_RECORDED)[:CLAIM_LIMIT]
        fence = fence_for(claim)
        detail = ", ".join(
            f"{name} {r[name]}" for name in ("subtype", "terminal_reason") if r.get(name)
        )
        lines += [
            f"The agent reported an error in round {round_no}"
            + (f" ({detail})" if detail else "")
            + ". Its text:",
            "",
            f"{fence}text",
            claim,
            fence,
            "",
        ]
    if claims and not errors:
        round_no, r = claims[-1]
        claim = str(r["claim"])
        shown = claim[:CLAIM_LIMIT] + ("\n[cut]" if len(claim) > CLAIM_LIMIT else "")
        fence = fence_for(shown)
        lines += [
            f"### The agent's own summary, round {round_no} (its claim, not checked)",
            "",
            "Read the gates above for what was checked. This is what the agent says it did.",
            "",
            f"{fence}text",
            shown,
            fence,
            "",
        ]
    lines += holdout_section(run, meta)
    return "\n".join(lines).rstrip() + "\n"


def holdout_section(run, meta):
    """The holdout result and what it was bound to. Absent files mean no section (Module 6 runs)."""
    holdout = load_json(run / "holdout.json")
    binding = load_json(run / "binding.json")
    if not holdout:
        return []
    candidate = holdout.get("candidate") or {}
    evaluated = candidate.get("tree") or NOT_RECORDED
    head_tree = meta.get("head_tree")
    if not head_tree:
        bound = NOT_RECORDED
    elif head_tree == evaluated:
        bound = "yes"
    else:
        bound = f"NO: the scenarios ran against tree {evaluated}, this commit has tree {head_tree}"
    totals = holdout.get("totals") or {}
    lines = ["### Holdout scenarios (run by the evaluate job; the agent could not read them)", ""]
    lines += ["| Item | Value |", "|---|---|"]
    lines += [
        f"| Verdict | {cell(holdout.get('verdict', NOT_RECORDED))} |",
        f"| Tree the scenarios ran against | {cell(evaluated)} |",
        f"| Tree of this commit | {cell(head_tree or NOT_RECORDED)} |",
        f"| Scenarios ran against this commit's files | {cell(bound)} |",
        f"| Patch sha256 | {cell(binding.get('patch_sha256', NOT_RECORDED))} |",
        f"| Base the patch was applied to | {cell(binding.get('base', NOT_RECORDED))} |",
        f"| Scenario set sha256 | {cell(holdout.get('scenarios_sha256', NOT_RECORDED))} |",
        f"| Evaluator repository commit | {cell(holdout.get('evaluator_commit', NOT_RECORDED))} |",
        f"| Totals | {totals.get('passed', 0)} passed, {totals.get('failed', 0)} failed, "
        f"{totals.get('errored', 0)} errored, {totals.get('not_applicable', 0)} not applicable |",
        "",
        "| Behaviour category | Passed | Failed | Errored | Not applicable |",
        "|---|---|---|---|---|",
    ]
    for name, counts in sorted((holdout.get("categories") or {}).items()):
        lines.append(
            f"| {cell(name)} | {counts.get('passed', 0)} | {counts.get('failed', 0)} | "
            f"{counts.get('errored', 0)} | {counts.get('not_applicable', 0)} |"
        )
    lines += [
        "",
        "A scenario that is not applicable did not run against this build. A category that ran "
        "nothing is sent to a person. The scenarios themselves are not listed here.",
        "",
    ]
    return lines


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--run-dir", default=".factory-run")
    parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    if not Path(args.run_dir).is_dir():
        print(f"evidence: {args.run_dir} is not a folder", file=sys.stderr)
        return 2
    Path(args.out).write_text(build(args.run_dir))
    return 0


if __name__ == "__main__":
    sys.exit(main())
