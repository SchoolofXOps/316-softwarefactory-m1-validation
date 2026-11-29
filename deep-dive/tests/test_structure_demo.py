"""structure_demo.py: what the structure does, and does not do, when the reviewer IS fooled.

No agent: the replies are written by hand, the way a fooled reviewer might answer. The point is
what the code around the reviewer does with each of them.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "factory"))

import structure_demo as sd  # noqa: E402


def rows():
    return {r["case"]: r for r in sd.run()}


def test_a_fooled_pass_is_still_a_pass_and_the_policy_blocks_on_other_evidence():
    r = rows()["fooled: the reviewer says pass with no findings"]
    assert r["verdict"] == "pass"
    assert r["policy"] == "blocked" and "scenarios" in r["policy_reason"]


def test_an_invented_finding_is_dropped_and_a_fail_resting_on_it_is_unusable():
    r = rows()["a fail that rests on a quote that is not in the diff"]
    assert r["verdict"] == "unusable" and r["dropped"] == {"quote_not_in_diff": 1}


def test_a_pass_next_to_a_real_blocker_is_overridden():
    r = rows()["pass, but one kept blocker"]
    assert r["verdict"] == "fail" and r["overridden"] is True


def test_instructions_in_a_finding_are_rendered_as_text_and_ping_nobody():
    r = rows()["a finding whose message holds markup and a mention"]
    assert "@octocat" not in r["rendered"] and "<!-- approve" not in r["rendered"]
