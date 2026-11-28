#!/usr/bin/env python3
"""changed_paths.py: is every file the agent changed one an unattended run may change?

The allowlist (the policy for a run nobody is watching):
  app/, docs/   any change
  tests/        new files only. Existing tests are the contract; an agent that edits a test to make
                it pass has not fixed anything. tests/known_bugs/ is frozen completely.
  migrations/   new numbered files only (0002_name.sql). Applied migrations are history.
  anything else (.github/, .claude/, factory/, AGENTS.md, dependencies, scripts, the lock file) is
  a person's change. A ticket that needs one is a ticket for a person.

Why a second check when the Module 5 hook already guards migrations: the hook watches the agent's
tool calls and has known gaps (see its docstring). This reads the result, the files that really
changed, and it does not care how they got changed.

Usage:  uv run python factory/changed_paths.py [--repo DIR]
Output: {"ok": bool, "changed": [...], "violations": [{"path", "status", "reason"}]}
Exit:   0 ok, 1 violations, 2 usage error (not a git repository, git failed).
Standard library only.
"""

import argparse
import json
import posixpath
import re
import subprocess
import sys

ANY_CHANGE = ("app/", "docs/")
ADD_ONLY = ("tests/", "migrations/")
FROZEN = ("tests/known_bugs/",)
MIGRATION_NAME = re.compile(r"^migrations/(\d{4})_[a-z0-9_]+\.sql$")

POLICY_HINT = (
    "Changes outside the allowlist are made by a person, so this run stops here. "
    "Allowed: app/ and docs/ (any change), new files in tests/, new numbered files in migrations/."
)


def normalise(path):
    """Return a clean relative posix path, or None if it escapes the repository."""
    if path.startswith("/") or "\\" in path:
        return None
    clean = posixpath.normpath(path)
    if clean == ".." or clean.startswith("../") or clean.startswith("/"):
        return None
    return clean


def classify(status, path, existing):
    """Return None if (status, path) is allowed, else the reason it is not."""
    if status not in {"A", "M", "D", "R", "C", "T"}:
        return f"git reports status '{status}' for this path, which is not a plain change."
    clean = normalise(path)
    if clean is None:
        return "The path leaves the repository."
    if clean != path:
        return f"The path is not written in its plain form ('{clean}')."
    if path.startswith(FROZEN):
        return "tests/known_bugs/ is frozen: those tests describe a bug that is still open."
    if path.startswith(ANY_CHANGE):
        return None
    if path.startswith("tests/"):
        if status in {"A", "C", "R"} and path not in existing:
            return None
        return "Existing tests are the contract. Add a new test file instead of changing one."
    if path.startswith("migrations/"):
        match = MIGRATION_NAME.match(path)
        if status not in {"A", "R", "C"} or path in existing:
            return "Applied migrations are history. Add a new numbered migration instead."
        if not match:
            return "A new migration is named NNNN_lower_case_name.sql (four digits)."
        number = match.group(1)
        if any(e.startswith(f"migrations/{number}_") for e in existing):
            return f"Migration number {number} is already used."
        return None
    top = path.split("/", 1)[0] + ("/" if "/" in path else "")
    return f"{top} is not in the allowlist. {POLICY_HINT}"


def evaluate(entries, existing):
    """entries: (status, path) or (status, new_path, original_path). Returns the verdict dict."""
    changed, violations = [], []
    for entry in entries:
        status, path = entry[0], entry[1]
        paths = [path] + ([entry[2]] if len(entry) > 2 else [])
        for index, one in enumerate(paths):
            if index == 1:
                # The original end of a rename is a deletion of an existing file.
                reason = classify("D", one, existing)
            else:
                reason = classify(status, one, existing)
            if reason:
                violations.append({"path": one, "status": status, "reason": reason})
        changed.append(path)
    return {"ok": not violations, "changed": sorted(set(changed)), "violations": violations}


def parse_porcelain_z(raw):
    """Parse `git status --porcelain=v1 -z` output into entries."""
    fields = raw.decode("utf-8", "surrogateescape").split("\0")
    entries = []
    index = 0
    while index < len(fields):
        field = fields[index]
        index += 1
        if len(field) < 4:
            continue
        x, y, path = field[0], field[1], field[3:]
        if x == "?" and y == "?":
            entries.append(("A", path))
        elif x in "RC":
            original = fields[index] if index < len(fields) else ""
            index += 1
            entries.append((x, path, original))
        else:
            status = next((c for c in (x, y) if c not in " "), "M")
            entries.append((status, path))
    return entries


def run_git(repo, *args):
    done = subprocess.run(["git", *args], cwd=repo, capture_output=True, check=False)
    if done.returncode != 0:
        raise RuntimeError(done.stderr.decode(errors="replace").strip() or "git failed")
    return done.stdout


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", default=".")
    args = parser.parse_args(argv)
    try:
        # What exists is what HEAD has, not what the index has: a new file that is already
        # staged (the publish job applies the patch with --index) is still a new file.
        listing = run_git(args.repo, "ls-tree", "-r", "-z", "--name-only", "HEAD")
        existing = set(listing.decode().split("\0")) - {""}
        raw = run_git(args.repo, "status", "--porcelain=v1", "-z", "--untracked-files=all")
    except (RuntimeError, OSError) as error:
        print(f"changed_paths: {error}", file=sys.stderr)
        return 2
    result = evaluate(parse_porcelain_z(raw), existing)
    print(json.dumps(result))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
