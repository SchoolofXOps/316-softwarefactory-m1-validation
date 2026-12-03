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

Module 9 adds these options:
  --repo DIR --tree T  run the gates on a clean export of git tree T: exactly the files that will be
                       bound and published, with nothing ignored or left over. The record names T.
  --sandbox PATH       run every gate that executes the repository's code through
                       `PATH nonet --workdir DIR -- COMMAND`: a container with no network and no
                       credential (sandbox/sandbox.sh). The factory's own checks run from a
                       trusted copy at /trusted, which that code cannot change. Ruff uses the
                       trusted pyproject.toml, so a nested config changes nothing. The record is
                       written HERE, from the exit code, so a result file the code writes does not
                       count.
  --scan-config DIR    add the secret and code scan (scan_gate.py, configuration read from DIR,
                       which the workflow sets to a copy taken from the base). The scan only reads
                       files, so it runs on the host (`"host": true`).

What the tests gate does not prove: pytest imports the code under test into its own process, so
hostile code can end that process with exit code 0 before any test fails. The sandbox limits what
such code can reach. It does not make the exit code trustworthy. The independent check is the
holdout, which talks to the running application over HTTP from another process.

The log shows each gate's name and result. Its output goes to gates-N.txt only: logs are public
in a public repository, and that text comes from the code under test.

Usage:  python3 -I factory/run_gates.py --round N --out-dir DIR [--repo DIR --tree TREE]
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
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import acceptance as acceptance_checks  # noqa: E402
import changed_paths  # noqa: E402
from safe_text import defuse  # noqa: E402

TAIL_LINES = 60
TRUSTED_ROOT = Path(__file__).resolve().parents[1]  # this file's own copy, never the candidate's


def sandboxed(cmd):
    """The same check, with nothing that judges the change taken from the change.

    The image already holds the tools, so `uv run`, which reads the project it runs in, is dropped.
    Python's -I keeps the candidate's folder off the import path of the factory's own scripts.
    """
    if cmd[:2] != ["uv", "run"]:
        return cmd
    cmd = cmd[2:]
    if cmd[0] == "ruff":
        return [*cmd, "--config", "/trusted/pyproject.toml"]
    if cmd[0] == "python" and cmd[1].startswith("factory/"):
        return ["python", "-I", f"/trusted/{cmd[1]}", *cmd[2:]]
    return cmd


def default_gates(acceptance, scan_config=None, repo=None, tree=None, export="."):
    gates = [
        {"name": "ruff", "cmd": ["uv", "run", "ruff", "check"]},
        {"name": "architecture lint", "cmd": ["uv", "run", "python", "factory/lint_arch.py"]},
        {"name": "tests", "cmd": ["uv", "run", "pytest", "-q"]},
        # Module 12: mypy --strict on app/, minus the exception list (factory/typecheck.py).
        {"name": "strict types", "cmd": ["uv", "run", "python", "factory/typecheck.py", "check"]},
    ]
    if acceptance:
        commands = acceptance_checks.commands(acceptance)
        for index, argv in enumerate(commands, start=1):
            gates.append({"name": f"acceptance {acceptance} {index}/{len(commands)}", "cmd": argv})
    if scan_config:
        here = Path(__file__).resolve().parent
        cmd = [
            sys.executable,
            "-I",
            str(here / "scan_gate.py"),
            "--tree",
            str(export),
            "--config-dir",
            str(scan_config),
        ]
        if tree:
            cmd += ["--repo", str(repo), "--head-tree", tree]
        base = os.environ.get("FACTORY_SCAN_BASE_REF")  # a pull request: since its merge base
        if base or tree:
            cmd += ["--base-ref", base or "HEAD"]
        shown = "python3 -I factory/scan_gate.py (trusted copy, on the host)"
        gates.append({"name": "secret and code scan", "cmd": cmd, "host": True, "shown": shown})
    return gates


def run_one(gate, timeout, sandbox=None, workdir="."):
    started = time.monotonic()
    cmd = shown = gate["cmd"]
    if sandbox and not gate.get("host"):
        shown = sandboxed(cmd)
        cmd = [sandbox, "nonet", "--workdir", str(workdir), "--timeout", str(timeout)]
        cmd += ["--trusted", str(TRUSTED_ROOT), "--", *shown]
    try:
        done = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout + (30 if sandbox else 0),
            check=False,
            cwd=None if sandbox or workdir == "." else workdir,
            errors="replace",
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
        "command": gate.get("shown") or shlex.join(shown),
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
    parser.add_argument("--repo", help="the repository that holds --tree")
    parser.add_argument("--tree", help="the git tree to export and check")
    args = parser.parse_args(argv)
    if bool(args.repo) != bool(args.tree):
        parser.error("--repo and --tree go together")
    if args.sandbox:
        args.sandbox = str(Path(args.sandbox).resolve())
    if args.tree:
        args.repo = str(Path(args.repo).resolve())
    if args.scan_config:
        args.scan_config = str(Path(args.scan_config).resolve())
    with tempfile.TemporaryDirectory(prefix="gates-") as tmp:
        export = "."
        if args.tree:
            export = Path(tmp) / "export"
            try:
                changed_paths.export_tree(args.repo, args.tree, export)
            except (RuntimeError, OSError):
                print("run_gates: cannot export the tree to check", file=sys.stderr)
                return 2
        return check(args, export)


def check(args, export):
    if os.environ.get("FACTORY_GATES_JSON"):
        gates = json.loads(os.environ["FACTORY_GATES_JSON"])
    else:
        try:
            gates = default_gates(
                args.acceptance, args.scan_config, args.repo, args.tree, export
            )
        except KeyError:
            print(f"run_gates: unknown acceptance check '{args.acceptance}'", file=sys.stderr)
            return 2

    results = [run_one(gate, args.timeout, args.sandbox, export) for gate in gates]
    passed = all(r["exit_code"] == 0 for r in results)

    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    record = {
        "round": args.round,
        "passed": passed,
        "tree": args.tree,
        "gates": [{k: v for k, v in r.items() if k != "output"} for r in results],
    }
    (out / f"gates-{args.round}.json").write_text(json.dumps(record, indent=2) + "\n")

    parts, verdicts = [], []
    for r in results:
        if r["exit_code"] == 0:
            verdict = f"PASS {r['name']}"
        else:
            verdict = f"FAIL {r['name']} (exit {r['exit_code']})"
        verdicts.append(verdict)
        parts.append(f"=== {verdict} ===\n$ {r['command']}\n{tail(r['output'])}\n")
    text = defuse("\n".join(parts))
    (out / f"gates-{args.round}.txt").write_text(text)
    print("\n".join(verdicts))
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
