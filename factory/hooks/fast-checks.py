#!/usr/bin/env python3
"""Stop hook: do not let the agent say "done" while the fast checks fail.

Claude Code runs this when the agent finishes a turn. If the checks fail, this script prints a
JSON decision {"decision": "block", "reason": "..."} and the agent keeps working, with the
failure output as its next instruction. If they pass (or nothing changed) it prints nothing and
the agent stops.

Why a Stop hook and not a line in AGENTS.md: "run the tests before you finish" is a request the
agent can forget or summarise away. This runs the tests whether or not the agent remembered, and
what it reports is the real output, not the agent's description of it.

The loop guard (a block that can never clear would trap the agent for ever)
  1. Claude Code sends "stop_hook_active": true when it is already continuing because of a stop
     hook. It also overrides a stop hook that has blocked eight times in a row. Both are
     documented, and neither is enough on its own: the first needs a policy and the second is
     a lot of wasted turns.
  2. Our policy: count the blocks per session (a small file in the temp folder, keyed by
     session_id) and stop blocking after FAST_CHECKS_MAX_BLOCKS (default 3). If there is no
     session_id to key on, fall back to the documented field: block once, and never when
     stop_hook_active is already true. A passing run clears the count.

Settings (environment, all optional)
  FAST_CHECKS_MAX_BLOCKS  blocks allowed per session            default 3
  FAST_CHECKS_TIMEOUT     seconds per check                     default 180
  FAST_CHECKS_JSON        replace the checks: [{"name": ..., "cmd": [...]}]   (used by the tests)
  FAST_CHECKS_STATE_DIR   where the counters live               default the temp folder

Standard library only. Run it from anywhere: it changes into the project root itself.
"""

import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

DEFAULT_CHECKS = [
    {"name": "ruff", "cmd": ["uv", "run", "ruff", "check"]},
    {"name": "architecture lint", "cmd": ["uv", "run", "python", "factory/lint_arch.py"]},
    {"name": "tests", "cmd": ["uv", "run", "pytest", "-q"]},
]
TAIL_LINES = 40


def read_input():
    try:
        payload = json.load(sys.stdin)
        return payload if isinstance(payload, dict) else {}
    except ValueError:
        # A Stop hook that cannot read its input must let the agent stop. Blocking here would
        # trap the agent with no way to clear the condition.
        return {}


def has_changes():
    """True when the working tree differs from HEAD, or when this is not a git repository."""
    try:
        out = subprocess.run(
            ["git", "status", "--porcelain"], capture_output=True, text=True, check=True
        )
    except (OSError, subprocess.CalledProcessError):
        return True
    return bool(out.stdout.strip())


def run_check(check, timeout):
    """Return None when the check passes, else the text to show the agent."""
    try:
        done = subprocess.run(check["cmd"], capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        return f"command not found: {check['cmd'][0]}"
    except subprocess.TimeoutExpired:
        return f"timed out after {timeout} seconds"
    if done.returncode == 0:
        return None
    lines = (done.stdout + done.stderr).strip().splitlines()
    return "\n".join(lines[-TAIL_LINES:]) or f"exited with status {done.returncode}"


def counter_path(session_id):
    folder = Path(os.environ.get("FAST_CHECKS_STATE_DIR") or tempfile.gettempdir())
    return folder / f"fast-checks-{re.sub(r'[^A-Za-z0-9_-]', '_', session_id)}.count"


def read_count(path):
    try:
        return int(path.read_text())
    except (OSError, ValueError):
        return 0


def main():
    payload = read_input()
    os.chdir(os.environ.get("CLAUDE_PROJECT_DIR") or payload.get("cwd") or os.getcwd())

    if not has_changes():
        return  # the agent changed nothing, so there is nothing new to check

    checks = json.loads(os.environ.get("FAST_CHECKS_JSON") or "null") or DEFAULT_CHECKS
    timeout = int(os.environ.get("FAST_CHECKS_TIMEOUT", "180"))
    cap = int(os.environ.get("FAST_CHECKS_MAX_BLOCKS", "3"))
    session_id = payload.get("session_id")
    counter = counter_path(session_id) if session_id else None

    failures = []
    for check in checks:
        problem = run_check(check, timeout)
        if problem:
            failures.append(f"--- {check['name']} failed ---\n{problem}")

    if not failures:
        if counter:
            counter.unlink(missing_ok=True)
        return

    if counter:
        blocked = read_count(counter)
        if blocked >= cap:
            print(
                f"fast-checks: still failing after {blocked} blocks, giving up and letting the "
                "agent stop. A person has to look at this.",
                file=sys.stderr,
            )
            return
        counter.write_text(str(blocked + 1))
    elif payload.get("stop_hook_active"):
        return  # no session to count in; the documented field says we already blocked once

    reason = (
        "The fast checks failed, so the work is not finished. Fix what they report, then run "
        "them again before you stop.\n\n" + "\n\n".join(failures)
    )
    print(json.dumps({"decision": "block", "reason": reason}))


if __name__ == "__main__":
    main()
