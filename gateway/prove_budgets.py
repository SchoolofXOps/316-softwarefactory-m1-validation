#!/usr/bin/env python3
"""prove_budgets.py: show the gateway's three controls with real requests.

  1. A budget for each run: a virtual key with max_budget. Requests go through until the key's
     spend reaches it; the next one is refused by the gateway.
  2. A daily cap: both run keys belong to one team whose budget resets every day. When the team's
     spend reaches it, a key with budget left is refused too.
  3. A cost tag for each task: each request carries `x-litellm-tags: task-N`; the gateway's spend
     log adds the cost up per tag.

It talks only to the gateway on 127.0.0.1. The admin calls use LITELLM_MASTER_KEY from the
environment; no key is ever printed (keys are named by their alias). With the stub upstream the
cost per request is fixed by made-up prices (litellm-stub.yaml), so the numbers below are the
stub's, not a model's.

Usage: LITELLM_MASTER_KEY=... python3 -I gateway/prove_budgets.py [--run-budget 0.05]
       [--daily-cap 0.08] [--out result.json]
Standard library only.
"""

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

BASE = os.environ.get("GATEWAY_URL", "http://127.0.0.1:4000")


def call(method, path, key, body=None, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(BASE + path, data=data, method=method)
    request.add_header("Authorization", f"Bearer {key}")
    request.add_header("Content-Type", "application/json")
    for name, value in (headers or {}).items():
        request.add_header(name, value)
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as error:
        try:
            detail = json.loads(error.read() or b"{}")
        except ValueError:
            detail = {}
        return error.code, detail


def wait_ready(key, seconds=180):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            status, _ = call("GET", "/health/liveliness", key)
            if status == 200:
                return True
        except OSError:
            pass
        time.sleep(2)
    return False


def priced(master, model="factory-model"):
    """True only if the gateway shows a price above zero for both input and output tokens of the
    model the agent will use. A model the price list does not know is priced at zero, so no budget
    would ever trip: the controls are off, and this answers False (fail closed) for anything that
    is not a plain positive number, a missing model, an error or an answer in another shape."""
    try:
        status, info = call("GET", "/model/info", master)
    except (OSError, ValueError):
        return False
    rows = info.get("data") if status == 200 and isinstance(info, dict) else None
    if not isinstance(rows, list):
        return False
    found = [r for r in rows if isinstance(r, dict) and r.get("model_name") == model]
    if not found:
        return False

    def positive(value):
        return type(value) in (int, float) and 0 < value < 1

    return all(
        positive((r.get("model_info") or {}).get("input_cost_per_token"))
        and positive((r.get("model_info") or {}).get("output_cost_per_token"))
        for r in found
    )


NOT_PRICED = (
    "the gateway shows no price above zero for the model, so no budget could ever trip. "
    "Add input_cost_per_token and output_cost_per_token under model_info in the config "
    "(see gateway/README.md), then restart the gateway."
)


def message(key, tag):
    body = {"model": "factory-model", "max_tokens": 64,
            "messages": [{"role": "user", "content": "Say hello."}]}  # fmt: skip
    return call("POST", "/v1/messages", key, body, {"x-litellm-tags": tag})


KEY_SHAPE = re.compile(r"\(?\bsk-[A-Za-z0-9_-]{16,}\)?|[0-9a-f]{32,}")


def redact(text):
    """A key's shape becomes [key]. Anchored at a word start, so `task-7` and `--task-ceiling` stay."""
    return KEY_SHAPE.sub("[key]", text)


def error_words(detail):
    """The gateway's refusal, shortened to its kind. Never a key."""
    text = json.dumps(detail)
    for kind in ("ExceededTokenBudget", "Budget has been exceeded", "budget_exceeded",
                 "ExceededBudget", "Crossed spend"):  # fmt: skip
        if kind.lower() in text.lower():
            return kind
    return "other"


def spend_of_key(master, key):
    # The key is the bearer token of the request: it never goes into a URL (access logs keep URLs).
    status, info = call("GET", "/key/info", key)
    return (info.get("info") or {}).get("spend") if status == 200 else None


def run_until_refused(master, key, alias, tag, limit=15, pause=1.0):
    rows = []
    for n in range(1, limit + 1):
        status, detail = message(key, tag)
        time.sleep(pause)  # the gateway adds a request's cost after it answers
        spend = spend_of_key(master, key)
        row = {"key": alias, "tag": tag, "request": n, "status": status,
               "key_spend_after": round(spend, 6) if spend is not None else None}  # fmt: skip
        if status != 200:
            row["refused_because"] = error_words(detail)
            message_text = json.dumps(detail.get("error", detail))
            redacted = redact(message_text)
            row["gateway_said"] = redacted[:400]
        rows.append(row)
        if status != 200:
            break
    return rows


def read_spend(master, team_id):
    status, team_info = call("GET", f"/team/info?team_id={team_id}", master)
    team_spend = ((team_info.get("team_info") or {}).get("spend")) if status == 200 else None
    tags = {}
    status, found = call("GET", "/spend/tags", master)
    for item in found if status == 200 and isinstance(found, list) else []:
        name = item.get("individual_request_tag")
        if name in ("task-7", "task-8"):
            tags[name] = {"spend": round(float(item.get("total_spend") or 0), 6),
                          "requests": item.get("log_count")}  # fmt: skip
    return team_spend, tags


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--run-budget", type=float, default=0.05)
    parser.add_argument("--daily-cap", type=float, default=0.08)
    parser.add_argument("--check-cost", action="store_true",
                        help="only check that the model is priced, then exit (0 priced, 2 not)")
    parser.add_argument("--out")
    parser.add_argument("--settle", type=int, default=120,
                        help="seconds to wait for the spend log to be written")
    args = parser.parse_args(argv)
    master = os.environ.get("LITELLM_MASTER_KEY", "")
    if not master:
        print("prove_budgets: set LITELLM_MASTER_KEY", file=sys.stderr)
        return 2
    if not wait_ready(master):
        print("prove_budgets: the gateway did not answer", file=sys.stderr)
        return 2

    if not priced(master):
        print(f"prove_budgets: {NOT_PRICED}", file=sys.stderr)
        return 2
    if args.check_cost:
        print("prove_budgets: the model is priced")
        return 0

    stamp = str(int(time.time()))
    status, team = call("POST", "/team/new", master, {
        "team_alias": f"factory-daily-{stamp}", "max_budget": args.daily_cap,
        "budget_duration": "1d"})  # fmt: skip
    if status != 200:
        print(f"prove_budgets: could not create the team ({status})", file=sys.stderr)
        return 1
    team_id = team["team_id"]
    rows = []
    for alias, tag in (("run-1", "task-7"), ("run-2", "task-8")):
        status, made = call("POST", "/key/generate", master, {
            "key_alias": f"{alias}-{stamp}", "team_id": team_id, "max_budget": args.run_budget,
            "metadata": {"task": tag}})  # fmt: skip
        if status != 200:
            print(f"prove_budgets: could not create key {alias} ({status})", file=sys.stderr)
            return 1
        rows += run_until_refused(master, made["key"], alias, tag)

    # The gateway refuses from its own running total at once; the database's spend log is written
    # in batches. Wait until the log has every accepted request before reading it.
    accepted = sum(1 for r in rows if r["status"] == 200)
    end = time.monotonic() + args.settle
    while True:
        team_spend, tags = read_spend(master, team_id)
        logged = sum(t["requests"] or 0 for t in tags.values())
        tagged = sum(t["spend"] for t in tags.values())
        settled = logged >= accepted and team_spend is not None and team_spend >= tagged - 1e-9
        if (settled and tagged > 0) or time.monotonic() > end:
            break
        time.sleep(5)
    _, keys = call("GET", "/key/list?return_full_object=true&team_id=" + team_id, master)
    key_spend = {
        str(k.get("key_alias")).rsplit("-", 1)[0]: round(float(k.get("spend") or 0), 6)
        for k in (keys.get("keys") or [])
        if isinstance(k, dict)
    }
    result = {
        "run_budget": args.run_budget,
        "daily_cap": args.daily_cap,
        "requests": rows,
        "team_spend": round(team_spend, 6) if team_spend is not None else None,
        "key_spend": key_spend,
        "spend_by_tag": tags,
        "accepted": sum(1 for r in rows if r["status"] == 200),
        "refused": [r for r in rows if r["status"] != 200],
    }
    text = json.dumps(result, indent=2)
    print(text)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as handle:
            handle.write(text + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
