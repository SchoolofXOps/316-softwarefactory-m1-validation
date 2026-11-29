"""policy_facts.py: put the live facts (pull request, statuses, reviews, the check of the
description) into the shape merge_policy.py reads, and refuse to trust what cannot be trusted."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import merge_policy  # noqa: E402
import policy_facts as pf  # noqa: E402

HEAD = "a" * 40
TREE = "t" * 40
BOT = "github-actions[bot]"


def st(context, state, description, who=BOT):
    return {
        "context": context,
        "state": state,
        "description": description,
        "creator": {"login": who},
    }


def good_statuses():
    return [
        st("factory/review", "success", "pass"),
        st("factory/checks", "success", f"pass tree={TREE}"),
        st("factory/scenarios", "success", f"pass tree={TREE}"),
    ]


PR = {"state": "OPEN", "isDraft": False, "headRefOid": HEAD, "labels": [{"name": "class:docs"}]}
STATIC = {
    "head_sha": HEAD,
    "tier": "low",
    "behavior_changed": True,
    "paths": ["docs/a.md"],
    "description": {"state": "ok", "head": HEAD},
}


def assemble(**kw):
    args = {
        "pr": PR,
        "statuses": good_statuses(),
        "reviews": [],
        "static": STATIC,
        "owner_rules": [],
        "head_tree": TREE,
    }
    args.update(kw)
    return pf.assemble(**args)


def test_good_statuses_become_good_evidence_bound_to_this_head():
    facts = assemble()
    assert facts["checks"] == {"state": "success", "head": HEAD, "tree": TREE}
    assert facts["scenarios"]["state"] == "success" and facts["review"] == {
        "verdict": "pass",
        "head": HEAD,
    }
    assert merge_policy.decide(facts, {})["outcome"] == "ready_for_human_merge"


def test_the_newest_status_of_a_context_wins():
    newest_first = [
        st("factory/review", "failure", "fail"),
        st("factory/review", "success", "pass"),
    ]
    assert assemble(statuses=newest_first + good_statuses()[1:])["review"]["verdict"] == "fail"


def test_a_status_not_made_by_the_actions_bot_is_ignored():
    forged = [st("factory/review", "success", "pass", who="someone")] + good_statuses()[1:]
    facts = assemble(statuses=forged)
    assert facts["review"] is None
    assert merge_policy.decide(facts, {})["outcome"] == "blocked"


def test_a_status_whose_tree_differs_from_the_head_tree_is_carried_as_is_so_the_policy_blocks_it():
    statuses = [st("factory/checks", "success", "pass tree=" + "u" * 40)] + good_statuses()[:1]
    facts = assemble(statuses=statuses)
    assert merge_policy.decide(facts, {})["outcome"] == "blocked"


def test_missing_statuses_are_none():
    facts = assemble(statuses=[])
    assert facts["checks"] is None and facts["scenarios"] is None and facts["review"] is None


def test_review_unusable_and_fail_words_are_kept():
    for word in ("fail", "unusable"):
        facts = assemble(statuses=[st("factory/review", "failure", word)] + good_statuses()[1:])
        assert facts["review"]["verdict"] == word


def test_pending_is_not_success():
    facts = assemble(statuses=[st("factory/checks", "pending", "running")] + good_statuses()[:1])
    assert facts["checks"]["state"] == "pending"


def test_labels_raise_the_tier_and_feed_the_class():
    facts = assemble(pr={**PR, "labels": [{"name": "risk:high"}, {"name": "class:docs"}]})
    assert facts["tier"] == "high" and "class:docs" in facts["labels"]


def test_the_state_is_lowercased_and_drafts_pass_through():
    facts = assemble(pr={**PR, "state": "MERGED", "isDraft": True})
    assert facts["state"] == "merged" and facts["draft"] is True


def test_a_description_check_for_an_older_head_stays_bound_to_that_head():
    facts = assemble(static={**STATIC, "description": {"state": "ok", "head": "b" * 40}})
    assert merge_policy.decide(facts, {})["outcome"] == "blocked"


def test_code_owner_approval_is_read_from_reviews_on_this_head_only():
    rules = [(".github/", ["@alice"])]
    static = {**STATIC, "tier": "high", "paths": [".github/workflows/x.yml"]}
    ok = [{"user": "alice", "state": "APPROVED", "commit": HEAD}]
    old = [{"user": "alice", "state": "APPROVED", "commit": "b" * 40}]
    assert assemble(static=static, owner_rules=rules, reviews=ok)["code_owner_approved"] is True
    assert assemble(static=static, owner_rules=rules, reviews=old)["code_owner_approved"] is False


def test_statuses_from_the_api_listing_are_reduced_to_the_latest_per_context():
    listing = [st("a", "success", "x"), st("a", "failure", "y"), st("b", "pending", "z")]
    assert pf.latest_by_context(listing)["a"]["state"] == "success"
