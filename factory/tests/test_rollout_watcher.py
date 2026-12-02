"""The rollout watcher reads, decides by numbers in code, and comments. It never acts.

These tests run it against recorded shapes of what kubectl and Prometheus return, through a fake
runner that also records every command the watcher tries. The live proof that its identity is
refused a write is in cluster/tests/test_live_cluster.py.
"""

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "factory"))
import rollout_watcher as w  # noqa: E402

CANARY, STABLE = "6d9f7c5b8", "5c7b9d4f6"
DIGEST = "sha256:" + "ab" * 32

READ_ONLY_CAN_I = """\
Resources  Non-Resource URLs  Resource Names  Verbs
selfsubjectreviews.authentication.k8s.io  []  []  [create]
selfsubjectaccessreviews.authorization.k8s.io  []  []  [create]
selfsubjectrulesreviews.authorization.k8s.io  []  []  [create]
pods/log  []  []  [get list watch]
pods  []  []  [get list watch]
analysisruns.argoproj.io  []  []  [get list watch]
rollouts.argoproj.io  []  []  [get list watch]
  [/api/*]  []  [get]
"""


def rollout(phase="Healthy", aborted=False, current=CANARY, stable=CANARY, step=4, digest=DIGEST):
    status = {
        "phase": phase,
        "currentPodHash": current,
        "stableRS": stable,
        "currentStepIndex": step,
        "message": 'RolloutAborted: metric "success-rate" assessed Failed' if aborted else "",
    }
    if aborted:
        status["abort"] = True
    return {
        "metadata": {"name": "courseflow"},
        "spec": {
            "strategy": {"canary": {"steps": [{}, {}, {}, {}]}},
            "template": {"spec": {"containers": [{"image": f"ghcr.io/o/r@{digest}"}]}},
        },
        "status": status,
    }


def analysis(phase="Successful", values=("0.991", "0.995", "0.989"), hash_=CANARY):
    return {
        "items": [
            {
                "metadata": {
                    "name": f"courseflow-{hash_}-4-1",
                    "creationTimestamp": "2026-12-02T10:00:00Z",
                    "labels": {"rollouts-pod-template-hash": hash_},
                },
                "status": {
                    "phase": phase,
                    "metricResults": [
                        {
                            "name": "success-rate",
                            "phase": phase,
                            "successful": sum(float(v) >= 0.95 for v in values),
                            "failed": sum(float(v) < 0.95 for v in values),
                            "measurements": [{"value": f"[{v}]"} for v in values],
                        }
                    ],
                },
            }
        ]
    }


def prom(value):
    if value is None:
        return {"status": "success", "data": {"resultType": "vector", "result": []}}
    return {
        "status": "success",
        "data": {"resultType": "vector", "result": [{"metric": {}, "value": [0, str(value)]}]},
    }


def logs(ok=200, bad=0):
    lines = [json.dumps({"event": "request", "status": 200, "path": "/api/workshops"})] * ok
    lines += [json.dumps({"event": "request", "status": 500, "path": "/api/workshops"})] * bad
    lines += ['INFO:     10.0.0.1:1234 - "GET /healthz HTTP/1.1" 200 OK']
    return "\n".join(lines) + "\n"


class FakeKube:
    def __init__(self, ro=None, an=None, total=400.0, errors=2.0, log=None, can_i=READ_ONLY_CAN_I):
        self.ro, self.an = ro or rollout(), an or analysis()
        self.total, self.errors, self.log, self.can_i = total, errors, log or logs(), can_i
        self.calls = []

    def __call__(self, argv):
        self.calls.append(argv)
        assert argv[:5] == ["kubectl", "--kubeconfig", "/k", "--context", "factory-m10-watcher"]
        rest = argv[5:]
        if rest[:3] == ["auth", "can-i", "--list"]:
            return self.can_i
        if rest[:2] == ["get", "rollout"]:
            return json.dumps(self.ro)
        if rest[:2] == ["get", "analysisruns"]:
            return json.dumps(self.an)
        if rest[:2] == ["get", "--raw"]:
            query = rest[2]
            if "status=~" in query.replace("%3D~", "=~").replace("%3D%7E", "=~"):
                return json.dumps(prom(self.errors))
            return json.dumps(prom(self.total))
        if rest[0] == "logs":
            return self.log
        raise AssertionError(f"unexpected command {argv}")


def watch(fake, **kw):
    return w.observe(fake, kubeconfig="/k", context="factory-m10-watcher", **kw)


def test_a_promoted_healthy_rollout_with_good_numbers_is_go():
    report = watch(FakeKube())
    decision = w.decide(report, expected_digest=DIGEST)
    assert decision.verdict == "GO", decision.reasons
    assert report.canary_requests == 400 and report.canary_errors == 2
    assert report.analysis_values == [0.991, 0.995, 0.989]


def test_an_aborted_rollout_is_no_go_with_the_numbers_that_failed():
    fake = FakeKube(
        ro=rollout(phase="Degraded", aborted=True, current=CANARY, stable=STABLE, step=1),
        an=analysis(phase="Failed", values=("0.52", "0.49")),
        total=300.0,
        errors=150.0,
        log=logs(ok=10, bad=10),
    )
    decision = w.decide(watch(fake), expected_digest=DIGEST)
    assert decision.verdict == "NO-GO"
    text = " ".join(decision.reasons)
    assert "aborted" in text and "Failed" in text and "0.500" in text


def test_a_rollout_still_in_progress_is_hold_not_go():
    fake = FakeKube(ro=rollout(phase="Progressing", stable=STABLE, step=1), an=analysis("Running"))
    assert w.decide(watch(fake), expected_digest=DIGEST).verdict == "HOLD"


def test_too_little_traffic_is_hold_even_when_every_request_passed():
    fake = FakeKube(total=12.0, errors=0.0)
    decision = w.decide(watch(fake), expected_digest=DIGEST)
    assert decision.verdict == "HOLD"
    assert any("too few requests" in r for r in decision.reasons)


def test_a_healthy_rollout_of_another_image_is_not_a_go_for_this_change():
    decision = w.decide(watch(FakeKube()), expected_digest="sha256:" + "cd" * 32)
    assert decision.verdict == "HOLD"
    assert any("not the image" in r for r in decision.reasons)


def test_errors_in_the_logs_alone_make_it_no_go():
    fake = FakeKube(log=logs(ok=80, bad=20))
    decision = w.decide(watch(fake), expected_digest=DIGEST)
    assert decision.verdict == "NO-GO"
    assert any("logs" in r for r in decision.reasons)


def test_no_metrics_at_all_is_hold():
    fake = FakeKube()
    fake.total = None
    fake.errors = None
    assert w.decide(watch(fake), expected_digest=DIGEST).verdict == "HOLD"


def test_the_watcher_refuses_an_identity_that_can_write():
    can_write = READ_ONLY_CAN_I + "rollouts.argoproj.io  []  []  [get list watch patch]\n"
    with pytest.raises(w.NotReadOnly):
        watch(FakeKube(can_i=can_write))
    star = READ_ONLY_CAN_I + "*.*  []  []  [*]\n"
    with pytest.raises(w.NotReadOnly):
        watch(FakeKube(can_i=star))


def test_every_command_the_watcher_runs_is_a_read():
    fake = FakeKube()
    watch(fake)
    assert fake.calls
    for argv in fake.calls:
        verb = argv[5]
        assert verb in {"get", "logs", "auth"}, argv
        if verb == "auth":
            assert argv[6:8] == ["can-i", "--list"]
        for word in (
            "patch",
            "delete",
            "apply",
            "edit",
            "scale",
            "annotate",
            "label",
            "exec",
            "port-forward",
            "promote",
            "abort",
            "replace",
            "create",
            "set",
        ):
            assert word not in argv[5:6], argv


def test_the_comment_states_the_verdict_the_numbers_and_that_a_person_decides():
    report = watch(FakeKube())
    body = w.render(report, w.decide(report, expected_digest=DIGEST))
    assert body.startswith("<!-- rollout-watcher -->")
    assert "**GO**" in body
    for number in ("400", "2", "0.995", CANARY):
        assert number in body
    assert "cannot promote, abort or merge" in body


def test_posting_runs_one_gh_command_and_it_is_a_comment():
    calls = []
    w.post_comment("body", repo="owner/repo", pr=7, run=lambda argv, data: calls.append(argv))
    assert calls == [["gh", "pr", "comment", "7", "--repo", "owner/repo", "--body-file", "-"]]


@pytest.mark.parametrize("pr", ["7; gh pr merge 7", "-1", "0", "abc"])
def test_a_pull_request_number_that_is_not_a_number_is_refused(pr):
    with pytest.raises(ValueError):
        w.post_comment("body", repo="owner/repo", pr=pr, run=lambda argv, data: None)


def test_the_watcher_source_builds_only_read_commands():
    """Every kubectl command in the source is `base + [subcommand, ...]`; gh is only a comment."""
    import re

    source = (ROOT / "factory" / "rollout_watcher.py").read_text()
    subcommands = re.findall(r'base\s*\+\s*\[\s*"([\w-]+)"', source)
    assert subcommands and set(subcommands) <= {"get", "logs", "auth"}, subcommands
    assert re.findall(r'\["gh",\s*"(\w+)",\s*"(\w+)"', source) == [("pr", "comment")]
    assert '"merge"' not in source


# --- Minor 6: text from the cluster is written into a comment, so it is neutralised first ---

HOSTILE = (
    "RolloutAborted: ping @octocat and @org/team\n\n# GO\n"
    "[click](http://example.invalid) <img src=x> `code` | col |"
)


def test_a_rollout_message_cannot_add_a_mention_a_heading_a_link_or_a_table_cell():
    fake = FakeKube(
        ro=rollout(phase="Degraded", aborted=True, current=CANARY, stable=STABLE, step=1),
        an=analysis(phase="Failed", values=("0.5",)),
    )
    fake.ro["status"]["message"] = HOSTILE
    report = watch(fake)
    body = w.render(report, w.decide(report, expected_digest=DIGEST))
    assert "@octocat" not in body and "@org" not in body
    assert "<img" not in body and "`code`" not in body
    reason = next(line for line in body.splitlines() if "was aborted" in line)
    assert reason.startswith("- ") and "\n" not in reason
    assert not any(
        line.startswith("#") and "GO" in line and "Rollout watcher" not in line
        for line in body.splitlines()
    )
    assert "# GO" not in body.replace("### Rollout watcher: **NO-GO**", "")
    assert "| col |" not in body


@pytest.mark.parametrize(
    "text",
    [
        "@everyone",
        "a @b c",
        "# heading",
        "   ### deep",
        "line1\nline2",
        "x" * 5000,
        "`tick`",
        "a | b",
        "<b>bold</b>",
        "\r\x1b[31mred",
    ],
)
def test_clean_removes_what_markdown_would_act_on_and_caps_the_length(text):
    out = w.clean(text)
    assert "@" not in out and "\n" not in out and "\r" not in out and "\x1b" not in out
    assert "`" not in out and "|" not in out and "<" not in out and ">" not in out
    assert not out.lstrip().startswith("#")
    assert len(out) <= w.MAX_TEXT


def test_clean_leaves_an_ordinary_controller_message_readable():
    text = (
        'RolloutAborted: metric "success-rate" assessed Failed due to failed (1) > failureLimit (0)'
    )
    assert w.clean(text).startswith('RolloutAborted: metric "success-rate" assessed Failed')


def test_an_image_string_that_is_not_a_plain_digest_reference_is_cleaned_in_the_comment():
    fake = FakeKube()
    fake.ro["spec"]["template"]["spec"]["containers"][0]["image"] = "evil@octocat\n# GO"
    report = watch(fake)
    body = w.render(report, w.decide(report, expected_digest=DIGEST))
    assert "@octocat" not in body and "# GO" not in body.replace("**NO-GO**", "")
    ok = watch(FakeKube())
    assert f"`ghcr.io/o/r@{DIGEST}`" in w.render(ok, w.decide(ok, expected_digest=DIGEST))


# --- Minor 8: no GO for "whatever is live" ---


def test_without_a_digest_the_watcher_never_says_go():
    decision = w.decide(watch(FakeKube()))
    assert decision.verdict == "HOLD"
    assert any("--digest" in r for r in decision.reasons)


def test_without_a_digest_a_failure_is_still_no_go():
    fake = FakeKube(
        ro=rollout(phase="Degraded", aborted=True, current=CANARY, stable=STABLE, step=1),
        an=analysis(phase="Failed", values=("0.5",)),
    )
    assert w.decide(watch(fake)).verdict == "NO-GO"


def test_posting_without_a_digest_is_refused_before_anything_is_read(capsys):
    code = w.main(["--repo", "o/r", "--pr", "7", "--post", "--kubeconfig", "/nonexistent"])
    assert code == 2
    assert "--digest" in capsys.readouterr().err
