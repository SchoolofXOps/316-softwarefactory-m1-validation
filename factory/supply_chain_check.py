#!/usr/bin/env python3
"""supply_chain_check.py: two small checks on what the factory pulls in.

pins   every `uses:` in the workflows names a full 40-character commit (or a docker image by
       digest, or a path in this repository). A tag or a branch can be moved after you reviewed it.
lock   what changed in uv.lock between two versions. Each added or bumped package is listed. A
       package that comes from anywhere but the default index (git, url, path, another registry), or
       has no hash, fails. Added or bumped packages always need a person (`needs_person`).

Usage:  supply_chain_check.py pins [--workflows .github/workflows]
        supply_chain_check.py lock --base FILE --head FILE
Exit:   0 ok, 1 a finding, 2 a file could not be read.
Standard library plus PyYAML (a dev dependency).
"""

import argparse
import json
import re
import sys
import tomllib
from pathlib import Path

import yaml

SHA = re.compile(r"^[\w.-]+/[\w.-]+(?:/[\w./-]+)?@[0-9a-f]{40}$")
DIGEST = re.compile(r"^docker://[^@\s]+@sha256:[0-9a-f]{64}$")
DEFAULT_INDEX = "https://pypi.org/simple"


def _uses(workflow):
    for job_name, job in (workflow.get("jobs") or {}).items():
        if "uses" in job:
            yield job_name, job["uses"]
        for index, step in enumerate(job.get("steps") or []):
            if "uses" in step:
                yield f"{job_name}/{step.get('name') or step.get('id') or index}", step["uses"]


def check_pins(name, text):
    findings = []
    for where, ref in _uses(yaml.safe_load(text) or {}):
        ref = str(ref)
        if ref.startswith("./") or SHA.match(ref) or DIGEST.match(ref):
            continue
        findings.append({"workflow": name, "where": where, "uses": ref})
    return {"ok": not findings, "findings": findings}


def _packages(text):
    data = tomllib.loads(text)
    return {p["name"]: p for p in data.get("package", [])}


def check_lock(base_text, head_text):
    result = {
        "ok": False,
        "needs_person": False,
        "added": [],
        "changed": [],
        "removed": [],
        "findings": [],
    }
    try:
        base, head = _packages(base_text), _packages(head_text)
    except (tomllib.TOMLDecodeError, KeyError) as error:
        result["findings"].append({"reason": f"lock file unreadable: {type(error).__name__}"})
        return result
    for name, pkg in sorted(head.items()):
        old = base.get(name)
        if old is None:
            result["added"].append(f"{name} {pkg.get('version', '?')}")
        elif old.get("version") != pkg.get("version") or old.get("source") != pkg.get("source"):
            result["changed"].append(f"{name} {old.get('version')} -> {pkg.get('version')}")
        else:
            continue
        source = pkg.get("source", {})
        if source.get("registry") != DEFAULT_INDEX and not source.get("editable") == ".":
            if source.get("virtual") == ".":
                pass
            else:
                result["findings"].append(
                    {"reason": f"{name}: source {json.dumps(source)} is not the default index"}
                )
        hashed = any("hash" in w for w in (pkg.get("wheels") or []) + [pkg.get("sdist") or {}])
        if not hashed and "registry" in source:
            result["findings"].append({"reason": f"{name}: no hash in the lock file"})
    result["removed"] = [
        f"{n} {p.get('version')}" for n, p in sorted(base.items()) if n not in head
    ]
    result["needs_person"] = bool(result["added"] or result["changed"] or result["removed"])
    result["ok"] = not result["findings"]
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("pins")
    p.add_argument("--workflows", default=".github/workflows")
    k = sub.add_parser("lock")
    k.add_argument("--base", required=True)
    k.add_argument("--head", required=True)
    args = parser.parse_args(argv)
    try:
        if args.cmd == "pins":
            findings = []
            for path in sorted(Path(args.workflows).glob("*.y*ml")):
                findings += check_pins(path.name, path.read_text())["findings"]
            for f in findings:
                print(f"UNPINNED {f['workflow']} {f['where']}: {f['uses']}")
            print(f"pins: {'ok' if not findings else 'FAILED'}")
            return 0 if not findings else 1
        result = check_lock(Path(args.base).read_text(), Path(args.head).read_text())
    except (OSError, yaml.YAMLError) as error:
        print(f"supply_chain_check: {error}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
