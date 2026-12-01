#!/usr/bin/env python3
"""permissions_check.py: what can each workflow job reach, and does it run untrusted code?

For every job in every workflow file this reports: the token permissions the job really gets
(its own block, else the workflow's, else the repository default), the secrets its steps name,
its environment, and whether it runs untrusted code.

Untrusted code is anything the ticket author or the agent can influence and that is then executed:
the agent itself, the gates that run the agent's changes (tests, lint of its files), the holdout
runner and the candidate it starts, a patch applied and run, a checkout of a pull request head.
The markers are listed in UNTRUSTED_MARKERS so a reviewer can read them.

The rule: a job that runs untrusted code may not hold a write permission or a secret, unless a
person reviewed that exact job and wrote it in factory/permissions-allowlist.json with a reason
and the secrets it may hold (and, optionally, the steps that may name them).

`secrets.GITHUB_TOKEN` is the job's own short-lived token: it is governed by the permissions block,
not counted as a secret here.

Usage:  python factory/permissions_check.py [--workflows .github/workflows]
                                    [--allowlist factory/permissions-allowlist.json] [--json]
Exit:   0 every job is within the rule, 1 a finding, 2 a file could not be read or parsed.
Needs PyYAML (a dev dependency of the repository).
"""

import argparse
import json
import re
import sys
from pathlib import Path

import yaml

DEFAULT_ALLOWLIST = "factory/permissions-allowlist.json"
UNTRUSTED_MARKERS = (
    r"uses:\s*anthropics/claude-code-action",
    r"\buv run (?:--[\w-]+ )*pytest\b",
    r"\bpytest\b",
    r"\brun_gates\.py\b",
    r"\brunner\.py\b",
    r"\bsandbox/run-sandboxed\.sh\b",
    r"\bsandbox/run-candidate\b",
    r"\buvicorn\b",
)
HEAD_CHECKOUT = re.compile(
    r"github\.event\.pull_request\.head|github\.head_ref|refs/pull/|\bpull_request_target\b"
)
APPLIES_PATCH = re.compile(r"\bgit apply\b")
SECRET_REF = re.compile(r"\bsecrets\.([A-Za-z_][A-Za-z0-9_]*)")


def load_allowlist_text(text):
    data = json.loads(text) if text.strip() else {"jobs": []}
    for entry in data.get("jobs", []):
        if not entry.get("reason", "").strip():
            raise ValueError(
                f"allowlist entry for {entry.get('workflow')}/{entry.get('job')} has no reason"
            )
        if not entry.get("workflow") or not entry.get("job"):
            raise ValueError("allowlist entry needs a workflow and a job")
    return data


def _write_scopes(perms):
    if perms == "default":
        return ["default (unset: the repository's default token)"]
    if isinstance(perms, str):
        return ["write-all"] if perms == "write-all" else []
    return sorted(k for k, v in perms.items() if v == "write")


def _effective_permissions(workflow, job):
    for source in (job, workflow):
        if "permissions" in source:
            value = source["permissions"]
            if value is None:
                return {}
            return value
    return "default"


def _step_text(step):
    return yaml.safe_dump(step, sort_keys=True)


def _step_label(step, index):
    return str(step.get("id") or step.get("name") or f"step-{index}")


def _untrusted_reasons(job):
    reasons = []
    for index, step in enumerate(job.get("steps") or []):
        text = _step_text(step)
        raw = []
        if "uses" in step:
            raw.append(f"uses: {step['uses']}")
        if "run" in step:
            raw.append(str(step["run"]))
        joined = "\n".join(raw)
        for marker in UNTRUSTED_MARKERS:
            if re.search(marker, joined):
                reasons.append(f"{_step_label(step, index)}: matches {marker}")
                break
        else:
            if str(step.get("uses", "")).startswith("actions/checkout") and HEAD_CHECKOUT.search(
                text
            ):
                reasons.append(f"{_step_label(step, index)}: checks out a pull request head")
            elif APPLIES_PATCH.search(joined) and re.search(r"\buv run\b|\bpython3?\b", joined):
                reasons.append(f"{_step_label(step, index)}: applies a patch and runs code")
    return reasons


def analyse_workflow(name, text, allowlist):
    workflow = yaml.safe_load(text) or {}
    if not isinstance(workflow, dict) or not isinstance(workflow.get("jobs"), dict):
        raise ValueError(f"{name}: no jobs")
    jobs, findings, open_entries = [], [], []
    for job_name, job in workflow["jobs"].items():
        perms = _effective_permissions(workflow, job)
        step_secrets = {}
        for index, step in enumerate(job.get("steps") or []):
            for secret in SECRET_REF.findall(_step_text(step)):
                if secret != "GITHUB_TOKEN":
                    step_secrets.setdefault(secret, []).append(_step_label(step, index))
        job_level = [
            s
            for s in SECRET_REF.findall(
                yaml.safe_dump({k: v for k, v in job.items() if k != "steps"})
            )
            if s != "GITHUB_TOKEN"
        ]
        secrets = sorted(set(step_secrets) | set(job_level))
        environment = job.get("environment")
        if isinstance(environment, dict):
            environment = environment.get("name")
        reasons = _untrusted_reasons(job)
        record = {
            "workflow": name,
            "job": job_name,
            "permissions": perms,
            "write_permissions": _write_scopes(perms),
            "secrets": secrets,
            "secret_steps": {k: sorted(set(v)) for k, v in step_secrets.items()},
            "environment": environment,
            "untrusted_code": bool(reasons),
            "untrusted_reasons": reasons,
        }
        jobs.append(record)
        if not reasons:
            continue
        entry = next(
            (
                e
                for e in allowlist.get("jobs", [])
                if e["workflow"] == name and e["job"] == job_name
            ),
            None,
        )
        if entry and entry.get("open"):
            open_entries.append({"workflow": name, "job": job_name, "reason": entry["reason"]})
        allowed_write = set(entry.get("write", [])) if entry else set()
        allowed_secrets = set(entry.get("secrets", [])) if entry else set()
        for scope in record["write_permissions"]:
            if scope not in allowed_write:
                findings.append(
                    _finding(record, f"runs untrusted code and has write permission: {scope}")
                )
        for secret in secrets:
            if secret not in allowed_secrets:
                findings.append(
                    _finding(
                        record,
                        f"runs untrusted code and holds secret {secret}, not in the allowlist",
                    )
                )
        if entry and entry.get("secret_steps") is not None:
            for secret, steps in step_secrets.items():
                for step in steps:
                    if step not in entry["secret_steps"]:
                        findings.append(
                            _finding(
                                record,
                                f"secret {secret} is named in step '{step}', not allowed there",
                            )
                        )
    return {"ok": not findings, "jobs": jobs, "findings": findings, "open": open_entries}


def _finding(record, reason):
    return {"workflow": record["workflow"], "job": record["job"], "reason": reason}


def analyse_folder(folder, allowlist):
    result = {"ok": True, "jobs": [], "findings": [], "open": []}
    for path in sorted(Path(folder).glob("*.y*ml")):
        one = analyse_workflow(path.name, path.read_text(), allowlist)
        result["jobs"] += one["jobs"]
        result["findings"] += one["findings"]
        result["open"] += one["open"]
    result["ok"] = not result["findings"]
    return result


def render(result):
    lines = [
        f"{'workflow':<16} {'job':<12} {'permissions':<34} {'secrets':<28} {'env':<10} untrusted"
    ]
    for j in result["jobs"]:
        perms = j["permissions"]
        shown = (
            perms
            if isinstance(perms, str)
            else ",".join(f"{k}:{v}" for k, v in sorted(perms.items())) or "none"
        )
        lines.append(
            f"{j['workflow']:<16} {j['job']:<12} {shown:<34} {','.join(j['secrets']) or '-':<28} "
            f"{j['environment'] or '-':<10} {'untrusted' if j['untrusted_code'] else 'trusted'}"
        )
    for f in result["findings"]:
        lines.append(f"FAIL {f['workflow']} / {f['job']}: {f['reason']}")
    for o in result.get("open", []):
        lines.append(
            f"OPEN {o['workflow']} / {o['job']}: known hole, allowed for now: {o['reason']}"
        )
    lines.append("permissions_check: " + ("ok" if result["ok"] else "FAILED"))
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--workflows", default=".github/workflows")
    parser.add_argument("--allowlist", default=DEFAULT_ALLOWLIST)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        allow_path = Path(args.allowlist)
        allowlist = load_allowlist_text(allow_path.read_text() if allow_path.exists() else "")
        result = analyse_folder(args.workflows, allowlist)
    except (OSError, ValueError, yaml.YAMLError) as error:
        print(f"permissions_check: {error}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2) if args.json else render(result))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
