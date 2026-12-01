#!/usr/bin/env python3
"""risk.py: the tier of a change, from the paths it touches.

low     documentation (docs/, README and other markdown at the top, specs/)
medium  application logic: app/, tests/, and code files that sit in docs/
high    migrations/ (a schema change is hard to undo), and the files that make the factory work or
        decide who may change it: workflows, factory scripts, the harness (.claude/, AGENTS.md,
        CLAUDE.md, REVIEW.md), ownership, dependencies, build files. AND any path this table
        does not know: an unknown path is not trusted.

The tier of a change is the highest tier of any file in it, counting both ends of a rename. A risk
label (`risk:low|medium|high`) put on the pull request by a person can raise the tier and never
lower it; an unknown `risk:` value counts as high.

`behavior_changed` is true when the change touches app/ or migrations/: the files the hidden
scenarios exercise. The policy asks for scenario evidence only then.

Usage:  risk.py classify --diff FILE     prints JSON
Standard library only.
"""

import argparse
import json
import posixpath
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import diffparse  # noqa: E402
import protected_paths  # noqa: E402

ORDER = {"low": 0, "medium": 1, "high": 2}
HIGH_PREFIXES = (".github/", ".claude/", "factory/", "sandbox/", "scripts/", "migrations/")
HIGH_FILES = {
    "AGENTS.md",
    "CLAUDE.md",
    "REVIEW.md",
    "CODEOWNERS",
    "pyproject.toml",
    "uv.lock",
    "Dockerfile",
    "compose.yaml",
    ".dockerignore",
    ".gitignore",
}
MEDIUM_PREFIXES = ("app/", "tests/")
BEHAVIOR_PREFIXES = ("app/", "migrations/")
DOC_EXTENSIONS = {".md", ".txt", ".rst", ".png", ".jpg", ".jpeg", ".gif", ".svg"}


def classify_path(path):
    if not isinstance(path, str) or not path or path.startswith("/") or "\\" in path:
        return "high"
    clean = posixpath.normpath(path)
    if clean != path or clean.startswith("..") or clean == ".":
        return "high"
    # Module 9: the same list the blast-radius check refuses (policy files at any depth, any case).
    if protected_paths.is_protected(clean):
        return "high"
    if clean in HIGH_FILES or clean.startswith(HIGH_PREFIXES):
        return "high"
    if clean.startswith(MEDIUM_PREFIXES):
        return "medium"
    if clean.startswith(("docs/", "specs/")):
        return "low" if posixpath.splitext(clean)[1].lower() in DOC_EXTENSIONS else "medium"
    if "/" not in clean and clean.endswith(".md"):
        return "low"
    return "high"


def behavior_changed(paths):
    return any(p.startswith(BEHAVIOR_PREFIXES) for p in paths)


def classify_files(files):
    paths = diffparse.all_paths(files)
    by_file = {p: classify_path(p) for p in paths}
    tier = max(by_file.values(), key=ORDER.get) if by_file else "high"
    return {
        "tier": tier,
        "by_file": by_file,
        "behavior_changed": behavior_changed(paths),
        "paths": paths,
    }


def effective_tier(tier, labels):
    result = tier if tier in ORDER else "high"
    for label in labels or []:
        if not isinstance(label, str) or not label.lower().startswith("risk:"):
            continue
        value = label[5:].lower()
        labelled = value if value in ORDER else "high"
        if ORDER[labelled] > ORDER[result]:
            result = labelled
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("classify")
    c.add_argument("--diff", required=True)
    args = parser.parse_args(argv)
    try:
        text = Path(args.diff).read_text(errors="replace")
    except OSError as error:
        print(f"risk: {error}", file=sys.stderr)
        return 2
    print(json.dumps(classify_files(diffparse.parse(text))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
