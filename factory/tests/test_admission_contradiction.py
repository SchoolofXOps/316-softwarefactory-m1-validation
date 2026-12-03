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
    assert pairs == [(1, 2), (1, 3)]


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
