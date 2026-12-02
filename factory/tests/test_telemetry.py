"""Module 11: reading the agent CLI's OpenTelemetry export (telemetry.py) and the collector rules.

The files here are in the shape the collector's file exporter writes: one OTLP JSON document per
line, one file per signal. A real run's files, after the collector's allow-list, are in
fixtures/telemetry-run/ (captured from the live laptop run, see recorded-run/).
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

FACTORY = Path(__file__).resolve().parents[1]
ROOT = FACTORY.parent
sys.path.insert(0, str(FACTORY))
import telemetry  # noqa: E402

SCRIPT = str(FACTORY / "telemetry.py")
FIXTURE = Path(__file__).parent / "fixtures" / "telemetry-run"


def attrs(**values):
    out = []
    for key, value in values.items():
        key = key.replace("__", ".")
        if isinstance(value, bool):
            out.append({"key": key, "value": {"boolValue": value}})
        elif isinstance(value, int):
            out.append({"key": key, "value": {"intValue": str(value)}})
        elif isinstance(value, float):
            out.append({"key": key, "value": {"doubleValue": value}})
        else:
            out.append({"key": key, "value": {"stringValue": value}})
    return out


RESOURCE = {"attributes": attrs(service__name="claude-code", factory__task="7")}


def span(sid, name, parent="", start=0, end=1_000_000_000, **a):
    return {
        "traceId": "c" * 32,
        "spanId": sid,
        "parentSpanId": parent,
        "name": name,
        "startTimeUnixNano": str(1_700_000_000_000_000_000 + start),
        "endTimeUnixNano": str(1_700_000_000_000_000_000 + end),
        "attributes": attrs(**a),
    }


def log(name, **a):
    return {
        "timeUnixNano": "1700000000000000000",
        "body": {"stringValue": name},
        "attributes": attrs(event__name=name.split(".", 1)[1], **a),
    }


def write_run(folder, spans, logs, extra_resource=None):
    folder.mkdir(parents=True, exist_ok=True)
    resource = {"attributes": RESOURCE["attributes"] + (extra_resource or [])}
    (folder / "traces.jsonl").write_text(
        json.dumps({"resourceSpans": [{"resource": resource, "scopeSpans": [{"spans": spans}]}]})
        + "\n"
    )
    (folder / "logs.jsonl").write_text(
        json.dumps({"resourceLogs": [{"resource": resource, "scopeLogs": [{"logRecords": logs}]}]})
        + "\n"
    )
    (folder / "metrics.jsonl").write_text(
        json.dumps(
            {
                "resourceMetrics": [
                    {
                        "resource": resource,
                        "scopeMetrics": [
                            {
                                "metrics": [
                                    {
                                        "name": "claude_code.token.usage",
                                        "unit": "tokens",
                                        "sum": {
                                            "dataPoints": [
                                                {
                                                    "attributes": attrs(
                                                        type="output", model="made-up-model-1"
                                                    ),
                                                    "asDouble": 40,
                                                }
                                            ]
                                        },
                                    }
                                ]
                            }
                        ],
                    }
                ]
            }
        )
        + "\n"
    )
    return folder


def small_run(folder):
    spans = [
        span("a" * 16, "claude_code.interaction", end=9_000_000_000, user_prompt_length=120),
        span(
            "b" * 16,
            "claude_code.llm_request",
            "a" * 16,
            0,
            2_000_000_000,
            input_tokens=3,
            output_tokens=40,
            cache_read_tokens=900,
            cache_creation_tokens=100,
            success=True,
        ),
        span(
            "c" * 16, "claude_code.tool", "a" * 16, 2_000_000_000, 3_000_000_000, tool_name="Bash"
        ),
        span(
            "d" * 16,
            "claude_code.tool.execution",
            "c" * 16,
            2_000_000_000,
            3_000_000_000,
            success=False,
        ),
        span(
            "e" * 16, "claude_code.tool", "a" * 16, 3_000_000_000, 4_000_000_000, tool_name="Read"
        ),
    ]
    logs = [
        log(
            "claude_code.api_request",
            cost_usd=0.02,
            input_tokens=3,
            output_tokens=40,
            cache_read_tokens=900,
            cache_creation_tokens=100,
            model="made-up-model-1",
        ),
        log("claude_code.tool_result", tool_name="Bash", success="false"),
        log("claude_code.tool_result", tool_name="Read", success="true"),
    ]
    return write_run(folder, spans, logs)


def test_summary_counts_requests_tools_tokens_and_reported_cost(tmp_path):
    data = telemetry.load(small_run(tmp_path / "run"))
    s = telemetry.summary(data)
    assert s["traces"] == 1 and s["interactions"] == 1 and s["llm_requests"] == 1
    assert s["tool_calls"] == 2 and s["tool_calls_by_name"] == {"Bash": 1, "Read": 1}
    assert s["tool_errors"] == 1
    assert s["tokens"] == {
        "input": 3,
        "output": 40,
        "cache_read": 900,
        "cache_creation": 100,
        "total": 1043,
    }
    assert s["cost_reported_usd"] == pytest.approx(0.02)
    assert s["duration_s"] == pytest.approx(9.0)


def test_trace_prints_the_tree_with_durations_and_no_ids(tmp_path):
    lines = telemetry.tree(telemetry.load(small_run(tmp_path / "run")))
    assert lines[0].startswith("claude_code.interaction")
    assert any(ln.startswith("  claude_code.llm_request") for ln in lines)
    assert any(
        ln.startswith("    claude_code.tool.execution") and "success=false" in ln for ln in lines
    )
    assert all("aaaa" not in ln for ln in lines)


def test_scan_flags_identity_and_content_keys_anywhere(tmp_path):
    spans = [span("a" * 16, "claude_code.interaction", user_prompt="MADE-UP-PROMPT")]
    logs = [log("claude_code.api_request", user__email="made-up@example.invalid")]
    run = write_run(tmp_path / "run", spans, logs, attrs(session__id="made-up-session"))
    findings = telemetry.scan(telemetry.load(run))
    keys = {f["key"] for f in findings}
    assert {"user_prompt", "user.email", "session.id"} <= keys
    text = json.dumps(findings)
    assert "MADE-UP-PROMPT" not in text and "example.invalid" not in text


def test_scan_passes_the_small_run_and_the_cli_exit_codes(tmp_path):
    run = small_run(tmp_path / "run")
    assert telemetry.scan(telemetry.load(run)) == []
    assert subprocess.run([sys.executable, "-I", SCRIPT, "scan", str(run)]).returncode == 0
    bad = write_run(tmp_path / "bad", [], [log("claude_code.user_prompt", prompt="x")])
    done = subprocess.run(
        [sys.executable, "-I", SCRIPT, "scan", str(bad)], capture_output=True, text=True
    )
    # The log is public: a finding names a location in fixed words, never the key or its value.
    assert done.returncode == 1 and "log attribute" in done.stdout
    assert "prompt" not in done.stdout


def test_an_unreadable_file_is_an_error_not_an_empty_run(tmp_path):
    run = tmp_path / "run"
    run.mkdir()
    (run / "traces.jsonl").write_text("{not json\n")
    done = subprocess.run(
        [sys.executable, "-I", SCRIPT, "summary", str(run)], capture_output=True, text=True
    )
    assert done.returncode == 2


# --- the collector's rules are the same allow-list ------------------------------------------------


def collector_keeps(path):
    config = yaml.safe_load(path.read_text())
    statements = config["processors"]["transform/allow-list"]
    found = {}
    for signal in ("trace_statements", "log_statements", "metric_statements"):
        for block in statements[signal]:
            for line in block["statements"]:
                target, keys = telemetry.parse_keep_keys(line)
                if target is None:
                    continue  # not a keep_keys statement (the log body rule)
                found.setdefault((signal, block["context"], target), set()).update(keys)
    return found


@pytest.mark.parametrize("config", ["sandbox/otel/collector.yaml", "observe/collector.yaml"])
def test_each_collector_keeps_only_the_allow_list_in_telemetry_py(config):
    found = collector_keeps(ROOT / config)
    for (signal, context, target), keys in found.items():
        assert keys == set(telemetry.ALLOWED[context][target]), (signal, context, target)
    contexts = {context for _, context, _ in found}
    assert {"resource", "span", "spanevent", "log", "datapoint"} <= contexts


def test_no_identity_or_content_key_is_on_the_allow_list():
    allowed = {
        k for by_target in telemetry.ALLOWED.values() for keys in by_target.values() for k in keys
    }
    assert not allowed & set(telemetry.FORBIDDEN)
    for key in (
        "user.email",
        "user.account_uuid",
        "user.account_id",
        "organization.id",
        "user.id",
        "session.id",
        "prompt",
        "user_prompt",
        "tool_input",
        "full_command",
        "file_path",
        "body",
        "response",
        "error",
    ):
        assert key in telemetry.FORBIDDEN


def test_the_sandbox_collector_has_no_way_out_but_its_files():
    config = yaml.safe_load((ROOT / "sandbox/otel/collector.yaml").read_text())
    assert set(config["exporters"]) == {"file/traces", "file/metrics", "file/logs"}
    assert set(config["receivers"]) == {"otlp"}
    assert set(config["receivers"]["otlp"]["protocols"]) == {"http"}


def test_the_fixture_from_the_live_run_passes_the_scan():
    if not FIXTURE.exists():
        pytest.skip("no live fixture yet")
    data = telemetry.load(FIXTURE)
    assert telemetry.scan(data) == []
    assert telemetry.summary(data)["llm_requests"] >= 1


def test_span_link_attributes_are_scanned_too(tmp_path):
    # The collector's transform processor has no context for span links, so the scan is the only
    # check on them: `link.type` (seen in a real run) passes, anything else is a finding.
    linked = span("a" * 16, "claude_code.llm_request")
    linked["links"] = [
        {"traceId": "c" * 32, "spanId": "b" * 16, "attributes": attrs(link__type="parent_of")}
    ]
    run = write_run(tmp_path / "ok", [linked], [])
    assert telemetry.scan(telemetry.load(run)) == []
    linked["links"][0]["attributes"] += attrs(full_command="MADE-UP")
    run = write_run(tmp_path / "bad", [linked], [])
    assert [f["key"] for f in telemetry.scan(telemetry.load(run))] == ["full_command"]


# --- values and every other field, not only attribute names (security review M1, M2) -----------
# The collector keeps an allow-list of attribute names. Free text anywhere else in the export is a
# channel from the agent's code to a public artifact. `scan` is a structural allow-list: it knows
# every field of the three documents, checks the value of every field it allows, and reports
# fixed category words only, never text the agent chose.

PLANTED = (
    "MADE-UP-PLANTED-TEXT",
    "made-up@example.invalid",
    "made-up-session",
    "FAKE-PAYLOAD-AS-KEY-aGVsbG8=",
)


def ok_scope(name="com.anthropic.claude_code.tracing", version="1.0.0", **extra):
    return {"name": name, "version": version, **extra}


def run_of(folder, *, traces=None, metrics=None, logs=None):
    folder.mkdir(parents=True, exist_ok=True)
    for name, doc in (("traces", traces), ("metrics", metrics), ("logs", logs)):
        if doc is not None:
            (folder / f"{name}.jsonl").write_text(json.dumps(doc) + "\n")
    return folder


def traces_doc(spans, scope=None, resource=None):
    return {
        "resourceSpans": [
            {
                "resource": resource or RESOURCE,
                "scopeSpans": [{"scope": scope or ok_scope(), "spans": spans}],
            }
        ]
    }


def metrics_doc(metric, scope=None):
    return {
        "resourceMetrics": [
            {
                "resource": RESOURCE,
                "scopeMetrics": [
                    {
                        "scope": scope or ok_scope("com.anthropic.claude_code", "2.1.1"),
                        "metrics": [metric],
                    }
                ],
            }
        ]
    }


def logs_doc(records, scope=None):
    return {
        "resourceLogs": [
            {
                "resource": RESOURCE,
                "scopeLogs": [
                    {
                        "scope": scope or ok_scope("com.anthropic.claude_code.events"),
                        "logRecords": records,
                    }
                ],
            }
        ]
    }


def finds(run):
    return {f["where"] for f in telemetry.scan(telemetry.load(run))}


def good_span(**a):
    return span("a" * 16, "claude_code.tool", tool_name="Bash", **a)


def test_m1_a_clean_run_with_scope_and_status_still_passes(tmp_path):
    clean = good_span()
    clean["status"] = {"code": 1}
    run = run_of(tmp_path / "r", traces=traces_doc([clean]))
    assert telemetry.scan(telemetry.load(run)) == []


@pytest.mark.parametrize(
    "where, build",
    [
        (
            "scope attribute",
            lambda: (
                "traces",
                traces_doc([good_span()], scope=ok_scope(attributes=attrs(user__email=PLANTED[1]))),
            ),
        ),
        ("scope name", lambda: ("traces", traces_doc([good_span()], scope=ok_scope(PLANTED[0])))),
        (
            "scope version",
            lambda: ("traces", traces_doc([good_span()], scope=ok_scope(version=PLANTED[0]))),
        ),
        ("span name", lambda: ("traces", traces_doc([span("a" * 16, PLANTED[0] + "\nx")]))),
        (
            "span status",
            lambda: (
                "traces",
                traces_doc([{**good_span(), "status": {"message": PLANTED[0], "code": 2}}]),
            ),
        ),
        (
            "span event name",
            lambda: (
                "traces",
                traces_doc([{**good_span(), "events": [{"name": PLANTED[0], "attributes": []}]}]),
            ),
        ),
        (
            "span link attribute",
            lambda: (
                "traces",
                traces_doc(
                    [
                        {
                            **good_span(),
                            "links": [
                                {
                                    "traceId": "c" * 32,
                                    "spanId": "b" * 16,
                                    "attributes": attrs(**{PLANTED[3]: "x"}),
                                }
                            ],
                        }
                    ]
                ),
            ),
        ),
        ("span field", lambda: ("traces", traces_doc([{**good_span(), "traceState": PLANTED[0]}]))),
        (
            "span attribute value",
            lambda: (
                "traces",
                traces_doc([span("a" * 16, "claude_code.tool", tool_name=PLANTED[0])]),
            ),
        ),
        (
            "resource attribute value",
            lambda: (
                "traces",
                traces_doc(
                    [good_span()],
                    resource={
                        "attributes": attrs(service__name="claude-code", factory__task=PLANTED[1])
                    },
                ),
            ),
        ),
        (
            "exemplar",
            lambda: (
                "metrics",
                metrics_doc(
                    {
                        "name": "claude_code.token.usage",
                        "unit": "tokens",
                        "sum": {
                            "dataPoints": [
                                {
                                    "asDouble": 1,
                                    "exemplars": [
                                        {
                                            "asDouble": 1,
                                            "filteredAttributes": attrs(user__email=PLANTED[1]),
                                        }
                                    ],
                                }
                            ]
                        },
                    }
                ),
            ),
        ),
        (
            "datapoint attribute",
            lambda: (
                "metrics",
                metrics_doc(
                    {
                        "name": "claude_code.token.usage",
                        "unit": "tokens",
                        "summary": {
                            "dataPoints": [{"attributes": attrs(organization__id="made-up-org")}]
                        },
                    }
                ),
            ),
        ),
        (
            "datapoint attribute",
            lambda: (
                "metrics",
                metrics_doc(
                    {
                        "name": "claude_code.token.usage",
                        "unit": "tokens",
                        "exponentialHistogram": {
                            "dataPoints": [{"attributes": attrs(session__id=PLANTED[2])}]
                        },
                    }
                ),
            ),
        ),
        (
            "metric kind",
            lambda: (
                "metrics",
                metrics_doc(
                    {
                        "name": "claude_code.token.usage",
                        "unit": "tokens",
                        "somethingNew": {"dataPoints": []},
                    }
                ),
            ),
        ),
        (
            "metric name",
            lambda: (
                "metrics",
                metrics_doc({"name": PLANTED[0], "unit": "tokens", "sum": {"dataPoints": []}}),
            ),
        ),
        (
            "metric description",
            lambda: (
                "metrics",
                metrics_doc(
                    {
                        "name": "claude_code.token.usage",
                        "description": PLANTED[3],
                        "sum": {"dataPoints": []},
                    }
                ),
            ),
        ),
        (
            "log body",
            lambda: (
                "logs",
                logs_doc(
                    [
                        {
                            "body": {
                                "kvlistValue": {
                                    "values": [
                                        {"key": "prompt", "value": {"stringValue": PLANTED[0]}}
                                    ]
                                }
                            },
                            "attributes": [],
                        }
                    ]
                ),
            ),
        ),
        (
            "log body",
            lambda: ("logs", logs_doc([{"body": {"stringValue": PLANTED[0]}, "attributes": []}])),
        ),
        (
            "log field",
            lambda: (
                "logs",
                logs_doc(
                    [
                        {
                            "body": {"stringValue": "claude_code.x"},
                            "severityText": PLANTED[0],
                            "attributes": [],
                        }
                    ]
                ),
            ),
        ),
        (
            "log attribute value",
            lambda: (
                "logs",
                logs_doc(
                    [
                        {
                            "body": {"stringValue": "claude_code.x"},
                            "attributes": attrs(model=PLANTED[0] + " " + PLANTED[1]),
                        }
                    ]
                ),
            ),
        ),
    ],
)
def test_m1_each_other_field_and_each_value_is_checked(tmp_path, where, build):
    signal, doc = build()
    run = run_of(tmp_path / "r", **{signal: doc})
    assert where in finds(run)


def test_m1_the_crafted_run_of_the_review_is_refused_with_every_location_named(tmp_path):
    spans = [
        {
            **span("a" * 16, PLANTED[0], tool_name=PLANTED[0]),
            "status": {"message": PLANTED[0]},
            "events": [{"name": PLANTED[0]}],
            "links": [{"attributes": attrs(**{PLANTED[3]: "x"})}],
        }
    ]
    run = run_of(
        tmp_path / "r",
        traces=traces_doc(spans, scope=ok_scope(attributes=attrs(user__email=PLANTED[1]))),
        metrics=metrics_doc(
            {
                "name": "claude_code.token.usage",
                "unit": "tokens",
                "summary": {"dataPoints": [{"attributes": attrs(organization__id="o")}]},
            }
        ),
        logs=logs_doc([{"body": {"kvlistValue": {"values": []}}, "attributes": []}]),
    )
    done = subprocess.run(
        [sys.executable, "-I", SCRIPT, "scan", str(run)], capture_output=True, text=True
    )
    assert done.returncode == 1
    for where in (
        "scope attribute",
        "span name",
        "span status",
        "span event name",
        "span link attribute",
        "span attribute value",
        "datapoint attribute",
        "log body",
    ):
        assert where in done.stdout, where


def test_m2_scan_never_prints_text_the_agent_chose(tmp_path):
    spans = [
        {
            **span("a" * 16, "NAME\n::warning title=Injected::" + PLANTED[0], tool_name=PLANTED[0]),
            "links": [{"attributes": attrs(**{PLANTED[3]: "x", "KEY\n::error::x": "y"})}],
        }
    ]
    run = run_of(
        tmp_path / "r",
        traces=traces_doc(spans),
        logs=logs_doc(
            [{"body": {"stringValue": "claude_code.x"}, "attributes": attrs(**{PLANTED[1]: "v"})}]
        ),
    )
    done = subprocess.run(
        [sys.executable, "-I", SCRIPT, "scan", str(run)], capture_output=True, text=True
    )
    assert done.returncode == 1
    text = done.stdout + done.stderr
    assert "::" not in text
    for planted in PLANTED + ("NAME", "Injected", "KEY"):
        assert planted not in text
    for line in text.splitlines():  # one finding per line, nothing that starts a command
        assert not line.lstrip().startswith("::")
    assert "finding(s)" in text


def test_m2_a_summary_or_trace_of_a_dirty_run_does_not_need_to_be_clean_but_scan_is_the_gate(
    tmp_path,
):
    # `trace` prints span names for a person at a terminal; the workflow only runs `scan`.
    assert "scan" in (ROOT / ".github/workflows/implementer.yml").read_text()


@pytest.mark.parametrize("config", ["sandbox/otel/collector.yaml", "observe/collector.yaml"])
def test_m1_both_collector_files_carry_exactly_the_rules_telemetry_py_generates(config):
    block = yaml.safe_load((ROOT / config).read_text())["processors"]["transform/allow-list"]
    rules = telemetry.collector_rules()
    for signal in ("trace_statements", "log_statements", "metric_statements"):
        assert block[signal] == rules[signal], signal
    contexts = {b["context"] for signal in rules.values() for b in signal}
    assert {"resource", "scope", "span", "spanevent", "log", "metric", "datapoint"} <= contexts


def test_m1_every_allowed_key_has_a_value_rule_and_the_other_way_round():
    allowed = {k for ctx in telemetry.ALLOWED.values() for k in ctx["attributes"]}
    assert allowed == set(telemetry.VALUE_RULES)


def test_m2_a_file_that_cannot_be_read_does_not_echo_what_it_held(tmp_path):
    run = tmp_path / "r"
    run.mkdir()
    bad = json.dumps(
        {
            "resourceSpans": [
                {
                    "scopeSpans": [
                        {
                            "spans": [
                                {"name": "x", "startTimeUnixNano": "NOT-A-NUMBER-" + PLANTED[0]}
                            ]
                        }
                    ]
                }
            ]
        }
    )
    (run / "traces.jsonl").write_text(bad + "\n")
    for command in ("trace", "summary", "scan"):
        done = subprocess.run(
            [sys.executable, "-I", SCRIPT, command, str(run)], capture_output=True, text=True
        )
        assert PLANTED[0] not in done.stdout + done.stderr, command
