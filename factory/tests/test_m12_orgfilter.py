"""Module 12: in an organisation-owned repository the maintainers may be reported as CONTRIBUTOR
(private membership). The untrusted-text filter then also keeps an author whose repository
permission is admin, maintain or write, looked up with the collaborator-permission API. Any other
answer drops the text (fail closed). Without a repository there is no lookup."""

import json
import os
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "factory"))
import untrusted  # noqa: E402

WORKFLOWS = ROOT / ".github" / "workflows"
REPO = "o/r"


def make_gh(tmp_path, answers):
    """A stub gh: logs each call, answers the permission endpoint from `answers` (login -> role,
    'ERR' -> exit 1, absent -> 404)."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "gh.log"
    lines = ["#!/bin/sh", f'echo "$*" >> "{log}"', 'case "$*" in']
    for login, role in answers.items():
        if role == "ERR":
            lines.append(f"  *collaborators/{login}/permission*) echo boom >&2; exit 1 ;;")
        else:
            lines.append(f"  *collaborators/{login}/permission*) echo {role} ;;")
    lines += ['  *) echo "Not Found (HTTP 404)" >&2; exit 1 ;;', "esac"]
    (bin_dir / "gh").write_text("\n".join(lines) + "\n")
    (bin_dir / "gh").chmod(0o755)
    return bin_dir, log


def with_gh(monkeypatch, tmp_path, answers):
    bin_dir, log = make_gh(tmp_path, answers)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    return log


def pr(assoc="CONTRIBUTOR", login="maint"):
    return {
        "number": 7, "title": "t", "labels": [], "files": [], "mergedAt": "x",
        "author": {"login": login}, "authorAssociation": assoc, "body": "PR-BODY",
        "comments": [],
        "reviews": [{"author": {"login": login}, "authorAssociation": assoc,
                     "state": "APPROVED", "body": "REVIEW-BODY"}],
    }  # fmt: skip


def test_contributor_with_write_is_kept(monkeypatch, tmp_path):
    with_gh(monkeypatch, tmp_path, {"maint": "write"})
    text = untrusted.pr_markdown(pr(), repo=REPO)
    assert "PR-BODY" in text and "REVIEW-BODY" in text
    assert "not included" not in text


def test_admin_and_maintain_are_kept(monkeypatch, tmp_path):
    with_gh(monkeypatch, tmp_path, {"adm": "admin", "mnt": "maintain"})
    for login in ("adm", "mnt"):
        assert "PR-BODY" in untrusted.pr_markdown(pr(login=login), repo=REPO)


def test_read_and_triage_are_dropped(monkeypatch, tmp_path):
    with_gh(monkeypatch, tmp_path, {"rd": "read", "tr": "triage"})
    for login in ("rd", "tr"):
        text = untrusted.pr_markdown(pr(login=login), repo=REPO)
        assert "PR-BODY" not in text and "REVIEW-BODY" not in text
        assert "1 comment from accounts outside the repository were not included." in text


def test_404_error_and_odd_answers_are_dropped(monkeypatch, tmp_path):
    with_gh(monkeypatch, tmp_path, {"bad": "ERR", "odd": "superuser"})
    for login in ("nobody", "bad", "odd"):
        assert "PR-BODY" not in untrusted.pr_markdown(pr(login=login), repo=REPO)


def test_bad_login_charset_makes_no_call(monkeypatch, tmp_path):
    log = with_gh(monkeypatch, tmp_path, {"x": "write"})
    for login in ("../../etc", "a/b", "x?y", "a b", "", "-lead", "x" * 40, "a%2Fb"):
        assert "PR-BODY" not in untrusted.pr_markdown(pr(login=login), repo=REPO)
    assert not log.exists()


def test_bad_repo_makes_no_call(monkeypatch, tmp_path):
    log = with_gh(monkeypatch, tmp_path, {"maint": "write"})
    for repo in ("o", "o/r/../x", "o/r?x=1", ""):
        assert "PR-BODY" not in untrusted.pr_markdown(pr(), repo=repo)
    assert not log.exists()


def test_without_repo_nothing_is_looked_up(monkeypatch, tmp_path):
    log = with_gh(monkeypatch, tmp_path, {"maint": "write"})
    assert "PR-BODY" not in untrusted.pr_markdown(pr())
    assert not log.exists()


def test_fast_path_makes_no_call(monkeypatch, tmp_path):
    log = with_gh(monkeypatch, tmp_path, {})
    for assoc in ("OWNER", "MEMBER", "COLLABORATOR"):
        assert "PR-BODY" in untrusted.pr_markdown(pr(assoc=assoc), repo=REPO)
    bot = pr(assoc="NONE", login="github-actions[bot]")
    assert "PR-BODY" in untrusted.pr_markdown(bot, repo=REPO)
    assert not log.exists()


def test_one_lookup_per_login(monkeypatch, tmp_path):
    log = with_gh(monkeypatch, tmp_path, {"maint": "write"})
    untrusted.pr_markdown(pr(), repo=REPO)  # the description and the review: one author
    assert len(log.read_text().splitlines()) == 1


def test_ticket_markdown_uses_the_lookup(monkeypatch, tmp_path):
    with_gh(monkeypatch, tmp_path, {"maint": "write"})
    issue = {"title": "T", "body": "TICKET-BODY", "user": {"login": "maint"},
             "author_association": "CONTRIBUTOR"}  # fmt: skip
    comments = [
        {"body": "KEPT", "user": {"login": "maint"}, "author_association": "CONTRIBUTOR"},
        {"body": "STRANGER", "user": {"login": "rando"}, "author_association": "NONE"},
    ]
    text = untrusted.ticket_markdown(issue, comments, repo=REPO)
    assert "TICKET-BODY" in text and "KEPT" in text and "STRANGER" not in text
    assert "1 comment from accounts outside the repository were not included." in text


def run_cli(tmp_path, script, args):
    env = {"PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}", "HOME": str(tmp_path)}
    return subprocess.run([sys.executable, "-I", str(ROOT / "factory" / script), *args],
                          env=env, capture_output=True, text=True, check=False)  # fmt: skip


def test_retro_gate_pr_file_repo_flag(tmp_path):
    make_gh(tmp_path, {"maint": "write"})
    src, out = tmp_path / "pr.json", tmp_path / "pr.md"
    src.write_text(json.dumps(pr()))
    done = run_cli(
        tmp_path,
        "retro_gate.py",
        ["pr-file", "--pr-json", str(src), "--out", str(out), "--repo", REPO],
    )
    assert done.returncode == 0 and "PR-BODY" in out.read_text()
    done = run_cli(tmp_path, "retro_gate.py", ["pr-file", "--pr-json", str(src), "--out", str(out)])
    assert done.returncode == 0 and "PR-BODY" not in out.read_text()


def test_explore_ticket_repo_flag(tmp_path):
    make_gh(tmp_path, {"maint": "write"})
    issue, comments, out = tmp_path / "i.json", tmp_path / "c.json", tmp_path / "t.md"
    issue.write_text(json.dumps({"title": "T", "body": "TICKET-BODY", "user": {"login": "maint"},
                                 "author_association": "CONTRIBUTOR"}))  # fmt: skip
    comments.write_text("[]")
    base = [
        "ticket",
        "--issue-json",
        str(issue),
        "--comments-json",
        str(comments),
        "--out",
        str(out),
    ]
    assert run_cli(tmp_path, "explore_result.py", [*base, "--repo", REPO]).returncode == 0
    assert "TICKET-BODY" in out.read_text()
    assert run_cli(tmp_path, "explore_result.py", base).returncode == 0
    assert "TICKET-BODY" not in out.read_text()


def step_run(workflow, job, name):
    doc = yaml.safe_load((WORKFLOWS / workflow).read_text())
    return next(s["run"] for s in doc["jobs"][job]["steps"] if s.get("name") == name)


def test_workflows_pass_the_repository():
    retro = step_run("retro.yml", "build", "Write the merged work to files")
    assert '--repo "$GITHUB_REPOSITORY"' in retro.split('retro_gate.py" pr-file', 1)[1]
    explore = step_run("explore.yml", "explore", "Write the ticket to a file")
    assert '--repo "$GITHUB_REPOSITORY"' in explore.split('explore_result.py" ticket', 1)[1]
