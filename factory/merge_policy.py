#!/usr/bin/env python3
"""merge_policy.py: the merge policy as code. Facts in, exactly one outcome out.

  blocked                     something is missing, stale or failing. Nothing merges.
  needs_human                 Module 14: every piece of evidence is good except that the hidden
                              scenarios were `incomplete`: a category ran nothing (all "not
                              applicable"). A person decides; it never merges by itself.
  needs_code_owner            every piece of evidence is good and the change is high tier: a code
                              owner of those files has to approve this commit.
  ready_for_human_merge       every piece of evidence is good: a person may merge.
  merge_without_human_review  Module 13 (it was switched off in Module 8). Needs ALL of: the switch
                              in the setting on, with the class listed; a task class that trusted
                              code recognised from the change itself (fact `task_class`; a
                              `class:` label is not enough); that class at `merge` for this tier
                              in factory/autonomy.yaml, after provenance and demotions (fact
                              `autonomy`, factory/autonomy.py); no instruction file, factory policy
                              or protected path in the change, and not high tier
                              (autonomy.never_merge, whatever the file says); and every piece of
                              evidence good.

Fail closed. Evidence that is absent, unreadable, failed, bound to an older commit or to another
tree is the same as evidence that says no. Every reason is listed, not only the first.

The evidence, and what it is bound to:
  checks       the standing gates, run by the reviewer workflow on THIS head's files (status
               `factory/checks`; bound to the commit it is posted on and to its tree)
  scenarios    the hidden scenarios, same binding (`factory/scenarios`). Required only when
  the change
               touches behaviour (app/, migrations/)
  review       the structured verdict (`factory/review`), bound to the commit it was written for
  description  the description check (deterministic), bound to the head it ran on
  tier         from the paths, raised (never lowered) by a risk label

Module 12: a change to the factory's own instructions (AGENTS.md, CLAUDE.md, REVIEW.md, .claude/,
factory/prompts/; protected_paths.is_instructions) always needs a code owner's approval, whatever
tier the paths or a label give it, and it can never be `merge_without_human_review`. The retro
workflow proposes exactly such changes. `instructions_changed` that is missing or not a plain false
counts as true.

The setting and autonomy.yaml are read from the default branch, never from the pull request: a
change to either is a high-tier change and does not take effect until it is merged.

Usage:
  merge_policy.py decide --facts FILE [--settings FILE] [--autonomy FILE]   prints JSON, exit 0
Standard library only.
"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import autonomy  # noqa: E402

OUTCOMES = (
    "ready_for_human_merge",
    "needs_code_owner",
    "needs_human",
    "blocked",
    "merge_without_human_review",
)
TIERS = ("low", "medium", "high")
SETTINGS_FILE = Path(__file__).resolve().parent / "merge-policy.json"
OFF = {"merge_without_human_review": {"enabled": False, "task_classes": []}}


def load_settings(path=SETTINGS_FILE):
    try:
        data = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return OFF
    return data if isinstance(data, dict) else OFF


def switch(settings):
    """(enabled, task_classes). Only a plain true with a list of classes switches it on."""
    section = settings.get("merge_without_human_review") if isinstance(settings, dict) else None
    if not isinstance(section, dict) or section.get("enabled") is not True:
        return False, []
    classes = section.get("task_classes")
    if not isinstance(classes, list) or not classes or not all(isinstance(c, str) for c in classes):
        return False, []
    return True, classes


def _short(sha):
    return str(sha)[:7] if sha else "none"


def _bound(name, item, head, tree, need_tree, reasons, holds=None):
    """Check one piece of evidence that carries a state, a head and (optionally) a tree.

    `holds` collects a reason that needs a person and is not a failure: evidence that says it is
    `incomplete`. Evidence for another commit or tree is still a reason, so that stays blocked."""
    if not isinstance(item, dict):
        reasons.append(f"no {name} result for this commit")
        return
    state = item.get("state", item.get("verdict"))
    if holds is not None and item.get("incomplete") is True:
        holds.append(
            f"{name} is incomplete: a behaviour category ran nothing, so a person must decide"
        )
    elif state not in ("success", "pass", "ok"):
        errors = [
            f["code"]
            for f in item.get("findings") or []
            if isinstance(f, dict) and f.get("severity") == "error" and f.get("code")
        ]
        detail = f": {', '.join(errors)}" if errors else ""
        reasons.append(f"{name} did not pass (it says: {state}{detail})")
    item_head = item.get("head")
    if not item_head:
        reasons.append(f"{name} has no commit recorded, so it is treated as an older commit")
    elif item_head != head:
        reasons.append(f"{name} is for an older commit ({_short(item_head)}), not {_short(head)}")
    if need_tree and (not tree or item.get("tree") != tree):
        reasons.append(f"{name} ran on a different tree than this commit's tree")


def decide(facts, settings, grants=None):
    facts = facts if isinstance(facts, dict) else {}
    reasons, notes, holds = [], [], []
    head, tree = facts.get("head_sha"), facts.get("head_tree")
    tier = facts.get("tier")
    labels = facts.get("labels") if isinstance(facts.get("labels"), list) else []

    if facts.get("state") != "open":
        reasons.append(f"the pull request is not open (state: {facts.get('state')})")
    if not head:
        reasons.append("the head commit is not known")
    if tier not in TIERS:
        reasons.append(f"the risk tier is not known (tier: {tier})")
    if "needs-human" in labels:
        reasons.append("the pull request carries needs-human")

    # Reasons the trusted jobs found outside the evidence (a release too young, a default branch
    # that moved since the check). Absent or empty is fine; anything malformed blocks.
    blockers = facts.get("blockers")
    if blockers is not None:
        if not isinstance(blockers, list) or any(
            not isinstance(b, str) or not b.strip() for b in blockers
        ):
            reasons.append("the blockers fact is malformed, so it is treated as a block")
        else:
            reasons.extend(blockers)

    _bound("checks", facts.get("checks"), head, tree, True, reasons)
    _bound("review", facts.get("review"), head, None, False, reasons)
    _bound("description check", facts.get("description"), head, None, False, reasons)
    if facts.get("behavior_changed") is not False:
        _bound("scenarios", facts.get("scenarios"), head, tree, True, reasons, holds)
    if facts.get("draft"):
        notes.append("draft: mark it ready for review before anyone merges it")

    result = {"tier": tier, "reasons": reasons, "notes": notes}
    if reasons:
        return {**result, "outcome": "blocked"}
    if holds:
        return {**result, "outcome": "needs_human", "reasons": holds}
    if (
        facts.get("instructions_changed") is not False
        and facts.get("code_owner_approved") is not True
    ):
        reasons_owner = [
            "the change touches the factory's own instructions: a code owner must approve this "
            "commit, whatever the risk tier says"
        ]
        return {**result, "outcome": "needs_code_owner", "reasons": reasons_owner}
    if tier == "high" and facts.get("code_owner_approved") is not True:
        reasons_owner = [
            "the change touches high-tier files: a code owner must approve this commit"
        ]
        return {**result, "outcome": "needs_code_owner", "reasons": reasons_owner}
    enabled, classes = switch(settings)
    klass = facts.get("task_class")
    klass = klass if isinstance(klass, str) and klass in autonomy.TASK_CLASSES else None
    if facts.get("instructions_changed") is not False:
        notes.append("the factory's own instructions changed: a person merges this")
    elif enabled and klass in classes:
        grants = grants if isinstance(grants, autonomy.Grants) else autonomy.Grants()
        level, why = autonomy.effective(grants, klass, tier, facts.get("autonomy"))
        floor = autonomy.never_merge(facts.get("paths"), klass, tier)
        if level == "merge" and not floor:
            notes.append(
                f"task class {klass} is at merge for tier {tier} in factory/autonomy.yaml: "
                "it merges without human review"
            )
            return {**result, "outcome": "merge_without_human_review"}
        notes.append(f"task class {klass}, tier {tier}: {level} in factory/autonomy.yaml")
        notes += why + [f"a person merges: {reason}" for reason in floor]
    return {**result, "outcome": "ready_for_human_merge"}


def status_for(outcome):
    """(state, description) of the commit status `factory/merge-policy`."""
    table = {
        "ready_for_human_merge": ("success", "ready for human merge"),
        "merge_without_human_review": ("success", "merge without human review"),
        "needs_code_owner": ("pending", "needs a code owner"),
        "needs_human": ("pending", "needs a person"),
        "blocked": ("failure", "blocked"),
    }
    return table.get(outcome, ("failure", "blocked"))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("decide")
    d.add_argument("--facts", required=True)
    d.add_argument("--settings", default=str(SETTINGS_FILE))
    d.add_argument("--autonomy", default=str(autonomy.FILE))
    args = parser.parse_args(argv)
    try:
        facts = json.loads(Path(args.facts).read_text())
    except (OSError, ValueError) as error:
        print(f"merge_policy: cannot read the facts: {error}", file=sys.stderr)
        return 2
    grants = autonomy.load(args.autonomy)
    print(json.dumps(decide(facts, load_settings(args.settings), grants), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
