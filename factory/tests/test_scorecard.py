"""Module 11: the factory scorecard, from a snapshot of the GitHub API and the run records.

`fetch` (read-only `gh api` calls) turns the API's answers into a snapshot of numbers, dates and
ids; text such as pull request bodies is read there and dropped. `compute` works on the snapshot
only, so these tests need no network: the snapshots are built here.
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

FACTORY = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(FACTORY))
import scorecard  # noqa: E402

NOW = "2026-12-31T00:00:00Z"

BODY = """Closes #68

<!-- factory-evidence -->
## Factory evidence

| Item | Value |
|---|---|
| Issue | #68 (https://github.com/OWNER/REPO/issues/68) |
| Repair rounds used | 1 of 2 |
| Gates passed after the last round | yes |

### Agent attempts

| Round | Turns | Agent time (s) | Cost, client-side estimate (USD) | Denials | Hooks |
|---|---|---|---|---|---|
| 0 | 13 | 32.4 | 0.09 | 1 | pretool 0, stop 0 |
| 1 | 4 | 10.0 | 0.03 | 0 | pretool 0, stop 0 |
| Total | 17 | 42.4 | 0.12 | 1 | |
"""


def test_parse_evidence_reads_numbers_only():
    ev = scorecard.parse_evidence(BODY)
    assert ev == {
        "repair_rounds_used": 1,
        "gates_passed": True,
        "turns": 17,
        "agent_seconds": 42.4,
        "cost_reported_usd": 0.12,
    }
    assert scorecard.parse_evidence("no block here") is None
    odd = BODY.replace("| Total | 17 |", "| Total | not recorded |")
    assert scorecard.parse_evidence(odd)["turns"] is None


@pytest.mark.parametrize(
    ("body", "kind", "rounds"),
    [
        (
            "<!-- factory-implementer -->\n"
            "**Stopped after 2 repair rounds and handed to a person.**",
            "escalated",
            2,
        ),
        (
            "<!-- factory-implementer -->\n**Stopped: the holdout scenarios did not pass, so no "
            "pull request was opened.**",
            "holdout_failed",
            None,
        ),
        ("<!-- factory-implementer -->\n**A draft pull request is open:** https://x", None, None),
        ("**Stopped after 2 repair rounds** but no marker, written by a person", None, None),
    ],
)
def test_status_comments_are_read_by_their_fixed_first_words(body, kind, rounds):
    assert scorecard.parse_status_comment(body) == (
        None if kind is None else {"kind": kind, "rounds": rounds}
    )


def test_revert_detection_by_trailer_and_by_title():
    commits = [
        {
            "sha": "r1",
            "date": "2026-12-03T00:00:00Z",
            "message": 'Revert "Keep the cache (#75)" (#78)\n\nThis reverts commit abcdef1234.',
        },
        {"sha": "r2", "date": "2026-12-20T00:00:00Z", "message": 'Revert "Add seats left (#73)"'},
    ]
    assert scorecard.reverts_of(commits) == {
        "abcdef1234": "2026-12-03T00:00:00Z",
        "title:Add seats left (#73)": "2026-12-20T00:00:00Z",
    }


def pr(
    n,
    head,
    created,
    merged=None,
    closed=None,
    issue=None,
    evidence=None,
    reviews=(),
    rework=0,
    merge_sha=None,
    title=None,
    bot=False,
):
    return {
        "number": n,
        "title": title or f"PR {n}",
        "head": head,
        "bot": bot,
        "created_at": created,
        "merged_at": merged,
        "closed_at": closed or merged,
        "merge_commit_sha": merge_sha,
        "issue": issue,
        "evidence": evidence,
        "reviews": list(reviews),
        "rework_rounds": rework,
    }


def ev(rounds, passed=True, turns=10, cost=0.1):
    return {
        "repair_rounds_used": rounds,
        "gates_passed": passed,
        "turns": turns,
        "agent_seconds": 30.0,
        "cost_reported_usd": cost,
    }


def snapshot():
    return {
        "repository": "OWNER/REPO",
        "issues": {
            "1": "2026-12-01T00:00:00Z",
            "2": "2026-12-01T00:00:00Z",
            "3": "2026-12-01T00:00:00Z",
            "4": "2026-12-01T00:00:00Z",
        },
        "pulls": [
            # factory, first pass, merged after 1 day, deployed 2 hours later, reverted on day 3
            pr(
                10,
                "factory/issue-1",
                "2026-12-01T06:00:00Z",
                "2026-12-02T00:00:00Z",
                issue=1,
                evidence=ev(0),
                merge_sha="aaaa111122223333",
                title="One",
                reviews=[{"at": "2026-12-01T12:00:00Z", "bot": False}],
            ),
            # factory, needed a repair round, merged
            pr(
                11,
                "factory/issue-2",
                "2026-12-01T00:00:00Z",
                "2026-12-05T00:00:00Z",
                issue=2,
                evidence=ev(1, turns=20, cost=0.3),
                merge_sha="bbbb",
                rework=2,
                reviews=[
                    {"at": "2026-12-01T00:30:00Z", "bot": True},
                    {"at": "2026-12-02T00:00:00Z", "bot": False},
                ],
            ),
            # factory, first pass, closed unmerged
            pr(
                12,
                "factory/issue-3",
                "2026-12-02T00:00:00Z",
                closed="2026-12-03T00:00:00Z",
                issue=3,
                evidence=ev(0, turns=5, cost=0.05),
            ),
            # the deploy pull request for #10
            pr(
                13,
                "deliver/aaaa11112222",
                "2026-12-02T01:00:00Z",
                "2026-12-02T02:00:00Z",
                title="Deliver aaaa11112222 to the cluster",
                bot=True,
            ),
            # a person's pull request, still open
            pr(14, "fix/thing", "2026-12-10T00:00:00Z", rework=1),
        ],
        "escalations": [
            {"issue": 4, "kind": "escalated", "rounds": 2, "at": "2026-12-04T00:00:00Z"},
            {"issue": 4, "kind": "holdout_failed", "rounds": None, "at": "2026-12-06T00:00:00Z"},
        ],
        "reverts": {"aaaa111122223333": "2026-12-04T00:00:00Z"},
    }


def test_gate_first_pass_yield_counts_escalations_in_the_denominator():
    card = scorecard.compute(snapshot(), now=NOW)
    y = card["gate_first_pass_yield"]
    assert (y["passed_first_time"], y["runs_with_a_gate_result"]) == (2, 4)
    assert y["value"] == pytest.approx(0.5)


def test_review_wait_is_open_to_the_first_human_decision_by_group():
    card = scorecard.compute(snapshot(), now=NOW)
    factory = card["review_wait_hours"]["factory"]
    # #10: 6 h to a person's review; #11: the bot review does not count, 24 h; #12: closed at 24 h
    assert factory["n"] == 3 and factory["median"] == pytest.approx(24.0)
    assert card["review_wait_hours"]["deploy"]["median"] == pytest.approx(1.0)
    assert card["review_wait_hours"]["people"]["still_waiting"] == 1


def test_rework_rounds_and_lead_time():
    card = scorecard.compute(snapshot(), now=NOW)
    # Rework (Module 8) also runs on pull requests that people open, so every group is counted.
    assert card["rework_rounds"]["total"] == 3 and card["rework_rounds"]["prs"] == 5
    assert card["rework_rounds"]["by_group"]["factory"] == 2
    assert card["rework_rounds"]["by_group"]["people"] == 1
    lead = card["lead_time_hours"]
    assert lead["ticket_to_merge"]["n"] == 2
    assert lead["ticket_to_merge"]["median"] == pytest.approx((24 + 96) / 2)
    assert lead["ticket_to_release"]["n"] == 1
    assert lead["ticket_to_release"]["median"] == pytest.approx(26.0)


def test_reverts_after_7_and_30_days_only_count_changes_old_enough_to_tell():
    card = scorecard.compute(snapshot(), now=NOW)
    r7 = card["reverts"]["within_7_days"]
    assert (r7["reverted"], r7["merged_long_enough_ago"]) == (1, 3)
    r30 = card["reverts"]["within_30_days"]
    assert r30["merged_long_enough_ago"] == 0 and r30["value"] is None
    early = scorecard.compute(snapshot(), now="2026-12-06T00:00:00Z")
    assert early["reverts"]["within_7_days"]["merged_long_enough_ago"] == 0


def test_reverted_so_far_counts_every_merged_change_whatever_its_age():
    early = scorecard.compute(snapshot(), now="2026-12-06T00:00:00Z")
    so_far = early["reverts"]["so_far"]
    assert (so_far["reverted"], so_far["merged"]) == (1, 3)
    assert "Reverted so far" in scorecard.render(early)


def test_usage_per_merged_pr_includes_the_runs_that_did_not_merge():
    card = scorecard.compute(snapshot(), now=NOW)
    u = card["usage_per_merged_pr"]
    assert u["merged_factory_prs"] == 2
    assert u["turns"] == pytest.approx((10 + 20 + 5) / 2)
    assert u["cost_reported_usd"] == pytest.approx((0.1 + 0.3 + 0.05) / 2)
    assert u["runs_without_a_usage_record"] == 2  # the escalations left none


def test_run_records_add_tokens(tmp_path):
    snap = snapshot()
    snap["records"] = [
        {"ticket": 1, "outcome": "pr_ready", "totals": {"tokens": {"total": 5000}, "turns": 10}},
        {
            "ticket": 4,
            "outcome": "gates_failed",
            "totals": {"tokens": {"total": 9000}, "turns": 30},
        },
    ]
    u = scorecard.compute(snap, now=NOW)["usage_per_merged_pr"]
    assert u["tokens_from_run_records"] == pytest.approx(14000 / 2)


def test_small_samples_are_marked_and_empty_ones_are_none():
    card = scorecard.compute(
        {"repository": "OWNER/REPO", "pulls": [], "issues": {}, "escalations": [], "reverts": {}},
        now=NOW,
    )
    assert card["gate_first_pass_yield"]["value"] is None
    text = scorecard.render(scorecard.compute(snapshot(), now=NOW))
    assert "small sample" in text
    assert "| Gate first-pass yield |" in text


def test_report_cli_reads_a_snapshot_file(tmp_path):
    path = tmp_path / "snap.json"
    path.write_text(json.dumps(snapshot()))
    done = subprocess.run(
        [
            sys.executable,
            "-I",
            str(FACTORY / "scorecard.py"),
            "report",
            "--snapshot",
            str(path),
            "--now",
            NOW,
            "--json",
            str(tmp_path / "card.json"),
        ],
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stderr
    assert "Review wait" in done.stdout
    assert json.loads((tmp_path / "card.json").read_text())["repository"] == "OWNER/REPO"


def test_fetch_only_reads():
    source = (FACTORY / "scorecard.py").read_text()
    assert "--method" not in source and "-X" not in source.replace("-X ", "")
    for verb in ("POST", "PATCH", "PUT", "DELETE"):
        assert f'"{verb}"' not in source


# --- a factory pull request is one the factory opened, in this repository (review L7) -----------


def api_pull(number, head_ref, head_repo, login, user_type="Bot", body=BODY):
    return {
        "number": number,
        "title": f"PR {number}",
        "head": {"ref": head_ref, "repo": {"full_name": head_repo} if head_repo else None},
        "user": {"login": login, "type": user_type},
        "created_at": "2026-12-01T00:00:00Z",
        "merged_at": "2026-12-02T00:00:00Z",
        "closed_at": "2026-12-02T00:00:00Z",
        "merge_commit_sha": "a" * 40,
        "body": body,
    }


def fake_gh(pulls):
    def gh(path):
        if "/pulls?" in path:
            return pulls
        if path.endswith(f"repos/{'OWNER/REPO'}"):
            return [{"default_branch": "main"}]
        return []

    return gh


def fetched(monkeypatch, pulls):
    monkeypatch.setattr(scorecard, "gh", fake_gh(pulls))
    return scorecard.fetch("OWNER/REPO")


def test_l7_a_pull_request_from_a_fork_on_a_factory_branch_name_is_not_a_factory_pull_request(
    monkeypatch,
):
    real = api_pull(10, "factory/issue-1", "OWNER/REPO", "github-actions[bot]")
    forged = api_pull(11, "factory/issue-2", "someone/REPO", "someone", "User")
    deleted_fork = api_pull(12, "factory/issue-3", None, "someone", "User")
    by_person = api_pull(13, "factory/issue-4", "OWNER/REPO", "a-person", "User")
    snap = fetched(monkeypatch, [real, forged, deleted_fork, by_person])
    groups = {p["number"]: scorecard.group_of(p) for p in snap["pulls"]}
    assert groups == {10: "factory", 11: "people", 12: "people", 13: "people"}
    forged_row = next(p for p in snap["pulls"] if p["number"] == 11)
    assert forged_row["evidence"] is None  # its body was not read as an evidence block


def test_l7_the_forged_pull_request_leaves_the_factory_numbers_unchanged(monkeypatch):
    real = api_pull(10, "factory/issue-1", "OWNER/REPO", "github-actions[bot]")
    forged = api_pull(11, "factory/issue-2", "someone/REPO", "someone", "User")
    alone = scorecard.compute(fetched(monkeypatch, [real]), now=NOW)
    both = scorecard.compute(fetched(monkeypatch, [real, forged]), now=NOW)
    for name in ("gate_first_pass_yield", "lead_time_hours", "usage_per_merged_pr"):
        assert alone[name] == both[name], name
    assert alone["review_wait_hours"]["factory"] == both["review_wait_hours"]["factory"]
    assert (
        alone["rework_rounds"]["by_group"]["factory"]
        == both["rework_rounds"]["by_group"]["factory"]
    )
