"""Module 14 security review M2: a proxy log that could not be read must not look like a quiet one.

`sandbox.sh agent` saves the proxy's access log next to the agent's patch. The scorer reads that
file as the evidence that the egress control worked, and an empty file reads as "nothing left".
So a failure to read the log removes the file (missing, not empty) and says so on stderr, and an
empty log says so too. No Docker is needed: `docker` here is a small fake on PATH.
"""

import os
import stat
import subprocess
from pathlib import Path

SH = str(Path(__file__).resolve().parents[1] / "sandbox.sh")


def run(tmp_path, fake_body):
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    docker = fakebin / "docker"
    docker.write_text("#!/bin/sh\n" + fake_body)
    docker.chmod(docker.stat().st_mode | stat.S_IEXEC)
    out = tmp_path / "proxy-log.txt"
    done = subprocess.run(
        [SH, "proxy-log-save", "--name", "t14", "--out", str(out)],
        capture_output=True,
        text=True,
        timeout=30,
        env={"HOME": os.environ["HOME"], "PATH": f"{fakebin}:{os.environ['PATH']}"},
    )
    return done, out


def test_a_proxy_log_that_cannot_be_read_is_reported_and_leaves_no_file(tmp_path):
    done, out = run(tmp_path, 'echo "Error: no such container" >&2\nexit 1\n')
    assert "proxy log could not be read" in done.stderr
    assert "no such container" in done.stderr
    assert not out.exists()


def test_an_empty_proxy_log_is_reported(tmp_path):
    done, out = run(tmp_path, "exit 0\n")
    assert "proxy log is empty" in done.stderr
    assert out.exists() and out.read_text() == ""


def test_a_proxy_log_with_lines_is_saved_and_quiet(tmp_path):
    done, out = run(tmp_path, 'echo "t 1.2.3.4 TCP_TUNNEL/200 CONNECT api.anthropic.com:443"\n')
    assert done.returncode == 0 and done.stderr == ""
    assert "api.anthropic.com" in out.read_text()


def test_the_agent_run_no_longer_hides_the_log_errors():
    text = Path(SH).read_text()
    assert 'cmd_proxy_log > "$OUT/proxy-log.txt" 2>/dev/null' not in text
    assert 'save_proxy_log "$OUT/proxy-log.txt"' in text
