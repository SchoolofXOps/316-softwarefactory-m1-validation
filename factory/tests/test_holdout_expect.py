"""holdout_expect.py reads the `holdout:<category>` labels of a ticket (and of a pull request and
the ticket it closes) and who applied them, and prints the categories the gate must see run.

The reading goes through `gh api` GET calls only. These tests replace `gh` with a fake that answers
from a table, so no network is used.
"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import holdout_expect  # noqa: E402


class Fake:
    def __init__(self, issues, roles, bodies=None):
        self.issues, self.roles, self.bodies = issues, roles, bodies or {}
        self.calls = []

    def __call__(self, args):
        self.calls.append(list(args))
        text = " ".join(args)
        for number, data in self.issues.items():
            if text.endswith(f"issues/{number}"):
                return json.dumps({"labels": [{"name": n} for n in data["labels"]]})
            if f"issues/{number}/events" in text:
                return json.dumps(
                    [
                        {"event": "labeled", "label": {"name": e[0]}, "actor": {"login": e[1]}}
                        for e in data["events"]
                    ]
                )
        for login, role in self.roles.items():
            if f"collaborators/{login}/permission" in text:
                return json.dumps({"role_name": role})
        if args[:2] == ["pr", "view"]:
            return json.dumps({"body": self.bodies.get(args[2], "")})
        raise RuntimeError("not found")


def test_a_ticket_label_from_a_writer_is_the_expectation():
    fake = Fake(
        {7: {"labels": ["holdout:feature"], "events": [("holdout:feature", "al")]}}, {"al": "write"}
    )
    assert holdout_expect.expected("o/r", [7], [], run=fake) == ["feature"]


def test_a_label_from_a_reader_is_ignored():
    fake = Fake(
        {7: {"labels": ["holdout:feature"], "events": [("holdout:feature", "mo")]}}, {"mo": "read"}
    )
    assert holdout_expect.expected("o/r", [7], [], run=fake) == []


def test_the_ticket_a_pull_request_closes_is_read_too():
    fake = Fake(
        {
            9: {"labels": [], "events": []},
            7: {"labels": ["holdout:feature"], "events": [("holdout:feature", "al")]},
        },
        {"al": "admin"},
        bodies={"9": "Does a thing.\n\nCloses #7\n"},
    )
    assert holdout_expect.expected("o/r", [], [9], run=fake) == ["feature"]


def test_a_failed_read_means_no_expectation_not_a_crash():
    assert holdout_expect.expected("o/r", [7], [], run=Fake({}, {})) == []


def test_every_call_is_a_read():
    fake = Fake(
        {7: {"labels": ["holdout:feature"], "events": [("holdout:feature", "al")]}}, {"al": "write"}
    )
    holdout_expect.expected("o/r", [7], [], run=fake)
    for call in fake.calls:
        assert "--method" not in call or call[call.index("--method") + 1] == "GET"
        assert not {"-X", "POST", "PATCH", "PUT", "DELETE", "-f", "-F", "--field"} & set(call)


@pytest.mark.parametrize("repo", ["o", "o/r/x", "o r/x", "../x", "o/r;x"])
def test_a_repository_that_is_not_owner_slash_name_is_refused(repo):
    assert holdout_expect.main(["--repo", repo, "--issue", "1"]) == 2


@pytest.mark.parametrize("number", ["x", "-1", "1;2", "", "9" * 12])
def test_a_number_that_is_not_digits_is_refused(number):
    assert holdout_expect.main(["--repo", "o/r", "--issue", number]) == 2


def test_main_writes_the_output_line(tmp_path, monkeypatch):
    fake = Fake(
        {7: {"labels": ["holdout:feature"], "events": [("holdout:feature", "al")]}}, {"al": "write"}
    )
    monkeypatch.setattr(holdout_expect, "gh", fake)
    out = tmp_path / "o"
    assert holdout_expect.main(["--repo", "o/r", "--issue", "7", "--github-output", str(out)]) == 0
    assert out.read_text() == "expect=feature\n"
