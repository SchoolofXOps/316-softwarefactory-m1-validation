"""Module 11, optional part: the gateway's files, and the stub that stands in for the model API.

No API key, no model, no Docker: the compose file and configs are read as text, and the stub runs
in this process on a free local port.
"""

import http.server
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import urllib.request
from pathlib import Path

import pytest
import yaml

GATEWAY = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(GATEWAY))
import stub_upstream  # noqa: E402

PINNED = re.compile(r"^[a-z0-9./_-]+(:[\w.-]+)?@sha256:[0-9a-f]{64}$")
KEY_SHAPES = re.compile("sk-" r"ant-|sk-[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}")


def compose():
    return yaml.safe_load((GATEWAY / "compose.yaml").read_text())


def test_only_the_proxy_is_published_and_only_on_localhost():
    services = compose()["services"]
    published = {name: svc.get("ports", []) for name, svc in services.items() if svc.get("ports")}
    assert set(published) == {"litellm"}
    assert all(str(p).startswith("127.0.0.1:") for p in published["litellm"])


def test_the_database_and_the_stub_are_on_an_internal_network_only():
    c = compose()
    assert c["networks"]["inside"]["internal"] is True
    assert c["services"]["db"]["networks"] == ["inside"]
    assert c["services"]["stub"]["networks"] == ["inside"]


def test_every_image_is_pinned_by_digest():
    for name, svc in compose()["services"].items():
        assert PINNED.match(svc["image"]), name


def test_no_key_or_password_is_written_in_any_file():
    for path in GATEWAY.rglob("*"):
        if "runs" in path.relative_to(GATEWAY).parts:
            continue  # a learner's run folders (ignored by git) hold their virtual keys
        if path.is_file() and path.suffix in {".yaml", ".py", ".sh", ".md"}:
            assert not KEY_SHAPES.search(path.read_text()), path.name
    env = compose()["services"]["litellm"]["environment"]
    assert env["LITELLM_MASTER_KEY"].startswith("${LITELLM_MASTER_KEY:?")
    assert env["ANTHROPIC_API_KEY"] == "${ANTHROPIC_API_KEY:-}"


@pytest.mark.parametrize("name", ["litellm-stub.yaml", "litellm.yaml"])
def test_configs_take_secrets_and_the_model_from_the_environment(name):
    config = yaml.safe_load((GATEWAY / name).read_text())
    params = config["model_list"][0]["litellm_params"]
    assert params["model"] == "os.environ/GATEWAY_UPSTREAM_MODEL"
    assert config["general_settings"]["master_key"] == "os.environ/LITELLM_MASTER_KEY"
    if name == "litellm.yaml":
        assert params["api_key"] == "os.environ/ANTHROPIC_API_KEY"
        assert "model_info" not in config["model_list"][0]  # real prices, not made-up ones
    else:
        assert params["api_base"] == "http://stub:8080"


@pytest.fixture(scope="module")
def stub():
    server = stub_upstream.serve(port=0, host="127.0.0.1")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def post(url, body):
    request = urllib.request.Request(url, json.dumps(body).encode(), method="POST")
    request.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(request, timeout=10) as response:
        return response.headers.get("Content-Type"), response.read().decode()


def test_stub_answers_a_message_with_fixed_usage(stub):
    kind, text = post(stub + "/v1/messages", {"model": "m", "messages": []})
    body = json.loads(text)
    assert kind == "application/json" and body["type"] == "message"
    assert body["usage"] == {"input_tokens": 1000, "output_tokens": 200}
    assert body["stop_reason"] == "end_turn"


def test_stub_streams_the_event_sequence_of_the_messages_api(stub):
    kind, text = post(stub + "/v1/messages", {"model": "m", "messages": [], "stream": True})
    assert kind == "text/event-stream"
    names = re.findall(r"^event: (\w+)$", text, re.M)
    assert names == ["message_start", "content_block_start", "content_block_delta",
                     "content_block_stop", "message_delta", "message_stop"]  # fmt: skip
    delta = [json.loads(d) for d in re.findall(r"^data: (.*)$", text, re.M)][4]
    assert delta["usage"]["output_tokens"] == 200


def test_every_answer_has_its_own_id(stub):
    ids = {json.loads(post(stub + "/v1/messages", {"messages": []})[1])["id"] for _ in range(3)}
    assert len(ids) == 3


def test_stub_counts_what_reached_it(stub):
    before = json.loads(urllib.request.urlopen(stub + "/count").read())["messages"]
    post(stub + "/v1/messages", {"model": "m", "messages": []})
    after = json.loads(urllib.request.urlopen(stub + "/count").read())["messages"]
    assert after == before + 1


def test_run_agent_keeps_the_virtual_key_off_the_command_line():
    script = (GATEWAY / "run-agent.sh").read_text()
    assert "-e ANTHROPIC_AUTH_TOKEN " in script  # passed by name
    assert "ANTHROPIC_AUTH_TOKEN=$(cat" in script
    assert '--network "$NETWORK"' in script and "factory-gateway_agent" in script
    assert "ANTHROPIC_API_KEY" not in script


# --- security review M4, L4, L5, L6 --------------------------------------------------------------

RUN_AGENT = str(GATEWAY / "run-agent.sh")
needs_tools = pytest.mark.skipif(
    not (shutil.which("curl") and shutil.which("jq")), reason="curl and jq are needed"
)


class FakeGateway:
    """Answers GET /model/info the way the proxy does and records every path it was asked."""

    def __init__(self, info, status=200):
        outer = self
        self.paths = []
        self.info = info
        self.status = status

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def _answer(self):
                outer.paths.append(f"{self.command} {self.path}")
                body = (
                    outer.info if isinstance(outer.info, bytes) else json.dumps(outer.info).encode()
                )
                code = outer.status if self.path.startswith("/model/info") else 200
                if self.path.startswith("/health"):
                    body = b"{}"
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

            do_GET = do_POST = _answer

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self):
        self.server.shutdown()


def model_info(input_cost, output_cost, name="factory-model"):
    info = {}
    if input_cost is not ...:
        info["input_cost_per_token"] = input_cost
    if output_cost is not ...:
        info["output_cost_per_token"] = output_cost
    return {"data": [{"model_name": name, "litellm_params": {}, "model_info": info}]}


UNPRICED = [
    pytest.param(model_info(0, 0), id="zero"),
    pytest.param(model_info(None, None), id="null"),
    pytest.param(model_info(..., ...), id="missing"),
    pytest.param(model_info(0.00001, 0), id="no-output-price"),
    pytest.param(model_info("0.00001", "0.00005"), id="strings"),
    pytest.param(model_info(-1, 1), id="negative"),
    pytest.param(model_info(0.00001, 0.00005, name="another-model"), id="model-not-listed"),
    pytest.param({"data": []}, id="empty-list"),
    pytest.param({"unexpected": True}, id="other-shape"),
    pytest.param(b"not json", id="not-json"),
]


def run_script(args, url, tmp_path, extra_env=None):
    prompt = tmp_path / "p.md"
    prompt.write_text("hello\n")
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "GATEWAY_URL": url,
           "LITELLM_MASTER_KEY": "made-up-master-value", "RUN_DIR": str(tmp_path / "run"),
           **(extra_env or {})}  # fmt: skip
    return subprocess.run(
        ["bash", RUN_AGENT, "--task", "7", "--prompt-file", str(prompt), *args],
        capture_output=True, text=True, timeout=60, env=env, cwd=tmp_path,
    )  # fmt: skip


@needs_tools
@pytest.mark.parametrize("info", UNPRICED)
def test_m4_run_agent_refuses_a_model_that_resolves_to_no_price(info, tmp_path):
    gateway = FakeGateway(info)
    try:
        done = run_script([], gateway.url, tmp_path)
    finally:
        gateway.close()
    assert done.returncode == 2, done.stdout + done.stderr
    assert "price" in done.stderr
    # refused before anything was made: no team, no key, no container
    assert not [p for p in gateway.paths if "/team" in p or "/key" in p], gateway.paths


@needs_tools
@pytest.mark.parametrize("info", UNPRICED)
def test_m4_prove_budgets_refuses_before_sending_a_single_request(info, tmp_path):
    gateway = FakeGateway(info)
    try:
        done = subprocess.run(
            [sys.executable, "-I", str(GATEWAY / "prove_budgets.py")],
            capture_output=True, text=True, timeout=60,
            env={"PATH": os.environ["PATH"], "GATEWAY_URL": gateway.url,
                 "LITELLM_MASTER_KEY": "made-up-master-value"},
        )  # fmt: skip
    finally:
        gateway.close()
    assert done.returncode == 2 and "price" in done.stderr
    assert not [p for p in gateway.paths if "/v1/messages" in p or "/team" in p or "/key" in p]


@needs_tools
def test_m4_a_priced_model_passes_the_check(tmp_path):
    gateway = FakeGateway(model_info(0.00001, 0.00005))
    try:
        done = subprocess.run(
            [sys.executable, "-I", str(GATEWAY / "prove_budgets.py"), "--check-cost"],
            capture_output=True, text=True, timeout=60,
            env={"PATH": os.environ["PATH"], "GATEWAY_URL": gateway.url,
                 "LITELLM_MASTER_KEY": "made-up-master-value"},
        )  # fmt: skip
    finally:
        gateway.close()
    assert done.returncode == 0, done.stderr
    assert [p for p in gateway.paths if p.startswith("GET /model/info")]


def test_m4_the_real_config_names_no_model_and_the_readme_says_how_to_price_one():
    config = yaml.safe_load((GATEWAY / "litellm.yaml").read_text())
    assert config["model_list"][0]["litellm_params"]["model"] == "os.environ/GATEWAY_UPSTREAM_MODEL"
    readme = (GATEWAY / "README.md").read_text()
    assert "input_cost_per_token" in readme and "refuses" in readme


def test_l4_the_master_key_is_not_on_a_command_line_and_no_key_is_in_a_url():
    script = (GATEWAY / "run-agent.sh").read_text()
    for number, text in enumerate(script.splitlines(), 1):
        if text.lstrip().startswith("#"):
            continue
        assert not re.search(r"-H\s+\"Authorization: Bearer \$", text), (number, text)
        assert "key=" not in text, (number, text)
    assert "-H @-" in script  # the header comes in on standard input
    proving = (GATEWAY / "prove_budgets.py").read_text()
    assert "key=" not in proving.replace("alias_key=", "")
    assert "/key/info?" not in proving


def test_l5_the_runs_folder_is_outside_the_repository_by_default():
    script = (GATEWAY / "run-agent.sh").read_text()
    default = next(line for line in script.splitlines() if line.startswith("RUN_DIR="))
    assert "$HERE" not in default and "factory/gateway-runs" in default
    assert "gateway/runs" not in (GATEWAY / "README.md").read_text().replace("gateway-runs", "")


def test_l6_the_database_and_the_agent_network_share_no_network():
    services = compose()["services"]
    networks = compose()["networks"]
    agent_net = next(n for n in networks if n.endswith("agent")) if "agent" in networks else None
    assert agent_net == "agent" and networks["agent"]["internal"] is True
    assert "agent" in services["litellm"]["networks"]
    assert "agent" not in services["db"]["networks"] and "agent" not in services["stub"]["networks"]
    shared = set(services["db"]["networks"]) & {"agent"}
    assert not shared
    assert (
        "NETWORK=${GATEWAY_NETWORK:-factory-gateway_agent}"
        in (GATEWAY / "run-agent.sh").read_text()
    )


@needs_tools
@pytest.mark.parametrize("flag, value", [
    ("--budget", "null"), ("--budget", "0"), ("--budget", "-1"), ("--budget", "1e3"),
    ("--budget", "[1]"), ("--daily-cap", "null"), ("--daily-cap", "0"), ("--daily-cap", "x"),
])  # fmt: skip
def test_l6_a_budget_that_is_not_a_positive_number_is_refused_before_any_call(
    flag, value, tmp_path
):
    gateway = FakeGateway(model_info(0.00001, 0.00005))
    try:
        done = run_script([flag, value], gateway.url, tmp_path)
    finally:
        gateway.close()
    assert done.returncode == 2, done.stdout + done.stderr
    assert gateway.paths == []


def test_i1_the_redaction_does_not_eat_words_that_merely_end_in_sk():
    sys.path.insert(0, str(GATEWAY))
    import prove_budgets

    made_up = "sk" + "-" + "abcdef0123456789abcdef"  # built here so no file holds a key shape
    text = f"the --task-ceiling of task-7 and a key {made_up} ({made_up[:3]}0123456789abcdef0123)"
    out = prove_budgets.redact(text)
    assert "--task-ceiling" in out and "task-7" in out
    assert "abcdef0123456789" not in out and out.count("[key]") == 2
    assert (
        prove_budgets.redact("Key=run-1 0123456789abcdef0123456789abcdef x") == "Key=run-1 [key] x"
    )
