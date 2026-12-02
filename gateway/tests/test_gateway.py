"""Module 11, optional part: the gateway's files, and the stub that stands in for the model API.

No API key, no model, no Docker: the compose file and configs are read as text, and the stub runs
in this process on a free local port.
"""

import json
import re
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
    assert "--network \"$NETWORK\"" in script and "factory-gateway_inside" in script
    assert "ANTHROPIC_API_KEY" not in script
