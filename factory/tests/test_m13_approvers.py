"""Module 13: who counts as an approver of a grant, in an organisation-owned repository.

GitHub reports a maintainer whose organisation membership is private as CONTRIBUTOR to the
workflow token, so the review's author_association cannot decide. The repository permission of
the reviewer does: admin, maintain or write counts, whatever the association says. Every other
rule stays (approved at the final head, a code owner as before the change). A lookup that fails
is reported with a fixed reason and fails closed.
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import autonomy_events as ev  # noqa: E402
import test_autonomy_events as base  # noqa: E402

REPO = base.REPO
PERM = f"repos/{REPO}/collaborators/alice/permission"
REVIEWS = f"repos/{REPO}/pulls/7/reviews"


def collect(association, permission, **extra):
    answered = base.answers(**{REVIEWS: [base.review(association=association)]})
    answered[PERM] = permission
    answered.update(extra)
    return ev.collect(base.FakeAPI(answered), REPO, "main", base.RULES)


class Failing(base.FakeAPI):
    def __init__(self, answers, error):
        super().__init__(answers)
        self.error = error

    def __call__(self, path, method="GET", fields=None):
        if path.endswith("/permission"):
            raise RuntimeError(self.error)
        return super().__call__(path, method, fields)


def test_a_contributor_with_write_access_counts():
    live = collect("CONTRIBUTOR", {"role_name": "write", "permission": "write"})
    assert live["provenance_ok"] is True and live["owners"] == ["alice"]


@pytest.mark.parametrize("role", ["write", "maintain", "admin"])
@pytest.mark.parametrize("association", ["NONE", "CONTRIBUTOR", "FIRST_TIME_CONTRIBUTOR", "", None])
def test_any_association_counts_when_the_permission_is_a_writer(association, role):
    assert collect(association, {"role_name": role})["provenance_ok"] is True


def test_the_legacy_permission_field_is_read_when_role_name_is_missing():
    assert collect("CONTRIBUTOR", {"permission": "admin"})["provenance_ok"] is True


def test_none_with_read_access_does_not_count_and_says_why():
    live = collect("NONE", {"role_name": "read", "permission": "read"})
    assert live["provenance_ok"] is False and live["owners"] == []
    assert "alice: association NONE and permission read" in live["provenance"]


def test_an_owner_with_write_access_counts():
    assert collect("OWNER", {"role_name": "write"})["owners"] == ["alice"]


def test_a_lookup_that_fails_does_not_count_and_the_reason_is_reported():
    answered = base.answers()
    api = Failing(answered, "gh api GET repos/o/r/collaborators/alice/permission failed: HTTP 403")
    live = ev.collect(api, REPO, "main", base.RULES)
    assert live["provenance_ok"] is False and live["owners"] == []
    assert "alice: permission lookup failed: HTTP 403" in live["provenance"]


def test_a_failure_with_no_status_code_gets_a_fixed_reason_not_the_error_text():
    api = Failing(base.answers(), "boom ghp_secretlooking\nnewline")
    live = ev.collect(api, REPO, "main", base.RULES)
    assert "alice: permission lookup failed: error" in live["provenance"]
    assert "ghp_" not in live["provenance"] and "boom" not in live["provenance"]


def test_a_writer_who_is_not_a_code_owner_does_not_count():
    helper = f"repos/{REPO}/collaborators/helper/permission"
    answered = base.answers(**{REVIEWS: [base.review("helper", association="CONTRIBUTOR")],
                               helper: {"role_name": "write"}})  # fmt: skip
    live = ev.collect(base.FakeAPI(answered), REPO, "main", base.RULES)
    assert live["provenance_ok"] is False and live["owners"] == []


def test_a_writer_who_approved_an_earlier_commit_does_not_count():
    answered = base.answers(**{REVIEWS: [base.review(commit="e" * 40, association="CONTRIBUTOR")]})
    live = ev.collect(base.FakeAPI(answered), REPO, "main", base.RULES)
    assert live["provenance_ok"] is False
    assert "alice: not approved at the final commit" in live["provenance"]


def test_a_login_outside_githubs_charset_makes_no_lookup():
    rules = ev.codeowners.parse("* @bad;login\n")
    asked = []

    def api(path, method="GET", fields=None):
        asked.append(path)
        return {"role_name": "admin"}

    found, reasons = ev._approvers(api, REPO, rules, [
        {"user": "bad;login", "state": "APPROVED", "commit": base.PR_HEAD,
         "association": "CONTRIBUTOR"}], base.PR_HEAD)  # fmt: skip
    assert found == [] and reasons and asked == []


def test_approvers_returns_the_found_logins_and_one_reason_per_owner():
    reviews = [{"user": "alice", "state": "APPROVED", "commit": base.PR_HEAD,
                "association": "CONTRIBUTOR"}]  # fmt: skip
    api = base.FakeAPI(base.answers(**{PERM: {"role_name": "maintain"}}))
    found, reasons = ev._approvers(api, REPO, base.RULES, reviews, base.PR_HEAD)
    assert found == ["alice"] and reasons == {}


def test_the_collect_command_prints_the_reasons_when_provenance_fails(tmp_path, capsys):
    answered = base.answers(**{REVIEWS: [base.review(association="NONE")]})
    answered[PERM] = {"role_name": "read"}
    out = tmp_path / "live.json"
    code = ev.main(["collect", "--repo", REPO, "--branch", "main", "--out", str(out)],
                   api=base.FakeAPI(answered))  # fmt: skip
    assert code == 0
    assert "association NONE and permission read" in out.read_text()
    assert "association NONE and permission read" in capsys.readouterr().out


def test_the_policy_step_of_decide_prints_the_provenance_reason():
    root = Path(__file__).resolve().parents[2]
    text = (root / ".github/workflows/dependency-update.yml").read_text()
    assert "jq -c '{provenance_ok, provenance, owners" in text
