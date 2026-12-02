#!/usr/bin/env python3
"""telemetry.py: read one agent run's OpenTelemetry export as a trace, a summary, or a scan.

The agent CLI exports three signals when telemetry is on (see sandbox/sandbox.sh --telemetry):
traces (beta: one `claude_code.interaction` span per prompt, with `claude_code.llm_request` and
`claude_code.tool` spans under it), metrics (counters such as `claude_code.token.usage`) and
events (log records such as `claude_code.api_request`, which carry the client's cost estimate).
The collector in the sandbox writes each signal to its own file, one OTLP JSON document a line:
traces.jsonl, metrics.jsonl, logs.jsonl.

The collector keeps only the attributes in ALLOWED (sandbox/otel/collector.yaml and
observe/collector.yaml carry the same lists, and a test checks that they do). `scan` checks a
run's files against the same lists, so the rule is enforced twice: by the collector, and by the
workflow before the files go to the outbox.

Usage:
  telemetry.py trace   DIR      the spans as an indented tree, with durations and key numbers
  telemetry.py summary DIR      JSON: requests, tool calls, tokens, the reported cost, time
  telemetry.py scan    DIR      exit 1 and the key names if anything outside the allow-list is there
Exit: 0 ok, 1 scan finding, 2 a file could not be read.
Standard library only.
"""

import argparse
import json
import re
import sys
from pathlib import Path

ALLOWED = {
    "resource": {
        "attributes": ["service.name", "service.version", "factory.task", "factory.round"]
    },
    "span": {
        "attributes": [
            "span.type",
            "model",
            "gen_ai.system",
            "speed",
            "effort",
            "query_source",
            "duration_ms",
            "ttft_ms",
            "input_tokens",
            "output_tokens",
            "cache_read_tokens",
            "cache_creation_tokens",
            "attempt",
            "success",
            "status_code",
            "stop_reason",
            "tool_name",
            "result_tokens",
            "decision",
            "source",
            "error_class",
            "interaction.sequence",
            "interaction.duration_ms",
            "user_prompt_length",
        ]
    },
    "spanevent": {"attributes": []},
    # No transform context exists for span links, so only the scan checks these.
    "spanlink": {"attributes": ["link.type"]},
    "log": {
        "attributes": [
            "event.name",
            "event.timestamp",
            "event.sequence",
            "prompt.id",
            "model",
            "speed",
            "effort",
            "query_source",
            "cost_usd",
            "cost_usd_micros",
            "duration_ms",
            "input_tokens",
            "output_tokens",
            "cache_read_tokens",
            "cache_creation_tokens",
            "cache_creation_5m_tokens",
            "cache_creation_1h_tokens",
            "tool_name",
            "success",
            "error_type",
            "decision_type",
            "decision_source",
            "tool_input_size_bytes",
            "tool_result_size_bytes",
            "status_code",
            "attempt",
            "prompt_length",
            "response_length",
        ]
    },
    "datapoint": {
        "attributes": [
            "type",
            "model",
            "query_source",
            "speed",
            "effort",
            "tool_name",
            "decision",
            "source",
            "language",
            "start_type",
        ]
    },
}

# Never kept, whatever a future version of the CLI adds to the allow-list's neighbourhood.
# Identity (the vendor's page: user.email and organization.id are "always included when
# available"), session ids, and every content-bearing field the page lists.
FORBIDDEN = (
    "user.email",
    "user.id",
    "user.account_uuid",
    "user.account_id",
    "organization.id",
    "session.id",
    "terminal.type",
    "host.name",
    "prompt",
    "user_prompt",
    "prompt_text",
    "response",
    "tool_input",
    "tool_parameters",
    "full_command",
    "file_path",
    "error",
    "body",
    "body_ref",
    "category",
    "vcs.ref.head.revision",
    "vcs.ref.head.name",
    "request_id",
    "client_request_id",
    "message.uuid",
    "tool_use_id",
)

EVENT_BODY = re.compile(r"claude_code\.[a-z_.]+")
SIGNALS = {"traces": "resourceSpans", "metrics": "resourceMetrics", "logs": "resourceLogs"}


class Unreadable(Exception):
    pass


def parse_keep_keys(statement):
    """`keep_keys(attributes, ["a", "b"])` -> ("attributes", ["a", "b"])."""
    match = re.fullmatch(r"\s*keep_keys\((\w+),\s*(\[.*\])\)\s*", statement)
    if not match:
        return None, []
    return match.group(1), json.loads(match.group(2))


def value_of(value):
    if not isinstance(value, dict):
        return None
    if "stringValue" in value:
        return value["stringValue"]
    if "intValue" in value:
        return int(value["intValue"])
    if "doubleValue" in value:
        return float(value["doubleValue"])
    if "boolValue" in value:
        return bool(value["boolValue"])
    if "arrayValue" in value:
        return [value_of(v) for v in value["arrayValue"].get("values", [])]
    return None


def attrs(items):
    return {a.get("key"): value_of(a.get("value")) for a in items or [] if isinstance(a, dict)}


def _documents(path):
    if not path.exists():
        return []
    docs = []
    for raw in path.read_text().splitlines():
        if not raw.strip():
            continue
        try:
            docs.append(json.loads(raw))
        except ValueError as error:
            raise Unreadable(f"{path.name} is not OTLP JSON lines") from error
    return docs


def load(folder):
    """Flatten the three files into lists of plain dicts."""
    folder = Path(folder)
    data = {"resources": [], "spans": [], "logs": [], "datapoints": []}
    for doc in _documents(folder / "traces.jsonl"):
        for rs in doc.get("resourceSpans", []):
            data["resources"].append(attrs(rs.get("resource", {}).get("attributes")))
            for ss in rs.get("scopeSpans", []):
                for s in ss.get("spans", []):
                    data["spans"].append(
                        {
                            "trace": s.get("traceId"),
                            "id": s.get("spanId"),
                            "parent": s.get("parentSpanId") or "",
                            "name": s.get("name"),
                            "start": int(s.get("startTimeUnixNano") or 0),
                            "end": int(s.get("endTimeUnixNano") or 0),
                            "attributes": attrs(s.get("attributes")),
                            "links": [attrs(k.get("attributes")) for k in s.get("links", [])],
                        "events": [
                                {"name": e.get("name"), "attributes": attrs(e.get("attributes"))}
                                for e in s.get("events", [])
                            ],
                        }
                    )
    for doc in _documents(folder / "logs.jsonl"):
        for rl in doc.get("resourceLogs", []):
            data["resources"].append(attrs(rl.get("resource", {}).get("attributes")))
            for sl in rl.get("scopeLogs", []):
                for record in sl.get("logRecords", []):
                    data["logs"].append(
                        {
                            "body": value_of(record.get("body")),
                            "attributes": attrs(record.get("attributes")),
                        }
                    )
    for doc in _documents(folder / "metrics.jsonl"):
        for rm in doc.get("resourceMetrics", []):
            data["resources"].append(attrs(rm.get("resource", {}).get("attributes")))
            for sm in rm.get("scopeMetrics", []):
                for metric in sm.get("metrics", []):
                    for kind in ("sum", "gauge", "histogram"):
                        for point in (metric.get(kind) or {}).get("dataPoints", []):
                            data["datapoints"].append(
                                {
                                    "metric": metric.get("name"),
                                    "attributes": attrs(point.get("attributes")),
                                    "value": point.get("asDouble", point.get("asInt")),
                                }
                            )
    return data


def scan(data):
    """Key names (never values) outside the allow-list, by where they were found."""
    findings = []

    def check(where, context, keys):
        allowed = set(ALLOWED[context]["attributes"])
        for key in sorted(keys):
            if key in FORBIDDEN or key not in allowed:
                findings.append({"where": where, "key": key})

    for resource in data["resources"]:
        check("resource", "resource", resource)
    for span in data["spans"]:
        check(f"span {span['name']}", "span", span["attributes"])
        for link in span.get("links", []):
            check(f"span link of {span['name']}", "spanlink", link)
        for event in span["events"]:
            check(f"span event {event['name']}", "spanevent", event["attributes"])
    for log in data["logs"]:
        check(f"event {log['attributes'].get('event.name')}", "log", log["attributes"])
        body = log["body"]
        if body not in (None, "") and not (isinstance(body, str) and EVENT_BODY.fullmatch(body)):
            findings.append({"where": "event", "key": "body"})
    for point in data["datapoints"]:
        check(f"metric {point['metric']}", "datapoint", point["attributes"])
    unique = []
    for finding in findings:
        if finding not in unique:
            unique.append(finding)
    return unique


def _num(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return value
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def summary(data):
    spans = data["spans"]
    llm = [s for s in spans if s["name"] == "claude_code.llm_request"]
    tools = [s for s in spans if s["name"] == "claude_code.tool"]
    executions = [s for s in spans if s["name"] == "claude_code.tool.execution"]
    tokens = {"input": 0, "output": 0, "cache_read": 0, "cache_creation": 0}
    source = llm or [x for x in data["logs"] if x["attributes"].get("event.name") == "api_request"]
    for item in source:
        for name in tokens:
            tokens[name] += _num(item["attributes"].get(f"{name}_tokens")) or 0
    tokens["total"] = sum(tokens.values())
    by_name = {}
    for span in tools:
        name = str(span["attributes"].get("tool_name") or "other")
        by_name[name] = by_name.get(name, 0) + 1
    costs = [
        _num(x["attributes"].get("cost_usd"))
        for x in data["logs"]
        if x["attributes"].get("event.name") == "api_request"
    ]
    costs = [c for c in costs if c is not None]
    starts = [s["start"] for s in spans if s["start"]]
    ends = [s["end"] for s in spans if s["end"]]
    return {
        "traces": len({s["trace"] for s in spans}),
        "interactions": sum(1 for s in spans if s["name"] == "claude_code.interaction"),
        "llm_requests": len(llm),
        "tool_calls": len(tools),
        "tool_calls_by_name": by_name,
        "tool_errors": sum(1 for s in executions if s["attributes"].get("success") is False),
        "tokens": tokens,
        "cost_reported_usd": sum(costs) if costs else None,
        "api_request_events": len(costs),
        "duration_s": (max(ends) - min(starts)) / 1e9 if starts and ends else None,
    }


SHOW = (
    "tool_name",
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "success",
    "status_code",
    "attempt",
    "stop_reason",
)


def tree(data):
    """One line per span: indented under its parent, with its duration and a few numbers."""
    spans = sorted(data["spans"], key=lambda s: s["start"])
    ids = {s["id"] for s in spans}
    children = {}
    for span in spans:
        parent = span["parent"] if span["parent"] in ids else ""
        children.setdefault(parent, []).append(span)
    lines = []

    def walk(span, depth):
        seconds = (span["end"] - span["start"]) / 1e9
        shown = []
        for key in SHOW:
            if key in span["attributes"]:
                value = span["attributes"][key]
                if isinstance(value, bool):
                    value = str(value).lower()
                shown.append(f"{key}={value}")
        lines.append(f"{'  ' * depth}{span['name']}  {seconds:.2f}s  {' '.join(shown)}".rstrip())
        for child in children.get(span["id"], []):
            walk(child, depth + 1)

    for root in children.get("", []):
        walk(root, 0)
    return lines


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=["trace", "summary", "scan"])
    parser.add_argument("folder")
    args = parser.parse_args(argv)
    try:
        data = load(args.folder)
    except (Unreadable, OSError, ValueError, TypeError) as error:
        print(f"telemetry: {error}", file=sys.stderr)
        return 2
    if args.command == "trace":
        print("\n".join(tree(data)) or "(no spans)")
        return 0
    if args.command == "summary":
        print(json.dumps(summary(data), indent=2))
        return 0
    findings = scan(data)
    for finding in findings:
        print(f"not allowed: {finding['key']} ({finding['where']})")
    print(f"telemetry scan: {len(findings)} finding(s)")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
