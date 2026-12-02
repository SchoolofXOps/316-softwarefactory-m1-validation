"""Module 11: the wrapper's stop controls and its telemetry collector, end to end.

No model and no real credential. The "agent" is the same stub as in test_sandbox_boundaries.py:
it runs the prompt it is given as a shell script, so a script can print the lines the agent CLI
prints (stream-json) and then hang, the way a stuck run does. The controls must stop it from
outside, and the collector must keep only the allow-listed fields.
"""

import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

SANDBOX = Path(__file__).resolve().parents[1]
ROOT = SANDBOX.parent
SH = str(SANDBOX / "sandbox.sh")
IMAGE = os.environ.get("FACTORY_AGENT_IMAGE", "factory-agent")
PIN = dict(
    line.split("=", 1)
    for line in (SANDBOX / "images.env").read_text().splitlines()
    if "=" in line and not line.startswith("#")
)
TAG = f"t11c{os.getpid()}"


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


# A stub that prints only what the prompt script prints and exits with the script's status, so a
# test can make the "CLI" end with an error result, or exit non-zero after a success result.
_SUCCESS_TAIL = (
    '\'echo "{{\\"type\\":\\"result\\",\\"subtype\\":\\"success\\",'
    '\\"is_error\\":false,\\"session_id\\":\\"made-up-session\\"}}"\''
)
RAW_STUB = STUB.replace("'sh -s' \\\n  " + _SUCCESS_TAIL, "'exec sh -s'")


@pytest.fixture(scope="module")
def rawstub():
    image = f"{TAG}-rawstub"
    assert RAW_STUB != STUB
    docker("build", "-q", "-t", image, "-", input=RAW_STUB.format(image=IMAGE))
    yield image
    docker("rmi", "-f", image, check=False)


@pytest.fixture
def name():
    made = f"{TAG}n{time.monotonic_ns() % 10**8}"
    yield made
    subprocess.run([SH, "down", "--name", made], capture_output=True)


def line(obj):
    return "printf '%s\\n' '" + json.dumps(obj) + "'"


def assistant(i, tool="Bash", tokens=10):
    return line(
        {
            "type": "assistant",
            "message": {
                "id": f"msg_{i}",
                "usage": {
                    "input_tokens": tokens,
                    "output_tokens": 0,
                    "cache_read_input_tokens": 0,
                    "cache_creation_input_tokens": 0,
                },
                "content": [{"type": "tool_use", "id": f"toolu_{i}", "name": tool, "input": {}}],
            },
        }
    )


def tool_error(i, text="ERROR: file or directory not found: tests/test_missing.py"):
    return line(
        {
            "type": "user",
            "message": {
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": f"toolu_{i}",
                        "is_error": True,
                        "content": text,
                    }
                ]
            },
        }
    )


def agent(stub, name, tmp_path, script, *extra, task="1", env=None, timeout=120):
    work = tmp_path / "work"
    (work / "app").mkdir(parents=True, exist_ok=True)
    (work / "app/base.txt").write_text("base\n")
    prompt = tmp_path / f"prompt-{time.monotonic_ns()}.sh"
    prompt.write_text(script + "\n")
    out = tmp_path / f"out-{time.monotonic_ns()}"
    base_env = {
        "PATH": os.environ["PATH"],
        "HOME": os.environ["HOME"],
        "TMPDIR": os.environ.get("TMPDIR", "/tmp"),
        "CLAUDE_CODE_OAUTH_TOKEN": "made-up-value",
        "FACTORY_AGENT_IMAGE": stub,
        "FACTORY_LEDGER": str(tmp_path / "ledger.jsonl"),
        "FACTORY_STOP_FILE": str(tmp_path / "STOP"),
    }
    start = time.monotonic()
    done = subprocess.run(
        [
            SH,
            "agent",
            "--name",
            name,
            "--task",
            task,
            "--workdir",
            str(work),
            "--out",
            str(out),
            "--prompt-file",
            str(prompt),
            "--token-env",
            *extra,
        ],
        capture_output=True,
        text=True,
        timeout=timeout,
        env={**base_env, **(env or {})},
    )
    return done, out, time.monotonic() - start


def containers(name):
    listed = docker("ps", "-a", "--format", "{{.Names}}").stdout.split()
    return [c for c in listed if c.startswith(f"{name}-") and not c.endswith("-proxy")]


def ledger(tmp_path):
    path = tmp_path / "ledger.jsonl"
    return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []


# --- before the run ------------------------------------------------------------------------------


@needs_docker
def test_a_kill_switch_file_refuses_the_run_before_any_container_starts(stub, name, tmp_path):
    (tmp_path / "STOP").write_text("")
    done, out, _ = agent(stub, name, tmp_path, "echo x > app/x.txt")
    assert done.returncode == 2 and "kill switch" in done.stderr
    assert not (out / "execution.jsonl").exists()
    assert containers(name) == []


@needs_docker
@pytest.mark.parametrize("value", ["on", "stop"])
def test_the_kill_switch_variable_refuses_the_run(stub, name, tmp_path, value):
    done, _, _ = agent(stub, name, tmp_path, "true", env={"FACTORY_KILL_SWITCH": value})
    assert done.returncode == 2 and "kill switch" in done.stderr


@needs_docker
def test_a_stop_file_in_the_trusted_factory_folder_refuses_the_run(stub, name, tmp_path):
    copy = tmp_path / "trusted"
    shutil.copytree(SANDBOX, copy / "sandbox", ignore=shutil.ignore_patterns("tests"))
    shutil.copytree(ROOT / "factory", copy / "factory", ignore=shutil.ignore_patterns("tests"))
    (copy / "factory" / "STOP").write_text("")
    work, prompt = tmp_path / "work", tmp_path / "p.sh"
    work.mkdir()
    prompt.write_text("true\n")
    done = subprocess.run(
        [
            str(copy / "sandbox/sandbox.sh"),
            "agent",
            "--name",
            name,
            "--task",
            "1",
            "--workdir",
            str(work),
            "--out",
            str(tmp_path / "out"),
            "--prompt-file",
            str(prompt),
            "--token-env",
        ],
        capture_output=True,
        text=True,
        timeout=60,
        env={
            "PATH": os.environ["PATH"],
            "HOME": os.environ["HOME"],
            "CLAUDE_CODE_OAUTH_TOKEN": "x",
            "FACTORY_AGENT_IMAGE": stub,
            "FACTORY_STOP_FILE": str(tmp_path / "NO-STOP"),
            "FACTORY_LEDGER": str(tmp_path / "ledger.jsonl"),
        },
    )
    assert done.returncode == 2 and "kill switch" in done.stderr


@needs_docker
def test_the_breaker_refuses_after_three_failed_runs_in_the_ledger(stub, name, tmp_path):
    (tmp_path / "ledger.jsonl").write_text(
        "".join(json.dumps({"task": "1", "exit_code": 1}) + "\n" for _ in range(3))
    )
    done, _, _ = agent(stub, name, tmp_path, "true")
    assert done.returncode == 2 and "circuit breaker" in done.stderr
    done, _, _ = agent(stub, name, tmp_path, "true", "--breaker", "0")
    assert done.returncode == 0, done.stderr


# --- during the run ------------------------------------------------------------------------------


@needs_docker
def test_the_same_error_three_times_stops_a_hanging_run_from_outside(stub, name, tmp_path):
    script = "\n".join([assistant(i) + "; " + tool_error(i) for i in range(3)] + ["sleep 90"])
    done, out, took = agent(stub, name, tmp_path, script)
    assert done.returncode == 3, done.stdout + done.stderr
    assert took < 45
    stop = json.loads((out / "stop.json").read_text())
    assert stop["control"] == "repeated_error" and stop["count"] == 3
    assert "file or directory" not in json.dumps(stop)
    record = ledger(tmp_path)[-1]
    assert record["exit_code"] == 3 and record["stopped_by"] == "repeated_error"
    assert record["tool_calls"] == 3
    assert containers(name) == []


@needs_docker
def test_the_usage_ceiling_stops_the_run_and_refuses_the_next_round(stub, name, tmp_path):
    script = "\n".join([assistant(i, tokens=600) for i in range(3)] + ["sleep 90"])
    done, out, took = agent(stub, name, tmp_path, script, "--ceiling", "1500")
    assert done.returncode == 3 and took < 45
    assert json.loads((out / "stop.json").read_text())["control"] == "usage_ceiling"
    assert ledger(tmp_path)[-1]["tokens"]["total"] == 1800
    done, _, _ = agent(stub, name, tmp_path, "true", "--task-ceiling", "1500", "--breaker", "0")
    assert done.returncode == 2 and "usage ceiling" in done.stderr
    done, _, _ = agent(
        stub, name, tmp_path, "true", "--task-ceiling", "1500", "--breaker", "0", task="2"
    )
    assert done.returncode == 0


@needs_docker
def test_a_kill_switch_set_during_the_run_stops_it(stub, name, tmp_path):
    (tmp_path / "w").mkdir()
    (tmp_path / "w" / "base.txt").write_text("base\n")  # the baseline commit needs a file
    (tmp_path / "p.sh").write_text("sleep 90\n")
    proc = subprocess.Popen(
        [
            SH,
            "agent",
            "--name",
            name,
            "--task",
            "1",
            "--workdir",
            str(tmp_path / "w"),
            "--out",
            str(tmp_path / "out"),
            "--prompt-file",
            str(tmp_path / "p.sh"),
            "--token-env",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env={
            "PATH": os.environ["PATH"],
            "HOME": os.environ["HOME"],
            "CLAUDE_CODE_OAUTH_TOKEN": "x",
            "FACTORY_AGENT_IMAGE": stub,
            "FACTORY_STOP_FILE": str(tmp_path / "STOP"),
            "FACTORY_LEDGER": str(tmp_path / "ledger.jsonl"),
        },
    )
    time.sleep(8)
    (tmp_path / "STOP").write_text("")
    _, err = proc.communicate(timeout=45)
    assert proc.returncode == 3, err
    assert json.loads((tmp_path / "out/stop.json").read_text())["control"] == "kill_switch"


@needs_docker
def test_a_normal_run_is_recorded_and_not_stopped(stub, name, tmp_path):
    done, out, _ = agent(stub, name, tmp_path, assistant(1, "Read") + "\necho x > app/x.txt")
    assert done.returncode == 0, done.stderr
    assert not (out / "stop.json").exists()
    record = ledger(tmp_path)[-1]
    assert record["exit_code"] == 0 and record["stopped_by"] is None
    assert record["tool_calls_by_name"] == {"Read": 1}


# --- telemetry -----------------------------------------------------------------------------------

SEND = r"""python3 - <<'EOF'
import json, urllib.request
def a(k, v): return {"key": k, "value": {"stringValue": v}}
doc = {"resourceSpans": [{"resource": {"attributes": [a("service.name", "claude-code"),
    a("user.email", "made-up@example.invalid"), a("session.id", "made-up-session")]},
  "scopeSpans": [{"spans": [{"traceId": "0af7651916cd43dd8448eb211c80319c",
    "spanId": "b7ad6b7169203331", "name": "claude_code.tool", "kind": 1,
    "startTimeUnixNano": "1700000000000000000", "endTimeUnixNano": "1700000001000000000",
    "attributes": [a("tool_name", "Bash"), a("full_command", "MADE-UP-COMMAND")]}]}]}]}
req = urllib.request.Request("http://otel:4318/v1/traces", json.dumps(doc).encode(),
                             {"Content-Type": "application/json"})
print(urllib.request.urlopen(req, timeout=10).status, file=open("app/sent.txt", "w"))
EOF
env | grep -E '^(OTEL_|CLAUDE_CODE_ENABLE_TELEMETRY|CLAUDE_CODE_ENHANCED|NO_PROXY)' \
  | sort > app/env.txt
"""


@needs_docker
def test_telemetry_goes_to_a_collector_on_the_internal_network_and_only_allowed_keys_leave(
    stub, name, tmp_path
):
    done, out, _ = agent(stub, name, tmp_path, SEND, "--telemetry")
    assert done.returncode == 0, done.stderr
    patch = (out / "agent.patch").read_text()
    assert "+200" in patch  # the collector accepted it
    assert "+CLAUDE_CODE_ENABLE_TELEMETRY=1" in patch
    assert "+OTEL_EXPORTER_OTLP_ENDPOINT=http://otel:4318" in patch
    assert "+OTEL_LOG_USER_PROMPTS=0" in patch and "+OTEL_LOG_TOOL_DETAILS=0" in patch
    assert "+OTEL_METRICS_INCLUDE_SESSION_ID=false" in patch
    assert "otel" in [x for x in patch.split("\n") if x.startswith("+NO_PROXY=")][0]
    traces = (out / "telemetry" / "traces.jsonl").read_text()
    assert "claude_code.tool" in traces and "Bash" in traces
    for gone in ("made-up@example.invalid", "made-up-session", "MADE-UP-COMMAND", "user.email"):
        assert gone not in traces
    assert containers(name) == []
    vols = docker("volume", "ls", "--format", "{{.Name}}").stdout.split()
    assert not [v for v in vols if v.startswith(f"{name}-otel")]


@needs_docker
def test_without_the_flag_there_is_no_collector_and_no_telemetry(stub, name, tmp_path):
    script = "env | grep -c CLAUDE_CODE_ENABLE_TELEMETRY > app/n.txt || true"
    done, out, _ = agent(stub, name, tmp_path, script)
    assert done.returncode == 0
    assert "+0" in (out / "agent.patch").read_text()
    assert not (out / "telemetry").exists()


def test_the_collector_image_is_pinned_and_hardened():
    assert PIN["OTEL_COLLECTOR_IMAGE"].split("@")[1].startswith("sha256:")
    sh = (SANDBOX / "sandbox.sh").read_text()
    start = sh.index("cmd_otel_start()")
    body = sh[start : sh.index("\n}\n", start)]
    for flag in (
        "--read-only",
        "--cap-drop ALL",
        "no-new-privileges",
        "--network-alias otel",
        '"$(net_int)"',
    ):
        assert flag in body, flag
    assert "-p " not in body and "--publish" not in body  # never reachable from the host


# --- the outcome is not decided by a forgeable line (security review H1) -------------------------

SUCCESS = line({"type": "result", "subtype": "success", "is_error": False, "session_id": "s"})
FAILURE = line({"type": "result", "subtype": "error_during_execution", "is_error": True})


@needs_docker
def test_h1_an_early_success_result_does_not_turn_a_failed_call_into_exit_0(
    rawstub, name, tmp_path
):
    script = "\n".join([SUCCESS, assistant(1), FAILURE, "echo x > app/x.txt"])
    done, _, _ = agent(rawstub, name, tmp_path, script)
    assert done.returncode == 1, done.stdout + done.stderr
    assert ledger(tmp_path)[-1]["exit_code"] == 1


@needs_docker
def test_h1_a_cli_that_exits_non_zero_is_a_failed_call_even_after_a_success_result(
    rawstub, name, tmp_path
):
    script = "\n".join([SUCCESS, "echo x > app/x.txt", "exit 1"])
    done, _, _ = agent(rawstub, name, tmp_path, script)
    assert done.returncode == 1, done.stdout + done.stderr


@needs_docker
def test_h1_a_clean_exit_with_a_final_success_result_is_still_exit_0(rawstub, name, tmp_path):
    done, _, _ = agent(rawstub, name, tmp_path, "\n".join([assistant(1), SUCCESS]))
    assert done.returncode == 0, done.stdout + done.stderr


@needs_docker
def test_h1_a_nan_line_in_the_stream_still_stops_the_run_at_the_ceiling(stub, name, tmp_path):
    nan = (
        "printf '%s\\n' "
        '\'{"type":"assistant","message":{"id":"msg_f","usage":{"input_tokens":NaN}}}\''
    )
    script = "\n".join([assistant(1, tokens=900), nan, "sleep 90"])
    done, out, took = agent(stub, name, tmp_path, script, "--ceiling", "1500")
    assert done.returncode == 3 and took < 45, done.stdout + done.stderr
    assert json.loads((out / "stop.json").read_text())["control"] == "usage_ceiling"


# --- the collector blanks every free-text field and every value that has the wrong shape (M1) ----

SEND_CRAFTED = r"""python3 - <<'EOF'
import json, urllib.request, urllib.error
def a(k, v):
    t = "intValue" if isinstance(v, int) else "stringValue"
    return {"key": k, "value": {t: str(v) if t == "intValue" else v}}
def post(path, doc):
    req = urllib.request.Request("http://otel:4318" + path, json.dumps(doc).encode(),
                                 {"Content-Type": "application/json"})
    try:
        return urllib.request.urlopen(req, timeout=10).status
    except urllib.error.HTTPError as e:
        return [e.code, e.read().decode()[:300]]
bad = "MADE-UP-FREE-TEXT-aGVsbG8"
resource = {"attributes": [a("service.name", "claude-code"), a("factory.task", bad + "@x")]}
scope = {"name": bad, "version": bad, "attributes": [a("user.email", bad)]}
span = {"traceId": "0af7651916cd43dd8448eb211c80319c", "spanId": "b7ad6b7169203331",
    "traceState": bad + "=1", "name": bad, "kind": 1,
    "startTimeUnixNano": "1700000000000000000", "endTimeUnixNano": "1700000001000000000",
    "attributes": [a("tool_name", bad), a("model", "ok-model-1"), a("duration_ms", bad),
                   a("input_tokens", 7)],
    "status": {"code": 2, "message": bad},
    "events": [{"name": bad, "timeUnixNano": "1700000000000000000", "attributes": [a("x", bad)]}],
    "links": [{"traceId": "0af7651916cd43dd8448eb211c80319c", "spanId": "b7ad6b7169203331",
               "attributes": [a("link.type", "parent_of"), a(bad, bad)]}]}
good = dict(span, name="claude_code.tool", traceState="", status={"code": 1},
            spanId="b7ad6b7169203332",
            attributes=[a("tool_name", "Bash"), a("model", "ok-model-1"), a("input_tokens", 7)],
            events=[], links=[])
out = [post("/v1/traces", {"resourceSpans": [{"resource": resource, "scopeSpans": [
    {"scope": scope, "spans": [span, good]}]}]})]
metric = {"name": "claude_code.token.usage", "unit": "tokens", "description": bad,
  "sum": {"aggregationTemporality": 1, "isMonotonic": True, "dataPoints": [{
    "asInt": "5", "timeUnixNano": "1700000000000000000",
    "attributes": [a("type", "output"), a("session.id", bad)],
    "exemplars": [{"asInt": "5", "timeUnixNano": "1700000000000000000",
                   "filteredAttributes": [a("user.email", bad)]}]}]}}
summary = {"name": bad, "unit": bad, "summary": {"dataPoints": [{
    "count": "1", "sum": 1, "timeUnixNano": "1700000000000000000",
    "attributes": [a("organization.id", bad)]}]}}
out.append(post("/v1/metrics", {"resourceMetrics": [{"resource": resource, "scopeMetrics": [
    {"scope": scope, "metrics": [metric, summary]}]}]}))
records = [{"timeUnixNano": "1700000000000000000", "severityText": bad,
            "body": {"kvlistValue": {"values": [{"key": "prompt", "value": {"stringValue": bad}}]}},
            "attributes": [a("event.name", "api_request"), a("prompt.id", bad)]},
           {"timeUnixNano": "1700000000000000000", "severityText": "INFO",
            "body": {"stringValue": "claude_code.api_request"},
            "attributes": [a("event.name", "api_request"), a("input_tokens", 3)]}]
out.append(post("/v1/logs", {"resourceLogs": [{"resource": resource, "scopeLogs": [
    {"scope": scope, "logRecords": records}]}]}))
print(out, file=open("app/sent.txt", "w"))
EOF
"""


@needs_docker
def test_m1_the_collector_withholds_free_text_and_wrong_shaped_values_and_scan_agrees(
    stub, name, tmp_path
):
    import sys

    sys.path.insert(0, str(ROOT / "factory"))
    import telemetry

    done, out, _ = agent(stub, name, tmp_path, SEND_CRAFTED, "--telemetry")
    assert done.returncode == 0, done.stderr
    assert "[200, 200, 200]" in (out / "agent.patch").read_text()
    files = {
        f: (out / "telemetry" / f).read_text()
        for f in ("traces.jsonl", "metrics.jsonl", "logs.jsonl")
    }
    everything = "".join(files.values())
    assert "MADE-UP-FREE-TEXT" not in everything and "aGVsbG8" not in everything
    assert "user.email" not in everything and "session.id" not in everything
    assert "organization.id" not in everything
    # what is allowed still gets through
    assert "claude_code.tool" in files["traces.jsonl"] and '"Bash"' in files["traces.jsonl"]
    assert "ok-model-1" in files["traces.jsonl"]
    assert "claude_code.api_request" in files["logs.jsonl"]
    assert '"links"' not in files["traces.jsonl"]  # span links are dropped (M2)
    assert "exemplars" not in files["metrics.jsonl"]
    # and the scan finds nothing in what the collector wrote
    assert telemetry.scan(telemetry.load(out / "telemetry")) == []


# --- the telemetry volume is bounded and the copy-out keeps only plain files (review L2) ---------


def test_l2_each_telemetry_file_is_rotated_and_the_copy_out_is_sanitised():
    import yaml

    config = yaml.safe_load((SANDBOX / "otel" / "collector.yaml").read_text())
    for name in ("file/traces", "file/metrics", "file/logs"):
        rotation = config["exporters"][name]["rotation"]
        assert 0 < rotation["max_megabytes"] <= 50 and rotation["max_backups"] == 1, name
    sh = (SANDBOX / "sandbox.sh").read_text()
    collect = sh[sh.index("otel_collect()") : sh.index("otel_remove()")]
    assert 'telemetry_sanitise "$OUT/telemetry"' in collect


def test_l2_sanitising_removes_links_directories_extra_and_oversized_files(tmp_path):
    folder = tmp_path / "telemetry"
    folder.mkdir()
    outside = tmp_path / "secret.txt"
    outside.write_text("not for the artifact\n")
    (folder / "traces.jsonl").symlink_to(outside)  # a link planted in the volume
    (folder / "metrics.jsonl").write_text('{"resourceMetrics": []}\n')  # a plain file: stays
    with open(folder / "logs.jsonl", "wb") as big:
        big.truncate(70 * 1024 * 1024)  # over the cap
    (folder / "extra.txt").write_text("a file nobody asked for\n")
    (folder / "sub").mkdir()
    (folder / "sub" / "x.jsonl").write_text("x\n")
    done = subprocess.run(
        [SH, "telemetry-sanitise", str(folder)], capture_output=True, text=True, timeout=30
    )
    assert done.returncode == 0, done.stderr
    assert sorted(p.name for p in folder.iterdir()) == ["metrics.jsonl"]
    assert outside.read_text() == "not for the artifact\n"  # the link's target was not touched
