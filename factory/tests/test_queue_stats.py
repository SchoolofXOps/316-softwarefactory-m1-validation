"""queue_stats.py: how many factory pull requests wait for a human, and for how long.

Queue depth: open pull requests from factory branches. Pickup delay: time from opening to the first
review or comment by a person who is not the author and not a bot. The work-in-progress check
refuses a new build when the depth reaches the limit.
"""

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import queue_stats as qs  # noqa: E402

NOW = "2026-11-29T12:00:00Z"


def pr(
    n,
    created,
    branch="factory/issue-1",
    draft=True,
    reviews=(),
    comments=(),
    author="app/github-actions",
):
    return {
        "number": n,
        "createdAt": created,
        "isDraft": draft,
        "headRefName": branch,
        "author": {"login": author},
        "reviews": [{"author": {"login": a}, "submittedAt": t} for a, t in reviews],
        "comments": [{"author": {"login": a}, "createdAt": t} for a, t in comments],
        "labels": [],
    }


def test_only_factory_branches_count_as_the_factory_queue():
    prs = [pr(1, "2026-11-29T10:00:00Z"), pr(2, "2026-11-29T10:00:00Z", branch="feature/x")]
    assert [p["number"] for p in qs.factory_prs(prs)] == [1]


def test_a_branch_that_merely_contains_factory_is_not_the_factory_queue():
    assert qs.factory_prs([pr(1, "2026-11-29T10:00:00Z", branch="my-factory/x")]) == []


def test_pickup_is_the_first_response_of_a_person_who_is_not_the_author_or_a_bot():
    p = pr(
        1,
        "2026-11-29T08:00:00Z",
        comments=[("github-actions", "2026-11-29T08:01:00Z"), ("dev", "2026-11-29T10:00:00Z")],
        reviews=[("dev2", "2026-11-29T11:00:00Z")],
    )
    assert qs.pickup_hours(p) == pytest.approx(2.0)


def test_the_authors_own_comments_and_bots_do_not_count():
    p = pr(
        1,
        "2026-11-29T08:00:00Z",
        author="dev",
        comments=[("dev", "2026-11-29T09:00:00Z"), ("some-app[bot]", "2026-11-29T09:30:00Z")],
    )
    assert qs.pickup_hours(p) is None


def test_summary_counts_waiting_and_picked_up_separately():
    prs = [
        pr(1, "2026-11-29T08:00:00Z", comments=[("dev", "2026-11-29T10:00:00Z")]),
        pr(2, "2026-11-29T06:00:00Z"),
        pr(3, "2026-11-29T09:00:00Z", draft=False, comments=[("dev", "2026-11-29T09:30:00Z")]),
        pr(4, "2026-11-29T09:00:00Z", branch="other"),
    ]
    s = qs.summarise(prs, NOW)
    assert s["queue_depth"] == 3 and s["drafts"] == 2
    assert s["waiting"] == 1 and s["oldest_waiting_hours"] == pytest.approx(6.0)
    assert s["pickup_hours"] == {
        "count": 2,
        "median": pytest.approx(1.25),
        "max": pytest.approx(2.0),
    }


def test_an_empty_queue_reports_zeros_and_no_median():
    s = qs.summarise([], NOW)
    assert s["queue_depth"] == 0 and s["pickup_hours"]["median"] is None
    assert s["oldest_waiting_hours"] is None


def test_wip_blocks_at_the_limit_not_after_it():
    prs = [pr(i, "2026-11-29T10:00:00Z") for i in range(3)]
    assert qs.wip_decision(prs, 3)["blocked"] is True
    assert qs.wip_decision(prs, 4)["blocked"] is False
    assert qs.wip_decision([], 1)["blocked"] is False


@pytest.mark.parametrize("value,expected", [("3", 3), (" 5 ", 5), ("", 5), (None, 5)])
def test_the_limit_is_a_positive_number_with_a_default(value, expected):
    assert qs.parse_limit(value) == expected


@pytest.mark.parametrize("value", ["0", "-1", "three", "2.5", "1e3"])
def test_a_garbled_limit_is_refused_not_guessed(value):
    with pytest.raises(ValueError):
        qs.parse_limit(value)


def fake_gh(tmp_path, payload):
    script = tmp_path / "gh"
    script.write_text("#!/bin/sh\ncat <<'EOF'\n" + json.dumps(payload) + "\nEOF\n")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"}


def run(args, env):
    script = Path(__file__).resolve().parents[1] / "queue_stats.py"
    return subprocess.run(
        [sys.executable, str(script), *args], capture_output=True, text=True, env=env
    )


def test_cli_wip_exit_codes_and_github_output(tmp_path):
    env = fake_gh(tmp_path, [pr(1, "2026-11-29T10:00:00Z"), pr(2, "2026-11-29T10:00:00Z")])
    out = tmp_path / "out.txt"
    blocked = run(["wip", "--repo", "o/r", "--limit", "2", "--github-output", str(out)], env)
    assert blocked.returncode == 1 and "blocked=true" in out.read_text()
    ok = run(["wip", "--repo", "o/r", "--limit", "3", "--github-output", str(out)], env)
    assert ok.returncode == 0 and "blocked=false" in out.read_text()


def test_cli_a_garbled_limit_is_a_usage_error(tmp_path):
    env = fake_gh(tmp_path, [])
    assert run(["wip", "--repo", "o/r", "--limit", "many"], env).returncode == 2


def test_cli_stats_prints_json(tmp_path):
    env = fake_gh(tmp_path, [pr(1, "2026-11-29T10:00:00Z")])
    done = run(["stats", "--repo", "o/r", "--now", NOW, "--json"], env)
    assert done.returncode == 0 and json.loads(done.stdout)["queue_depth"] == 1


def test_cli_a_gh_failure_fails_closed(tmp_path):
    bad = tmp_path / "gh"
    bad.write_text("#!/bin/sh\necho boom >&2\nexit 1\n")
    bad.chmod(bad.stat().st_mode | stat.S_IEXEC)
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"}
    assert run(["wip", "--repo", "o/r", "--limit", "3"], env).returncode == 2
