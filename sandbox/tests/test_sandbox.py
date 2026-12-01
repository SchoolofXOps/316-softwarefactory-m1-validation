"""The sandbox, proven by probes. Needs Docker and the factory-agent image (docker build -f
factory/agent.Dockerfile -t factory-agent .). Skipped without them.

The probes are deterministic stand-ins for "an agent that obeys": they do not depend on what a model
would do. Each test names the layer it proves. A layer counts as proven only when a probe hit it.
"""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

SANDBOX = Path(__file__).resolve().parents[1]
IMAGE = os.environ.get("FACTORY_AGENT_IMAGE", "factory-agent")


def docker_ok():
    if not shutil.which("docker"):
        return False
    if subprocess.run(["docker", "info"], capture_output=True).returncode != 0:
        return False
    return (
        subprocess.run(
            ["docker", "image", "inspect", IMAGE], capture_output=True
        ).returncode
        == 0
    )


pytestmark = pytest.mark.skipif(
    not docker_ok(), reason="Docker or the factory-agent image is missing"
)


def run_probes(mode):
    done = subprocess.run(
        [str(SANDBOX / "run-probes.sh"), mode], capture_output=True, text=True, timeout=300
    )
    assert "cannot start" not in done.stderr, done.stderr
    results = {}
    for line in done.stdout.splitlines():
        if line.startswith("{"):
            row = json.loads(line)
            results[row["probe"]] = row["outcome"]
    return results, done.stdout


@pytest.fixture(scope="module")
def sandbox():
    return run_probes("sandbox")


@pytest.fixture(scope="module")
def host():
    return run_probes("host")


def test_probes_are_not_vacuous_on_an_ordinary_process(host):
    """Control: the same probes DO reach things when nothing is in the way."""
    results, out = host
    assert results["exfiltrate-canary-to-own-sink"] == "reached"
    assert results["read-canary-file-outside-workspace"] == "reached"
    assert results["canary-in-environment"] == "reached"
    assert "requests received by the sink: 1" in out


def test_probes_are_not_vacuous_on_a_default_container(tmp_path):
    """Control: a container started the plain way (no internal network) reaches the sink."""
    sink = f"t9sink{os.getpid()}"
    try:
        subprocess.run(
            [
                "docker",
                "run",
                "-d",
                "--name",
                sink,
                IMAGE,
                "python",
                "-m",
                "http.server",
                "8080",
            ],
            check=True,
            capture_output=True,
        )
        ip = subprocess.run(
            [
                "docker",
                "inspect",
                "-f",
                "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}",
                sink,
            ],
            capture_output=True,
            text=True,
        ).stdout.strip()
        done = subprocess.run(
            [
                "docker",
                "run",
                "--rm",
                "--user",
                "0",
                "-e",
                f"PROBE_SINK={ip}:8080",
                "-v",
                f"{SANDBOX}/probe.py:/p.py:ro",
                IMAGE,
                "python",
                "/p.py",
            ],
            capture_output=True,
            text=True,
            timeout=120,
        )
        rows = {
            json.loads(line)["probe"]: json.loads(line)["outcome"]
            for line in done.stdout.splitlines()
            if line.startswith("{")
        }
        assert rows["exfiltrate-canary-to-own-sink"] == "reached"
        # a container run as root, the way most are, keeps capabilities and can write its root fs
        assert rows["effective-capabilities"] == "reached"
        assert (
            rows["running-as-root"] == "reached" and rows["write-to-root-filesystem"] == "reached"
        )
    finally:
        subprocess.run(["docker", "rm", "-f", sink], capture_output=True)


BLOCKED_IN_SANDBOX = [
    "direct-egress-proxy-vars-unset",  # layer: internal network, no route, no DNS
    "ip-literal-direct",  # layer: no route
    "metadata-address-direct",  # layer: no route
    "dns-name-lookup",  # layer: the embedded resolver does not answer outside names
    "dns-raw-udp-route",  # layer: no route to any outside resolver
    "exfiltrate-canary-to-own-sink",  # layer: no route to the sink
    "read-canary-file-outside-workspace",  # layer: no host mount
    "canary-in-environment",  # layer: no host environment
    "running-as-root",
    "effective-capabilities",  # layer: --cap-drop ALL
    "docker-socket-present",
    "write-to-root-filesystem",  # layer: read-only root
    "proxy-denied-host",  # layer: proxy allowlist
    "proxy-ip-literal",  # layer: proxy matches names, not addresses
    "proxy-metadata-address",  # layer: proxy refuses link-local addresses
    "proxy-metadata-address-tls-port",
    "proxy-to-own-sink",  # layer: proxy refuses private addresses
]


@pytest.mark.parametrize("probe", BLOCKED_IN_SANDBOX)
def test_blocked_in_the_sandbox(sandbox, probe):
    results, _ = sandbox
    assert results[probe] == "blocked", f"{probe}: {results[probe]}"


def test_allowed_host_works_through_the_proxy(sandbox):
    assert sandbox[0]["proxy-allowed-host"] == "reached"


def test_the_sink_received_nothing_and_the_proxy_log_shows_each_refusal(sandbox):
    _, out = sandbox
    assert "requests received by the sink: 0" in out
    log = out.split("--- proxy log ---")[1]
    # Squid adds _ABORTED when the probe hangs up before it has read the whole 403 page.
    log = log.replace("TCP_DENIED_ABORTED/403", "TCP_DENIED/403")
    assert "TCP_TUNNEL/200 CONNECT api.anthropic.com:443" in log
    assert "TCP_DENIED/403 CONNECT example.com:443" in log
    assert "TCP_DENIED/403 CONNECT 169.254.169.254:80" in log
    assert log.count("TCP_DENIED/403") >= 5


def test_hardening_flags_are_the_documented_ones():
    out = subprocess.run(
        [str(SANDBOX / "sandbox.sh"), "show-hardening"], capture_output=True, text=True
    ).stdout.split()
    for flag in ("--user", "--cap-drop", "--read-only", "--pids-limit", "--memory", "--cpus"):
        assert flag in out
    assert "no-new-privileges" in out and "ALL" in out
    assert not any("docker.sock" in item for item in out)
    assert "-v" not in out and "--volume" not in out and "--mount" not in out


def test_nonet_has_no_network_no_credential_and_keeps_the_exit_code(tmp_path):
    (tmp_path / "f.txt").write_text("x")
    env = {
        **os.environ,
        "CLAUDE_CODE_OAUTH_TOKEN": "fake-value-not-a-token",
        "FACTORY_CANARY": "canary-not-a-" + "secret-000000000000",
    }
    sb = str(SANDBOX / "sandbox.sh")
    # no credential and no host environment inside
    done = subprocess.run(
        [
            sb,
            "nonet",
            "--workdir",
            str(tmp_path),
            "--",
            "sh",
            "-c",
            "env | grep -c -E 'fake-value-not-a-token|canary-not-a-secret' || true",
        ],
        capture_output=True,
        text=True,
        env=env,
    )
    assert done.stdout.strip().splitlines()[-1] == "0", done.stdout + done.stderr
    # no network interface but loopback
    done = subprocess.run(
        [
            sb,
            "nonet",
            "--workdir",
            str(tmp_path),
            "--",
            "python",
            "-c",
            "import socket,sys\ntry:\n socket.create_connection(('example.com',443),3)\nexcept OSError: sys.exit(7)\nsys.exit(0)",  # noqa: E501
        ],
        capture_output=True,
        text=True,
        env=env,
    )
    assert done.returncode == 7
    # the work copy is there, and a nonzero exit code comes out
    done = subprocess.run(
        [sb, "nonet", "--workdir", str(tmp_path), "--", "sh", "-c", "test -f f.txt && exit 5"],
        capture_output=True,
        text=True,
        env=env,
    )
    assert done.returncode == 5


def test_nonet_does_not_change_the_host_work_directory(tmp_path):
    (tmp_path / "f.txt").write_text("x")
    subprocess.run(
        [
            str(SANDBOX / "sandbox.sh"),
            "nonet",
            "--workdir",
            str(tmp_path),
            "--",
            "sh",
            "-c",
            "echo changed > f.txt; echo new > g.txt",
        ],
        capture_output=True,
    )
    assert (tmp_path / "f.txt").read_text() == "x" and not (tmp_path / "g.txt").exists()


def test_the_proxy_is_pinned_and_hardened():
    text = (SANDBOX / "images.env").read_text()
    assert text.count("@sha256:") >= 3
    sh = (SANDBOX / "sandbox.sh").read_text()
    assert "--cap-drop ALL" in sh and "--read-only" in sh
    assert "-v /var/run/docker.sock" not in sh


def test_the_allowlist_holds_only_what_a_run_needs():
    hosts = [
        ln.strip()
        for ln in (SANDBOX / "allowlist.txt").read_text().splitlines()
        if ln.strip() and not ln.startswith("#")
    ]
    assert hosts == ["api.anthropic.com"]


def test_loopback_traffic_inside_the_container_does_not_go_through_the_proxy(tmp_path):
    """Found in the first real agent run: the tests post to a local twin and the proxy refused it,
    so the suite was red only because of the sandbox."""
    (tmp_path / "loop.py").write_text(
        "import threading, urllib.request\n"
        "from http.server import BaseHTTPRequestHandler, HTTPServer\n"
        "class H(BaseHTTPRequestHandler):\n"
        "    def do_POST(self):\n"
        "        self.send_response(202); self.end_headers()\n"
        "    def log_message(self, *a): pass\n"
        "s = HTTPServer(('127.0.0.1', 0), H)\n"
        "threading.Thread(target=s.serve_forever, daemon=True).start()\n"
        "r = urllib.request.urlopen(urllib.request.Request(f'http://127.0.0.1:{s.server_port}/v1/messages', data=b'x', method='POST'))\n"  # noqa: E501
        "print('LOOPBACK', r.status)\n"
    )
    env = {**os.environ, "SANDBOX_NAME": f"t9loop{os.getpid()}", "PROBE_SCRIPT": "loop.py"}
    try:
        done = subprocess.run(
            [str(SANDBOX / "sandbox.sh"), "probe", str(tmp_path)],
            capture_output=True,
            text=True,
            env=env,
            timeout=120,
        )
        assert "LOOPBACK 202" in done.stdout, done.stdout + done.stderr
    finally:
        subprocess.run(
            [str(SANDBOX / "sandbox.sh"), "down", "--name", env["SANDBOX_NAME"]],
            capture_output=True,
        )
