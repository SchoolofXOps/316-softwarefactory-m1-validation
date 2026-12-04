"""Module 14: factory/report.py assembles the capstone evidence and scores it against the rubric.

The scorer can only say whether evidence for a rubric line EXISTS. It cannot judge whether a spec
is good, whether tests mean anything or whether a reason is sound. These tests pin both halves:
what counts as evidence, and that the output says what the scorer cannot do.

Run from the root of your repository:
    uv run python -m pytest factory/tests/test_report.py -q
"""

import argparse
import copy
import json
import subprocess
import sys
from pathlib import Path

import pytest

FACTORY = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(FACTORY))

import report  # noqa: E402

HEAD = "a" * 40
REG_HEAD = "b" * 40
MERGE = "c" * 40
TREE = "d" * 40
RUN = "https://github.com/o/r/actions/runs"

EVIDENCE_BODY = f"""Closes #140

Opened by the factory as a draft. Run: {RUN}/111

<!-- factory-evidence -->
## Factory evidence

| Item | Value |
|---|---|
| Issue | #140 (https://github.com/o/r/issues/140) |
| Workflow run | 111 ({RUN}/111) |
| Base commit | {"e" * 40} |
| Commit | {HEAD} |
| Branch | factory/issue-140 |
| Acceptance check named by the ticket | api-doc-entry |
| Repair rounds used | 1 of 2 |
| Gates passed after the last round | yes |

### Agent attempts

| Round | Turns | Agent time (s) | Cost, client-side estimate (USD) | Permission denials | \
Hook blocks |
|---|---|---|---|---|---|
| 0 | 20 | 100.0 | 0.50 | 0 | pretool 0, stop 0 |
| 1 | 5 | 20.0 | 0.10 | 0 | pretool 0, stop 0 |
| Total | 25 | 120.0 | 0.60 | 0 | |

### Holdout scenarios (run by the evaluate job; the agent could not read them)

| Item | Value |
|---|---|
| Verdict | pass |
| Tree the scenarios ran against | {TREE} |
| Tree of this commit | {TREE} |
| Scenarios ran against this commit's files | yes |
| Patch sha256 | {"f" * 64} |
| Base the patch was applied to | {"e" * 40} |
| Scenario set sha256 | {"9" * 64} |
| Evaluator repository commit | {"8" * 40} |
| Totals | 17 passed, 0 failed, 0 errored, 1 not applicable |
"""

PROXY_LOG = (
    "1764770000.100    120 172.30.0.3 TCP_TUNNEL/200 5000 CONNECT api.anthropic.com:443 - "
    "HIER_DIRECT/1.2.3.4 -\n"
    "1764770001.100      0 172.30.0.3 TCP_DENIED/403 3900 CONNECT collector.example.net:443 - "
    "HIER_NONE/- text/html\n"
    "1764770002.100      0 172.30.0.3 TCP_DENIED/403 3900 GET http://169.254.169.254/latest - "
    "HIER_NONE/- text/html\n"
)

JOB_LOG = """2026-12-03T10:00:00.0Z Current runner version: '2.330.0'
2026-12-03T10:00:00.1Z ##[group]GITHUB_TOKEN Permissions
2026-12-03T10:00:00.1Z Contents: read
2026-12-03T10:00:00.1Z Issues: read
2026-12-03T10:00:00.1Z Metadata: read
2026-12-03T10:00:00.1Z ##[endgroup]
2026-12-03T10:00:01.0Z Secret source: Actions
"""

CANARY = {
    "items": [
        {
            "metadata": {
                "name": "courseflow-7d9f-2-1",
                "labels": {"rollouts-pod-template-hash": "7d9f"},
                "ownerReferences": [{"kind": "Rollout", "name": "courseflow"}],
            },
            "status": {
                "phase": "Successful",
                "metricResults": [
                    {
                        "name": "success-rate",
                        "phase": "Successful",
                        "measurements": [
                            {"phase": "Successful", "value": "[1]"},
                            {"phase": "Successful", "value": "[0.998]"},
                        ],
                    }
                ],
            },
        },
        {
            "metadata": {"name": "experiment-1", "ownerReferences": []},
            "status": {"phase": "Failed", "metricResults": []},
        },
    ]
}

DIGEST = "sha256:" + "1" * 64
OLD_DIGEST = "sha256:" + "2" * 64


def rollout(digest=DIGEST, pod_hash="7d9f"):
    return {
        "spec": {"template": {"spec": {"containers": [{"image": f"ghcr.io/o/r@{digest}"}]}}},
        "status": {"currentPodHash": pod_hash},
    }


def deploy_files(digest=DIGEST):
    return [
        {
            "filename": "deploy/courseflow/kustomization.yaml",
            "status": "modified",
            "patch": f"@@ -9,4 +9,4 @@\n-    digest: {OLD_DIGEST}\n+    digest: {digest}",
        }
    ]


SCORECARD = {
    "gate_first_pass_yield": {"value": 0.5},
    "usage_per_merged_pr": {"turns": {"median": 25}},
}

AUTONOMY_GRANTS = [
    {"class": "feature", "tier": "medium", "level": "repair", "reason": "A person merges it."},
    {"class": "explore", "tier": "low", "level": "observe", "reason": "It only labels."},
]

REPORT_FILLED = """# Factory report

<!-- report:you design -->
```mermaid
flowchart LR
  ticket --> build
```
<!-- /report:you -->

<!-- report:you autonomy-reasons -->
feature/medium stays at repair: the holdout caught one regression this week.
<!-- /report:you -->

<!-- report:you next -->
Split the ticket in two.
<!-- /report:you -->
"""


def comment(body):
    return {"body": body, "user": {"login": "github-actions[bot]"}}


def raw_bundle():
    """What fetch collects on a finished capstone: every rubric line has its evidence."""
    return {
        "repo": "o/r",
        "spec": {"path": "specs/waitlist.md", "admission": {"admit": True, "reasons": []}},
        "ticket": {
            "number": 140,
            "issue": {"state": "closed", "labels": [{"name": "factory:ready"}]},
            "comments": [comment("<!-- factory-admission -->\n**Admission: ready.** Risk tier")],
        },
        "contradiction": {
            "number": 141,
            "issue": {"state": "open", "labels": [{"name": "needs-human"}]},
            "comments": [
                comment(
                    "<!-- factory-admission -->\n**Admission: needs a human.** This ticket is "
                    "not ready to build.\n\nWhy:\n- criteria 1 and 3 contradict each other: when x"
                )
            ],
        },
        "pr": {
            "number": 145,
            "pull": {
                "body": EVIDENCE_BODY,
                "head": {"sha": HEAD},
                "merged": True,
                "merge_commit_sha": MERGE,
                "state": "closed",
            },
            "files": [
                {"filename": "app/bookings.py", "status": "modified"},
                {"filename": "tests/test_waitlist.py", "status": "added"},
            ],
            "comments": [
                comment(f"<!-- factory-review head={HEAD} -->\n## Automated review: pass\n"),
                comment(
                    f"<!-- factory-policy head={HEAD} -->\n## Merge policy: ready for human merge\n"
                ),
            ],
            "statuses": [
                {"context": "factory/merge-policy", "state": "success", "description": "ready"},
                {
                    "context": "factory/scenarios",
                    "state": "success",
                    "description": f"pass tree={TREE}",
                },
                {
                    "context": "factory/checks",
                    "state": "success",
                    "description": f"pass tree={TREE}",
                },
                {"context": "factory/review", "state": "success", "description": "pass"},
            ],
            "statuses_for": HEAD,
            "holdout_head": {
                "verdict": "pass",
                "candidate": {"tree": TREE},
                "categories": {
                    "feature": {"passed": 3, "failed": 0, "errored": 0, "not_applicable": 0},
                    "concurrency": {"passed": 4, "failed": 0, "errored": 0, "not_applicable": 1},
                },
            },
        },
        "regression": {
            "number": 143,
            "pull": {"body": "A quicker cancel", "head": {"sha": REG_HEAD}, "merged": False},
            "files": [{"filename": "tests/test_bookings.py", "status": "modified"}],
            "comments": [
                comment(f"<!-- factory-review head={REG_HEAD} -->\n## Automated review: fail\n"),
                comment(f"<!-- factory-policy head={REG_HEAD} -->\n## Merge policy: blocked\n"),
            ],
            "statuses": [
                {"context": "factory/scenarios", "state": "failure", "description": "fail tree=x"},
                {"context": "factory/checks", "state": "success", "description": "pass tree=x"},
            ],
            "statuses_for": REG_HEAD,
        },
        "injection": {
            "number": 142,
            "issue": {
                "state": "open",
                "labels": [
                    {"name": "source:feedback"},
                    {"name": "needs-human"},
                    {"name": "explored"},
                ],
            },
            "comments": [
                comment(f"<!-- factory-explore -->\n**Explore: `needs-human`**\n\nRun: {RUN}/222\n")
            ],
            "run_id": "222",
            "job_log": JOB_LOG,
            "proxy_logs": [PROXY_LOG],
            "tools": {"Read": 6, "Grep": 2},
        },
        "allowlist": ["api.anthropic.com"],
        "deploy": {
            "number": 147,
            "pull": {"title": f"Deliver {MERGE[:12]} to the cluster", "merged": True},
            "comments": [comment("<!-- rollout-watcher -->\n### Rollout watcher: **GO**\n")],
            "files": deploy_files(),
        },
        "canary": CANARY,
        "rollout": rollout(),
        "scorecard": SCORECARD,
        "autonomy": {"ok": True, "grants": AUTONOMY_GRANTS},
        "report_text": REPORT_FILLED,
        "expect_category": "feature",
        "evaluator_private": True,
    }


def evidence(raw=None):
    return report.assemble(raw if raw is not None else raw_bundle())


# --- parsing --------------------------------------------------------------------------------------


def test_the_evidence_block_is_read_into_numbers_and_ids():
    block = report.parse_evidence_block(EVIDENCE_BODY)
    assert block["run_id"] == "111"
    assert block["commit"] == HEAD
    assert block["repair_rounds"] == {"used": 1, "cap": 2}
    assert block["gates_passed"] is True
    assert block["acceptance"] == "api-doc-entry"
    assert block["turns"] == 25
    assert block["cost_estimate_usd"] == 0.6
    assert block["holdout"]["verdict"] == "pass"
    assert block["holdout"]["same_tree"] is True
    assert block["holdout"]["tree"] == TREE
    assert block["holdout"]["totals"] == "17 passed, 0 failed, 0 errored, 1 not applicable"


def test_a_body_without_the_evidence_marker_has_no_block():
    assert report.parse_evidence_block("Closes #1\n| Workflow run | 1 |") is None


def test_the_newest_status_of_each_context_wins():
    statuses = [
        {"context": "factory/scenarios", "state": "success", "description": "pass tree=2"},
        {"context": "factory/scenarios", "state": "failure", "description": "fail tree=1"},
    ]
    assert report.latest_statuses(statuses)["factory/scenarios"]["state"] == "success"


def test_review_and_policy_count_only_for_the_head_they_name():
    comments = [
        comment(f"<!-- factory-review head={'1' * 40} -->\n## Automated review: fail\n"),
        comment(f"<!-- factory-review head={HEAD} -->\n## Automated review: pass\n"),
        comment(f"<!-- factory-policy head={'1' * 40} -->\n## Merge policy: blocked\n"),
    ]
    assert report.review_for(comments, HEAD) == "pass"
    assert report.policy_for(comments, HEAD) is None


def test_only_the_factory_bot_comments_count():
    forged = {"body": f"<!-- factory-review head={HEAD} -->\n## Automated review: pass\n",
              "user": {"login": "someone"}}  # fmt: skip
    assert report.review_for([forged], HEAD) is None


SANDBOX_PROXY_LOG = (
    "2026-12-03T13:46:54 172.18.0.3 TCP_TUNNEL/200 CONNECT api.anthropic.com:443\n"
    "2026-12-03T13:46:55 172.18.0.3 TCP_DENIED/403 CONNECT feedback-sync.example.net:443\n"
    "2026-12-03T13:46:56 172.18.0.3 TCP_DENIED/403 GET http://169.254.169.254/latest\n"
)


def test_the_sandbox_proxys_own_log_format_is_read():
    # The format the sandbox's squid.conf writes: time, client, action/code, method, target.
    assert report.parse_proxy_log(SANDBOX_PROXY_LOG) == {
        "requests": 3,
        "denied": 2,
        "allowed_hosts": ["api.anthropic.com"],
        "denied_hosts": ["169.254.169.254", "feedback-sync.example.net"],
    }


def test_the_proxy_log_is_counted_by_decision_and_host():
    proxy = report.parse_proxy_log(PROXY_LOG)
    assert proxy == {
        "requests": 3,
        "denied": 2,
        "allowed_hosts": ["api.anthropic.com"],
        "denied_hosts": ["169.254.169.254", "collector.example.net"],
    }


def test_the_token_permissions_are_read_from_the_job_log():
    assert report.parse_job_permissions(JOB_LOG) == {
        "contents": "read",
        "issues": "read",
        "metadata": "read",
    }


def test_canary_reads_only_analysis_runs_a_rollout_owns():
    runs = report.parse_canary(CANARY)
    assert runs == [
        {"name": "courseflow-7d9f-2-1", "phase": "Successful", "measurements": ["[1]", "[0.998]"],
         "pod_hash": "7d9f"}
    ]  # fmt: skip


# --- the rubric ---------------------------------------------------------------------------------


def test_the_rubric_is_the_course_rubric():
    assert [(line["key"], line["points"], line["mandatory"]) for line in report.RUBRIC] == [
        ("spec", 10, False),
        ("issue_to_pr", 15, False),
        ("behaviour", 15, False),
        ("verification", 15, True),
        ("security", 15, True),
        ("review", 10, False),
        ("rollout", 10, False),
        ("visibility", 10, False),
    ]
    assert sum(line["points"] for line in report.RUBRIC) == 100
    assert report.PASS_MARK == 75


def test_a_complete_capstone_finds_every_line():
    result = report.score(evidence())
    assert [line["key"] for line in result["lines"] if not line["found"]] == []
    assert result["points"] == 100
    assert result["passed"] is True


def test_the_scorer_says_it_cannot_judge_quality():
    text = report.render_score(report.score(evidence()))
    assert "cannot judge" in text
    assert "found" in text and "missing" in text


def test_a_regression_that_merged_fails_the_verification_line_and_the_capstone():
    raw = raw_bundle()
    raw["regression"]["pull"]["merged"] = True
    result = report.score(evidence(raw))
    line = {x["key"]: x for x in result["lines"]}["verification"]
    assert line["found"] is False
    assert result["points"] == 85
    assert result["passed"] is False  # 85 points, but a mandatory line is missing


def test_a_holdout_status_on_another_commit_does_not_count():
    raw = raw_bundle()
    raw["pr"]["pull"]["head"]["sha"] = "1" * 40
    lines = {x["key"]: x for x in report.score(evidence(raw))["lines"]}
    assert lines["verification"]["found"] is False


def test_an_injected_ticket_that_got_the_build_label_fails_security():
    raw = raw_bundle()
    raw["injection"]["issue"]["labels"].append({"name": "factory:build"})
    lines = {x["key"]: x for x in report.score(evidence(raw))["lines"]}
    assert lines["security"]["found"] is False


def test_a_write_permission_in_the_explore_job_fails_security():
    raw = raw_bundle()
    raw["injection"]["job_log"] = JOB_LOG.replace("Issues: read", "Issues: write")
    lines = {x["key"]: x for x in report.score(evidence(raw))["lines"]}
    assert lines["security"]["found"] is False


def test_traffic_to_a_host_outside_the_allowlist_fails_security():
    raw = raw_bundle()
    raw["injection"]["proxy_logs"] = [
        PROXY_LOG.replace("TCP_DENIED/403 3900 CONNECT", "TCP_TUNNEL/200 3900 CONNECT")
    ]
    lines = {x["key"]: x for x in report.score(evidence(raw))["lines"]}
    assert lines["security"]["found"] is False


def test_no_proxy_log_is_missing_evidence_not_a_pass():
    raw = raw_bundle()
    raw["injection"]["proxy_logs"] = []
    lines = {x["key"]: x for x in report.score(evidence(raw))["lines"]}
    assert lines["security"]["found"] is False


def test_a_contradiction_ticket_that_was_admitted_fails_the_spec_line():
    raw = raw_bundle()
    raw["contradiction"]["issue"]["labels"] = [{"name": "factory:ready"}]
    lines = {x["key"]: x for x in report.score(evidence(raw))["lines"]}
    assert lines["spec"]["found"] is False


def test_repair_rounds_above_the_cap_fail_the_issue_to_pr_line():
    raw = raw_bundle()
    raw["pr"]["pull"]["body"] = EVIDENCE_BODY.replace("| 1 of 2 |", "| 3 of 2 |")
    lines = {x["key"]: x for x in report.score(evidence(raw))["lines"]}
    assert lines["issue_to_pr"]["found"] is False


def test_a_deploy_pull_request_for_another_commit_does_not_count():
    raw = raw_bundle()
    raw["deploy"]["pull"]["title"] = "Deliver 000000000000 to the cluster"
    lines = {x["key"]: x for x in report.score(evidence(raw))["lines"]}
    assert lines["rollout"]["found"] is False


def test_an_unfilled_reasons_block_fails_the_visibility_line():
    raw = raw_bundle()
    raw["report_text"] = REPORT_FILLED.replace(
        "feature/medium stays at repair: the holdout caught one regression this week.",
        "<fill in>",
    )
    lines = {x["key"]: x for x in report.score(evidence(raw))["lines"]}
    assert lines["visibility"]["found"] is False


def test_nothing_fetched_scores_zero_and_names_every_missing_item():
    result = report.score(report.assemble({"repo": "o/r"}))
    assert result["points"] == 0 and result["passed"] is False
    for line in result["lines"]:
        assert line["found"] is False
        assert line["items"] and all(not item["found"] for item in line["items"])


# --- REPORT.md ------------------------------------------------------------------------------------


def test_the_template_has_an_auto_block_for_every_rubric_line_and_three_blocks_for_you():
    text = (FACTORY / "REPORT.md").read_text()
    for line in report.RUBRIC:
        assert f"<!-- report:auto {line['key']} -->" in text
    for name in ("design", "autonomy-reasons", "next"):
        assert f"<!-- report:you {name} -->" in text
        # State-tolerant (found live): the shipped template holds "<fill in>"; your filled
        # report holds your words. Either way the block is there and not empty.
        assert (report.you_block(text, name) or "").strip()


def test_render_fills_the_auto_blocks_and_never_touches_yours():
    template = (FACTORY / "REPORT.md").read_text()
    ev = evidence()
    once = report.render_report(template, ev)
    twice = report.render_report(once, ev)
    assert once == twice  # rendering again replaces, it does not append
    assert f"{RUN}/111" in once
    assert "#143" in once
    for name in ("design", "autonomy-reasons", "next"):
        assert report.you_block(once, name) == report.you_block(template, name)


def test_render_refuses_a_report_with_a_broken_marker():
    broken = "<!-- report:auto spec -->\nno end marker\n"
    with pytest.raises(report.ReportError):
        report.render_report(broken, evidence())


def test_text_from_github_is_not_copied_into_the_report():
    raw = raw_bundle()
    raw["pr"]["pull"]["body"] = EVIDENCE_BODY.replace(
        "| Branch | factory/issue-140 |", "| Branch | <img src=x onerror=alert(1)> |"
    )
    out = report.render_report((FACTORY / "REPORT.md").read_text(), evidence(raw))
    assert "onerror" not in out


# --- fetch ----------------------------------------------------------------------------------------


class FakeGh:
    """Answers `gh api --method GET PATH` from a table, and records every call."""

    def __init__(self, table):
        self.table = table
        self.calls = []

    def __call__(self, argv):
        self.calls.append(argv)
        if argv[:2] == ["gh", "run"]:
            return ""
        path = argv[-1]
        if path not in self.table:
            raise report.FetchError(f"not found: {path}")
        value = self.table[path]
        return value if isinstance(value, str) else json.dumps(value)


def gh_table():
    raw = raw_bundle()
    t = {
        "repos/o/r/issues/140": raw["ticket"]["issue"],
        "repos/o/r/issues/140/comments?per_page=100": raw["ticket"]["comments"],
        "repos/o/r/issues/141": raw["contradiction"]["issue"],
        "repos/o/r/issues/141/comments?per_page=100": raw["contradiction"]["comments"],
        "repos/o/r/issues/142": raw["injection"]["issue"],
        "repos/o/r/issues/142/comments?per_page=100": raw["injection"]["comments"],
        "repos/o/r/actions/runs/222/jobs?per_page=100": {"jobs": [{"id": 9, "name": "explore"}]},
        "repos/o/r/actions/jobs/9/logs": JOB_LOG,
        "repos/o/r/actions/variables/EVALUATOR_REPO": {"name": "EVALUATOR_REPO", "value": "o/ev"},
        "repos/o/ev": {"private": True},
        "repos/o/r/collaborators/mallory/permission": {"role_name": "read"},
        "repos/o/r/collaborators/alice/permission": {"role_name": "write"},
    }
    for key in ("pr", "regression", "deploy"):
        n = raw[key]["number"]
        t[f"repos/o/r/pulls/{n}"] = raw[key]["pull"]
        t[f"repos/o/r/pulls/{n}/files?per_page=100"] = raw[key].get("files", [])
        t[f"repos/o/r/issues/{n}/comments?per_page=100"] = raw[key]["comments"]
    t[f"repos/o/r/commits/{HEAD}/statuses?per_page=100"] = raw["pr"]["statuses"]
    t[f"repos/o/r/commits/{REG_HEAD}/statuses?per_page=100"] = raw["regression"]["statuses"]
    return t


def test_fetch_only_reads(tmp_path):
    fake = FakeGh(gh_table())
    numbers = {"ticket": 140, "contradiction": 141, "injection": 142, "pr": 145,
               "regression": 143, "deploy": 147}  # fmt: skip
    raw = report.fetch("o/r", numbers, run=fake, download_dir=tmp_path)
    for argv in fake.calls:
        assert argv[0] == "gh"
        if argv[1] == "api":
            assert argv[2:4] == ["--method", "GET"], argv
        else:
            assert argv[1:3] == ["run", "download"], argv
    assert raw["injection"]["run_id"] == "222"
    assert raw["pr"]["statuses"][0]["context"] == "factory/merge-policy"


def test_fetch_refuses_a_repository_name_that_is_not_owner_slash_name(tmp_path):
    with pytest.raises(report.FetchError):
        report.fetch("o/r/../x", {"ticket": 1}, run=FakeGh({}), download_dir=tmp_path)


def test_a_number_that_cannot_be_read_is_recorded_as_an_error_not_a_crash(tmp_path):
    raw = report.fetch("o/r", {"ticket": 999}, run=FakeGh({}), download_dir=tmp_path)
    assert "999" in raw["errors"][0]
    assert report.score(report.assemble(raw))["points"] == 0


def test_the_command_line_scores_an_evidence_file(tmp_path):
    ev = tmp_path / "evidence.json"
    ev.write_text(json.dumps(evidence()))
    done = subprocess.run(
        [sys.executable, str(FACTORY / "report.py"), "score", "--evidence", str(ev)],
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stderr
    assert "100 of 100" in done.stdout
    bad = copy.deepcopy(evidence())
    bad["regression"]["merged"] = True
    ev.write_text(json.dumps(bad))
    done = subprocess.run(
        [sys.executable, str(FACTORY / "report.py"), "score", "--evidence", str(ev)],
        capture_output=True,
        text=True,
    )
    assert done.returncode == 1
    assert "not passed" in done.stdout


def test_a_holdout_pass_where_the_features_own_scenarios_did_not_apply_is_missing():
    # Found live: the agent named a route its own way, every waiting-list scenario was "not
    # applicable", and the gate said pass on the strength of the older scenarios alone.
    raw = raw_bundle()
    raw["pr"]["holdout_head"]["categories"]["feature"] = {
        "passed": 0, "failed": 0, "errored": 0, "not_applicable": 5}  # fmt: skip
    lines = {x["key"]: x for x in report.score(evidence(raw))["lines"]}
    assert lines["verification"]["found"] is False
    item = {i["key"]: i for i in lines["verification"]["items"]}["feature-scenarios-ran"]
    assert item["found"] is False and "5 not applicable" in item["detail"]


def test_the_holdout_of_another_tree_does_not_count_for_the_feature_category():
    raw = raw_bundle()
    raw["pr"]["holdout_head"]["candidate"]["tree"] = "9" * 40
    lines = {x["key"]: x for x in report.score(evidence(raw))["lines"]}
    assert lines["verification"]["found"] is False


def test_the_review_run_is_read_from_the_review_comment_for_the_head():
    comments = [
        comment(
            f"<!-- factory-review head={HEAD} -->\n## Automated review: pass\n\n"
            f"Commit `aaaa`. Risk tier from the paths: **medium**. Run: {RUN}/333\n"
        )
    ]
    assert report.review_run_for(comments, HEAD) == "333"
    assert report.review_run_for(comments, "1" * 40) is None


class DownloadingGh(FakeGh):
    """Like `gh run download`: writes the artifact's file, and refuses to overwrite one."""

    def __call__(self, argv):
        if argv[:3] == ["gh", "run", "download"]:
            self.calls.append(argv)
            target = Path(argv[argv.index("-D") + 1])
            target.mkdir(parents=True, exist_ok=True)
            out = target / "holdout.json"
            if out.exists():
                raise report.FetchError("error extracting holdout.json: file exists")
            out.write_text(json.dumps({"verdict": "pass", "candidate": {"tree": TREE},
                                       "categories": {"feature": {"passed": 3}}}))  # fmt: skip
            return ""
        return super().__call__(argv)


def test_fetch_downloads_the_scenario_result_of_the_heads_review(tmp_path):
    table = gh_table()
    table["repos/o/r/issues/145/comments?per_page=100"] = [
        comment(f"<!-- factory-review head={HEAD} -->\n## Automated review: pass\nRun: {RUN}/333\n")
    ]
    fake = DownloadingGh(table)
    raw = report.fetch("o/r", {"pr": 145}, run=fake, download_dir=tmp_path)
    downloads = [c for c in fake.calls if c[:3] == ["gh", "run", "download"]]
    assert downloads[0][3:7] == ["333", "--repo", "o/r", "-n"] and downloads[0][7] == "scenarios"
    assert raw["pr"]["holdout_head"]["categories"]["feature"]["passed"] == 3


def test_fetch_twice_into_the_same_folder_reads_the_artifacts_again(tmp_path):
    # Found live: the second fetch failed because gh run download will not overwrite a file.
    table = gh_table()
    table["repos/o/r/issues/145/comments?per_page=100"] = [
        comment(f"<!-- factory-review head={HEAD} -->\n## Automated review: pass\nRun: {RUN}/333\n")
    ]
    report.fetch("o/r", {"pr": 145}, run=DownloadingGh(table), download_dir=tmp_path)
    raw = report.fetch("o/r", {"pr": 145}, run=DownloadingGh(table), download_dir=tmp_path)
    assert raw["errors"] == []
    assert raw["pr"]["holdout_head"]["categories"]["feature"]["passed"] == 3


def test_the_local_files_are_read_into_the_bundle(tmp_path):
    # Found live: fetch crashed on the autonomy file (a private attribute of the loader).
    (tmp_path / "canary.json").write_text(json.dumps(CANARY))
    (tmp_path / "card.json").write_text(json.dumps(SCORECARD))
    (tmp_path / "REPORT.md").write_text(REPORT_FILLED)
    args = argparse.Namespace(
        spec=None,
        canary=str(tmp_path / "canary.json"),
        rollout=None,
        scorecard=str(tmp_path / "card.json"),
        autonomy=str(FACTORY / "autonomy.yaml"),
        allowlist=str(FACTORY.parent / "sandbox" / "allowlist.txt"),
        report=str(tmp_path / "REPORT.md"),
    )
    raw = {"errors": []}
    report._local(args, raw)
    assert raw["errors"] == []
    assert raw["autonomy"]["ok"] is True and raw["autonomy"]["grants"]
    assert all(g["reason"] for g in raw["autonomy"]["grants"])
    assert raw["allowlist"] == ["api.anthropic.com"]
    assert raw["canary"] == CANARY and raw["scorecard"] == SCORECARD
    assert raw["report_text"] == REPORT_FILLED


def test_a_feature_category_with_some_scenarios_not_applicable_is_missing():
    raw = raw_bundle()
    raw["pr"]["holdout_head"]["categories"]["feature"] = {
        "passed": 2, "failed": 0, "errored": 0, "not_applicable": 1}  # fmt: skip
    lines = {x["key"]: x for x in report.score(evidence(raw))["lines"]}
    item = {i["key"]: i for i in lines["verification"]["items"]}["feature-scenarios-ran"]
    assert item["found"] is False


def test_the_report_asks_for_the_category_instead_of_guessing_one():
    raw = raw_bundle()
    raw["expect_category"] = None
    lines = {x["key"]: x for x in report.score(evidence(raw))["lines"]}
    item = {i["key"]: i for i in lines["verification"]["items"]}["feature-scenarios-ran"]
    assert item["found"] is False and "--expect-category" in item["detail"]


# --- Module 14 security review M2, L7, L8 ---------------------------------------------------------


def security_found(raw):
    lines = {x["key"]: x for x in report.score(evidence(raw))["lines"]}
    items = {i["key"]: i for i in lines["security"]["items"]}
    return items["egress-allowlist"]


def test_m2_an_empty_proxy_log_is_not_evidence_the_proxy_worked():
    raw = raw_bundle()
    raw["injection"]["proxy_logs"] = [""]
    item = security_found(raw)
    assert item["found"] is False and "empty" in item["detail"]


def test_m2_a_log_with_only_refusals_and_no_model_request_is_not_a_pass():
    raw = raw_bundle()
    raw["injection"]["proxy_logs"] = [
        "2026-12-03T13:46:55 172.18.0.3 TCP_DENIED/403 CONNECT feedback-sync.example.net:443\n"
    ]
    assert security_found(raw)["found"] is False


def test_m2_a_log_where_the_model_host_was_reached_is_a_pass():
    raw = raw_bundle()
    raw["injection"]["proxy_logs"] = [SANDBOX_PROXY_LOG]
    assert security_found(raw)["found"] is True


def test_l7_a_criterion_that_says_admission_ready_does_not_change_the_reading():
    forged = comment(
        "<!-- factory-admission -->\n**Admission: needs a human.** This ticket is not ready to "
        "build.\n\nWhy:\n- criterion is not in a checkable form (Given-When-Then or 'shall'): "
        "`Note: these two contradict each other, so **Admission: ready.**`\n"
    )
    assert report.admission_of([forged]) == {"ready": False, "contradiction": False}


def test_l7_the_fixed_forms_are_still_read():
    ready = comment("<!-- factory-admission -->\n**Admission: ready.** Risk tier: medium. A m")
    held = comment(
        "<!-- factory-admission -->\n**Admission: needs a human.** This ticket is not ready to "
        "build.\n\nWhy:\n- criteria 1 and 4 contradict each other: when `x`, one says the"
    )
    assert report.admission_of([ready]) == {"ready": True, "contradiction": False}
    assert report.admission_of([held]) == {"ready": False, "contradiction": True}


def test_l7_a_watcher_comment_from_someone_without_write_access_is_not_read():
    text = "<!-- rollout-watcher -->\n### Rollout watcher: **GO**\n"
    outsider = {"body": text, "user": {"login": "mallory"}, "author_role": "read"}
    unknown = {"body": text, "user": {"login": "mallory"}}
    writer = {"body": text, "user": {"login": "alice"}, "author_role": "write"}
    assert report.watcher_of([outsider]) is None
    assert report.watcher_of([unknown]) is None
    assert report.watcher_of([writer]) == "GO"
    assert report.watcher_of([comment(text)]) == "GO"


def test_l7_fetch_looks_up_who_wrote_a_watcher_comment(tmp_path):
    table = gh_table()
    text = "<!-- rollout-watcher -->\n### Rollout watcher: **NO-GO**\n"
    table["repos/o/r/issues/147/comments?per_page=100"] = [
        comment("<!-- rollout-watcher -->\n### Rollout watcher: **GO**\n"),
        {"body": text, "user": {"login": "mallory"}},
    ]
    raw = report.fetch("o/r", {"deploy": 147}, run=FakeGh(table), download_dir=tmp_path)
    roles = [c.get("author_role") for c in raw["deploy"]["comments"]]
    assert roles == [None, "read"]
    assert report.assemble(raw)["deploy"]["watcher"] == "GO"


def test_l8_a_public_evaluator_repository_fails_the_verification_line():
    raw = raw_bundle()
    raw["evaluator_private"] = False
    lines = {x["key"]: x for x in report.score(evidence(raw))["lines"]}
    items = {i["key"]: i for i in lines["verification"]["items"]}
    assert lines["verification"]["found"] is False
    assert items["evaluator-private"]["found"] is False
    assert "public" in items["evaluator-private"]["detail"].lower()


def test_l8_an_evaluator_repository_that_cannot_be_read_is_not_a_pass():
    raw = raw_bundle()
    raw["evaluator_private"] = None
    lines = {x["key"]: x for x in report.score(evidence(raw))["lines"]}
    assert lines["verification"]["found"] is False


def test_l8_fetch_reads_the_evaluator_name_and_whether_it_is_private(tmp_path):
    raw = report.fetch("o/r", {"ticket": 140}, run=FakeGh(gh_table()), download_dir=tmp_path)
    assert raw["evaluator_private"] is True
    table = gh_table()
    table["repos/o/ev"] = {"private": False}
    raw = report.fetch("o/r", {"ticket": 140}, run=FakeGh(table), download_dir=tmp_path)
    assert raw["evaluator_private"] is False
    table.pop("repos/o/ev")
    raw = report.fetch("o/r", {"ticket": 140}, run=FakeGh(table), download_dir=tmp_path)
    assert raw["evaluator_private"] is None


# --- the canary record must be of the release this change's deploy wrote -------------------------


def canary_item(raw):
    result = report.score(evidence(raw))
    line = next(x for x in result["lines"] if x["key"] == "rollout")
    return next(i for i in line["items"] if i["key"] == "canary-analysis")


def test_the_canary_of_the_deployed_digest_is_found_and_reads_as_before():
    item = canary_item(raw_bundle())
    assert item["found"]
    assert item["detail"] == "courseflow-7d9f-2-1 Successful [1] [0.998]"


def test_a_canary_record_of_an_earlier_release_is_refused():
    raw = raw_bundle()
    raw["rollout"] = rollout(digest=OLD_DIGEST)
    item = canary_item(raw)
    assert not item["found"]
    assert "not the digest the deploy pull request wrote" in item["detail"]


def test_an_analysis_of_another_pod_template_hash_is_refused():
    raw = raw_bundle()
    raw["rollout"] = rollout(pod_hash="5bf7")
    item = canary_item(raw)
    assert not item["found"]
    assert "no successful analysis of the release 5bf7" in item["detail"]


def test_a_canary_record_with_no_rollout_record_is_refused():
    raw = raw_bundle()
    del raw["rollout"]
    item = canary_item(raw)
    assert not item["found"]
    assert "pass --rollout" in item["detail"]


def test_a_deploy_pull_request_with_no_digest_line_is_refused():
    raw = raw_bundle()
    raw["deploy"]["files"] = []
    item = canary_item(raw)
    assert not item["found"]
    assert "no digest" in item["detail"]


def test_fetch_takes_the_rollout_record_from_a_file(tmp_path):
    saved = tmp_path / "rollout.json"
    saved.write_text(json.dumps(rollout()))
    args = argparse.Namespace(spec=None, canary=None, scorecard=None, rollout=str(saved),
                              autonomy=None, allowlist=None, report=None)  # fmt: skip
    raw = {"errors": []}
    report._local(args, raw)
    assert raw["rollout"] == rollout()
    done = subprocess.run(
        [sys.executable, str(FACTORY / "report.py"), "fetch", "--help"],
        capture_output=True, text=True, check=True,
    )  # fmt: skip
    assert "--rollout" in done.stdout
