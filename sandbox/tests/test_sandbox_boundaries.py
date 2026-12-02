"""The sandbox's edges: the proxy's rules and its DNS lookups, the network, one task's state, and
what the wrapper hands in and takes out.

No model, no real credential, and no host outside this machine. The DNS tests use a resolver that
the test starts on an internal network. The host test only connects to a listener that the test
starts itself. The "agent" is a stub that runs the prompt it is given as a shell script.
"""

import os
import re
import shutil
import subprocess
import time
from pathlib import Path

import pytest

SANDBOX = Path(__file__).resolve().parents[1]
SH = str(SANDBOX / "sandbox.sh")
IMAGE = os.environ.get("FACTORY_AGENT_IMAGE", "factory-agent")
PIN = dict(
    line.split("=", 1)
    for line in (SANDBOX / "images.env").read_text().splitlines()
    if "=" in line and not line.startswith("#")
)
TAG = f"t9edge{os.getpid()}"


def docker(*args, check=True, **kwargs):
    done = subprocess.run(["docker", *args], capture_output=True, text=True, **kwargs)
    assert not check or done.returncode == 0, done.stderr
    return done


def docker_ok():
    if not shutil.which("docker"):
        return False
    return all(
        subprocess.run(["docker", *cmd], capture_output=True).returncode == 0
        for cmd in (["info"], ["image", "inspect", IMAGE])
    )


needs_docker = pytest.mark.skipif(not docker_ok(), reason="Docker or the agent image is missing")


# ---- the proxy -------------------------------------------------------------------------------
def rules():
    text = (SANDBOX / "proxy" / "squid.conf").read_text()
    return [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.startswith("#")]


def test_names_are_compared_without_dns_and_every_cheap_check_comes_before_the_address_check():
    conf = rules()
    assert 'acl allowed_hosts dstdomain -n "/etc/squid/allowlist.txt"' in conf
    assert [ln for ln in conf if ln.startswith("http_access")] == [
        "http_access deny !CONNECT",
        "http_access deny !TLS_port",
        "http_access deny !allowed_hosts",
        "http_access deny private_dst",
        "http_access allow all",
    ]


RESOLVER = r"""
import socket, struct
# Answers every A query with a private address and every PTR query with the allowed name.
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
s.bind(("0.0.0.0", 53))
print("READY", flush=True)
def name(n):
    return b"".join(bytes([len(p)]) + p.encode() for p in n.split(".")) + b"\0"
while True:
    q, who = s.recvfrom(1024)
    parts, i = [], 12
    while q[i]:
        parts.append(q[i + 1 : i + 1 + q[i]].decode())
        i += q[i] + 1
    kind = struct.unpack(">H", q[i + 1 : i + 3])[0]
    print("QUERY", kind, ".".join(parts), flush=True)
    data = {1: bytes([10, 9, 8, 7]), 12: name("api.anthropic.com")}.get(kind)
    head = q[:2] + b"\x81\x80" + q[4:6] + struct.pack(">HHH", 1 if data else 0, 0, 0)
    out = head + q[12 : i + 5]
    if data:
        out += b"\xc0\x0c" + struct.pack(">HHIH", kind, 1, 60, len(data)) + data
    s.sendto(out, who)
"""
ASK = r"""
import socket, sys
for target in sys.argv[2:]:
    s = socket.create_connection((sys.argv[1], 3128), 10)
    method, target = target.split("=", 1) if "=" in target else ("CONNECT", target)
    s.sendall(f"{method} {target} HTTP/1.1\r\nHost: x\r\n\r\n".encode())
    print(target, s.recv(4096).split(b" ")[1].decode(), flush=True)
    s.close()
"""


@pytest.fixture(scope="module")
def proxy(tmp_path_factory):
    """The real squid.conf and allowlist, with one line added: ask our own resolver."""
    conf = tmp_path_factory.mktemp("squid") / "squid.conf"
    net, dns, squid = f"{TAG}-dnsnet", f"{TAG}-dns", f"{TAG}-squid"
    try:
        docker("network", "create", "--internal", net)
        docker("run", "-d", "--name", dns, "--network", net, PIN["PYTHON_BASE_IMAGE"],
               "python", "-c", RESOLVER)  # fmt: skip
        template = "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}"
        ip = docker("inspect", "-f", template, dns).stdout.strip()
        text = (SANDBOX / "proxy" / "squid.conf").read_text()
        conf.write_text(f"{text}\ndns_nameservers {ip}\n")
        docker("run", "-d", "--name", squid, "--network", net, "--tmpfs", "/var/run/squid",
               "--tmpfs", "/var/log/squid:mode=0777", "--tmpfs", "/var/spool/squid",
               "-v", f"{conf}:/etc/squid/squid.conf:ro",
               "-v", f"{SANDBOX}/allowlist.txt:/etc/squid/allowlist.txt:ro",
               "--entrypoint", "squid", PIN["PROXY_IMAGE"], "-f", "/etc/squid/squid.conf",
               "-NYC")  # fmt: skip
        for _ in range(50):
            ready = "test -f /var/log/squid/access.log"
            if docker("exec", squid, "sh", "-c", ready, check=False).returncode == 0:
                break
            time.sleep(0.2)

        def ask(*targets):
            before = docker("logs", dns).stdout.count("QUERY")
            out = docker("run", "--rm", "--network", net, PIN["PYTHON_BASE_IMAGE"],
                         "python", "-c", ASK, squid, *targets, timeout=90).stdout  # fmt: skip
            time.sleep(0.5)
            queries = [ln for ln in docker("logs", dns).stdout.splitlines() if "QUERY" in ln]
            return dict(ln.split(" ") for ln in out.splitlines()), queries[before:]

        yield ask
    finally:
        docker("rm", "-f", "-v", squid, dns, check=False)
        docker("network", "rm", net, check=False)


@needs_docker
def test_a_refused_name_port_or_method_causes_no_dns_lookup(proxy):
    targets = ["made-up-label.example.invalid:443", "api.anthropic.com:80"]
    codes, queries = proxy(*targets, "GET=http://api.anthropic.com/")
    assert set(codes.values()) == {"403"} and len(codes) == 3
    assert queries == []


@needs_docker
def test_an_address_whose_reverse_name_is_the_allowed_host_is_refused_without_a_lookup(proxy):
    # 192.0.2.0/24 is reserved for documentation. The resolver would answer "api.anthropic.com".
    codes, queries = proxy("192.0.2.7:443", "[2001:db8::7]:443")
    assert set(codes.values()) == {"403"} and len(codes) == 2
    assert queries == []


@needs_docker
def test_the_allowed_name_is_looked_up_and_a_private_answer_is_refused(proxy):
    """Also the control: our resolver is the one the proxy asks, so an empty log means no lookup."""
    codes, queries = proxy("api.anthropic.com:443")
    assert codes == {"api.anthropic.com:443": "403"}
    assert any(q == "QUERY 1 api.anthropic.com" for q in queries)


# ---- the network -----------------------------------------------------------------------------
@pytest.fixture
def name():
    made = f"{TAG}n{time.monotonic_ns() % 10**8}"
    yield made
    subprocess.run([SH, "down", "--name", made], capture_output=True)
    for extra in ("foreign", "agent-x"):
        docker("rm", "-f", f"{made}-{extra}", check=False)
    docker("network", "rm", f"{made}-int", f"{made}-ext", check=False)


def up(name, **env):
    return subprocess.run(
        [SH, "up", "--name", name], capture_output=True, text=True, env={**os.environ, **env}
    )


@needs_docker
@pytest.mark.parametrize("flags", [[], ["--internal"]], ids=["ordinary", "internal-not-isolated"])
def test_up_refuses_an_existing_network_that_is_not_isolated(name, flags):
    docker("network", "create", *flags, f"{name}-int")
    done = up(name)
    assert done.returncode == 2 and "not an isolated internal network" in done.stderr
    assert docker("inspect", f"{name}-proxy", check=False).returncode != 0


@needs_docker
def test_up_makes_a_network_with_no_address_on_the_host_and_refuses_a_stranger_on_it(name):
    assert up(name).returncode == 0
    text = docker("network", "inspect", "-f", "{{.Internal}} {{json .Options}}", f"{name}-int")
    assert text.stdout.startswith("true ") and text.stdout.count('"isolated"') == 2
    docker("run", "-d", "--name", f"{name.replace('t9', 'x9')}-foreign", "--network",
           f"{name}-int", IMAGE, "sleep", "60")  # fmt: skip
    try:
        done = up(name)
        assert done.returncode == 2 and "another container" in done.stderr
    finally:
        docker("rm", "-f", f"{name.replace('t9', 'x9')}-foreign")


@needs_docker
def test_a_proxy_started_with_other_rules_is_replaced_and_a_current_one_is_kept(name, tmp_path):
    copy = tmp_path / "sandbox"
    shutil.copytree(SANDBOX, copy, ignore=shutil.ignore_patterns("__pycache__", "tests"))

    def go():
        cmd = [str(copy / "sandbox.sh"), "up", "--name", name]
        assert subprocess.run(cmd, capture_output=True).returncode == 0
        return docker("inspect", "-f", "{{.Id}}", f"{name}-proxy").stdout

    first = go()
    assert go() == first
    with (copy / "allowlist.txt").open("a") as handle:
        handle.write("made-up.example.invalid\n")
    second = go()
    assert second != first
    allow = docker("exec", "-u", "proxy", f"{name}-proxy", "cat", "/etc/squid/allowlist.txt")
    assert "made-up.example.invalid" in allow.stdout


def test_an_engine_without_isolated_mode_is_refused_and_nothing_is_created(tmp_path):
    calls = tmp_path / "calls"
    fake = tmp_path / "docker"
    fake.write_text(
        f'#!/bin/sh\necho "$@" >> {calls}\n'
        'case "$1" in version) echo 27.5.1 ;; info) ;; *) exit 1 ;; esac\n'
    )
    fake.chmod(0o755)
    done = up("t9old", PATH=f"{tmp_path}:{os.environ['PATH']}")
    assert done.returncode == 2 and "Docker Engine 28" in done.stderr
    assert not re.search(r"^(run|network create)", calls.read_text(), re.M)


LISTEN = (
    "import socket\ns = socket.socket()\ns.bind(('0.0.0.0', 0))\ns.listen()\n"
    "print(s.getsockname()[1], flush=True)\nwhile True:\n    s.accept()[0].close()\n"
)
CONNECT = (
    "import socket, sys\ntry:\n    socket.create_connection((sys.argv[1], int(sys.argv[2])), 3)\n"
    "except OSError:\n    sys.exit(7)\n"
)


@needs_docker
def test_the_agents_network_cannot_reach_a_listener_on_the_docker_host(name):
    """The control: from a plain internal network, the same listener can be reached."""
    host, plain = f"{name}-host", f"{name}-plain"
    try:
        # On the Docker host itself: the runner, or the VM that the laptop's engine runs in.
        docker("run", "-d", "--name", host, "--network", "host", PIN["PYTHON_BASE_IMAGE"],
               "python", "-c", LISTEN)  # fmt: skip
        for _ in range(50):
            port = docker("logs", host).stdout.strip()
            if port:
                break
            time.sleep(0.1)
        docker("network", "create", "--internal", plain)
        assert up(name).returncode == 0

        def reach(net):
            subnet = docker("network", "inspect", "-f", "{{(index .IPAM.Config 0).Subnet}}", net)
            first = subnet.stdout.split("/")[0].rsplit(".", 1)[0] + ".1"
            return docker("run", "--rm", "--network", net, PIN["PYTHON_BASE_IMAGE"], "python",
                          "-c", CONNECT, first, port, check=False).returncode  # fmt: skip

        assert reach(plain) == 0
        assert reach(f"{name}-int") == 7
    finally:
        docker("rm", "-f", host, check=False)
        docker("network", "rm", plain, check=False)


# ---- what the wrapper hands in and takes out --------------------------------------------------
STUB = """FROM {image}
USER root
RUN printf '%s\\n' '#!/bin/sh' 'echo "$@" > /tmp/args' 'sh -s' \\
  'echo "{{\\"type\\":\\"result\\",\\"subtype\\":\\"success\\",\\"is_error\\":false,\\"session_id\\":\\"$(cat /tmp/session 2>/dev/null || echo made-up-session)\\"}}"' \\
  > /usr/local/bin/stub && chmod 755 /usr/local/bin/stub \\
  && rm -f "$(command -v claude)" && ln -s /usr/local/bin/stub /usr/local/bin/claude
USER agent
"""  # noqa: E501


@pytest.fixture(scope="module")
def stub():
    image = f"{TAG}-stub"
    docker("build", "-q", "-t", image, "-", input=STUB.format(image=IMAGE))
    yield image
    docker("rmi", "-f", image, check=False)


def agent(stub, name, tmp_path, script, *extra, task="1", env=None, work=None):
    if work is None:
        work = tmp_path / "work"
        (work / "app").mkdir(parents=True, exist_ok=True)
        (work / "app/base.txt").write_text("base\n")
    prompt = tmp_path / "prompt.sh"
    prompt.write_text(script + "\n")
    out = tmp_path / f"out-{time.monotonic_ns()}"
    auth = [] if "--env-file" in extra else ["--token-env"]
    done = subprocess.run(
        [SH, "agent", "--name", name, "--task", task, "--workdir", str(work), "--out", str(out),
         "--prompt-file", str(prompt), *auth, *extra],
        capture_output=True, text=True, timeout=120,
        env={**os.environ, "CLAUDE_CODE_OAUTH_TOKEN": "made-up-value",
             "FACTORY_AGENT_IMAGE": stub,
             # Module 11: the run records go to this test's own ledger, never to ~/factory.
             "FACTORY_LEDGER": str(tmp_path / "ledger.jsonl"),
             "FACTORY_STOP_FILE": str(tmp_path / "STOP"), **(env or {})},
    )  # fmt: skip
    return done, out


@needs_docker
def test_the_wrapper_returns_a_patch_and_never_changes_the_work_directory(stub, name, tmp_path):
    work = tmp_path / "work"
    (work / "factory").mkdir(parents=True)
    (work / "factory/run_state.py").write_text("base\n")
    script = "echo HARMLESS-MARKER > factory/run_state.py; mkdir -p app; echo x > app/new.py"
    done, out = agent(stub, name, tmp_path, script, work=work)
    assert done.returncode == 0, done.stderr
    assert "HARMLESS-MARKER" in (out / "agent.patch").read_text()
    assert (work / "factory/run_state.py").read_text() == "base\n"
    assert not (work / "app").exists()


@needs_docker
def test_one_tasks_state_is_kept_for_its_repairs_and_never_seen_by_another(stub, name, tmp_path):
    look = "cat ~/marker > app/seen.txt 2>/dev/null; echo end >> app/seen.txt"
    assert agent(stub, name, tmp_path, "echo HARMLESS-MARKER > ~/marker")[0].returncode == 0
    _, again = agent(stub, name, tmp_path, look, "--resume", "made-up-session")
    assert "HARMLESS-MARKER" in (again / "agent.patch").read_text()
    _, other = agent(stub, name, tmp_path, look, task="2")
    assert "+end" in (other / "agent.patch").read_text()
    assert "HARMLESS-MARKER" not in (other / "agent.patch").read_text()
    _, fresh = agent(stub, name, tmp_path, look)  # the same task number, but not a repair round
    assert "HARMLESS-MARKER" not in (fresh / "agent.patch").read_text()


@needs_docker
def test_the_state_is_deleted_at_the_end_and_a_repair_without_it_is_refused(stub, name, tmp_path):
    def volumes():
        listed = docker("volume", "ls", "--format", "{{.Name}}").stdout.split()
        return [v for v in listed if v.startswith(f"{name}-")]

    agent(stub, name, tmp_path, "true", task="1")
    agent(stub, name, tmp_path, "true", task="2")
    assert len(volumes()) == 2
    cmd = [SH, "end-task", "--name", name, "--task", "1"]
    assert subprocess.run(cmd, capture_output=True).returncode == 0
    assert len(volumes()) == 1
    done, _ = agent(stub, name, tmp_path, "true", "--resume", "made-up-session")
    assert done.returncode == 2 and "no saved state" in done.stderr
    subprocess.run([SH, "down", "--name", name], capture_output=True)
    assert volumes() == []


@needs_docker
def test_only_the_named_credential_leaves_the_token_file(stub, name, tmp_path):
    creds = tmp_path / "made-up-credentials"
    creds.write_text("OTHER_MADE_UP=second\nCLAUDE_CODE_OAUTH_TOKEN=first=made-up\nTHIRD=x\n")
    script = (
        'test "$CLAUDE_CODE_OAUTH_TOKEN" = first=made-up && echo named > app/env.txt\n'
        "env | grep -c -E '^(OTHER_MADE_UP|THIRD)=' >> app/env.txt"
    )
    done, out = agent(stub, name, tmp_path, script, "--env-file", str(creds))
    patch = (out / "agent.patch").read_text()
    assert "+named" in patch and "+0" in patch, done.stderr + patch
    creds.write_text("OTHER_MADE_UP=second\n")
    done, _ = agent(stub, name, tmp_path, script, "--env-file", str(creds))
    assert done.returncode == 2 and "CLAUDE_CODE_OAUTH_TOKEN" in done.stderr
    assert "second" not in done.stdout + done.stderr


@needs_docker
def test_a_session_id_with_anything_but_plain_characters_is_dropped(stub, name, tmp_path):
    script = "printf 'abc\\\\nevil=made-up' > /tmp/session"
    done, out = agent(stub, name, tmp_path, script)
    assert (out / "session_id").read_text() == ""
    assert "made-up" not in done.stdout + done.stderr
    _, out = agent(stub, name, tmp_path, "printf abc-123 > /tmp/session")
    assert (out / "session_id").read_text() == "abc-123"


@needs_docker
def test_input_files_are_readable_inside_and_the_web_tools_are_off(stub, name, tmp_path):
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    (inputs / "ticket.md").write_text("MADE-UP-TICKET\n")
    script = "cat .factory-run/ticket.md > app/copy.txt; cat /tmp/args >> app/copy.txt"
    done, out = agent(stub, name, tmp_path, script, "--inputs", str(inputs))
    patch = (out / "agent.patch").read_text()
    assert "+MADE-UP-TICKET" in patch, done.stderr
    assert "--disallowedTools WebFetch,WebSearch" in patch
    assert "b/.factory-run/" not in patch


@needs_docker
def test_the_trusted_scripts_are_in_the_gate_container_and_its_code_cannot_change_them(tmp_path):
    trusted, work = tmp_path / "trusted", tmp_path / "work"
    (trusted / "factory").mkdir(parents=True)
    (trusted / "pyproject.toml").write_text("")
    (trusted / "factory/check.py").write_text("print('TRUSTED')\n")
    (work / "factory").mkdir(parents=True)
    (work / "factory/check.py").write_text("print('CANDIDATE')\n")
    (trusted / "factory/inner").mkdir()
    (trusted / "factory/inner/f.txt").write_text("x\n")
    subprocess.run(["chmod", "-R", "a-w", str(trusted)], check=True)  # as the workflow leaves it
    script = (
        "echo changed > /trusted/factory/check.py; rm -rf /trusted/factory; "
        "touch /trusted/new; python -I /trusted/factory/check.py; ls /trusted"
    )
    done = subprocess.run(
        [SH, "nonet", "--workdir", str(work), "--trusted", str(trusted), "--", "sh", "-c", script],
        capture_output=True, text=True,
    )  # fmt: skip
    subprocess.run(["chmod", "-R", "u+w", str(trusted)], check=True)  # so pytest can clean up
    assert done.stdout.split() == ["TRUSTED", "factory", "pyproject.toml"], done.stderr
