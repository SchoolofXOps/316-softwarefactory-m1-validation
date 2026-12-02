"""outbox.py: the one door that text takes out of a job.

A job collects what it wants to upload or post in a private folder. outbox.py copies a file to the
outbox only after a trusted scan of it passed. The token-shaped value here is made up and is put
together at test time.
"""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

FACTORY = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(FACTORY))
import outbox  # noqa: E402
import run_state  # noqa: E402
import scan_gate  # noqa: E402

CONFIG = FACTORY / "scanners"
DOCKER = (
    shutil.which("docker") is not None
    and subprocess.run(["docker", "info"], capture_output=True).returncode == 0
)
needs_docker = pytest.mark.skipif(not DOCKER, reason="Docker is not available")


def made_up():
    return "sk-" + "ant-" + "oat" + "01-" + "MADE-UP-NOT-A-TOKEN-" * 4


def run(src, dest, *names, output=None, required=()):
    cmd = [sys.executable, "-I", str(FACTORY / "outbox.py"), "--from", str(src), "--to", str(dest)]
    cmd += ["--config-dir", str(CONFIG)]
    if output:
        cmd += ["--text", "outcome.txt", "--github-output", str(output)]
    for name in required:
        cmd += ["--required", name]
    return subprocess.run([*cmd, *names], capture_output=True, text=True)


def everything(*folders):
    return b"".join(p.read_bytes() for f in folders for p in Path(f).rglob("*") if p.is_file())


@needs_docker
def test_a_token_shaped_value_reaches_no_artifact_output_comment_or_evidence(tmp_path):
    """The value is in the answer, the gate output, the patch, the proxy log and a transcript."""
    private, out, gh = tmp_path / "run", tmp_path / "outbox", tmp_path / "gh"
    private.mkdir()
    value = made_up()
    transcript = [
        {"type": "user", "message": {"content": [{"type": "tool_result", "content": value}]}},
        {"type": "result", "subtype": value, "is_error": False, "result": value,
         "session_id": value, "num_turns": 1},
    ]  # fmt: skip
    raw = tmp_path / "execution.json"
    raw.write_text(json.dumps(transcript))
    run_state.check_agent(str(raw), 0, private)
    tree = "a" * 40
    (private / "paths-0.json").write_text(
        json.dumps({"ok": True, "changed": ["app/a.py"], "violations": [], "tree": tree})
    )
    (private / "gates-0.json").write_text(
        json.dumps({"round": 0, "passed": False, "tree": tree, "gates": []})
    )
    (private / "gates-0.txt").write_text(f"=== FAIL tests (exit 1) ===\n{value}\n")
    (private / "attempt.patch").write_text(f"--- a/x\n+++ b/x\n@@ -0,0 +1 @@\n+{value}\n")
    (private / "proxy-log.txt").write_text(f"CONNECT {value}.invalid:443\n")
    (private / "escaped.json").write_text('{"note": "' + value.replace("s", "\\u0073", 1) + '"}')
    (private / "clean.txt").write_text("3 passed\n")
    cli = [sys.executable, "-I", str(FACTORY / "run_state.py")]
    subprocess.run([*cli, "decide", "--out-dir", str(private), "--round", "0",
                    "--github-output", str(gh)], check=True, capture_output=True)  # fmt: skip
    cli = [sys.executable, "-I", str(FACTORY / "evidence.py")]
    evidence = private / "evidence.md"
    subprocess.run([*cli, "--run-dir", str(private), "--out", str(evidence)], check=True)
    assert value not in evidence.read_text()  # what a pull request body is made from

    done = run(private, out, "*.json", "*.txt", "*.md", "*.patch", output=gh)
    assert done.returncode == 0, done.stdout + done.stderr
    assert value.encode() not in everything(out) + gh.read_bytes()
    assert value not in done.stdout + done.stderr
    kept = {p.name for p in out.iterdir()}
    assert {"clean.txt", "gates-0.json", "exec-0.json", "evidence.md", "withheld.json"} <= kept
    gone = {"check-0.json", "gates-0.txt", "attempt.patch", "proxy-log.txt", "outcome.txt"}
    assert not (gone | {"escaped.json"}) & kept
    withheld = json.loads((out / "withheld.json").read_text())
    assert {w["file"] for w in withheld} == gone | {"escaped.json"}
    assert "withheld" in gh.read_text()


@needs_docker
def test_clean_text_goes_out_unchanged(tmp_path):
    private, out, gh = tmp_path / "run", tmp_path / "outbox", tmp_path / "gh"
    private.mkdir()
    (private / "outcome.txt").write_text("=== FAIL tests (exit 1) ===\ntext<<EOF\n1 failed\n")
    assert run(private, out, "outcome.txt", output=gh).returncode == 0
    assert (out / "outcome.txt").read_bytes() == (private / "outcome.txt").read_bytes()
    lines = gh.read_text().splitlines()
    assert lines[0].startswith("text<<") and lines[0][6:] == lines[-1]
    assert lines[0][6:] not in "\n".join(lines[1:-1]) and "1 failed" in lines


def test_a_scanner_error_withholds_everything(tmp_path, monkeypatch):
    def broken(*args, **kwargs):
        raise scan_gate.ScannerError("made-up failure")

    monkeypatch.setattr(scan_gate, "scan_texts", broken)
    private, out, gh = tmp_path / "run", tmp_path / "outbox", tmp_path / "gh"
    private.mkdir()
    (private / "outcome.txt").write_text("MADE-UP-WORDS\n")
    code = outbox.main(["--from", str(private), "--to", str(out), "--config-dir", str(CONFIG),
                        "--text", "outcome.txt", "--github-output", str(gh), "outcome.txt"])
    assert code == 3 and [p.name for p in out.iterdir()] == ["withheld.json"]
    assert "MADE-UP-WORDS" not in gh.read_text() and "withheld" in gh.read_text()


def test_links_binary_patches_and_files_that_are_not_text_are_withheld(tmp_path, monkeypatch):
    monkeypatch.setattr(scan_gate, "scan_texts", lambda views, config: {})
    private, out = tmp_path / "run", tmp_path / "outbox"
    private.mkdir()
    (tmp_path / "elsewhere.txt").write_text("MADE-UP-WORDS")
    (private / "link.txt").symlink_to(tmp_path / "elsewhere.txt")
    (private / "binary.patch").write_text("diff --git a/x b/x\nGIT binary patch\nliteral 3\n")
    (private / "bytes.txt").write_bytes(b"\x00\xff")
    (private / "fine.txt").write_text("fine\n")
    code = outbox.main(["--from", str(private), "--to", str(out), "--config-dir", str(CONFIG),
                        "*.txt", "*.patch"])
    assert code == 0
    assert sorted(p.name for p in out.iterdir()) == ["fine.txt", "withheld.json"]


def test_a_required_file_that_is_missing_or_withheld_fails_the_step(tmp_path, monkeypatch):
    monkeypatch.setattr(scan_gate, "scan_texts", lambda views, config: {"a.txt": ["some-rule"]})
    private, out = tmp_path / "run", tmp_path / "outbox"
    private.mkdir()
    (private / "a.txt").write_text("x\n")
    base = ["--from", str(private), "--to", str(out), "--config-dir", str(CONFIG)]
    assert outbox.main([*base, "--required", "a.txt", "a.txt"]) == 1
    assert outbox.main([*base, "--required", "b.txt", "a.txt"]) == 1
    assert outbox.main([*base, "a.txt"]) == 0
