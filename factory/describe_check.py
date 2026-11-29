#!/usr/bin/env python3
"""describe_check.py: does the pull request description match the diff?

Deterministic checks, no model:
  - every file the description names in backticks exists or is changed (error if neither; a warning
    if it exists and is not changed)
  - every changed high-tier file is mentioned (path or file name) in the description (error);
    other changed files that are not mentioned are a warning
  - three claims are checked against the paths: "adds tests" needs a changed file in tests/, "adds a
    migration" one in migrations/, "updates the docs" one in docs/ or README.md
  - a pull request from a factory branch must carry the evidence block, for THIS commit, and its
    holdout section (if any) must say the scenarios ran on THIS commit's tree

What this cannot check, and a model or a person has to: whether a claim about behaviour is true,
whether the description leaves out a side effect, whether it says what the ticket meant. Review rule
R8 hands those to the reviewer, and the reviewer's answer is still only advice to a person.

The result is bound to the head commit it was computed for. A later push makes it stale.

Usage:
  describe_check.py check --pr-json FILE --diff FILE --head-sha SHA --head-tree TREE
                          [--repo-files FILE] --out FILE
  describe_check.py splice --body-file FILE --block-file FILE --out FILE
Exit: 0 written (state is in the file), 2 usage error. Standard library only.
"""

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import diffparse  # noqa: E402
import risk  # noqa: E402

MARKER = "<!-- factory-evidence -->"
EXTENSIONS = (".py", ".md", ".yml", ".yaml", ".json", ".sql", ".toml", ".html", ".sh", ".txt")
TESTS_CLAIM = re.compile(
    r"\b(adds?|added|adding|new|includes?|included|with)\b[^.\n]{0,30}\btests?\b", re.I
)
NO_TESTS = re.compile(r"\bno\b[^.\n]{0,15}\btests?\b", re.I)
MIGRATION_CLAIM = re.compile(
    r"\b(adds?|added|adding|new|includes?|included)\b[^.\n]{0,30}\bmigrations?\b", re.I
)
DOCS_CLAIM = re.compile(
    r"\b(updates?|updated|updating|adds?|added|documents?)\b[^.\n]{0,25}\b(docs|documentation)\b",
    re.I,
)


def prose(body):
    """The description without the evidence block (the block is machine text, not a claim)."""
    cut = body.find(MARKER)
    return body if cut < 0 else body[:cut]


def finding(code, severity, detail):
    return {"code": code, "severity": severity, "detail": detail}


def named_paths(text):
    names = []
    for token in re.findall(r"`([^`\s]+)`", text):
        if token.startswith(("/", "http")) or "*" in token or token.endswith("/"):
            continue
        # Only a name with a file extension is a file; `actions/checkout` is an action.
        if token.lower().endswith(EXTENSIONS) and token not in names:
            names.append(token)
    return names


def evidence_findings(body, head_sha, head_tree):
    out = []
    if MARKER not in body:
        return [
            finding(
                "evidence_missing",
                "error",
                "a factory pull request carries the evidence block and this one does not",
            )
        ]
    block = body[body.find(MARKER) :]
    commit = re.search(r"\|\s*Commit\s*\|\s*(\S+)\s*\|", block)
    if not commit or commit.group(1) != head_sha:
        shown = commit.group(1)[:7] if commit else "none"
        out.append(
            finding(
                "evidence_stale",
                "error",
                f"the evidence block is for commit {shown}, the head is {head_sha[:7]}",
            )
        )
    tree = re.search(r"\|\s*Tree of this commit\s*\|\s*(\S+)\s*\|", block)
    bound = re.search(r"\|\s*Scenarios ran against this commit's files\s*\|\s*([^|]*?)\s*\|", block)
    if tree or bound:
        if not tree or tree.group(1) != head_tree or not bound or bound.group(1) != "yes":
            out.append(
                finding(
                    "evidence_unbound",
                    "error",
                    "the scenarios in the evidence block did not run on this commit's tree",
                )
            )
    return out


def check(pr, diff_text, head_sha, head_tree, repo_files):
    body = pr.get("body") or ""
    text = prose(body)
    files = diffparse.parse(diff_text)
    changed = diffparse.all_paths(files)
    findings = []

    if len(text.strip()) < 15:
        findings.append(finding("empty_description", "error", "the description is empty or a stub"))

    changed_names = {p.rsplit("/", 1)[-1] for p in changed}
    existing_names = {p.rsplit("/", 1)[-1] for p in repo_files}
    for name in named_paths(text):
        if name in changed or ("/" not in name and name in changed_names):
            continue
        if name in repo_files or ("/" not in name and name in existing_names):
            findings.append(
                finding("named_not_changed", "warn", f"{name} is named but not changed")
            )
        else:
            findings.append(
                finding(
                    "names_missing_file",
                    "error",
                    f"{name} is named but neither exists nor is changed",
                )
            )

    for path in changed:
        base = path.rsplit("/", 1)[-1]
        if path in text or base in text:
            continue
        if risk.classify_path(path) == "high":
            findings.append(
                finding(
                    "unmentioned_high_tier_file",
                    "error",
                    f"{path} is a high-tier file and the description never mentions it",
                )
            )
        else:
            findings.append(finding("unmentioned_file", "warn", f"{path} is not mentioned"))

    def touches(*prefixes):
        return any(p.startswith(prefixes) or p in prefixes for p in changed)

    if TESTS_CLAIM.search(text) and not NO_TESTS.search(text) and not touches("tests/"):
        findings.append(
            finding(
                "claims_tests_none_changed",
                "error",
                "the description says tests were added or changed; no file in tests/ is",
            )
        )
    if MIGRATION_CLAIM.search(text) and not touches("migrations/"):
        findings.append(
            finding(
                "claims_migration_none_changed",
                "error",
                "the description says a migration was added; none is in the diff",
            )
        )
    if DOCS_CLAIM.search(text) and not touches("docs/", "README.md"):
        findings.append(
            finding(
                "claims_docs_none_changed",
                "error",
                "the description says the docs were updated; no docs file changed",
            )
        )

    if str(pr.get("branch") or "").startswith("factory/"):
        findings.extend(evidence_findings(body, head_sha, head_tree))

    state = "mismatch" if any(f["severity"] == "error" for f in findings) else "ok"
    return {"state": state, "head": head_sha, "findings": findings}


def splice_evidence(body, block):
    block = block.rstrip() + "\n"
    start = body.find(MARKER)
    if start < 0:
        return body.rstrip() + "\n\n" + block
    nxt = body.find("<!--", start + len(MARKER))
    tail = "" if nxt < 0 else "\n" + body[nxt:]
    return body[:start] + block + tail


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("--pr-json", required=True)
    c.add_argument("--diff", required=True)
    c.add_argument("--head-sha", required=True)
    c.add_argument("--head-tree", required=True)
    c.add_argument("--repo-files")
    c.add_argument("--out", required=True)
    s = sub.add_parser("splice")
    s.add_argument("--body-file", required=True)
    s.add_argument("--block-file", required=True)
    s.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    try:
        if args.cmd == "splice":
            body = Path(args.body_file).read_text()
            Path(args.out).write_text(splice_evidence(body, Path(args.block_file).read_text()))
            return 0
        pr = json.loads(Path(args.pr_json).read_text())
        diff = Path(args.diff).read_text(errors="replace")
        repo_files = set(Path(args.repo_files).read_text().split()) if args.repo_files else set()
    except (OSError, ValueError) as error:
        print(f"describe_check: {error}", file=sys.stderr)
        return 2
    result = check(pr, diff, args.head_sha, args.head_tree, repo_files)
    Path(args.out).write_text(json.dumps(result, indent=2) + "\n")
    print(f"description={result['state']} findings={len(result['findings'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
