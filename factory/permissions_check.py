#!/usr/bin/env python3
"""permissions_check.py: what can each workflow job reach, and has a person reviewed that job?

For every job in every workflow file this reports: the token permissions the job really gets
(its own block, else the workflow's, else the repository default), the secrets it can name, its
environment, and whether a person has reviewed it.

Every job is UNTRUSTED until a person has reviewed it. An earlier version looked for the names of
scripts known to run untrusted code, and a job that used another name passed. Now a review is an
entry in factory/permissions-allowlist.json with a reason, what the job may hold, and a hash of
the job together with what it inherits from its workflow (triggers, permissions, environment and
defaults). If any of that changes, or the job is removed, that is a finding. Renaming a step
cannot carry an old review over to new content.

The rules:
  an untrusted job may not hold a write permission, a secret or an environment, and may not call
  another workflow;
  no job, reviewed or not, may use: the trigger `pull_request_target`; `secrets: inherit`, or
  secrets taken as a whole or by a computed name; a checkout that keeps its credentials; a local
  action (its code is not part of the hash); an expression inside a command or script, where text
  becomes code (pass it through `env`).

What it does not do: it does not read the scripts a job runs, or decide whether a review was right.
A pull request that changes a reviewed job fails this check on purpose, because the hash is read
from the default branch. A person reads the change and decides.

`secrets.GITHUB_TOKEN` is the job's own short-lived token: it is governed by the permissions block,
not counted as a secret here.

Usage:  python factory/permissions_check.py [--workflows .github/workflows]
                        [--allowlist factory/permissions-allowlist.json] [--json | --digests]
        --digests prints each job's hash, for the person who has just reviewed it
Exit:   0 every job is within the rules, 1 a finding, 2 a file could not be read or parsed, or
        there is no workflow to check.
Needs PyYAML (a dev dependency of the repository).
"""

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

import yaml

DEFAULT_ALLOWLIST = "factory/permissions-allowlist.json"
EXPRESSION = re.compile(r"\$\{\{.*?\}\}", re.S)
# GitHub reads expressions without regard to case. A use of `secrets` that gives no name is a use
# of all of them.
SECRET_USE = re.compile(
    r"\bsecrets\b(?:\s*\.\s*([A-Z_][A-Z0-9_]*)|\s*\[\s*'([A-Z_][A-Z0-9_]*)'\s*\])?", re.I
)
INHERITED = ("permissions", "env", "defaults")  # what a job takes from its workflow


def load_allowlist_text(text):
    data = json.loads(text) if text.strip() else {"jobs": []}
    for entry in data.get("jobs", []):
        if not entry.get("workflow") or not entry.get("job"):
            raise ValueError("allowlist entry needs a workflow and a job")
        name = f"{entry['workflow']}/{entry['job']}"
        if not entry.get("reason", "").strip():
            raise ValueError(f"allowlist entry for {name} has no reason")
        if not re.fullmatch(r"[0-9a-f]{64}", str(entry.get("sha256"))):
            raise ValueError(f"allowlist entry for {name} has no hash of the reviewed job")
    return data


def _triggers(workflow):
    return workflow.get("on", workflow.get(True))  # YAML 1.1 reads the key `on` as true


def job_digest(text, job_name):
    """The hash a review is tied to: the job and everything it inherits from its workflow."""
    workflow = yaml.safe_load(text)
    content = {key: workflow.get(key, "not set") for key in INHERITED}
    content |= {"on": _triggers(workflow), "job": workflow["jobs"][job_name]}
    return hashlib.sha256(json.dumps(content, sort_keys=True, default=str).encode()).hexdigest()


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


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield str(key)
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def _secrets(value):
    """Returns (names, whole): the secrets named, and whether all of them could be read at once."""
    names, whole = [], False
    for text in _strings(value):
        for expression in EXPRESSION.findall(text):
            for match in SECRET_USE.finditer(expression):
                name = (match.group(1) or match.group(2) or "").upper()
                whole = whole or not name
                if name and name != "GITHUB_TOKEN":
                    names.append(name)
    return names, whole


def _step_label(step, index):
    return str(step.get("id") or step.get("name") or f"step-{index}")


def _never_allowed(workflow, job):
    """Reasons that no review can excuse."""
    reasons = []
    if "pull_request_target" in list(_strings(_triggers(workflow))):
        reasons.append("uses the trigger pull_request_target")
    if job.get("secrets") == "inherit":
        reasons.append("passes on every secret (secrets: inherit)")
    if _secrets(job)[1] or _secrets(workflow.get("env"))[1]:
        reasons.append("reads secrets as a whole or by a computed name")
    for index, step in enumerate(job.get("steps") or []):
        label, uses = _step_label(step, index), str(step.get("uses", "")).lower()
        given = step.get("with") or {}
        if uses.startswith("actions/checkout") and given.get("persist-credentials") is not False:
            reasons.append(f"{label}: the checkout needs persist-credentials: false")
        if uses.startswith("./"):
            reasons.append(f"{label}: a local action, whose code this check does not read")
        if "${{" in str(step.get("run", "")) or "${{" in str(given.get("script", "")):
            reasons.append(f"{label}: an expression inside a command or script (use env)")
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
            for secret in _secrets(step)[0]:
                step_secrets.setdefault(secret, []).append(_step_label(step, index))
        outside_steps = {k: v for k, v in job.items() if k != "steps"}
        shared = _secrets([outside_steps, workflow.get("env")])[0]
        environment = job.get("environment")
        if isinstance(environment, dict):
            environment = environment.get("name")
        entry = next(
            (
                e
                for e in allowlist.get("jobs", [])
                if e["workflow"] == name and e["job"] == job_name
            ),
            None,
        )
        reviewed = bool(entry) and entry.get("sha256") == job_digest(text, job_name)
        record = {
            "workflow": name,
            "job": job_name,
            "permissions": perms,
            "write_permissions": _write_scopes(perms),
            "secrets": sorted(set(step_secrets) | set(shared)),
            "secret_steps": {k: sorted(set(v)) for k, v in step_secrets.items()},
            "environment": environment,
            "untrusted_code": not reviewed,
        }
        jobs.append(record)
        reasons = _never_allowed(workflow, job)
        if entry and not reviewed:
            reasons.append("changed since a person reviewed it, so the review does not count")
        entry = entry if reviewed else {}
        if entry.get("open"):
            open_entries.append({"workflow": name, "job": job_name, "reason": entry["reason"]})
        if not reviewed and environment:
            reasons.append(f"is not reviewed and uses the environment {environment}")
        if not reviewed and "uses" in job:
            reasons.append("is not reviewed and calls another workflow")
        for scope in record["write_permissions"]:
            if scope not in entry.get("write", []):
                reasons.append(f"has write permission that no review allows: {scope}")
        for secret in record["secrets"]:
            if secret not in entry.get("secrets", []):
                reasons.append(f"holds secret {secret}, which no review allows")
        if entry.get("secret_steps") is not None:
            for secret, steps in step_secrets.items():
                for step in steps:
                    if step not in entry["secret_steps"]:
                        reasons.append(
                            f"secret {secret} is named in step '{step}', not allowed there"
                        )
        findings += [_finding(record, reason) for reason in reasons]
    return {"ok": not findings, "jobs": jobs, "findings": findings, "open": open_entries}


def _finding(record, reason):
    return {"workflow": record["workflow"], "job": record["job"], "reason": reason}


def workflow_files(folder):
    paths = sorted(Path(folder).glob("*.y*ml"))
    if not paths:
        raise ValueError(f"no workflow to check in {folder}")
    if any(p.is_symlink() for p in [Path(folder), *paths]):
        raise ValueError("a link in place of a workflow: GitHub would read something else")
    return paths


def analyse_folder(folder, allowlist):
    result = {"ok": True, "jobs": [], "findings": [], "open": []}
    for path in workflow_files(folder):
        one = analyse_workflow(path.name, path.read_text(), allowlist)
        result["jobs"] += one["jobs"]
        result["findings"] += one["findings"]
        result["open"] += one["open"]
    here = {(j["workflow"], j["job"]) for j in result["jobs"]}
    for entry in allowlist.get("jobs", []):  # removing a check must not be a way to pass
        if (entry["workflow"], entry["job"]) not in here:
            result["findings"].append(_finding(entry, "a reviewed job is missing"))
    result["ok"] = not result["findings"]
    return result


def render(result):
    lines = [
        f"{'workflow':<16} {'job':<12} {'permissions':<34} {'secrets':<28} {'env':<10} review"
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
            f"{j['environment'] or '-':<10} {'untrusted' if j['untrusted_code'] else 'reviewed'}"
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
    parser.add_argument("--digests", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.digests:
            for path in workflow_files(args.workflows):
                text = path.read_text()
                for job_name in yaml.safe_load(text)["jobs"]:
                    print(f"{job_digest(text, job_name)}  {path.name}  {job_name}")
            return 0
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
