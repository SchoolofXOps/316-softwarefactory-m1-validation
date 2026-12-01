#!/usr/bin/env python3
"""policy_check.py: run the policy checks on a pull request's files, with trusted code.

It runs the permissions check, the pins, the Dockerfile images and the lock-file check. This file
and the scripts and allowlist next to it come from a trusted checkout. The pull request's checkout
is read as data, and nothing in it is executed or imported.

Two workflows call it. scan.yml runs on the pull request event, so the pull request's own version
of scan.yml decides what happens: useful feedback, but not a control. reviewer.yml is dispatched,
so it runs from the default branch, and its result becomes part of the `factory/checks` status on
the exact commit it read.

Any change to the lock file needs a person, who sees it in the report. A lock file that breaks a
rule fails this check.

Usage:  trusted/.venv/bin/python -I trusted/factory/policy_check.py --candidate DIR --base COMMIT
Exit:   0 every check passed, 1 at least one did not (or could not run).
Needs PyYAML, from the trusted checkout's own environment.
"""

import argparse
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import changed_paths  # noqa: E402
from safe_text import defuse  # noqa: E402

READ = (".github", "factory", "sandbox", "uv.lock")


def linked(candidate):
    """Is any file these checks read a link, so that they would read some other file?"""
    raw = changed_paths.run_git(candidate, "ls-tree", "-r", "-z", "HEAD", "--", *READ)
    return any(entry.startswith(b"120000 ") for entry in raw.split(b"\0"))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--candidate", required=True)
    parser.add_argument("--base", required=True)
    args = parser.parse_args(argv)
    candidate = Path(args.candidate).resolve()
    try:
        if linked(candidate):
            print("policy_check: a link in place of a file these checks read: FAILED")
            return 1
        base_lock = changed_paths.run_git(candidate, "show", f"{args.base}:uv.lock")
    except (RuntimeError, OSError):
        print("policy_check: cannot read the two commits: FAILED")
        return 1
    workflows = str(candidate / ".github" / "workflows")
    allowlist = str(HERE / "permissions-allowlist.json")
    failed = []
    with tempfile.TemporaryDirectory() as tmp:
        old = Path(tmp) / "base.lock"
        old.write_bytes(base_lock)
        supply = "supply_chain_check.py"
        for cmd in (
            ["permissions_check.py", "--workflows", workflows, "--allowlist", allowlist],
            [supply, "pins", "--workflows", workflows],
            [supply, "images", "--root", str(candidate)],
            [supply, "lock", "--base", str(old), "--head", str(candidate / "uv.lock")],
        ):
            name = " ".join(cmd[:2] if cmd[0] == supply else cmd[:1])
            full = [sys.executable, "-I", str(HERE / cmd[0]), *cmd[1:]]
            done = subprocess.run(full, capture_output=True, text=True, cwd=tmp)
            print(f"--- {name}: exit {done.returncode}")
            print(defuse(done.stdout + done.stderr))
            if done.returncode != 0:
                failed.append(name)
    print(f"policy_check: {'FAILED: ' + ', '.join(failed) if failed else 'ok'}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
