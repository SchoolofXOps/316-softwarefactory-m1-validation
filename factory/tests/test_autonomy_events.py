"""Module 13: the live side of autonomy (factory/autonomy_events.py), against a fake GitHub API.

collect       provenance (the last change to autonomy.yaml came through a pull request that a
              code owner approved at its final commit) and every demotion record ever written
demote        a revert, pushed to the default branch, of an autonomous merge inside the window
              writes ONE demotion record (a commit status) on the grant's commit; outside the
              window, or for a change a person merged, nothing happens; running twice writes once
incident      the same, for an incident ticket that names the pull request
record_merge  the label and the marker comment that say what an autonomous merge was
sample        one autonomous merge in N opens an audit ticket, always the same one
"""

import base64
import hashlib
import re
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import autonomy  # noqa: E402
import autonomy_events as ev  # noqa: E402
import codeowners  # noqa: E402

REPO = "o/r"
BOT = "github-actions[bot]"
GRANT_COMMIT = "g" * 40
OLD_GRANT_COMMIT = "f" * 40
MERGED = "c" * 40  # a commit id is hex
PR_HEAD = "h" * 40
RULES = codeowners.parse("* @alice\n/factory/ @alice\n")
NOW = datetime(2026, 12, 3, 10, 30, tzinfo=UTC)
RECORD = {"class": "dependency-update", "tier": "low", "from": "merge", "to": "repair",
          "grant": "2026-12-03T10:15Z", "pr": 41}  # fmt: skip
MARKER = ev.merge_marker("dependency-update", "low", "merge", "2026-12-03T10:15Z")


class FakeAPI:
    """Answers GET paths from a dict; records every write."""

    def __init__(self, answers):
        self.answers = answers
        self.writes = []

    def __call__(self, path, method="GET", fields=None):
        if method != "GET":
            self.writes.append((method, path, dict(fields or {})))
            return {"html_url": f"https://example.invalid/{path}", "number": 99}
        if path in self.answers:
            return self.answers[path]
        for prefix, value in self.answers.items():
            if path.split("?")[0] == prefix:
                return value
        return []


def pr(number=41, merged_at="2026-12-03T10:20:00Z", labels=("autonomy:merged",), base="main"):
    return {
        "number": number,
        "merged_at": merged_at,
        "base": {"ref": base},
        "head": {"sha": PR_HEAD},
        "labels": [{"name": n} for n in labels],
    }


SEED = """version: 1
classes:
  dependency-update:
    low:
      level: patch
      reason: "Lock-file bumps of packages we already use."
      approved_by: alice
      approved_at: "2026-12-01"
"""
GRANT = """version: 1
classes:
  dependency-update:
    low:
      level: merge
      reason: "Lock-file bumps of packages we already use."
      approved_by: alice
      approved_at: "2026-12-03T10:15Z"
"""
PUSHED = GRANT.replace("low:", "medium:").replace("2026-12-03T10:15Z", "2026-12-02T08:00Z")
BASE_SHA = "b" * 40  # the tip of the default branch just before the grant commit landed
CODEOWNERS = "* @alice\n/factory/ @alice\n"
FILE = "factory/autonomy.yaml"
OWNERS_FILE = ".github/CODEOWNERS"


def blob(text):
    """What the contents API answers: the blob id and the base64 text (with its line breaks)."""
    return {"sha": hashlib.sha1(text.encode()).hexdigest(),
            "content": base64.encodebytes(text.encode()).decode()}  # fmt: skip


def at(path, ref, text):
    return {f"repos/{REPO}/contents/{path}?ref={ref}": blob(text)}


def review(login="alice", state="APPROVED", commit=PR_HEAD, association="MEMBER"):
    return {"user": {"login": login}, "state": state, "commit_id": commit,
            "author_association": association}  # fmt: skip


def answers(**extra):
    data = {
        f"repos/{REPO}/commits": [{"sha": GRANT_COMMIT}, {"sha": OLD_GRANT_COMMIT}],
        f"repos/{REPO}/commits/{GRANT_COMMIT}": {
            "sha": GRANT_COMMIT,
            "parents": [{"sha": BASE_SHA}],
        },
        f"repos/{REPO}/commits/{GRANT_COMMIT}/pulls": [pr(number=7)],
        f"repos/{REPO}/pulls/7/files": [{"filename": FILE}],
        f"repos/{REPO}/pulls/7/reviews": [review()],
        f"repos/{REPO}/collaborators/alice/permission": {
            "permission": "admin",
            "role_name": "admin",
        },
        f"repos/{REPO}/commits/{GRANT_COMMIT}/statuses": [],
        f"repos/{REPO}/commits/{OLD_GRANT_COMMIT}/statuses": [],
        f"repos/{REPO}/commits/{MERGED}/pulls": [pr()],
        f"repos/{REPO}/issues/41/comments": [{"user": {"login": BOT}, "body": MARKER}],
        **at(FILE, GRANT_COMMIT, GRANT),
        **at(FILE, PR_HEAD, GRANT),
        **at(FILE, OLD_GRANT_COMMIT, SEED),
        **at(OWNERS_FILE, BASE_SHA, CODEOWNERS),
        **at(OWNERS_FILE, GRANT_COMMIT, CODEOWNERS),
    }
    data.update(extra)
    return data


# --- collect -------------------------------------------------------------------------------------


def test_collect_shows_provenance_when_a_code_owner_approved_the_last_change():
    live = ev.collect(FakeAPI(answers()), REPO, "main", RULES)
    assert live["provenance_ok"] is True
    assert live["owners"] == ["alice"]
    assert live["grant_commit"] == GRANT_COMMIT and live["demotions"] == []


@pytest.mark.parametrize(
    "change,why",
    [
        ({f"repos/{REPO}/commits/{GRANT_COMMIT}/pulls": []}, "pull request"),
        (
            {f"repos/{REPO}/commits/{GRANT_COMMIT}/pulls": [pr(number=7, merged_at=None)]},
            "pull request",
        ),
        (
            {f"repos/{REPO}/commits/{GRANT_COMMIT}/pulls": [pr(number=7, base="other")]},
            "pull request",
        ),
        ({f"repos/{REPO}/pulls/7/reviews": []}, "code owner"),
        ({f"repos/{REPO}/pulls/7/reviews": [review("mallory")]}, "code owner"),
        ({f"repos/{REPO}/pulls/7/reviews": [review(commit="x" * 40)]}, "code owner"),
        (
            {f"repos/{REPO}/pulls/7/reviews": [review(), review(state="CHANGES_REQUESTED")]},
            "code owner",
        ),
        ({f"repos/{REPO}/commits": []}, "history"),
        ({f"repos/{REPO}/commits": [{"sha": c * 40} for c in "0123456789abcdef" * 7]}, "history"),
    ],
)
def test_collect_fails_closed_without_provenance(change, why):
    live = ev.collect(FakeAPI(answers(**change)), REPO, "main", RULES)
    assert live["provenance_ok"] is False
    assert why in live["provenance"]


def test_collect_reads_every_demotion_record_on_every_commit_of_the_file():
    record = autonomy.format_demotion(RECORD)
    statuses = [
        {"context": autonomy.DEMOTION_CONTEXT, "state": "failure", "description": record},
        {"context": autonomy.DEMOTION_CONTEXT, "state": "success", "description": "cleared!"},
        {"context": "factory/checks", "state": "success", "description": "pass"},
    ]
    api = FakeAPI(answers(**{f"repos/{REPO}/commits/{OLD_GRANT_COMMIT}/statuses": statuses}))
    live = ev.collect(api, REPO, "main", RULES)
    assert autonomy.parse_demotion(record) in live["demotions"]
    # A later status cannot clear an earlier record. One that names no class is reported and
    # ignored: the real record stays in force.
    assert live["unreadable_records"] == ["cleared!"]
    level, _ = autonomy.effective(autonomy.loads(GRANT), "dependency-update", "low", live)
    assert level == "repair"


# --- M1: every change since the oldest merge grant must be the approved content ------------------

PUSHED_COMMIT = "9" * 40


def history(*shas):
    return {f"repos/{REPO}/commits": [{"sha": x} for x in shas]}


def test_an_unreviewed_grant_pushed_earlier_does_not_ride_along_with_an_approved_change():
    # newest first: C (approved pull request #7), B (a direct push that grants medium), A (seed)
    api = FakeAPI(answers(**history(GRANT_COMMIT, PUSHED_COMMIT, OLD_GRANT_COMMIT),
                          **at(FILE, PUSHED_COMMIT, PUSHED),
                          **{f"repos/{REPO}/commits/{PUSHED_COMMIT}/pulls": []}))  # fmt: skip
    live = ev.collect(api, REPO, "main", RULES)
    assert live["provenance_ok"] is False
    assert "pull request" in live["provenance"] and PUSHED_COMMIT[:7] in live["provenance"]


def test_an_approved_pull_request_whose_content_is_not_what_main_holds_is_refused():
    # an evil merge: the commit on main carries a file the approved head never had
    api = FakeAPI(answers(**at(FILE, GRANT_COMMIT, PUSHED)))
    live = ev.collect(api, REPO, "main", RULES)
    assert live["provenance_ok"] is False
    assert "content" in live["provenance"]


def test_a_head_that_cannot_be_read_is_refused():
    answered = answers()
    del answered[f"repos/{REPO}/contents/{FILE}?ref={PR_HEAD}"]
    live = ev.collect(FakeAPI(answered), REPO, "main", RULES)
    assert live["provenance_ok"] is False


def test_changes_older_than_the_oldest_merge_grant_need_no_pull_request():
    # B is a direct push too, but it carries no merge grant and it is older than C's.
    api = FakeAPI(answers(**history(GRANT_COMMIT, PUSHED_COMMIT, OLD_GRANT_COMMIT),
                          **at(FILE, PUSHED_COMMIT, SEED),
                          **{f"repos/{REPO}/commits/{PUSHED_COMMIT}/statuses": []}))  # fmt: skip
    assert ev.collect(api, REPO, "main", RULES)["provenance_ok"] is True


def test_every_change_back_to_the_oldest_merge_grant_must_be_approved_in_its_own_pull_request():
    # B (older) is approved, and it holds the first merge grant; C is approved too.
    answered = answers(**history(GRANT_COMMIT, PUSHED_COMMIT, OLD_GRANT_COMMIT),
                       **at(FILE, PUSHED_COMMIT, PUSHED),
                       **at(FILE, "p" * 40, PUSHED),
                       **{f"repos/{REPO}/commits/{PUSHED_COMMIT}": {"sha": PUSHED_COMMIT,
                                                                    "parents": [{"sha": BASE_SHA}]},
                          f"repos/{REPO}/commits/{PUSHED_COMMIT}/pulls": [
                              {**pr(number=6), "head": {"sha": "p" * 40}}],
                          f"repos/{REPO}/pulls/6/files": [{"filename": FILE}],
                          f"repos/{REPO}/pulls/6/reviews": [review(commit="p" * 40)],
                          **at(OWNERS_FILE, PUSHED_COMMIT, CODEOWNERS)})  # fmt: skip
    live = ev.collect(FakeAPI(answered), REPO, "main", RULES)
    assert live["provenance_ok"] is True, live["provenance"]
    # ... and one of the two unreviewed makes the whole answer no.
    answered[f"repos/{REPO}/pulls/6/reviews"] = []
    assert ev.collect(FakeAPI(answered), REPO, "main", RULES)["provenance_ok"] is False


def test_a_file_that_cannot_be_read_at_some_commit_counts_as_holding_a_merge_grant():
    api = FakeAPI(answers(**history(GRANT_COMMIT, PUSHED_COMMIT, OLD_GRANT_COMMIT),
                          **at(FILE, PUSHED_COMMIT, "this: [is not\n"),
                          **{f"repos/{REPO}/commits/{PUSHED_COMMIT}/pulls": []}))  # fmt: skip
    assert ev.collect(api, REPO, "main", RULES)["provenance_ok"] is False


# --- M2: who is a code owner is decided by the repository as it was before the change ------------


def test_a_pull_request_that_changes_codeowners_is_not_provenance():
    owners = CODEOWNERS + "/factory/autonomy.yaml @helper\n"
    api = FakeAPI(answers(**at(OWNERS_FILE, GRANT_COMMIT, owners),
                          **{f"repos/{REPO}/pulls/7/reviews": [review("helper")]}))  # fmt: skip
    live = ev.collect(api, REPO, "main", RULES)
    assert live["provenance_ok"] is False and "CODEOWNERS" in live["provenance"]


def test_a_pull_request_that_lists_codeowners_among_its_files_is_not_provenance():
    files = [{"filename": FILE}, {"filename": ".github/CODEOWNERS"}]
    api = FakeAPI(answers(**{f"repos/{REPO}/pulls/7/files": files}))
    live = ev.collect(api, REPO, "main", RULES)
    assert live["provenance_ok"] is False and "CODEOWNERS" in live["provenance"]


def test_an_owner_who_is_only_listed_in_codeowners_after_the_change_does_not_count():
    # The base file lists alice only; helper approved. The current file on main is not consulted.
    api = FakeAPI(answers(**{f"repos/{REPO}/pulls/7/reviews": [review("helper")]}))
    live = ev.collect(api, REPO, "main", codeowners.parse("* @helper\n"))
    assert live["provenance_ok"] is False


def test_a_missing_codeowners_before_the_change_is_not_provenance():
    answered = answers()
    del answered[f"repos/{REPO}/contents/{OWNERS_FILE}?ref={BASE_SHA}"]
    assert ev.collect(FakeAPI(answered), REPO, "main", RULES)["provenance_ok"] is False


@pytest.mark.parametrize("association", ["NONE", "CONTRIBUTOR", "FIRST_TIME_CONTRIBUTOR", "", None])
def test_an_approval_from_an_account_that_is_not_a_collaborator_does_not_count(association):
    api = FakeAPI(answers(**{f"repos/{REPO}/pulls/7/reviews": [review(association=association)]}))
    assert ev.collect(api, REPO, "main", RULES)["provenance_ok"] is False


@pytest.mark.parametrize("role", ["read", "triage", "none", "", None])
def test_an_approval_from_an_account_without_write_access_does_not_count(role):
    perm = {f"repos/{REPO}/collaborators/alice/permission": {"role_name": role}}
    assert ev.collect(FakeAPI(answers(**perm)), REPO, "main", RULES)["provenance_ok"] is False


@pytest.mark.parametrize("role", ["write", "maintain", "admin"])
def test_write_maintain_and_admin_count(role):
    perm = {f"repos/{REPO}/collaborators/alice/permission": {"role_name": role}}
    assert ev.collect(FakeAPI(answers(**perm)), REPO, "main", RULES)["provenance_ok"] is True


def test_an_account_whose_access_cannot_be_looked_up_does_not_count():
    answered = answers()
    del answered[f"repos/{REPO}/collaborators/alice/permission"]  # the fake answers []
    assert ev.collect(FakeAPI(answered), REPO, "main", RULES)["provenance_ok"] is False


def test_the_owners_are_the_approvers_who_passed_both_checks():
    live = ev.collect(FakeAPI(answers()), REPO, "main", RULES)
    assert live["owners"] == ["alice"]
    not_approved = FakeAPI(answers(**{f"repos/{REPO}/pulls/7/reviews": []}))
    assert ev.collect(not_approved, REPO, "main", RULES)["owners"] == []


# --- L1: one unreadable demotion record must not floor every class ----------------------------


def _with_status(text, commit=OLD_GRANT_COMMIT):
    status = {"context": autonomy.DEMOTION_CONTEXT, "state": "failure", "description": text}
    return {f"repos/{REPO}/commits/{commit}/statuses": [status]}


def test_an_unreadable_record_that_names_no_class_is_reported_and_ignored():
    live = ev.collect(FakeAPI(answers(**_with_status("x"))), REPO, "main", RULES)
    assert live["unreadable_records"] == ["x"] and live["demotions"] == []
    level, _ = autonomy.effective(autonomy.loads(GRANT), "dependency-update", "low", live)
    assert level == "merge"


def test_an_unreadable_record_that_names_a_class_is_kept_for_that_class_only():
    text = "demote dependency-update low merge->? grant=nope"
    live = ev.collect(FakeAPI(answers(**_with_status(text))), REPO, "main", RULES)
    assert live["unreadable_records"] == [text]
    assert live["demotions"] == [{"unreadable": text, "class": "dependency-update", "tier": "low"}]
    assert (
        autonomy.effective(autonomy.loads(GRANT), "dependency-update", "low", live)[0] == "observe"
    )
    docs = GRANT.replace("dependency-update", "docs").replace("level: merge", "level: repair")
    assert autonomy.effective(autonomy.loads(docs), "docs", "low", live)[0] == "repair"


# --- I1: names and logins are plain, with no trailing newline ------------------------------------


def test_a_trailing_newline_is_not_a_login():
    with pytest.raises(ValueError):
        autonomy.promote_text(
            SEED.replace("patch", "repair"),
            "dependency-update",
            "low",
            "merge",
            "Lock-file bumps of packages we already use",
            "alice\n",
            "2026-12-03",
        )


# --- reverts --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "message",
    [
        f'Revert "Update uvicorn to 0.55.0"\n\nThis reverts commit {MERGED}.',
        f'Revert "Update uvicorn" (#43)\n\nThis reverts commit {MERGED}.\n',
        f"Merge pull request #43 from o/revert-41\n\nRevert ...\nThis reverts commit {MERGED}.",
    ],
)
def test_a_revert_is_found_in_a_commit_message(message):
    assert ev.find_reverts([{"sha": "r" * 40, "message": message}]) == [MERGED]


def test_a_mention_is_not_a_revert():
    msgs = [{"sha": "r" * 40, "message": f"Fix the thing that {MERGED[:12]} broke"}]
    assert ev.find_reverts(msgs) == []


def revert_push():
    return [{"sha": "r" * 40, "message": f'Revert "x"\n\nThis reverts commit {MERGED}.'}]


def test_a_revert_inside_the_window_writes_one_demotion_record_on_the_grant_commit():
    api = FakeAPI(answers())
    done = ev.demote(api, REPO, "main", revert_push(), window=900, now=NOW, run_url="u")
    assert [d["action"] for d in done] == ["demoted"]
    statuses = [w for w in api.writes if w[1] == f"repos/{REPO}/statuses/{GRANT_COMMIT}"]
    assert len(statuses) == 1
    fields = statuses[0][2]
    assert fields["context"] == autonomy.DEMOTION_CONTEXT and fields["state"] == "failure"
    assert autonomy.parse_demotion(fields["description"]) == {
        "class": "dependency-update", "tier": "low", "from": "merge", "to": "repair",
        "grant": "2026-12-03T10:15Z", "pr": 41,
    }  # fmt: skip
    assert any(w[1] == f"repos/{REPO}/issues/41/comments" for w in api.writes)


def test_a_revert_outside_the_window_changes_nothing():
    api = FakeAPI(answers())
    later = datetime(2026, 12, 3, 11, 0, tzinfo=UTC)
    done = ev.demote(api, REPO, "main", revert_push(), window=900, now=later, run_url="u")
    assert [d["action"] for d in done] == ["outside the window"]
    assert not any("statuses" in w[1] for w in api.writes)


@pytest.mark.parametrize(
    "change,action",
    [
        ({f"repos/{REPO}/commits/{MERGED}/pulls": [pr(labels=())]}, "not an autonomous merge"),
        ({f"repos/{REPO}/commits/{MERGED}/pulls": []}, "not an autonomous merge"),
        (
            {f"repos/{REPO}/issues/41/comments": [{"user": {"login": "mallory"}, "body": MARKER}]},
            "not an autonomous merge",
        ),
        ({f"repos/{REPO}/issues/41/comments": []}, "not an autonomous merge"),
    ],
)
def test_a_revert_of_a_change_the_factory_did_not_merge_on_its_own_changes_nothing(change, action):
    api = FakeAPI(answers(**change))
    done = ev.demote(api, REPO, "main", revert_push(), window=900, now=NOW, run_url="u")
    assert [d["action"] for d in done] == [action]
    assert not any("statuses" in w[1] for w in api.writes)


def test_demote_twice_writes_once():
    record = autonomy.format_demotion(RECORD)
    already = [{"context": autonomy.DEMOTION_CONTEXT, "state": "failure", "description": record}]
    api = FakeAPI(answers(**{f"repos/{REPO}/commits/{GRANT_COMMIT}/statuses": already}))
    done = ev.demote(api, REPO, "main", revert_push(), window=900, now=NOW, run_url="u")
    assert [d["action"] for d in done] == ["already demoted"]
    assert not any("statuses" in w[1] for w in api.writes)


def test_a_push_without_a_revert_does_nothing():
    api = FakeAPI(answers())
    plain = [{"sha": "x", "message": "Add a page"}]
    assert ev.demote(api, REPO, "main", plain, 900, NOW, "u") == []
    assert api.writes == []


# --- incidents ------------------------------------------------------------------------------------


def incident(labels=("incident",), body="Caused-by: #41\n", created="2026-12-03T10:25:00Z"):
    return {"number": 50, "labels": [{"name": n} for n in labels], "body": body,
            "created_at": created, "pull_request": None}  # fmt: skip


def test_an_incident_naming_an_autonomous_merge_inside_the_window_demotes():
    api = FakeAPI(answers(**{f"repos/{REPO}/issues/50": incident(),
                             f"repos/{REPO}/pulls/41": pr()}))  # fmt: skip
    done = ev.incident(api, REPO, "main", 50, window=900, run_url="u")
    assert [d["action"] for d in done] == ["demoted"]


@pytest.mark.parametrize(
    "issue,action",
    [
        (incident(labels=()), "not an incident"),
        (incident(body="It broke after the update."), "names no pull request"),
        (incident(created="2026-12-03T12:00:00Z"), "outside the window"),
    ],
)
def test_an_incident_that_is_not_one_or_too_late_does_nothing(issue, action):
    api = FakeAPI(answers(**{f"repos/{REPO}/issues/50": issue, f"repos/{REPO}/pulls/41": pr()}))
    done = ev.incident(api, REPO, "main", 50, window=900, run_url="u")
    assert [d["action"] for d in done] == [action]
    assert not any("statuses" in w[1] for w in api.writes)


# --- recording a merge and the sampling audit -----------------------------------------------------


def test_the_merge_marker_round_trips():
    assert ev.parse_marker(MARKER) == {"class": "dependency-update", "tier": "low",
                                       "level": "merge", "grant": "2026-12-03T10:15Z"}  # fmt: skip
    assert ev.parse_marker("<!-- factory:autonomy merged class=x -->") is None


def test_record_merge_labels_the_pull_request_and_writes_the_marker():
    api = FakeAPI({})
    ev.record_merge(api, REPO, 41, "dependency-update", "low", "merge", "2026-12-03T10:15Z", "u")
    paths = [w[1] for w in api.writes]
    assert f"repos/{REPO}/issues/41/labels" in paths
    body = [w[2]["body"] for w in api.writes if w[1] == f"repos/{REPO}/issues/41/comments"][0]
    assert body.splitlines()[0] == MARKER


def merged_list(n, klass="dependency-update"):
    return [{"number": i, "pull_request": {"url": "x"},
             "labels": [{"name": "autonomy:merged"}, {"name": f"class:{klass}"}]}
            for i in range(1, n + 1)]  # fmt: skip


@pytest.mark.parametrize(
    "k,every,sampled", [(1, 2, False), (2, 2, True), (5, 5, True), (4, 5, False), (3, 1, True)]
)
def test_sampling_opens_one_audit_ticket_for_the_kth_merge(k, every, sampled):
    items = merged_list(k) + [{"number": 900, "labels": [{"name": "autonomy:merged"}]}]
    api = FakeAPI({f"repos/{REPO}/issues": items + merged_list(2, klass="docs")})
    result = ev.sample(api, REPO, k, "dependency-update", every, "u")
    assert (result["k"], result["sampled"]) == (k, sampled)
    issues = [w for w in api.writes if w[1] == f"repos/{REPO}/issues"]
    assert len(issues) == (1 if sampled else 0)
    if sampled:
        assert "autonomy:audit" in issues[0][2]["labels"]
        assert f"#{k}" in issues[0][2]["title"]


def test_the_audit_ticket_tells_the_reader_what_to_check():
    body = ev.audit_body(7, "dependency-update", 2, 2)
    for words in ("#7", "1 in 2", "release notes", "revert"):
        assert words in body


# --- the gh wrapper ------------------------------------------------------------------------------


def fake_run(stdout="", returncode=0, seen=None):
    import subprocess

    def run(cmd, capture_output, text):
        if seen is not None:
            seen.append(cmd)
        return subprocess.CompletedProcess(cmd, returncode, stdout, "an error from gh")

    return run


def test_gh_api_joins_the_pages_of_a_list(monkeypatch):
    seen = []
    monkeypatch.setattr(ev.subprocess, "run", fake_run("[1, 2]\n[3]\n", seen=seen))
    assert ev.gh_api("repos/o/r/issues?state=all") == [1, 2, 3]
    assert seen[0][:3] == ["gh", "api", "--paginate"]


def test_gh_api_returns_one_object_and_sends_list_fields_as_arrays(monkeypatch):
    seen = []
    monkeypatch.setattr(ev.subprocess, "run", fake_run('{"number": 5}', seen=seen))
    assert ev.gh_api("repos/o/r/issues", "POST", {"title": "t", "labels": ["a", "b"]}) == {
        "number": 5
    }
    assert "--paginate" not in seen[0]
    assert seen[0][-6:] == ["-f", "title=t", "-f", "labels[]=a", "-f", "labels[]=b"]


def test_gh_api_raises_when_gh_fails(monkeypatch):
    monkeypatch.setattr(ev.subprocess, "run", fake_run(returncode=1))
    with pytest.raises(RuntimeError):
        ev.gh_api("repos/o/r/commits")


def test_the_command_line_reads_the_pushed_commits_and_demotes(capsys):
    api = FakeAPI(
        answers(
            **{
                f"repos/{REPO}/compare/{'a' * 40}...{'b' * 40}": {
                    "commits": [
                        {"sha": "r" * 40, "commit": {"message": revert_push()[0]["message"]}}
                    ]
                }
            }
        )
    )
    argv = ["demote", "--repo", REPO, "--branch", "main", "--before", "a" * 40,
            "--after", "b" * 40, "--window", "15m", "--run-url", "u"]  # fmt: skip
    code = ev.main(argv, api=api, now=NOW)
    assert code == 0
    assert '"action": "demoted"' in capsys.readouterr().out


def test_the_merge_just_made_counts_even_when_the_label_list_has_not_caught_up():
    # Found live (run 47075568735): the issues list filtered by label did not yet show the pull
    # request labelled a second earlier, and the first autonomous merge counted as k=0.
    api = FakeAPI({f"repos/{REPO}/issues": merged_list(1)})  # lists #1 only, not #2
    result = ev.sample(api, REPO, 2, "dependency-update", 2, "u")
    assert (result["k"], result["sampled"]) == (2, True)
    api = FakeAPI({f"repos/{REPO}/issues": []})
    assert ev.sample(api, REPO, 7, "dependency-update", 5, "u")["k"] == 1


@pytest.mark.parametrize("k", [1, 2, 3, 11, 22])
def test_the_audit_text_uses_no_broken_ordinal(k):
    # Found live (ticket #118): "the 2th change".
    body = ev.audit_body(7, "dependency-update", k, 2)
    assert not re.search(r"\b\d+(st|nd|rd|th)\b", body)
    assert f"number {k}" in body
