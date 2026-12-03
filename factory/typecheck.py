#!/usr/bin/env python3
"""typecheck.py: the stricter check (mypy --strict on app/) and the ratchet that tightens it.

Why mypy: it is the reference type checker for Python, it is a Python package (so uv pins it in
uv.lock like every other tool here, and the agent image has it offline), and its `--strict` flag
is one switch with a documented meaning. FastAPI, Pydantic and Jinja2 ship their own type
information, so the strict check is about CourseFlow's code, not about missing stubs.

The exception list (factory/strict-exceptions.txt) names the files that do not pass yet. They are
skipped. Every other file under app/ must pass `mypy --strict`, including every NEW file: new code
starts strict. The ratchet workflow takes one name off the list per run, fixes that file, and opens
one small pull request. The list can only shrink:

  shrink-only  compares two versions of the list and fails if the new one adds a name.
  check        exempts only names that are on EVERY list it is given. The workflows give it the
               base's list and the candidate's, so a change that adds a name exempts nothing, even
               before a person reads it. The list is also a policy file (factory/).

What does not count as a fix, in a file that is checked strictly: a `type: ignore` comment, an
inline `# mypy:` setting, and `no_type_check` (which switches checking off for what it wraps).
All three are findings. So is any `*.pyi` stub under app/: a stub next to a module replaces what
mypy reads of it, so a stub could hide the module's real types from the files that call it.
mypy reads its settings from the factory's own
pyproject.toml (`--config-file`), never from a mypy.ini, setup.cfg or pyproject.toml in the folder
being checked, and runs with -I, so a file named mypy.py in that folder is not imported.

Usage:
  typecheck.py check [--root DIR] [--list FILE ...]   default lists: ROOT's and this script's own
  typecheck.py shrink-only --base FILE --head FILE
  typecheck.py next   [--list FILE] [--history FILE --limit N]
                                         the first name the ratchet may fix (JSON; null when
                                         none). The list is in dependency order: a file before
                                         the files that call it. With a history (one JSON list of
                                         jobs per earlier ratchet run) a name that failed N times
                                         is skipped, and reported as `stuck` for a person.
  typecheck.py remove --file PATH [--list FILE]
Exit: 0 ok, 1 findings (or the list grew), 2 usage error.
"""

import argparse
import json
import posixpath
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import protected_paths  # noqa: E402

HERE = Path(__file__).resolve().parent
TRUSTED_ROOT = HERE.parent
LIST_NAME = "factory/strict-exceptions.txt"
SCOPE = "app"
IGNORE = re.compile(r"#\s*type:\s*ignore|#\s*mypy:|\bno_type_check\b", re.IGNORECASE)
IGNORE_WHY = "an ignore comment, an inline mypy setting or no_type_check is not a fix"
STUB_WHY = "a stub file (.pyi) under app/ would replace what is checked: not allowed"
STUCK_AFTER = 3  # failed attempts at one file, among the last runs, before the ratchet skips it
MYPY_FLAGS = ["--strict", "--follow-imports=silent", "--no-incremental", "--cache-dir=/dev/null",
              "--no-error-summary", "--show-error-codes"]  # fmt: skip


def norm(name):
    clean = posixpath.normpath(name.strip().replace("\\", "/").lower())
    return clean[2:] if clean.startswith("./") else clean


def read_list(path):
    names = []
    for line in Path(path).read_text().splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            names.append(norm(line))
    return names


def shrink_only(base, head):
    before, after = set(read_list(base)), set(read_list(head))
    added, removed = sorted(after - before), sorted(before - after)
    return {"ok": not added, "added": added, "removed": removed}


def attempt(jobs):
    """One earlier ratchet run, from its jobs: {"file", "published"}, or None if no build started.
    The build job's name carries the file ("build app/x.py"); `publish` succeeding is a pull
    request."""
    build = None
    for job in jobs if isinstance(jobs, list) else []:
        name = str(job.get("name") or "") if isinstance(job, dict) else ""
        if name.startswith("build ") and job.get("conclusion") != "skipped":
            build = norm(name[len("build ") :])
    if build is None:
        return None
    published = any(
        isinstance(j, dict) and j.get("name") == "publish" and j.get("conclusion") == "success"
        for j in jobs
    )
    return {"file": build, "published": published}


def stuck(entries, history, limit=STUCK_AFTER):
    """Names on the list whose last attempts failed `limit` times with no pull request."""
    failures = {}
    for item in history or []:
        if item and not item.get("published"):
            name = norm(item["file"])
            failures[name] = failures.get(name, 0) + 1
    return [name for name in entries if limit and failures.get(name, 0) >= limit]


def next_file(entries, history=None, limit=STUCK_AFTER):
    skip = set(stuck(entries, history, limit))
    for name in entries:
        if name not in skip and not protected_paths.is_protected(name):
            return name
    return None


def remove(path, name):
    path = Path(path)
    target = norm(name)
    lines = path.read_text().splitlines(keepends=True)
    kept = [
        x for x in lines if norm(x.split("#", 1)[0]) != target or not x.split("#", 1)[0].strip()
    ]
    if len(kept) == len(lines):
        raise ValueError(f"{name} is not on the list")
    path.write_text("".join(kept))


def in_scope(root):
    root = Path(root)
    return sorted(p.relative_to(root).as_posix() for p in (root / SCOPE).rglob("*.py"))


def check(root, lists, config=None):
    root = Path(root).resolve()
    sets = [set(read_list(p)) for p in lists if Path(p).is_file()]
    exempt_names = set.intersection(*sets) if sets else set()
    files = in_scope(root)
    lower = {f.lower(): f for f in files}
    findings = [
        {"path": name, "line": 0, "why": "on the list but not in the repository: take it off"}
        for name in sorted(exempt_names)
        if name not in lower
    ]
    exempt = sorted(lower[n] for n in exempt_names if n in lower)
    strict = [f for f in files if f not in exempt]
    for stub in sorted(p.relative_to(root).as_posix() for p in (root / SCOPE).rglob("*.pyi")):
        findings.append({"path": stub, "line": 0, "why": STUB_WHY})
    for name in strict:
        for number, line in enumerate((root / name).read_text().splitlines(), start=1):
            if IGNORE.search(line):
                findings.append({"path": name, "line": number, "why": IGNORE_WHY})
    output, code = [], 0
    if strict:
        config = config or (TRUSTED_ROOT / "pyproject.toml")
        done = subprocess.run(
            [sys.executable, "-I", "-m", "mypy", *MYPY_FLAGS, "--config-file", str(config),
             *strict],
            cwd=root, capture_output=True, text=True, check=False,
        )  # fmt: skip
        code = done.returncode
        output = [x for x in (done.stdout + done.stderr).splitlines() if x.strip()]
    ok = code == 0 and not findings
    return {"ok": ok, "strict_files": strict, "exempt": exempt, "findings": findings,
            "mypy_exit": code, "mypy_output": output[-60:]}  # fmt: skip


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("--root", default=".")
    c.add_argument("--list", action="append", default=None)
    s = sub.add_parser("shrink-only")
    s.add_argument("--base", required=True)
    s.add_argument("--head", required=True)
    n = sub.add_parser("next")
    n.add_argument("--list", default=LIST_NAME)
    n.add_argument("--history", default="")
    n.add_argument("--limit", type=int, default=STUCK_AFTER)
    r = sub.add_parser("remove")
    r.add_argument("--file", required=True)
    r.add_argument("--list", default=LIST_NAME)
    args = parser.parse_args(argv)
    try:
        if args.cmd == "check":
            lists = args.list or [Path(args.root) / LIST_NAME, TRUSTED_ROOT / LIST_NAME]
            result = check(args.root, lists)
            for finding in result["findings"]:
                print(f"{finding['path']}:{finding['line']}: {finding['why']}")
            for line in result["mypy_output"]:
                print(line)
            word = "ok" if result["ok"] else "FAILED"
            print(f"strict types: {word} ({len(result['strict_files'])} strict, "
                  f"{len(result['exempt'])} on the exception list)")  # fmt: skip
            return 0 if result["ok"] else 1
        if args.cmd == "shrink-only":
            result = shrink_only(args.base, args.head)
            print(json.dumps(result))
            return 0 if result["ok"] else 1
        if args.cmd == "next":
            entries = read_list(args.list)
            history = []
            if args.history:
                for line in Path(args.history).read_text().splitlines():
                    found = attempt(json.loads(line)) if line.strip() else None
                    if found:
                        history.append(found)
            print(json.dumps({"file": next_file(entries, history, args.limit),
                              "remaining": len(entries),
                              "stuck": stuck(entries, history, args.limit)}))  # fmt: skip
            return 0
        remove(args.list, args.file)
        print(f"typecheck: {norm(args.file)} is off the list")
        return 0
    except (OSError, ValueError) as error:
        print(f"typecheck: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
