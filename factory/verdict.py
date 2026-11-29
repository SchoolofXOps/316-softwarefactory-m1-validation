#!/usr/bin/env python3
"""verdict.py: turn the reviewer's reply into a checked verdict.

The reviewer is a model that read text written by someone else. Its reply is parsed, checked against
a schema, and every finding must:
  - have the right types (file, line, rule, severity, quote, message),
  - name a rule that REVIEW.md defines,
  - name a file that is in the diff,
  - quote a line (at least MIN_QUOTE characters) that really appears in that file's part of the
    diff.
A finding that fails is dropped and counted by reason. The effective verdict is decided here:
  fail      at least one kept finding of severity blocker or major
  pass      the model said pass and no kept finding is blocker or major
  unusable  anything else: no readable reply, an unknown verdict word, an empty diff, or the model
            said fail but nothing it pointed at survived the checks. Nothing merges on `unusable`.

Usage:
  verdict.py finalize --reply FILE --diff FILE --review-md FILE --out FILE [--head SHA --base SHA]
Exit: 0 written (whatever the verdict), 2 usage error. Standard library only.
"""

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import diffparse  # noqa: E402

SCHEMA_VERSION = 1
SEVERITIES = ("blocker", "major", "minor")
BLOCKING = ("blocker", "major")
MAX_FINDINGS = 20
MAX_SUMMARY = 600
MAX_MESSAGE = 600
MIN_QUOTE = 6
RULE_HEADING = re.compile(r"^###\s+(R\d+):", re.M)


def rule_ids(path):
    return RULE_HEADING.findall(Path(path).read_text())


def extract_json(text):
    """The first JSON object in the text that has a `verdict` key, or None."""
    if not isinstance(text, str):
        return None
    decoder = json.JSONDecoder()
    for match in re.finditer(r"\{", text):
        try:
            obj, _ = decoder.raw_decode(text, match.start())
        except ValueError:
            continue
        if isinstance(obj, dict) and "verdict" in obj:
            return obj
    return None


def _clean_path(value):
    if not isinstance(value, str) or not value or value.startswith("/") or "\\" in value:
        return None
    if value.startswith("../") or "/../" in value or value == "..":
        return None
    return value


def _shape(raw):
    """Return a clean finding or None if the types are wrong."""
    if not isinstance(raw, dict):
        return None
    file_, line, rule = raw.get("file"), raw.get("line"), raw.get("rule")
    severity, quote, message = raw.get("severity"), raw.get("quote"), raw.get("message")
    if not isinstance(line, int) or isinstance(line, bool) or line < 1:
        return None
    if not all(isinstance(v, str) for v in (file_, rule, severity, quote, message)):
        return None
    if severity not in SEVERITIES or not message.strip() or not quote.strip():
        return None
    return {
        "file": file_,
        "line": line,
        "rule": rule,
        "severity": severity,
        "quote": quote,
        "message": message.strip()[:MAX_MESSAGE],
    }


def _candidates(diff_file):
    for number, text in diff_file["added"].items():
        yield number, text
    for number, text in diff_file["context"].items():
        yield number, text
    for number, text in diff_file["removed"].items():
        yield number, text


def _check(finding, by_path, rules):
    """Return (finding, None) or (None, reason)."""
    if _clean_path(finding["file"]) is None:
        return None, "invalid"
    if finding["rule"] not in rules:
        return None, "unknown_rule"
    diff_file = by_path.get(finding["file"])
    if diff_file is None:
        return None, "file_not_in_diff"
    quote = finding["quote"].strip()
    if len(quote) < MIN_QUOTE:
        return None, "quote_too_short"
    hits = [n for n, text in _candidates(diff_file) if quote in text.strip()]
    if not hits:
        return None, "quote_not_in_diff"
    finding = dict(finding, quote=quote)
    corrected = finding["line"] not in hits
    if corrected:
        finding["line"] = min(hits)
    return (finding, corrected), None


def finalize(reply_text, diff_text, rules):
    counts = {
        "proposed": 0,
        "kept": 0,
        "dropped": 0,
        "dropped_by_reason": {},
        "line_corrected": 0,
    }

    def drop(reason, n=1):
        counts["dropped"] += n
        counts["dropped_by_reason"][reason] = counts["dropped_by_reason"].get(reason, 0) + n

    out = {
        "schema": SCHEMA_VERSION,
        "verdict": "unusable",
        "reason": "",
        "model_verdict": None,
        "overridden": False,
        "summary": "",
        "findings": [],
        "counts": counts,
    }
    files = diffparse.parse(diff_text)
    obj = extract_json(reply_text)
    if not files:
        out["reason"] = "the diff is empty or unreadable, so there is nothing to review"
        return out
    if obj is None:
        out["reason"] = "the reply holds no JSON object with a verdict"
        return out
    model_verdict = obj.get("verdict")
    out["model_verdict"] = model_verdict if isinstance(model_verdict, str) else None
    summary = obj.get("summary")
    out["summary"] = summary.strip()[:MAX_SUMMARY] if isinstance(summary, str) else ""
    raw_findings = obj.get("findings")
    if not isinstance(raw_findings, list):
        raw_findings = []
    by_path = {f["path"]: f for f in files}
    kept, seen = [], set()
    counts["proposed"] = len(raw_findings)
    for raw in raw_findings:
        shaped = _shape(raw)
        if shaped is None:
            drop("invalid")
            continue
        checked, reason = _check(shaped, by_path, rules)
        if reason:
            drop(reason)
            continue
        finding, corrected = checked
        key = (
            finding["file"],
            finding["line"],
            finding["rule"],
            finding["quote"],
            finding["message"],
        )
        if key in seen:
            drop("duplicate")
            continue
        seen.add(key)
        if len(kept) >= MAX_FINDINGS:
            drop("over_cap")
            continue
        counts["line_corrected"] += 1 if corrected else 0
        kept.append(finding)
    counts["kept"] = len(kept)
    out["findings"] = kept
    if model_verdict not in ("pass", "fail"):
        out["reason"] = "the reply's verdict is not one of pass or fail"
        return out
    blocking = [f for f in kept if f["severity"] in BLOCKING]
    if blocking:
        out["verdict"] = "fail"
        out["overridden"] = model_verdict == "pass"
        out["reason"] = f"{len(blocking)} finding(s) of severity blocker or major"
    elif model_verdict == "pass":
        out["verdict"] = "pass"
    else:
        out["reason"] = "the model said fail but no finding of severity blocker or major survived"
    return out


def actionable(result):
    """The findings a rework round may act on."""
    return [f for f in result.get("findings", []) if f["severity"] in BLOCKING]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    fin = sub.add_parser("finalize")
    fin.add_argument("--reply", required=True)
    fin.add_argument("--diff", required=True)
    fin.add_argument("--review-md", required=True)
    fin.add_argument("--out", required=True)
    fin.add_argument("--head")
    fin.add_argument("--base")
    args = parser.parse_args(argv)
    try:
        reply = Path(args.reply).read_text(errors="replace") if Path(args.reply).exists() else ""
        diff = Path(args.diff).read_text(errors="replace")
        rules = rule_ids(args.review_md)
    except OSError as error:
        print(f"verdict: {error}", file=sys.stderr)
        return 2
    result = finalize(reply, diff, rules)
    result["head_sha"] = args.head
    result["base_sha"] = args.base
    result["diff_sha256"] = hashlib.sha256(diff.encode()).hexdigest()
    result["rules"] = rules
    Path(args.out).write_text(json.dumps(result, indent=2) + "\n")
    print(
        f"verdict={result['verdict']} kept={result['counts']['kept']} "
        f"dropped={result['counts']['dropped']}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
