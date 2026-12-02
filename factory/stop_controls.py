#!/usr/bin/env python3
"""stop_controls.py: the controls that stop an agent run from OUTSIDE the model.

The model cannot be asked to stop itself reliably: a run that loops on the same error, or keeps
spending, is exactly a run whose judgement is off. So these controls live in the wrapper
(sandbox/sandbox.sh) and in the workflow, read only what the agent CLI and GitHub record, and act
by refusing to start a run or by killing its container.

  kill switch      a file (`factory/STOP` on the default branch, or `~/factory/STOP` on a laptop)
                   or a value (the repository variable FACTORY_KILL_SWITCH). Checked before every
                   run and, for the files, every few seconds during a run.
  usage ceiling    tokens read from the run's own stream-json output: every token the API reported,
                   cache reads included. During a run (`--ceiling`) and across the rounds of one
                   task (`--task-ceiling`, read from the ledger).
  circuit breaker  N failed runs in a row refuse the next one, until a run succeeds or a person
                   resets it. On a laptop it reads the ledger; on Actions it reads the build job's
                   result of the implementer's recent runs on the same commit of the default branch.
  repeated error   the same tool error N times (default 3) in one run stops it.

Subcommands
  preflight --task T [--kill-file F]... [--kill-switch V] [--ledger L] [--breaker N]
            [--task-ceiling N]                  exit 0 go, 2 refused (JSON on stdout says why)
  check     --stream F [--kill-file F]... [--ceiling N] [--repeat N]
                                                exit 0 carry on, 3 stop (JSON on stdout)
  append    --ledger L --task T --out DIR --exit-code N [--commit SHA]
                                                add the run record of one call to the ledger
  reset     --ledger L                          close the breaker (a person decided)
  gate      [--repo R --sha S --run-id ID | --runs-json F] [--kill-switch V] [--kill-file F]...
            [--breaker N] [--github-output F]   for the workflow: stopped=true|false and a text

Limit, said plainly: the stream is written INSIDE the sandbox, so the agent's own code can forge
any line in it. A forged number can raise the count or stop a run, never lower it (largest value per
response id, whole numbers only, anything else is a stop under a ceiling), and the exit status of
the CLI decides the outcome with the last result line. What still bounds a run whatever the stream
says is `--max-turns` and `--timeout`, which the wrapper enforces from outside.

Everything this prints is numbers and fixed words. Error text from a tool is hashed, never shown:
it can hold anything the agent could read.
Standard library only.
"""

import argparse
import datetime
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_state  # noqa: E402

OFF = {"", "off", "0", "false", "no"}
FAILED_BUILD = {"failure", "cancelled", "timed_out"}  # a cancelled build is not a success
FAILED_EXIT = {1, 3, 124}  # agent error or no result, stopped by a control, timed out
CONTROLS = (
    "kill_switch",
    "usage_ceiling",
    "circuit_breaker",
    "repeated_error",
    "ledger_unreadable",
)


# --- reading the stream --------------------------------------------------------------------------
# The stream is written inside the sandbox, so every number in it can be forged. A forged number may
# raise the count or stop the run; it must never lower the count or switch a ceiling off.


class NotFinite(ValueError):
    """A NaN or Infinity in a JSON document. Python's parser accepts them by default."""


def _reject(constant):
    raise NotFinite(constant)


def strict_loads(text):
    return json.loads(text, parse_constant=_reject)


def _scan(path):
    """(items, forged): the objects of a JSON Lines file, and whether any line held NaN/Infinity."""
    try:
        text = Path(path).read_text(errors="replace")
    except OSError:
        return [], False
    out, forged = [], False
    for raw in text.splitlines():
        try:
            item = strict_loads(raw)
        except NotFinite:
            forged = True
            continue
        except ValueError:
            continue  # the last line may be half written
        if isinstance(item, dict):
            out.append(item)
    return out, forged


def _lines(path):
    return _scan(path)[0]


def normalise(text):
    """The same error, give or take numbers, ids and spacing."""
    text = str(text).lower()
    text = re.sub(r"0x[0-9a-f]+|[0-9a-f]{8,}|\d+(\.\d+)?", "#", text)
    return re.sub(r"\s+", " ", text).strip()[:500]


def _result_text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(str(c.get("text", "")) for c in content if isinstance(c, dict))
    return ""


def read_stream(path):
    """Tokens (each API response once), tool calls by id, and tool errors by key."""
    usage, tools, errors, error_tool = {}, {}, {}, {}
    messages, forged = _scan(path)
    for message in messages:
        body = message.get("message") if isinstance(message.get("message"), dict) else {}
        if message.get("type") == "assistant":
            if (
                isinstance(body.get("id"), str)
                and body["id"]
                and isinstance(body.get("usage"), dict)
            ):
                # Per response id the largest value of each field: a repeat can only raise it.
                usage[body["id"]] = run_state.merge_usage(usage.get(body["id"]), body["usage"])
            for block in body.get("content") or []:
                if (
                    isinstance(block, dict)
                    and block.get("type") == "tool_use"
                    and isinstance(block.get("id"), str)
                    and block["id"]
                ):
                    tools[block["id"]] = str(block.get("name") or "")
        elif message.get("type") == "user":
            for block in body.get("content") or []:
                if not (isinstance(block, dict) and block.get("type") == "tool_result"):
                    continue
                if block.get("is_error") is not True:
                    continue
                tool = tools.get(block.get("tool_use_id"), "")
                key = hashlib.sha256(
                    f"{tool}\0{normalise(_result_text(block.get('content')))}".encode()
                ).hexdigest()[:16]
                errors[key] = errors.get(key, 0) + 1
                error_tool[key] = run_state.word(tool) or "other"
    tokens = sum(sum(counts.values()) for counts, _ in usage.values())
    invalid = forged or any(bad for _, bad in usage.values())
    return {
        "responses": len(usage),
        "tokens": tokens,
        "invalid_usage": invalid,
        "tool_calls": len(tools),
        "errors": errors,
        "error_tool": error_tool,
    }


# --- during a run --------------------------------------------------------------------------------


def _switched_on(value):
    return value is not None and str(value).strip().lower() not in OFF


def _kill_file(kill_files):
    return next((f for f in kill_files or [] if Path(f).exists()), None)


def check(stream, kill_files=(), ceiling=0, repeat=3):
    if _kill_file(kill_files):
        return {"stop": True, "control": "kill_switch", "why": "A kill-switch file exists."}
    seen = read_stream(stream)
    if repeat and seen["errors"]:
        key, count = max(seen["errors"].items(), key=lambda kv: kv[1])
        if count >= repeat:
            return {
                "stop": True,
                "control": "repeated_error",
                "count": count,
                "tool": seen["error_tool"][key],
                "error_key": key,
                "why": f"The same tool error came back {count} times.",
            }
    if ceiling and seen["invalid_usage"]:
        # A number that is not a plain count came from inside the sandbox. Fail closed.
        return {
            "stop": True,
            "control": "usage_ceiling",
            "tokens": seen["tokens"],
            "ceiling": ceiling,
            "why": "The usage numbers in the stream are not valid counts, so the ceiling cannot "
            "be trusted.",
        }
    if ceiling and seen["tokens"] >= ceiling:
        return {
            "stop": True,
            "control": "usage_ceiling",
            "tokens": seen["tokens"],
            "ceiling": ceiling,
            "why": "The run's tokens reached the ceiling.",
        }
    return {"stop": False, "tokens": seen["tokens"], "responses": seen["responses"]}


# --- before a run --------------------------------------------------------------------------------


def read_ledger(path):
    """A list of records, or None if the ledger exists and cannot be read."""
    if not path or not Path(path).exists():
        return []
    records = []
    try:
        for raw in Path(path).read_text().splitlines():
            if raw.strip():
                item = strict_loads(raw)
                if not isinstance(item, dict) or not _sane_tokens(item.get("tokens")):
                    return None
                records.append(item)
    except (OSError, ValueError):
        return None
    return records


def _sane_tokens(tokens):
    """The ledger's token numbers: absent, null, or whole non-negative counts. Anything else is a
    forged or damaged record, and the ledger is then refused rather than guessed at."""
    if tokens is None:
        return True
    if not isinstance(tokens, dict):
        return False
    return all(v is None or run_state.count(v) is not None for v in tokens.values())


def failures_in_a_row(records):
    count = 0
    for record in reversed(records):
        if record.get("reset"):
            break
        if record.get("exit_code") in FAILED_EXIT:
            count += 1
        elif record.get("exit_code") == 0:
            break
    return count


def preflight(task, kill_files=(), kill_switch=None, ledger=None, breaker=0, task_ceiling=0):
    if _switched_on(kill_switch):
        return {"ok": False, "control": "kill_switch", "why": "The kill switch is on."}
    if _kill_file(kill_files):
        return {"ok": False, "control": "kill_switch", "why": "A kill-switch file exists."}
    records = read_ledger(ledger)
    if records is None:
        return {
            "ok": False,
            "control": "ledger_unreadable",
            "why": "The ledger cannot be read, so the breaker and the ceiling cannot be checked.",
        }
    failed = failures_in_a_row(records)
    if breaker and failed >= breaker:
        return {
            "ok": False,
            "control": "circuit_breaker",
            "failed_in_a_row": failed,
            "why": f"The circuit breaker is open: {failed} failed runs in a row.",
        }
    if task_ceiling:
        unknown = [
            r
            for r in records
            if str(r.get("task")) == str(task)
            and (r.get("tokens_invalid") or r.get("record_error"))
        ]
        if unknown:
            return {
                "ok": False,
                "control": "usage_ceiling",
                "ceiling": task_ceiling,
                "why": "An earlier round of this task has usage that cannot be trusted, so the "
                "task's ceiling cannot be checked.",
            }
        spent = sum(
            (r.get("tokens") or {}).get("total") or 0
            for r in records
            if str(r.get("task")) == str(task) and not r.get("reset")
        )
        if spent >= task_ceiling:
            return {
                "ok": False,
                "control": "usage_ceiling",
                "tokens": spent,
                "ceiling": task_ceiling,
                "why": "This task's earlier rounds reached the usage ceiling.",
            }
    return {"ok": True}


# --- after a run ---------------------------------------------------------------------------------


def _load(path):
    try:
        data = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None
    return data


def append(ledger, task, out, exit_code, commit=""):
    """Add one line for this call. It always writes a line: what the host knows (task, exit code,
    wall time, the control that stopped it) goes in even when the agent's output cannot be read."""
    out = Path(out)
    sandbox = _load(out / "sandbox-run.json") or {}
    stop = _load(out / "stop.json") or {}
    control = stop.get("control") if isinstance(stop, dict) else None
    known = {
        "at": datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "task": str(task),
        "commit": commit if re.fullmatch(r"[0-9a-f]{40}", commit or "") else None,
        "exit_code": exit_code,
        "stopped_by": (control if control in CONTROLS else "other") if control else None,
        "wall_seconds": run_state.number(sandbox.get("wall_seconds"))
        if isinstance(sandbox, dict)
        else None,
    }
    try:
        messages = run_state.evidence.read_messages(out / "execution.json") or []
        if not messages:
            messages = _lines(out / "execution.jsonl")
        record = {**known, **run_state.round_record(messages)}
        line = json.dumps(record, allow_nan=False)
    except Exception:  # noqa: BLE001 - whatever the agent wrote, the call is still recorded
        record = {**known, "tokens": None, "record_error": True}
        line = json.dumps(record, allow_nan=False)
    Path(ledger).parent.mkdir(parents=True, exist_ok=True)
    with open(ledger, "a", encoding="utf-8") as handle:
        handle.write(line + "\n")
    return record


# --- on Actions ----------------------------------------------------------------------------------


def gate(kill_switch=None, kill_files=(), runs=(), build_results=None, breaker=3):
    """runs: the implementer's completed runs on this commit, newest first, this run excluded."""
    if _switched_on(kill_switch):
        return {
            "stopped": True,
            "control": "kill_switch",
            "text": "The kill switch is on: the repository variable FACTORY_KILL_SWITCH is set.",
        }
    if _kill_file(kill_files):
        return {
            "stopped": True,
            "control": "kill_switch",
            "text": "The kill switch is on: the file factory/STOP is on the default branch.",
        }
    failed = 0
    results = {str(k): v for k, v in (build_results or {}).items()}
    for run in runs:
        build = results.get(str(run.get("id")))
        if build in (None, "skipped"):
            continue  # this run built nothing: it neither counts nor resets
        if build in FAILED_BUILD:
            failed += 1
            continue
        break
    if breaker and failed >= breaker:
        return {
            "stopped": True,
            "control": "circuit_breaker",
            "failed_in_a_row": failed,
            "text": f"The circuit breaker is open: the last {failed} builds on this commit failed.",
        }
    return {"stopped": False, "control": None, "text": ""}


def _gh_json(args):
    done = subprocess.run(["gh", "api", *args], capture_output=True, text=True, timeout=60)
    if done.returncode != 0:
        raise RuntimeError("gh api failed")
    return json.loads(done.stdout)


def fetch_runs(repo, sha, this_run, need=3, per_page=30, max_pages=4):
    """The implementer's completed runs on this commit, newest first, and each run's build result.
    Walks pages until `need` runs that really built have been seen (runs that built nothing are
    skipped and must not push real failures out of the window) or the history ends. At most
    `max_pages` pages: past that the answer is whatever was read, never an invented success."""
    found, results, built = [], {}, 0
    for page in range(1, max_pages + 1):
        query = (
            f"repos/{repo}/actions/workflows/implementer.yml/runs"
            f"?head_sha={sha}&status=completed&per_page={per_page}&page={page}"
        )
        rows = _gh_json([query])["workflow_runs"]
        for run in rows:
            if str(run["id"]) == str(this_run):
                continue
            jobs = _gh_json([f"repos/{repo}/actions/runs/{run['id']}/jobs"])["jobs"]
            build = next((j for j in jobs if j["name"] == "build"), None)
            results[str(run["id"])] = build["conclusion"] if build else None
            found.append(run)
            if results[str(run["id"])] not in (None, "skipped"):
                built += 1
                if results[str(run["id"])] not in FAILED_BUILD:
                    return found, results  # a success closes the breaker: nothing older matters
            if need and built >= need:
                return found, results
        if len(rows) < per_page:
            break
    return found, results


# --- command line --------------------------------------------------------------------------------


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("preflight")
    p.add_argument("--task", required=True)
    p.add_argument("--kill-file", action="append", default=[])
    p.add_argument("--kill-switch", default=None)
    p.add_argument("--ledger")
    p.add_argument("--breaker", type=int, default=0)
    p.add_argument("--task-ceiling", type=int, default=0)
    c = sub.add_parser("check")
    c.add_argument("--stream", required=True)
    c.add_argument("--kill-file", action="append", default=[])
    c.add_argument("--ceiling", type=int, default=0)
    c.add_argument("--repeat", type=int, default=3)
    a = sub.add_parser("append")
    a.add_argument("--ledger", required=True)
    a.add_argument("--task", required=True)
    a.add_argument("--out", required=True)
    a.add_argument("--exit-code", type=int, required=True)
    a.add_argument("--commit", default="")
    r = sub.add_parser("reset")
    r.add_argument("--ledger", required=True)
    g = sub.add_parser("gate")
    g.add_argument("--repo")
    g.add_argument("--sha")
    g.add_argument("--run-id")
    g.add_argument("--runs-json")
    g.add_argument("--kill-switch", default=None)
    g.add_argument("--kill-file", action="append", default=[])
    g.add_argument("--breaker", type=int, default=3)
    g.add_argument("--github-output")
    args = parser.parse_args(argv)

    if args.cmd == "preflight":
        verdict = preflight(
            args.task,
            args.kill_file,
            args.kill_switch,
            args.ledger,
            args.breaker,
            args.task_ceiling,
        )
        print(json.dumps(verdict))
        return 0 if verdict["ok"] else 2
    if args.cmd == "check":
        verdict = check(args.stream, args.kill_file, args.ceiling, args.repeat)
        print(json.dumps(verdict))
        return 3 if verdict["stop"] else 0
    if args.cmd == "append":
        append(args.ledger, args.task, args.out, args.exit_code, args.commit)
        return 0
    if args.cmd == "reset":
        with open(args.ledger, "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"reset": True}) + "\n")
        print("stop_controls: the breaker is closed; the next run may start")
        return 0
    # gate
    try:
        if args.runs_json:
            data = json.loads(Path(args.runs_json).read_text())
            runs, results = data["runs"], data["build_results"]
        elif _switched_on(args.kill_switch) or _kill_file(args.kill_file) or not args.breaker:
            runs, results = [], {}
        else:
            runs, results = fetch_runs(args.repo, args.sha, args.run_id, need=args.breaker)
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError):
        # An unknown state is not a closed breaker.
        verdict = {
            "stopped": True,
            "control": "circuit_breaker",
            "text": "The run history could not be read, so the breaker could not be checked.",
        }
    else:
        verdict = gate(args.kill_switch, args.kill_file, runs, results, args.breaker)
    print(json.dumps(verdict))
    if args.github_output:
        with open(args.github_output, "a", encoding="utf-8") as handle:
            handle.write(f"stopped={'true' if verdict['stopped'] else 'false'}\n")
            handle.write(f"text={verdict['text']}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
