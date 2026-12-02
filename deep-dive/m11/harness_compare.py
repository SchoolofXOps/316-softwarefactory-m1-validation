#!/usr/bin/env python3
"""harness_compare.py: did a harness change help, with the model held fixed?

A harness change (a prompt, a hook, a tool list, a turn limit) is judged on the same tickets, run
before and after, with the same model. This reads two sets of run records (the ledger lines that
sandbox.sh writes, or run-record.json files), pairs them by task, and reports per task whether
each side succeeded and what it used.

It refuses to compare when the model id differs between or within the two sides: then the result
would mix two changes. It never prints the model id, only whether it matched.

With few tasks the result is a hint, not a finding. The sign test below says how likely a split at
least this lopsided is if the change made no difference (exact binomial, ties dropped).

Usage: harness_compare.py --before A.jsonl --after B.jsonl [--json OUT]
Exit:  0 compared, 1 refused (model differs or no pair), 2 usage error.
Standard library only.
"""

import argparse
import json
import math
import sys
from pathlib import Path


def records(path):
    path = Path(path)
    text = path.read_text()
    try:
        data = json.loads(text)
        items = data if isinstance(data, list) else [data]
    except ValueError:
        items = [json.loads(line) for line in text.splitlines() if line.strip()]
    out = []
    for item in items:
        if not isinstance(item, dict) or item.get("reset"):
            continue
        if "totals" in item:  # a run-record.json from the workflow
            out.append(
                {
                    "task": str(item.get("task")),
                    "model": item.get("model"),
                    "ok": item.get("outcome") == "pr_ready",
                    "tokens": (item["totals"].get("tokens") or {}).get("total"),
                    "turns": item["totals"].get("turns"),
                }
            )
        else:  # a ledger line from sandbox.sh
            out.append(
                {
                    "task": str(item.get("task")),
                    "model": item.get("model"),
                    "ok": item.get("exit_code") == 0 and not item.get("is_error"),
                    "tokens": (item.get("tokens") or {}).get("total"),
                    "turns": item.get("turns"),
                }
            )
    return out


def last_by_task(rows):
    found = {}
    for row in rows:
        found[row["task"]] = row
    return found


def sign_test(wins, losses):
    n = wins + losses
    if n == 0:
        return None
    k = max(wins, losses)
    tail = sum(math.comb(n, i) for i in range(k, n + 1)) / 2**n
    return min(1.0, 2 * tail)


def compare(before, after):
    models = {r["model"] for r in before + after if r["model"]}
    if len(models) > 1:
        return {"refused": "The model id differs between or within the two sides."}
    a, b = last_by_task(before), last_by_task(after)
    tasks = sorted(set(a) & set(b))
    if not tasks:
        return {"refused": "No task was run on both sides."}
    rows, better, worse = [], 0, 0
    for task in tasks:
        x, y = a[task], b[task]
        if y["ok"] and not x["ok"]:
            better += 1
        elif x["ok"] and not y["ok"]:
            worse += 1
        rows.append(
            {
                "task": task,
                "before_ok": x["ok"],
                "after_ok": y["ok"],
                "before_tokens": x["tokens"],
                "after_tokens": y["tokens"],
            }
        )
    return {
        "model_matched": bool(models),
        "tasks": len(tasks),
        "fixed_by_the_change": better,
        "broken_by_the_change": worse,
        "sign_test_p": sign_test(better, worse),
        "rows": rows,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--before", required=True)
    parser.add_argument("--after", required=True)
    parser.add_argument("--json")
    args = parser.parse_args(argv)
    result = compare(records(args.before), records(args.after))
    if "refused" in result:
        print(f"harness_compare: refused. {result['refused']}")
        return 1
    print("| Task | Before | After | Tokens before | Tokens after |")
    print("|---|---|---|---|---|")
    for r in result["rows"]:
        print(
            f"| {r['task']} | {'ok' if r['before_ok'] else 'failed'} | "
            f"{'ok' if r['after_ok'] else 'failed'} | {r['before_tokens']} | {r['after_tokens']} |"
        )
    p = result["sign_test_p"]
    print(
        f"\n{result['tasks']} tasks on both sides; "
        f"the change fixed {result['fixed_by_the_change']} "
        f"and broke {result['broken_by_the_change']}. Sign test p = "
        f"{'n/a (no task changed outcome)' if p is None else f'{p:.2f}'}."
    )
    if args.json:
        Path(args.json).write_text(json.dumps(result, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
