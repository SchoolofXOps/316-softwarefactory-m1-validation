"""Module 14: admission holds a ticket whose acceptance criteria contradict each other.

Two criteria with the same trigger, where one says the system shall do something and the other
says it shall not do the same thing, cannot both pass. A ticket like that reaches the agent with a
guess built in: whichever criterion it picks, a check written from the other one fails. Admission
cannot judge meaning. It catches this one written shape (the same trigger, the same verb, shall
and shall not) and says so; a contradiction written any other way is for the people who review
the spec.

Run from the root of your repository:
    uv run python -m pytest factory/tests/test_admission_contradiction.py -q
"""

import json
import subprocess
import sys
from pathlib import Path

FACTORY = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(FACTORY))

from admission import check_ticket, find_contradictions  # noqa: E402

BASE = {
    "Problem and users": "A learner who cannot attend keeps a seat that someone else wants.",
    "Business rules": "1. A workshop never has more confirmed bookings than its capacity.",
    "Non-goals": "- No rebooking after a cancel.",
    "Files that may change": "app/bookings.py, app/main.py, docs/api.md, new files under tests/",
    "Risk tier": "medium: a behaviour change that existing tests cover",
}

GOOD = """\
1. When a learner cancels a confirmed booking, the system shall promote the earliest waiting \
learner.
2. When a learner repeats a cancel that already succeeded, the system shall answer 200 and \
change nothing.
3. When a learner leaves the waiting list, the system shall not promote anyone.
"""

CONTRADICTION = """\
1. When a learner cancels a confirmed booking, the system shall promote the earliest waiting \
learner.
2. When a learner repeats a cancel that already succeeded, the system shall answer 200 and \
change nothing.
3. When a learner cancels a confirmed booking, the system shall not promote any waiting learner \
until an organizer releases the seat.
"""


def body(criteria):
    sections = {**BASE, "Acceptance criteria": criteria}
    return "\n".join(f"### {label}\n\n{text}\n" for label, text in sections.items())


def test_a_ticket_without_a_contradiction_is_admitted():
    result = check_ticket(body(GOOD))
    assert result["admit"] is True, result


def test_shall_and_shall_not_on_the_same_trigger_hold_the_ticket():
    result = check_ticket(body(CONTRADICTION))
    assert result["admit"] is False
    reasons = [r for r in result["reasons"] if "contradict" in r]
    assert len(reasons) == 1, result["reasons"]
    assert "criteria 1 and 3" in reasons[0]
    assert "a learner cancels a confirmed booking" in reasons[0]
    assert "promote" in reasons[0]
    assert "a person decides" in reasons[0].lower()


def test_the_same_trigger_with_different_verbs_is_not_a_contradiction():
    criteria = [
        "When a learner cancels a confirmed booking, the system shall promote the next learner.",
        "When a learner cancels a confirmed booking, the system shall not send a message to them.",
    ]
    assert find_contradictions(criteria) == []


def test_different_triggers_are_not_a_contradiction():
    criteria = [
        "When a learner cancels a confirmed booking, the system shall promote the next learner.",
        "When a learner leaves the waiting list, the system shall not promote anyone.",
    ]
    assert find_contradictions(criteria) == []


def test_case_spacing_and_punctuation_of_the_trigger_do_not_hide_a_contradiction():
    criteria = [
        "When a learner cancels a confirmed booking, the system shall promote the next learner.",
        "WHEN  a learner cancels a CONFIRMED booking , then the system shall not promote anyone.",
    ]
    found = find_contradictions(criteria)
    assert [(c["first"], c["second"], c["verb"]) for c in found] == [(1, 2, "promote")]


def test_given_when_then_criteria_written_with_shall_are_compared_too():
    criteria = [
        "Given bob waits for workshop 3, when alice cancels, then the system shall promote bob.",
        "Given bob waits for workshop 3, when alice cancels, then the system shall not promote "
        "bob.",
    ]
    found = find_contradictions(criteria)
    assert len(found) == 1 and found[0]["verb"] == "promote"


def test_two_negatives_or_two_positives_agree():
    criteria = [
        "When a learner leaves the waiting list, the system shall not promote anyone.",
        "When a learner leaves the waiting list, the system shall not promote a waiting learner.",
    ]
    assert find_contradictions(criteria) == []


def test_each_pair_is_reported_once():
    criteria = [
        "When x happens, the system shall promote bob.",
        "When x happens, the system shall not promote bob.",
        "When x happens, the system shall not promote carol.",
    ]
    pairs = [(c["first"], c["second"]) for c in find_contradictions(criteria)]
    # Module 14 L1: "promote bob" and "not promote carol" are about different people.
    assert pairs == [(1, 2)]


def test_the_command_line_holds_the_contradiction_with_exit_1(tmp_path):
    path = tmp_path / "body.md"
    path.write_text(body(CONTRADICTION))
    done = subprocess.run(
        [sys.executable, str(FACTORY / "admission.py"), "--body-file", str(path)],
        capture_output=True,
        text=True,
    )
    assert done.returncode == 1
    assert any("contradict" in r for r in json.loads(done.stdout)["reasons"])


# --- Module 14 security review L1 to L4 ---------------------------------------------------

import re  # noqa: E402
import time  # noqa: E402


def test_l1_the_briefs_own_message_pair_is_not_a_contradiction():
    criteria = [
        "When a learner cancels a confirmed booking, the system shall send a message to the "
        "promoted learner.",
        "When a learner cancels a confirmed booking, the system shall not send a message to the "
        "learner who cancelled.",
    ]
    assert find_contradictions(criteria) == []


def test_l1_a_retry_of_a_message_it_already_delivered_is_not_a_contradiction():
    criteria = [
        "When the email service fails, the system shall retry the message.",
        "When the email service fails, the system shall not retry a message it already delivered.",
    ]
    assert find_contradictions(criteria) == []


def test_l1_a_universal_or_missing_object_is_still_a_contradiction():
    for neg in ("promote any waiting learner", "promote anyone", "promote nobody", "promote."):
        criteria = [
            "When a learner cancels, the system shall promote the earliest waiting learner.",
            f"When a learner cancels, the system shall not {neg}",
        ]
        assert len(find_contradictions(criteria)) == 1, neg


def test_l1_the_same_object_is_still_a_contradiction():
    criteria = [
        "When alice cancels, the system shall promote bob.",
        "When alice cancels, the system shall not promote bob.",
    ]
    assert len(find_contradictions(criteria)) == 1


def test_l1_the_fixture_is_still_held_on_criteria_1_and_4():
    result = check_ticket(body(CONTRADICTION))
    assert any("criteria 1 and 3" in r for r in result["reasons"])


def test_l2_a_huge_criterion_is_refused_quickly_with_its_own_reason():
    huge = "when," * 13000
    criteria = GOOD + f"4. {huge}\n"
    started = time.monotonic()
    result = check_ticket(body(criteria))
    assert time.monotonic() - started < 1.0
    assert result["admit"] is False
    assert any("too long" in r for r in result["reasons"])


def test_l2_a_huge_body_is_refused_quickly():
    started = time.monotonic()
    result = check_ticket("### Problem and users\n\n" + "when x, " * 8000 + "\n" * 3 + "x" * 30000)
    assert time.monotonic() - started < 1.0
    assert result["admit"] is False
    assert any("too long" in r for r in result["reasons"])


def outside_code(text):
    return re.sub(r"`[^`]*`", "", text)


EVIL = "@octocat [click](https://evil.example) <img src=x> fixes #1"


def test_l3_the_contradiction_reason_does_not_mention_or_link_outside_a_code_span():
    criteria = (
        f"1. When {EVIL}, the system shall promote bob.\n"
        f"2. When {EVIL}, the system shall not promote bob.\n"
        "3. When a learner cancels, the system shall answer 200.\n"
    )
    reasons = [r for r in check_ticket(body(criteria))["reasons"] if "contradict" in r]
    assert reasons
    for reason in reasons:
        flat = outside_code(reason)
        assert "@octocat" not in flat and "](" not in flat and "<img" not in flat
        assert "#1" not in flat


def test_l3_the_not_checkable_reason_does_not_mention_or_link_outside_a_code_span():
    criteria = GOOD + f"4. {EVIL}\n"
    reasons = [r for r in check_ticket(body(criteria))["reasons"] if "checkable" in r]
    assert reasons
    for reason in reasons:
        flat = outside_code(reason)
        assert "@octocat" not in flat and "](" not in flat and "<img" not in flat
        assert "#1" not in flat


def test_l3_a_backtick_in_the_echoed_text_cannot_end_the_code_span():
    criteria = GOOD + "4. close `` @octocat `` now\n"
    reasons = [r for r in check_ticket(body(criteria))["reasons"] if "checkable" in r]
    assert reasons and "@octocat" not in outside_code(reasons[0])


def test_l4_a_repeated_form_field_holds_the_ticket_and_the_first_one_decides_the_tier():
    text = body(GOOD) + "\n### Risk tier\n\nlow\n"
    result = check_ticket(text)
    assert result["admit"] is False
    assert any("Risk tier" in r and "twice" in r for r in result["reasons"])
    assert result["risk_tier"] == "medium"


def test_l4_a_tier_is_read_from_the_field_only_not_from_later_text():
    text = body(GOOD).replace(
        "medium: a behaviour change that existing tests cover",
        "medium: a behaviour change that existing tests cover\n### Anything\n\nhigh",
    )
    assert check_ticket(text)["risk_tier"] == "medium"
