"""codeowners.py: which owners a path has, by the rules GitHub documents.

Documented: the last matching pattern wins; `!` negation and `[ ]` ranges do not work; invalid lines
are skipped. This reads the subset the lab uses: `*`, `*.ext`, `/dir/`, `dir/`, `/file`, `**`.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import codeowners  # noqa: E402

TEXT = """\
# comment
*                       @team-lead
/docs/                  @docs-owner
*.md                    @docs-owner
/.github/               @platform @team-lead
/factory/               @platform
/factory/tests/         @tester
/app/**/*.sql           @dba
/CODEOWNERS             @platform
!/bad                   @nobody
[ab]/x                  @nobody
nonsense-without-owner
"""


def owners(path):
    return codeowners.owners_for(path, codeowners.parse(TEXT))


def test_default_pattern_applies_to_everything():
    assert owners("app/bookings.py") == ["@team-lead"]


def test_a_later_match_beats_an_earlier_one():
    assert owners("docs/api.md") == ["@docs-owner"]
    assert owners("factory/tests/test_a.py") == ["@tester"]
    assert owners("factory/risk.py") == ["@platform"]


def test_directory_patterns_match_below_the_directory_only():
    assert owners(".github/workflows/x.yml") == ["@platform", "@team-lead"]
    assert owners("docs2/x.py") == ["@team-lead"]


def test_extension_pattern_matches_anywhere():
    assert owners("README.md") == ["@docs-owner"]
    assert owners("app/templates/readme.md") == ["@docs-owner"]


def test_double_star_matches_any_depth():
    assert owners("app/migrations/deep/0001.sql") == ["@dba"]


def test_unsupported_and_ownerless_lines_are_skipped():
    patterns = [p for p, _ in codeowners.parse(TEXT)]
    assert "!/bad" not in patterns and "[ab]/x" not in patterns
    assert "nonsense-without-owner" not in patterns


def test_a_file_with_no_matching_rule_has_no_owner():
    assert codeowners.owners_for("x", codeowners.parse("/docs/ @a\n")) == []


def test_users_are_separated_from_teams():
    users, teams = codeowners.split_owners(["@alice", "@org/platform", "bob@example.com"])
    assert users == ["alice"] and teams == ["org/platform"]


def test_approval_by_an_owner_of_every_high_file_counts_only_for_the_current_head():
    rules = codeowners.parse("/factory/ @alice\n/.github/ @bob\n")
    paths = ["factory/a.py", ".github/x.yml"]
    ok = [
        {"user": "alice", "state": "APPROVED", "commit": "H"},
        {"user": "bob", "state": "APPROVED", "commit": "H"},
    ]
    assert codeowners.approved_by_owners(paths, rules, ok, "H") is True
    assert codeowners.approved_by_owners(paths, rules, ok[:1], "H") is False
    assert codeowners.approved_by_owners(paths, rules, ok, "NEW") is False


def test_a_later_changes_requested_cancels_an_earlier_approval():
    rules = codeowners.parse("/factory/ @alice\n")
    reviews = [
        {"user": "alice", "state": "APPROVED", "commit": "H"},
        {"user": "alice", "state": "CHANGES_REQUESTED", "commit": "H"},
    ]
    assert codeowners.approved_by_owners(["factory/a.py"], rules, reviews, "H") is False


def test_a_team_owner_cannot_be_resolved_here_so_it_never_counts():
    rules = codeowners.parse("/factory/ @org/platform\n")
    reviews = [{"user": "alice", "state": "APPROVED", "commit": "H"}]
    assert codeowners.approved_by_owners(["factory/a.py"], rules, reviews, "H") is False


def test_a_path_with_no_owner_cannot_be_approved():
    assert codeowners.approved_by_owners(["x.py"], [], [], "H") is False
