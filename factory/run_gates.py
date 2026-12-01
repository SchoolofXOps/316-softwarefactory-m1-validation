#!/usr/bin/env python3
"""run_gates.py: the workflow's own checks, run after every agent attempt.

The agent says "done" and may even have run the tests. This is the workflow running them again,
from the committed rules, on the files the agent left. The result decides what happens next: a
pull request, one more attempt, or a person.

Every gate runs even when an earlier one fails, so the next attempt sees all of the problems at
once, not one per round. Output is trimmed to its tail (the end of a test run is where the
failure is). The text file is meant to be read by the agent as DATA: the workflow's prompt says
so, and it is not part of any instruction.

  gates-N.json  the machine-readable record (name, command, exit code, seconds) for evidence.py
  gates-N.txt   the text a repair attempt reads

Module 9 adds two options:
  --sandbox PATH       run every gate that executes the repository's code through
                       `PATH nonet --workdir . -- COMMAND`: a container with no network and no
                       credential (sandbox/sandbox.sh). The result is written HERE, from the exit
                       code, so nothing the agent's code writes can stand in for it.
  --scan-config DIR    add the secret and code scan (scan_gate.py, configuration read from DIR,
                       which the workflow sets to a copy taken from the base). The scan only reads
                       files, so it runs on the host (`"host": true`).

Usage:  uv run python factory/run_gates.py --round N --out-dir DIR
        [--acceptance NAME] [--timeout SECONDS] [--sandbox PATH] [--scan-config DIR]
Exit:   0 every gate passed, 1 a gate failed, 2 usage error.
Environment: FACTORY_GATES_JSON replaces the gate list (used by the tests).
Standard library only.
"""

import argparse
import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import acceptance as acceptance_checks  # noqa: E402
from safe_text import defuse  # noqa: E402

TAIL_LINES = 60


def default_gates(acceptance, scan_config=None):
    gates = [
        {"name": "ruff", "cmd": ["uv", "run", "ruff", "check"]},
        {"name": "architecture lint", "cmd": ["uv", "run", "python", "factory/lint_arch.py"]},
        {"name": "tests", "cmd": ["uv", "run", "pytest", "-q"]},
    ]
    if acceptance:
        commands = acceptance_checks.commands(acceptance)
        for index, argv in enumerate(commands, start=1):
            gates.append({"name": f"acceptance {acceptance} {index}/{len(commands)}", "cmd": argv})
    if scan_config:
        here = Path(__file__).resolve().parent
        cmd = [
            sys.executable,
            str(here / "scan_gate.py"),
            "--tree",
            ".",
            "--config-dir",
            str(scan_config),
        ]
        if os.environ.get("FACTORY_SCAN_BASE_REF"):  # a pull request: what changed since its base
            cmd += ["--base-ref", os.environ["FACTORY_SCAN_BASE_REF"]]
        gates.append({"name": "secret and code scan", "cmd": cmd, "host": True})
    return gates


def run_one(gate, timeout, sandbox=None):
    started = time.monotonic()
    cmd = gate["cmd"]
    if sandbox and not gate.get("host"):
        cmd = [sandbox, "nonet", "--workdir", ".", "--timeout", str(timeout), "--", *cmd]
    try:
        done = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout + (30 if sandbox else 0),
            check=False,
        )
        code, output = done.returncode, done.stdout + done.stderr
    except FileNotFoundError:
        code, output = 127, f"command not found: {gate['cmd'][0]}"
    except subprocess.TimeoutExpired as error:
        partial = error.stdout or ""
        if isinstance(partial, bytes):
            partial = partial.decode(errors="replace")
        code, output = 124, f"{partial}\ntimed out after {timeout} seconds"
    return {
        "name": gate["name"],
        "command": shlex.join(gate["cmd"]),
        "exit_code": code,
        "seconds": round(time.monotonic() - started, 1),
        "output": output,
    }


def tail(text):
    lines = text.strip().splitlines()
    if len(lines) <= TAIL_LINES:
        return "\n".join(lines)
    skipped = len(lines) - TAIL_LINES
    return f"[{skipped} earlier lines omitted]\n" + "\n".join(lines[-TAIL_LINES:])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--round", type=int, required=True)
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--acceptance")
    parser.add_argument("--timeout", type=int, default=300)
    parser.add_argument("--sandbox", help="path of sandbox.sh: run the gates in it, no network")
    parser.add_argument(
        "--scan-config", help="folder with the scanner configuration (from the base)"
    )
    args = parser.parse_args(argv)

    if os.environ.get("FACTORY_GATES_JSON"):
        gates = json.loads(os.environ["FACTORY_GATES_JSON"])
    else:
        try:
            gates = default_gates(args.acceptance, args.scan_config)
        except KeyError:
            print(f"run_gates: unknown acceptance check '{args.acceptance}'", file=sys.stderr)
            return 2

    results = [run_one(gate, args.timeout, args.sandbox) for gate in gates]
    passed = all(r["exit_code"] == 0 for r in results)

    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    record = {
        "round": args.round,
        "passed": passed,
        "gates": [{k: v for k, v in r.items() if k != "output"} for r in results],
    }
    (out / f"gates-{args.round}.json").write_text(json.dumps(record, indent=2) + "\n")

    parts = []
    for r in results:
        if r["exit_code"] == 0:
            verdict = f"PASS {r['name']}"
        else:
            verdict = f"FAIL {r['name']} (exit {r['exit_code']})"
        parts.append(f"=== {verdict} ===\n$ {r['command']}\n{tail(r['output'])}\n")
    text = defuse("\n".join(parts))
    (out / f"gates-{args.round}.txt").write_text(text)
    print(text)
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
