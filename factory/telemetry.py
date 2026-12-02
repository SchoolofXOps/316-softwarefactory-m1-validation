#!/usr/bin/env python3
"""telemetry.py: read one agent run's OpenTelemetry export as a trace, a summary, or a scan.

The agent CLI exports three signals when telemetry is on (see sandbox/sandbox.sh --telemetry):
traces (beta: one `claude_code.interaction` span per prompt, with `claude_code.llm_request` and
`claude_code.tool` spans under it), metrics (counters such as `claude_code.token.usage`) and
events (log records such as `claude_code.api_request`, which carry the client's cost estimate).
The collector in the sandbox writes each signal to its own file, one OTLP JSON document a line:
traces.jsonl, metrics.jsonl, logs.jsonl.

The collector keeps only the attributes in ALLOWED (sandbox/otel/collector.yaml and
observe/collector.yaml carry the same lists, and a test checks that they do) and blanks the other
free-text fields (names, status messages, scope data, links, exemplars). `scan` checks a run's
files against the same rules, so the rule is enforced twice: by the collector, and by the
workflow before the files go to the outbox. The scan is structural: it knows every field of the
three documents, checks the VALUE of every field it allows (a number, a fixed word, a bounded
pattern) and treats any field it does not know as a finding.

Usage:
  telemetry.py trace   DIR      the spans as an indented tree, with durations and key numbers
  telemetry.py summary DIR      JSON: requests, tool calls, tokens, the reported cost, time
  telemetry.py scan    DIR      exit 1 and a count per location if anything is outside the rules
Exit: 0 ok, 1 scan finding, 2 a file could not be read.

`scan` runs in the public job log, so it prints counts and fixed words only: never a name, a value
or a message from the files, because the agent can write them.
Standard library only.
"""

import argparse
import json
import math
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # python -I leaves it out
import run_state  # noqa: E402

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
    # The collector has no context for span links: it drops them (`set(links, nil)`). The scan
    # still checks what is there, for files that did not come through the collector.
    "spanlink": {"attributes": ["link.type"]},
    "scope": {"attributes": []},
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


def read_docs(folder):
    """(signal, document) for every line of the three files. Unreadable lines are an error."""
    folder = Path(folder)
    return [(signal, doc) for signal in SIGNALS for doc in _documents(folder / f"{signal}.jsonl")]


def load(folder):
    """Flatten the three files into lists of plain dicts (and keep the raw documents for scan)."""
    folder = Path(folder)
    data = {"resources": [], "spans": [], "logs": [], "datapoints": [], "docs": read_docs(folder)}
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


# --- the scan: a structural allow-list ----------------------------------------------------------
# Every field of the three documents is listed below with the shape its value may have. A field that
# is not listed is a finding, and so is a listed field whose value has another shape. Findings are
# {"where": a fixed location word, "what": "name" | "value" | "field"}; nothing the agent wrote is
# ever part of a finding (a key name is added as "key" only when it is plain lowercase).

HEXID = re.compile(r"[0-9a-f]{0,32}")
UINT = re.compile(r"[0-9]{1,20}")
NUMBER = re.compile(r"-?[0-9]+(\.[0-9]+)?([eE][+-]?[0-9]+)?")
SPAN_NAME = re.compile(r"(claude_code|gen_ai)\.[a-z_.]{1,60}")
METRIC_NAME = re.compile(r"claude_code\.[a-z_.]{1,60}")
SCOPE_NAME = re.compile(r"com\.anthropic\.claude_code(\.[a-z_]{1,24})?")
VERSION = re.compile(r"[0-9]{1,4}(\.[0-9]{1,4}){1,3}")
SAFE_KEY = re.compile(r"[a-z][a-z0-9_.]{0,63}")
UUID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")
ISO_TIME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.]{8,16}Z")
MODEL_VALUE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._\-]{0,63}")

# Descriptions and units are fixed strings the CLI sends today. The collector blanks any other.
DESCRIPTIONS = (
    "Cost of the Claude Code session",
    "Count of CLI sessions started",
    "Count of code editing tool permission decisions (accept/reject) for Edit, Write, and "
    "NotebookEdit tools",
    "Count of lines of code modified, with the 'type' attribute indicating whether lines were "
    "added or removed and the 'model' attribute indicating which model made the change",
    "Number of tokens used",
    "Total active time in seconds",
)
UNITS = ("USD", "s", "ms", "tokens", "1", "By")
SEVERITIES = ("", "TRACE", "DEBUG", "INFO", "WARN", "ERROR", "FATAL")
STOP_REASONS = ("end_turn", "tool_use", "max_tokens", "stop_sequence", "pause_turn", "refusal")
SPAN_TYPES = (
    "interaction",
    "llm_request",
    "tool",
    "tool.blocked_on_user",
    "tool.execution",
    "hook",
)


def _count(value):
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return 0 <= value <= 10**12
    return isinstance(value, str) and re.fullmatch(r"[0-9]{1,12}", value) is not None


def _decimal(value):
    if isinstance(value, bool):
        return False
    if isinstance(value, (int, float)):
        return math.isfinite(value) and 0 <= value <= 10**9
    return isinstance(value, str) and len(value) < 40 and NUMBER.fullmatch(value) is not None


def _flag(value):
    return isinstance(value, bool) or value in ("true", "false")


def _pattern(rx):
    return lambda v: isinstance(v, str) and rx.fullmatch(v) is not None


def _one_of(*words):
    return lambda v: isinstance(v, str) and v in words


# The shape each allowed attribute's value may have, as data: the scan builds its checks from it,
# and collector_statements() builds the collector's rules from the same table, so the two cannot
# drift apart.
#   ("count",)  a whole number 0..10^12, as a number or a string of digits
#   ("flag",)   true or false, as a boolean or a string
#   ("money",)  a finite number 0..10^9
#   ("re", R)   a string matching R in full (RE2 syntax: the collector uses the same text)
#   ("enum", W) one of the words W
# A key with no entry cannot be allowed.
BOUNDED = ("re", r"[a-z][a-z0-9_.:\-]{0,31}")
VALUE_RULES = {
    "service.name": ("re", r"[a-z][a-z0-9\-]{0,31}"),
    "service.version": ("re", VERSION.pattern),
    "factory.task": ("re", r"[A-Za-z0-9\-]{1,32}"),
    "factory.round": ("count",),
    "span.type": ("enum", SPAN_TYPES),
    "model": ("re", MODEL_VALUE.pattern),
    "gen_ai.system": ("enum", ("anthropic",)),
    "speed": ("enum", ("normal", "fast")),
    "effort": ("enum", ("low", "medium", "high", "xhigh", "max")),
    "query_source": BOUNDED,
    "duration_ms": ("count",),
    "ttft_ms": ("count",),
    "input_tokens": ("count",),
    "output_tokens": ("count",),
    "cache_read_tokens": ("count",),
    "cache_creation_tokens": ("count",),
    "cache_creation_5m_tokens": ("count",),
    "cache_creation_1h_tokens": ("count",),
    "result_tokens": ("count",),
    "attempt": ("count",),
    "success": ("flag",),
    "status_code": ("count",),
    "stop_reason": ("enum", STOP_REASONS),
    "tool_name": ("enum", tuple(sorted(run_state.WORDS))),
    "decision": ("enum", ("accept", "reject")),
    "source": BOUNDED,
    "error_class": BOUNDED,
    "error_type": BOUNDED,
    "interaction.sequence": ("count",),
    "interaction.duration_ms": ("count",),
    "user_prompt_length": ("count",),
    "prompt_length": ("count",),
    "response_length": ("count",),
    "event.name": ("re", r"[a-z_]{1,40}"),
    "event.timestamp": ("re", ISO_TIME.pattern),
    "event.sequence": ("count",),
    "prompt.id": ("re", UUID.pattern),
    "cost_usd": ("money",),
    "cost_usd_micros": ("count",),
    "decision_type": BOUNDED,
    "decision_source": BOUNDED,
    "tool_input_size_bytes": ("count",),
    "tool_result_size_bytes": ("count",),
    "type": ("re", r"[A-Za-z][A-Za-z_]{0,23}"),
    "language": ("re", r"[A-Za-z][A-Za-z0-9+#.\-]{0,23}"),
    "start_type": BOUNDED,
    "link.type": BOUNDED,
}


def _shape(rule):
    kind = rule[0]
    if kind == "count":
        return _count
    if kind == "flag":
        return _flag
    if kind == "money":
        return _decimal
    if kind == "re":
        return _pattern(re.compile(rule[1]))
    return _one_of(*rule[1])


VALUE_SHAPES = {key: _shape(rule) for key, rule in VALUE_RULES.items()}


def _regex(rule):
    if rule[0] == "enum":
        return "(" + "|".join(re.escape(w) for w in rule[1]) + ")"
    return rule[1]


def _ottl(text):
    """A regex or word as the text of an OTTL string literal."""
    return text.replace("\\", "\\\\").replace('"', '\\"')


def value_statement(key, rule):
    """The collector statement that deletes attribute `key` when its value has the wrong shape."""
    x = f'attributes["{key}"]'
    kind = rule[0]
    if kind == "count":
        ok = f'(IsInt({x}) and {x} >= 0) or (IsString({x}) and IsMatch({x}, "^[0-9]{{1,12}}$"))'
    elif kind == "flag":
        ok = f'IsBool({x}) or (IsString({x}) and IsMatch({x}, "^(true|false)$"))'
    elif kind == "money":
        ok = f"((IsInt({x}) or IsDouble({x})) and {x} >= 0 and {x} <= 1000000000)"
    else:
        ok = f'IsString({x}) and IsMatch({x}, "^{_ottl(_regex(rule))}$")'
    return f'delete_key(attributes, "{key}") where {x} != nil and not ({ok})'


def collector_statements(context):
    """Every statement the collector runs for one context, in order. The collector files carry
    exactly these lines (a test compares them), and `scan` accepts exactly what they let through."""
    keys = ALLOWED[context]["attributes"]
    out = ["keep_keys(attributes, [" + ", ".join(f'"{k}"' for k in keys) + "])"]
    out += [value_statement(k, VALUE_RULES[k]) for k in keys]
    return out


_NAME_RX = "^(claude_code|gen_ai)\\\\.[a-z_.]{1,60}$"
_WITHHELD = "claude_code.withheld"


def _any_of(field, words):
    return " or ".join(f'{field} == "{_ottl(w)}"' for w in words)


def collector_rules():
    """The whole transform processor rule set of the collector, as the YAML files hold it.
    Rules for attribute names (keep_keys) and values (delete_key) come from ALLOWED and
    VALUE_RULES; the rest blank or replace the free-text fields that carry no attribute."""
    withheld_name = f'set(name, "{_WITHHELD}") where not IsMatch(name, "{_NAME_RX}")'
    scope = [
        "keep_keys(attributes, [])",
        f'set(name, "com.anthropic.claude_code.withheld") where not IsMatch(name, '
        f'"^{_ottl(SCOPE_NAME.pattern)}$")',
        f'set(version, "0.0") where not IsMatch(version, "^{_ottl(VERSION.pattern)}$")',
    ]
    resource = {"context": "resource", "statements": collector_statements("resource")}
    return {
        "trace_statements": [
            resource,
            {"context": "scope", "statements": scope},
            {
                "context": "span",
                "statements": collector_statements("span")
                + [
                    withheld_name,
                    'set(status.message, "")',
                    'set(trace_state, "")',
                    "set(links, nil)",
                ],
            },
            {
                "context": "spanevent",
                "statements": ["keep_keys(attributes, [])", withheld_name],
            },
        ],
        "log_statements": [
            resource,
            {"context": "scope", "statements": scope},
            {
                "context": "log",
                "statements": collector_statements("log")
                + [
                    'set(body, "") where body != nil and not (IsString(body) and '
                    'IsMatch(body, "^claude_code\\\\.[a-z_.]+$"))',
                    'set(severity_text, "") where not IsMatch(severity_text, "^('
                    + "|".join(SEVERITIES)
                    + ')$")',
                    'set(event_name, "") where not IsMatch(event_name, '
                    '"^((claude_code|gen_ai)\\\\.[a-z_.]{1,60})?$")',
                ],
            },
        ],
        "metric_statements": [
            resource,
            {"context": "scope", "statements": scope},
            {
                "context": "metric",
                "statements": [
                    f'set(name, "{_WITHHELD}") where not IsMatch(name, '
                    f'"^{_ottl(METRIC_NAME.pattern)}$")',
                    'set(description, "") where not (' + _any_of("description", DESCRIPTIONS) + ")",
                    'set(unit, "") where not (' + _any_of("unit", ("",) + UNITS) + ")",
                ],
            },
            {
                "context": "datapoint",
                "statements": collector_statements("datapoint")
                + ["set(exemplars, nil) where metric.type != METRIC_DATA_TYPE_SUMMARY"],
            },
        ],
    }


TYPED = ("stringValue", "intValue", "doubleValue", "boolValue")


class _Findings:
    def __init__(self):
        self.items = []

    def add(self, where, what, key=None):
        item = {"where": where, "what": what}
        if isinstance(key, str) and SAFE_KEY.fullmatch(key):
            item["key"] = key
        if item not in self.items:
            self.items.append(item)


def _plain(value):
    """The Python value of an OTLP typed value, or the marker for anything that is not one."""
    if not isinstance(value, dict) or len(value) != 1:
        return _BAD
    ((kind, inner),) = value.items()
    if kind not in TYPED:
        return _BAD
    if kind == "intValue" and isinstance(inner, str) and re.fullmatch(r"-?[0-9]{1,19}", inner):
        return int(inner)
    return inner


_BAD = object()


def _attributes(context, label):
    allowed = set(ALLOWED[context]["attributes"])

    def rule(found, items):
        if not isinstance(items, list):
            found.add(f"{label} attribute", "field")
            return
        for item in items:
            if not isinstance(item, dict) or set(item) != {"key", "value"}:
                found.add(f"{label} attribute", "field")
                continue
            key = item["key"]
            if not isinstance(key, str) or key not in allowed or key in FORBIDDEN:
                found.add(f"{label} attribute", "name", key)
                continue
            shape = VALUE_SHAPES.get(key)
            value = _plain(item["value"])
            if shape is None or value is _BAD or not shape(value):
                found.add(f"{label} attribute value", "value", key)

    return rule


def _field(where, shape):
    def rule(found, value):
        if not shape(value):
            found.add(where, "value")

    return rule


def _empty(value):
    return value in ("", None)


def _hex(value):
    return isinstance(value, str) and HEXID.fullmatch(value) is not None


def _time(value):
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return 0 <= value <= 10**20
    return isinstance(value, str) and UINT.fullmatch(value) is not None


def _small(value):
    return isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 10**6


def _kind(value):
    return _small(value) or (isinstance(value, str) and re.fullmatch(r"[A-Z_]{1,40}", value))


def _signed(value):
    if isinstance(value, bool):
        return False
    if isinstance(value, (int, float)):
        return math.isfinite(value)
    return isinstance(value, str) and len(value) < 40 and NUMBER.fullmatch(value) is not None


def _number_list(value):
    return isinstance(value, list) and len(value) <= 4096 and all(_signed(v) for v in value)


def _object(name, spec, unknown=None):
    def rule(found, value):
        if not isinstance(value, dict):
            found.add(f"{name} field", "field")
            return
        for key, inner in value.items():
            if key in spec:
                spec[key](found, inner)
            else:
                found.add(unknown or f"{name} field", "field")

    return rule


def _each(inner, name):
    def rule(found, items):
        if not isinstance(items, list):
            found.add(f"{name} field", "field")
            return
        for item in items:
            inner(found, item)

    return rule


def _no_exemplars(found, value):
    if value not in ([], None):
        found.add("exemplar", "field")


def _datapoint(**extra):
    spec = {
        "attributes": _attributes("datapoint", "datapoint"),
        "startTimeUnixNano": _field("datapoint field", _time),
        "timeUnixNano": _field("datapoint field", _time),
        "flags": _field("datapoint field", _small),
        "exemplars": _no_exemplars,
    }
    spec.update(extra)
    return _object("datapoint", spec)


def _num_field(shape=_signed):
    return _field("datapoint field", shape)


def _buckets():
    return _object(
        "datapoint",
        {"offset": _num_field(), "bucketCounts": _num_field(_number_list)},
    )


_QUANTILE = _object("datapoint", {"quantile": _num_field(), "value": _num_field()})
_NUMBER_POINT = _datapoint(asInt=_num_field(), asDouble=_num_field())
_HISTOGRAM_POINT = _datapoint(
    count=_num_field(), sum=_num_field(), min=_num_field(), max=_num_field(),
    bucketCounts=_num_field(_number_list), explicitBounds=_num_field(_number_list),
)  # fmt: skip
_EXPONENTIAL_POINT = _datapoint(
    count=_num_field(), sum=_num_field(), min=_num_field(), max=_num_field(),
    scale=_num_field(), zeroCount=_num_field(), zeroThreshold=_num_field(),
    positive=_buckets(), negative=_buckets(),
)  # fmt: skip
_SUMMARY_POINT = _datapoint(
    count=_num_field(), sum=_num_field(), quantileValues=_each(_QUANTILE, "datapoint")
)


def _series(point):
    return _object(
        "metric series",
        {
            "dataPoints": _each(point, "metric series"),
            "aggregationTemporality": _field("metric series field", _small),
            "isMonotonic": _field("metric series field", lambda v: isinstance(v, bool)),
        },
    )


_METRIC = _object(
    "metric",
    {
        "name": _field("metric name", _pattern(METRIC_NAME)),
        "description": _field("metric description", _one_of("", *DESCRIPTIONS)),
        "unit": _field("metric unit", _one_of("", *UNITS)),
        "sum": _series(_NUMBER_POINT),
        "gauge": _series(_NUMBER_POINT),
        "histogram": _series(_HISTOGRAM_POINT),
        "exponentialHistogram": _series(_EXPONENTIAL_POINT),
        "summary": _series(_SUMMARY_POINT),
    },
    unknown="metric kind",
)

_SCOPE = _object(
    "scope",
    {
        "name": _field("scope name", _pattern(SCOPE_NAME)),
        "version": _field("scope version", _pattern(VERSION)),
        "attributes": _attributes("scope", "scope"),
        "droppedAttributesCount": _field("scope field", _small),
    },
)
_RESOURCE = _object(
    "resource",
    {
        "attributes": _attributes("resource", "resource"),
        "droppedAttributesCount": _field("resource field", _small),
    },
)
_SPAN = _object(
    "span",
    {
        "traceId": _field("span field", _hex),
        "spanId": _field("span field", _hex),
        "parentSpanId": _field("span field", _hex),
        "traceState": _field("span field", _empty),
        "flags": _field("span field", _small),
        "name": _field("span name", _pattern(SPAN_NAME)),
        "kind": _field("span field", _kind),
        "startTimeUnixNano": _field("span field", _time),
        "endTimeUnixNano": _field("span field", _time),
        "attributes": _attributes("span", "span"),
        "droppedAttributesCount": _field("span field", _small),
        "droppedEventsCount": _field("span field", _small),
        "droppedLinksCount": _field("span field", _small),
        "events": _each(
            _object(
                "span event",
                {
                    "name": _field("span event name", _pattern(SPAN_NAME)),
                    "timeUnixNano": _field("span event field", _time),
                    "attributes": _attributes("spanevent", "span event"),
                    "droppedAttributesCount": _field("span event field", _small),
                },
            ),
            "span",
        ),
        "links": _each(
            _object(
                "span link",
                {
                    "traceId": _field("span link field", _hex),
                    "spanId": _field("span link field", _hex),
                    "traceState": _field("span link field", _empty),
                    "flags": _field("span link field", _small),
                    "attributes": _attributes("spanlink", "span link"),
                    "droppedAttributesCount": _field("span link field", _small),
                },
            ),
            "span",
        ),
        "status": _object(
            "span status",
            {
                "message": _field("span status", _empty),
                "code": _field("span status", _kind),
            },
            unknown="span status",
        ),
    },
)


def _body(found, value):
    ok = value is None or (
        isinstance(value, dict)
        and set(value) == {"stringValue"}
        and isinstance(value["stringValue"], str)
        and (value["stringValue"] == "" or EVENT_BODY.fullmatch(value["stringValue"]))
    )
    if not ok:
        found.add("log body", "value")


_LOG = _object(
    "log",
    {
        "timeUnixNano": _field("log field", _time),
        "observedTimeUnixNano": _field("log field", _time),
        "severityNumber": _field(
            "log field",
            lambda v: (
                _small(v) or isinstance(v, str) and re.fullmatch(r"[A-Z0-9_]{1,40}", v) is not None
            ),
        ),
        "severityText": _field("log field", _one_of(*SEVERITIES)),
        "body": _body,
        "attributes": _attributes("log", "log"),
        "droppedAttributesCount": _field("log field", _small),
        "flags": _field("log field", _small),
        "traceId": _field("log field", _hex),
        "spanId": _field("log field", _hex),
        "eventName": _field("log field", lambda v: v == "" or _pattern(SPAN_NAME)(v)),
    },
)


def _wrap(parent, child_key, child_name, child_rule, scope_key="scope"):
    inner = _object(
        f"{child_name} group",
        {
            scope_key: _SCOPE,
            child_key: _each(child_rule, f"{child_name} group"),
            "schemaUrl": _field(f"{child_name} group field", _empty),
        },
    )
    return _object(
        parent,
        {
            "resource": _RESOURCE,
            f"scope{child_name[0].upper()}{child_name[1:]}": _each(inner, parent),
            "schemaUrl": _field(f"{parent} field", _empty),
        },
    )


DOCUMENTS = {
    "traces": ("resourceSpans", _wrap("resource spans", "spans", "spans", _SPAN)),
    "metrics": ("resourceMetrics", _wrap("resource metrics", "metrics", "metrics", _METRIC)),
    "logs": ("resourceLogs", _wrap("resource logs", "logRecords", "logs", _LOG)),
}


def scan(data):
    """Where the run's files leave the allow-list: a list of {"where", "what"} (fixed words)."""
    found = _Findings()
    for signal, doc in data.get("docs", []):
        top, rule = DOCUMENTS[signal]
        if not isinstance(doc, dict) or set(doc) - {top}:
            found.add(f"{signal} document", "field")
            continue
        _each(rule, f"{signal} document")(found, doc.get(top, []))
    return found.items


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
        data = {"docs": read_docs(args.folder)} if args.command == "scan" else load(args.folder)
    except Unreadable as error:
        print(f"telemetry: {error}", file=sys.stderr)  # the file name only, fixed text
        return 2
    except (OSError, ValueError, TypeError, AttributeError, KeyError) as error:
        # Never the error's own text: it can quote what the agent wrote.
        print(f"telemetry: a file could not be read ({type(error).__name__})", file=sys.stderr)
        return 2
    if args.command == "trace":
        print("\n".join(tree(data)) or "(no spans)")
        return 0
    if args.command == "summary":
        print(json.dumps(summary(data), indent=2))
        return 0
    findings = scan(data)
    counts = {}
    for finding in findings:
        label = f"{finding['where']} ({finding['what']})"
        counts[label] = counts.get(label, 0) + 1
    for label, number in sorted(counts.items()):
        # Fixed words and a count. `::` cannot start a line, whatever the words become.
        print(f"not allowed: {label}: {number}".replace("::", ": :"))
    print(f"telemetry scan: {len(findings)} finding(s)")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
