#!/usr/bin/env python3
"""policy_facts.py: gather the live facts about a pull request into the shape merge_policy.py reads.

Sources, and why each is trusted as far as it is:
  pull request    state, draft, head commit, labels: from the API, now
  statuses        `factory/checks`, `factory/scenarios`, `factory/review`: commit statuses on
THIS head.
                  A status belongs to the commit it was posted on, so an older head's status is
simply
                  not there. Only statuses created by the Actions bot are read; a status posted by a
                  person's token is ignored. (A workflow in the same repository posts as
the same bot:
                  this is a convention among writers, not a defence against one.)
  static          computed by the prepare job for the head it ran on: tier, behaviour, the changed
                  paths and the description check, each carrying its head
  reviews         approvals, for the code-owner check; only an approval whose commit is this head
counts
  CODEOWNERS      read from the default branch, not from the pull request

Usage:
  policy_facts.py collect --repo R --pr N --static FILE [--codeowners FILE] --out FILE
Environment: GH_TOKEN. Exit 0 written, 1 gh failed (nothing written: the policy then has no
facts and
the workflow stops), 2 usage error. Standard library only.
"""

import argparse
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import codeowners  # noqa: E402
import protected_paths  # noqa: E402
import risk  # noqa: E402

BOT = "github-actions[bot]"
TREE_KEY = "tree="


def latest_by_context(statuses):
    """The API lists newest first, so the first one seen per context is the current one."""
    latest = {}
    for status in statuses:
        latest.setdefault(status.get("context"), status)
    return latest


def _tree_of(description):
    for word in str(description or "").split():
        if word.startswith(TREE_KEY):
            return word[len(TREE_KEY) :]
    return None


def assemble(pr, statuses, reviews, static, owner_rules, head_tree):
    head = pr.get("headRefOid")
    trusted = [s for s in statuses if (s.get("creator") or {}).get("login") == BOT]
    latest = latest_by_context(trusted)

    def bound(context):
        status = latest.get(context)
        if not status:
            return None
        item = {
            "state": status.get("state"),
            "head": head,
            "tree": _tree_of(status.get("description")),
        }
        # Module 14: the reviewer writes "incomplete tree=..." when a category ran nothing.
        if str(status.get("description") or "").split(" ")[0] == "incomplete":
            item["incomplete"] = True
        return item

    review = latest.get("factory/review")
    labels = [x.get("name") for x in pr.get("labels") or [] if isinstance(x, dict)]
    paths = static.get("paths") or []
    return {
        "state": str(pr.get("state", "")).lower(),
        "draft": bool(pr.get("isDraft")),
        "head_sha": head,
        "head_tree": head_tree,
        "tier": risk.effective_tier(static.get("tier"), labels),
        "behavior_changed": static.get("behavior_changed"),
        "labels": labels,
        "checks": bound("factory/checks"),
        "scenarios": bound("factory/scenarios"),
        "review": (
            {"verdict": str(review.get("description", "")).split(" ")[0], "head": head}
            if review
            else None
        ),
        "description": static.get("description"),
        "code_owner_approved": codeowners.approved_by_owners(paths, owner_rules, reviews, head),
        # Module 12: None (unknown) when the paths are missing; merge_policy reads that as true.
        "instructions_changed": (
            any(protected_paths.is_instructions(p) for p in paths) if paths else None
        ),
    }


def gh_lines(*args):
    done = subprocess.run(["gh", *args], capture_output=True, text=True)
    if done.returncode != 0:
        raise RuntimeError(done.stderr.strip() or "gh failed")
    return [json.loads(line) for line in done.stdout.splitlines() if line.strip()]


def collect(repo, number, static, owner_text):
    pr = gh_lines(
        "pr", "view", str(number), "--repo", repo, "--json", "state,isDraft,headRefOid,labels"
    )[0]
    head = pr["headRefOid"]
    statuses = gh_lines("api", f"repos/{repo}/commits/{head}/statuses", "--paginate", "--jq", ".[]")
    reviews = gh_lines(
        "api",
        f"repos/{repo}/pulls/{number}/reviews",
        "--paginate",
        "--jq",
        ".[] | {user: .user.login, state: .state, commit: .commit_id}",
    )
    tree = subprocess.run(
        ["gh", "api", f"repos/{repo}/git/commits/{head}", "--jq", ".tree.sha"],
        capture_output=True,
        text=True,
    )
    if tree.returncode != 0:
        raise RuntimeError(tree.stderr.strip() or "gh failed")
    return assemble(
        pr, statuses, reviews, static, codeowners.parse(owner_text), tree.stdout.strip()
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("collect")
    c.add_argument("--repo", required=True)
    c.add_argument("--pr", required=True)
    c.add_argument("--static", required=True)
    c.add_argument("--codeowners")
    c.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    try:
        static = json.loads(Path(args.static).read_text())
        owners = (
            Path(args.codeowners).read_text()
            if args.codeowners and Path(args.codeowners).exists()
            else ""
        )
        facts = collect(args.repo, args.pr, static, owners)
    except (OSError, ValueError) as error:
        print(f"policy_facts: {error}", file=sys.stderr)
        return 2
    except (RuntimeError, KeyError, IndexError) as error:
        print(f"policy_facts: could not read the live facts: {error}", file=sys.stderr)
        return 1
    Path(args.out).write_text(json.dumps(facts, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
