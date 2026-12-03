"""The agent's tool list: only the tools the caller names exist, not just auto-approved.

The CLI's --allowedTools only auto-approves; a tool left out of it is still available (read-only
shell commands even run without asking). --tools sets which built-in tools exist at all. The
wrapper passes both, so a list without Bash gives an agent without a shell.

No model and no real credential. The "agent" is the stub from test_sandbox_boundaries.py: it
writes the arguments it was started with into the work directory, and the patch carries them back.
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
TAG = f"t12tools{os.getpid()}"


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

STUB = """FROM {image}
USER root
RUN printf '%s\\n' '#!/bin/sh' 'echo "$@" > /tmp/args' 'sh -s' \\
  'echo "{{\\"type\\":\\"result\\",\\"subtype\\":\\"success\\",\\"is_error\\":false,\\"session_id\\":\\"made-up-session\\"}}"' \\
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


@pytest.fixture
def name():
    made = f"{TAG}n{time.monotonic_ns() % 10**8}"
    yield made
    subprocess.run([SH, "down", "--name", made], capture_output=True)
    docker("rm", "-f", f"{made}-agent-x", check=False)
    docker("network", "rm", f"{made}-int", f"{made}-ext", check=False)


def run_wrapper(tmp_path, image, name, *extra):
    work = tmp_path / "work"
    (work / "app").mkdir(parents=True, exist_ok=True)
    (work / "app/base.txt").write_text("base\n")
    prompt = tmp_path / "prompt.sh"
    prompt.write_text("cat /tmp/args > app/args.txt\n")
    out = tmp_path / f"out-{time.monotonic_ns()}"
    done = subprocess.run(
        [SH, "agent", "--name", name, "--task", "1", "--workdir", str(work), "--out", str(out),
         "--prompt-file", str(prompt), "--token-env", *extra],
        capture_output=True, text=True, timeout=120,
        env={"HOME": os.environ["HOME"], "PATH": os.environ["PATH"],
             "CLAUDE_CODE_OAUTH_TOKEN": "made-up-value", "FACTORY_AGENT_IMAGE": image,
             "FACTORY_LEDGER": str(tmp_path / "ledger.jsonl"),
             "FACTORY_STOP_FILE": str(tmp_path / "STOP")},
    )  # fmt: skip
    return done, out


def argv(out):
    """(--tools value, --allowedTools value) as the agent CLI was started with them."""
    patch = (out / "agent.patch").read_text()
    tools = re.search(r"^\+.*--tools (\S+)", patch, re.M)
    allowed = re.search(r"--allowedTools (.*?) --disallowedTools", patch)
    assert tools and allowed, patch
    return tools.group(1), allowed.group(1)


@needs_docker
def test_bash_is_not_available_when_the_list_has_no_bash(stub, name, tmp_path):
    done, out = run_wrapper(tmp_path, stub, name, "--tools", "Read,Edit,Glob,Grep")
    assert done.returncode == 0, done.stderr
    tools, allowed = argv(out)
    assert tools.split(",") == ["Read", "Edit", "Glob", "Grep"]
    assert "Bash" not in tools and "Bash" not in allowed
    assert "--disallowedTools WebFetch,WebSearch" in (out / "agent.patch").read_text()


@needs_docker
def test_a_bash_pattern_makes_bash_available_and_the_pattern_still_narrows_it(stub, name, tmp_path):
    done, out = run_wrapper(tmp_path, stub, name)  # the default list
    assert done.returncode == 0, done.stderr
    tools, allowed = argv(out)
    assert tools.split(",") == ["Read", "Edit", "Write", "Glob", "Grep", "Bash"]
    assert allowed == "Read,Edit,Write,Glob,Grep,Bash(uv run pytest:*)"


@needs_docker
def test_repeated_names_are_listed_once_in_the_order_they_first_appear(stub, name, tmp_path):
    spec = "Read,Bash(uv run pytest:*),Bash(git diff:*),Edit,Read"
    done, out = run_wrapper(tmp_path, stub, name, "--tools", spec)
    assert done.returncode == 0, done.stderr
    tools, allowed = argv(out)
    assert tools == "Read,Bash,Edit"
    assert allowed == spec


@pytest.mark.parametrize(
    "bad",
    ["", ",", " ", "Read,,Edit", "Read, Edit", "Read;touch x", "Bash(uv run pytest:*", "Re ad",
     "Read\nEdit", "$(id)", "Read,*", "(Bash)", "Bash)"],
)  # fmt: skip
def test_an_empty_or_invalid_list_refuses_to_start_and_never_falls_back_to_the_default(
    bad, name, tmp_path
):
    # The image does not exist, so even a wrapper that let the list through could not reach a model.
    done, out = run_wrapper(tmp_path, "no-such-image-made-up", name, "--tools", bad)
    assert done.returncode == 2, done.stderr
    assert "tool names" in done.stderr, done.stderr
    assert not (out / "agent.patch").exists()
