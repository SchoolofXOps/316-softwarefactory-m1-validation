"""rehearse-gate.sh runs the gate's steps on a laptop: apply a patch to a throw-away clone, run the
default checks, then the holdout scenarios, and say what each said. These tests drive it with a
tiny fake project and a fake candidate server, through the variables the script reads."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "rehearse-gate.sh"
# The runner belongs to the evaluator repository. Point M7_RUNNER_DIR at a checkout of it to run
# these tests inside your own repository; without one they are skipped.
RUNNER_DIR = Path(
    os.environ.get("M7_RUNNER_DIR") or Path(__file__).resolve().parents[2] / "evaluator"
)
pytestmark = pytest.mark.skipif(
    not (RUNNER_DIR / "runner.py").exists(), reason="no evaluator runner"
)


def git(cwd, *args):
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout


def make_project(tmp_path):
    repo = tmp_path / "proj"
    repo.mkdir()
    (repo / "fake_server.py").write_text(
        "import json,sys\n"
        "from http.server import BaseHTTPRequestHandler as H, ThreadingHTTPServer as S\n"
        "class X(H):\n"
        "  def log_message(self,*a): pass\n"
        "  def do_GET(self):\n"
        "    d=json.dumps({'ok':1}).encode(); self.send_response(200); "
        "self.send_header('Content-Length',str(len(d))); self.end_headers(); self.wfile.write(d)\n"
        "S(('127.0.0.1',int(sys.argv[1])),X).serve_forever()\n"
    )
    (repo / "app.txt").write_text("1\n")
    (repo / "factory").mkdir()
    shutil.copy(SCRIPT.parent / "bind.py", repo / "factory" / "bind.py")  # the project has it
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.email", "t@e.invalid")
    git(repo, "config", "user.name", "t")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "base")
    (repo / "app.txt").write_text("2\n")
    git(repo, "add", "-A")
    patch = tmp_path / "x.patch"
    patch.write_text(git(repo, "diff", "--cached", "--binary"))
    git(repo, "reset", "-q", "--hard", "HEAD")
    scen = tmp_path / "scenarios"
    scen.mkdir()
    (scen / "a.py").write_text(
        "NAME='a'\nCATEGORY='contract'\n"
        "def run(ctx):\n    assert ctx.request('GET','/healthz').status == 200\n"
    )
    return repo, patch, scen


def run(tmp_path, checks="true"):
    repo, patch, scen = make_project(tmp_path)
    env = {
        **os.environ,
        "REHEARSE_SYNC": "true",
        "REHEARSE_CHECKS": checks,
        "REHEARSE_RUNNER_ARGS": (
            f"--no-twin --server-cmd '{sys.executable} fake_server.py {{port}}'"
        ),
        "REHEARSE_RUNNER": str(RUNNER_DIR / "runner.py"),
    }
    env.pop("EVALUATOR_TOKEN", None)
    out = tmp_path / "out"
    proc = subprocess.run(
        ["bash", str(SCRIPT), str(patch), str(scen), str(out)],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    return proc, out, repo


def test_it_applies_the_patch_to_a_clone_not_to_the_working_tree(tmp_path):
    proc, out, repo = run(tmp_path)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert (repo / "app.txt").read_text() == "1\n"
    assert git(repo, "status", "--porcelain") == ""


def test_it_writes_the_binding_the_check_output_and_the_public_result(tmp_path):
    proc, out, _ = run(tmp_path)
    assert json.loads((out / "binding.json").read_text())["patch_sha256"]
    assert (out / "checks.txt").exists()
    assert json.loads((out / "holdout.json").read_text())["verdict"] == "pass"
    assert "gate: pass" in proc.stdout


def test_a_failing_default_check_is_reported_and_the_scenarios_still_run(tmp_path):
    proc, out, _ = run(tmp_path, checks="false")
    assert "default checks: FAIL" in proc.stdout
    assert (out / "holdout.json").exists()
