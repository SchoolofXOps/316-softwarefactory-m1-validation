"""Module 14 deep dive: trace_change.py follows one change through every piece of evidence.

Each link is a value two records must share: a run id, a commit, a git tree, an image digest. A
link that does not hold means two records talk about different bytes, whatever each one says.

Run from the root of your repository:
    uv run python -m pytest deep-dive/m14 -q
"""

import copy
import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import trace_change as tr  # noqa: E402

HEAD = "a" * 40
FIRST = "e" * 40
MERGE = "c" * 40
TREE = "d" * 40
DIGEST = "sha256:" + "f" * 64
BOT = {"login": "github-actions[bot]"}

BODY = f"""Closes #139

<!-- factory-evidence -->
| Issue | #139 (https://github.com/o/r/issues/139) |
| Workflow run | 111 (https://github.com/o/r/actions/runs/111) |
| Commit | {FIRST} |
| Verdict | pass |
| Tree the scenarios ran against | {"1" * 40} |
| Tree of this commit | {"1" * 40} |
| Scenarios ran against this commit's files | yes |
"""


def data():
    return {
        "sha": MERGE,
        "pull": {
            "number": 140,
            "body": BODY,
            "head": {"sha": HEAD},
            "merge_commit_sha": MERGE,
            "merged_at": "2026-12-03T14:00:00Z",
            "user": BOT,
        },  # fmt: skip
        "head_tree": TREE,
        "statuses": [
            {
                "context": "factory/scenarios",
                "state": "success",
                "description": f"pass tree={TREE}",
            },
            {"context": "factory/checks", "state": "success", "description": f"pass tree={TREE}"},
            {"context": "factory/merge-policy", "state": "success", "description": "ready"},
        ],
        "comments": [
            {
                "user": BOT,
                "body": f"<!-- factory-review head={HEAD} -->\n## Automated review: pass",
            },
            {
                "user": BOT,
                "body": f"<!-- factory-policy head={HEAD} -->\n## Merge policy: ready "
                "for human merge",
            },  # fmt: skip
        ],
        "deploy": {
            "number": 141,
            "title": f"Deliver {MERGE[:12]} to the cluster",
            "merged_at": "2026-12-03T14:10:00Z",
            "patch": f"-    digest: sha256:{'0' * 64}\n+    digest: {DIGEST}\n",
        },  # fmt: skip
        "rollout": {
            "spec": {"template": {"spec": {"containers": [{"image": f"ghcr.io/o/r@{DIGEST}"}]}}},
            "status": {"phase": "Healthy", "currentPodHash": "7d9f", "stableRS": "7d9f"},
        },  # fmt: skip
        "analysis": {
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
                            {"measurements": [{"value": "[1]"}, {"value": "[0.99]"}]}
                        ],
                    },
                }
            ]
        },  # fmt: skip
    }


def links(d=None):
    return {x["key"]: x for x in tr.bind(d if d is not None else data())}


def test_every_link_holds_on_one_consistent_change():
    got = links()
    assert [k for k, v in got.items() if not v["ok"]] == []
    assert list(got) == [
        "pr-merged-as-this-commit",
        "factory-made-it",
        "holdout-on-the-first-commit",
        "scenarios-on-the-head-tree",
        "checks-on-the-head-tree",
        "review-on-the-head",
        "policy-on-the-head",
        "deploy-names-the-merge",
        "cluster-runs-the-deployed-digest",
        "analysis-of-that-release",
    ]


def test_a_scenario_status_for_another_tree_breaks_the_link():
    d = data()
    d["statuses"][0]["description"] = f"pass tree={'9' * 40}"
    assert links(d)["scenarios-on-the-head-tree"]["ok"] is False


def test_a_review_of_an_earlier_commit_does_not_cover_the_head():
    d = data()
    d["comments"][0]["body"] = d["comments"][0]["body"].replace(HEAD, FIRST)
    assert links(d)["review-on-the-head"]["ok"] is False


def test_a_review_comment_from_a_person_is_not_the_factorys():
    d = data()
    d["comments"][0]["user"] = {"login": "someone"}
    assert links(d)["review-on-the-head"]["ok"] is False


def test_the_cluster_running_another_digest_breaks_the_link():
    d = data()
    d["rollout"]["spec"]["template"]["spec"]["containers"][0]["image"] = (
        "ghcr.io/o/r@sha256:" + "0" * 64
    )
    assert links(d)["cluster-runs-the-deployed-digest"]["ok"] is False


def test_an_analysis_of_another_release_does_not_count():
    d = data()
    d["analysis"]["items"][0]["metadata"]["labels"]["rollouts-pod-template-hash"] = "1111"
    assert links(d)["analysis-of-that-release"]["ok"] is False


def test_a_deploy_for_another_commit_breaks_the_link():
    d = data()
    d["deploy"]["title"] = "Deliver 000000000000 to the cluster"
    assert links(d)["deploy-names-the-merge"]["ok"] is False


def test_missing_records_are_reported_not_crashed_on():
    got = tr.bind({"sha": MERGE})
    assert all(x["ok"] is False for x in got)


def test_the_table_says_what_each_link_compares():
    text = tr.render(tr.bind(data()))
    assert "| pr-merged-as-this-commit | ok |" in text
    assert DIGEST[:19] in text


def test_the_command_line_reads_a_saved_bundle(tmp_path):
    path = tmp_path / "bundle.json"
    path.write_text(json.dumps(data()))
    done = subprocess.run([sys.executable, str(HERE.parent / "trace_change.py"), "show", "--bundle",
                           str(path)], capture_output=True, text=True)  # fmt: skip
    assert done.returncode == 0, done.stderr
    broken = copy.deepcopy(data())
    broken["head_tree"] = "9" * 40
    path.write_text(json.dumps(broken))
    done = subprocess.run([sys.executable, str(HERE.parent / "trace_change.py"), "show", "--bundle",
                           str(path)], capture_output=True, text=True)  # fmt: skip
    assert done.returncode == 1
    assert "BROKEN" in done.stdout
