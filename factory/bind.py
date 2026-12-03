#!/usr/bin/env python3
"""bind.py: tie the holdout result to the exact change that will be published.

The build job makes a patch. The evaluate job applies it to a checkout of the base commit and runs
the scenarios against those files. The publish job, later, applies the same patch to a fresh
checkout and commits it. Three jobs, three checkouts. What makes them the same change?

  patch_sha256  the hash of the patch file that crossed the job boundary
  tree          the git tree id of the files with the patch applied (`git write-tree`)
  base          the commit the patch was applied to

The commit id cannot be the binding: the commit does not exist when the scenarios run, and its id
changes with every timestamp. The tree id is the commit's content. A commit made from the patch
has the tree that was evaluated or it is not the change that was judged.

Usage:
  bind.py apply [--repo DIR] --patch FILE --out binding.json [--expect-tree TREE]
      in the checkout of the base: apply the patch to the index, write the binding. With
      --expect-tree the result must be that tree: the one the build job's gates ran on
  bind.py decide --binding binding.json --holdout holdout.json [--expect CAT[,CAT]]
                 [--github-output FILE]
      pass only if the scenarios passed, with the candidate in its own container (the result must
      say so), on the tree named in the binding. Every expected category must have run in full:
      present, at least one pass, nothing "not applicable". With no expectation, a category that
      ran nothing but "not applicable" gives `incomplete`. exit 0 pass, 1 fail or incomplete
  bind.py verify-published [--repo DIR] --binding binding.json --patch FILE
      in the publish job, after the commit: same patch, same tree. exit 0 ok, 1 not
Exit 2: usage error or a patch that does not apply. Standard library only.
"""

import argparse
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path


class BindError(Exception):
    pass


def git(repo, *args):
    proc = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True)
    if proc.returncode != 0:
        raise BindError(f"git {' '.join(args)} failed: {proc.stderr.strip()[:300]}")
    return proc.stdout.strip()


def sha256_file(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def apply_patch(repo, patch, expect_tree=None):
    """Apply the patch to the index of `repo` (a clean checkout) and describe the result."""
    base = git(repo, "rev-parse", "HEAD")
    git(repo, "apply", "--index", str(Path(patch).resolve()))
    tree = git(repo, "write-tree")
    if expect_tree is not None and tree != expect_tree:
        raise BindError("the patch does not give the tree that the gates ran on")
    return {"base": base, "patch_sha256": sha256_file(patch), "tree": tree}


CATEGORY = re.compile(r"[a-z0-9_-]{1,40}")


def decide(binding, holdout, expect=None):
    """Return ("pass" | "fail" | "incomplete", why). Pass needs scenarios that passed on THIS tree.

    `expect` names the categories a person said must run. Each must be present, with a pass and no
    scenario that was skipped. Without it, a category in which nothing passed and something was
    skipped is `incomplete`: the gate cannot say the behaviour was checked."""
    if not holdout or not isinstance(holdout, dict) or "verdict" not in holdout:
        return "fail", "there is no result from the scenarios"
    if holdout.get("isolation") != "container":
        return "fail", "the candidate did not run in its own container"
    candidate = holdout.get("candidate") or {}
    if candidate.get("tree") != binding.get("tree"):
        return "fail", "the scenarios ran against a different tree than the one that was bound"
    if candidate.get("tree_unchanged_during_run") is not True:
        return "fail", "the candidate changed its own files while the scenarios ran"
    if holdout["verdict"] != "pass":
        return "fail", "the scenarios did not all pass"
    categories = holdout.get("categories")
    categories = categories if isinstance(categories, dict) else {}
    for name in expect or []:
        counts = categories.get(name)
        counts = counts if isinstance(counts, dict) else {}
        if not counts.get("passed"):
            return "fail", f"the expected category {name} has no scenario that passed"
        if counts.get("not_applicable"):
            return "fail", f"the expected category {name} has scenarios that did not run"
    if not expect:
        idle = sorted(
            name
            for name, counts in categories.items()
            if isinstance(counts, dict)
            and not counts.get("passed")
            and counts.get("not_applicable")
        )
        if idle:
            return "incomplete", f"the category {', '.join(idle)} ran nothing"
    return "pass", ""


def verify_published(repo, binding, patch):
    """After the commit: the patch is the one that was evaluated and so is the tree."""
    actual = sha256_file(patch)
    if actual != binding.get("patch_sha256"):
        raise BindError(
            f"the patch is not the one that was evaluated ({actual} != "
            f"{binding.get('patch_sha256')})"
        )
    tree = git(repo, "rev-parse", "HEAD^{tree}")
    if tree != binding.get("tree"):
        raise BindError(
            f"the commit's tree {tree} is not the tree that was evaluated {binding.get('tree')}"
        )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("apply")
    a.add_argument("--repo", default=".")
    a.add_argument("--patch", required=True)
    a.add_argument("--out", required=True)
    a.add_argument("--expect-tree")
    d = sub.add_parser("decide")
    d.add_argument("--binding", required=True)
    d.add_argument("--holdout", required=True)
    d.add_argument("--expect", default="")
    d.add_argument("--github-output")
    v = sub.add_parser("verify-published")
    v.add_argument("--repo", default=".")
    v.add_argument("--binding", required=True)
    v.add_argument("--patch", required=True)
    args = parser.parse_args(argv)
    try:
        if args.cmd == "apply":
            binding = apply_patch(args.repo, args.patch, args.expect_tree)
            Path(args.out).write_text(json.dumps(binding, indent=2) + "\n")
            print(json.dumps(binding))
            return 0
        binding = json.loads(Path(args.binding).read_text())
        if args.cmd == "decide":
            try:
                holdout = json.loads(Path(args.holdout).read_text())
            except (OSError, ValueError):
                holdout = None
            expect = [part for part in args.expect.split(",")] if args.expect else []
            if not all(CATEGORY.fullmatch(part) for part in expect):
                print("bind: --expect takes category names like a-z, 0-9, _ and -", file=sys.stderr)
                return 2
            verdict, why = decide(binding, holdout, expect)
            if args.github_output:
                with open(args.github_output, "a") as handle:
                    handle.write(f"verdict={verdict}\nwhy={why}\n")
            print(f"verdict={verdict} {why}".strip())
            return 0 if verdict == "pass" else 1
        verify_published(args.repo, binding, args.patch)
        print("published change is the evaluated change")
        return 0
    except BindError as err:
        print(f"bind: {err}", file=sys.stderr)
        return 1 if args.cmd == "verify-published" else 2
    except (OSError, ValueError) as err:
        print(f"bind: {err}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
