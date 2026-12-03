#!/usr/bin/env python3
"""dep_update.py: recognise a dependency update from the change itself, and make one.

Module 13 lets exactly one task class merge without a person: dependency updates, at low tier.
A label can be added by anyone who can triage, so the class is never taken from a label. It is
recognised here, from git and the lock file, and only when ALL of this holds:

  the change    exactly one file, `uv.lock` at the root, edited in place as a regular file.
                `pyproject.toml` is not part of the class: it also holds the settings of pytest,
                Ruff and mypy, so a change there is a person's.
  the header    the lock file's header (format version, revision, Python range, resolution
                markers, manifest) is the same.
  the packages  the same set of names, each once. Exactly ONE package differs, and it is not the
                project itself.
  that package  from the default index, before and after. A newer plain release (`1.2.3`: no
                pre-release, dev, post, local or epoch part). Its dependencies and every other
                field are the same; only `version`, `sdist` and `wheels` change. Every file comes
                from the index's download host with a sha256, is named for the new version, and
                there is at least one wheel (a source archive alone would run build code when it
                is installed).
  the tier      low inside one major version (1.4 -> 1.5, 0.54 -> 0.55), medium across one.
                A `risk:` label on the pull request can only raise it.
  the source    opened by the Actions bot (this repository's own workflow), from this repository,
                on the branch `deps/<package>-<version>`, into the default branch, open, not draft.

What this does not tell you: whether the new version behaves the same. The gates decide that, with
the new version installed (dependency-update.yml), and the sampling audit and the revert rule
catch what the gates miss.

Usage:
  dep_update.py classify --repo DIR --base SHA --head SHA [--out F]
  dep_update.py make     --repo DIR --package NAME --version X.Y.Z [--out F]
  dep_update.py facts    --pr-json F --check-json F --live-json F --default-branch B --out F
Exit: 0 written (classify/make: the result says ok or not), 1 not recognised (classify, make),
2 usage error. Standard library only.
"""

import argparse
import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
import changed_paths  # noqa: E402
import protected_paths  # noqa: E402
import risk  # noqa: E402

CLASS = "dependency-update"
LOCK = "uv.lock"
DEFAULT_INDEX = "https://pypi.org/simple"
DOWNLOAD_HOST = "files.pythonhosted.org"
SHA256 = re.compile(r"^sha256:[0-9a-f]{64}$")
RELEASE = re.compile(r"^[0-9]+(?:\.[0-9]+){0,4}$")
NAME = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._-]{0,98}[A-Za-z0-9])?$")
BOT = "github-actions[bot]"
CHANGEABLE = {"version", "sdist", "wheels"}
MAX_PACKAGES = 1


def release(version):
    """A plain release as a tuple with trailing zeros removed: 2 == 2.0."""
    parts = [int(x) for x in str(version).split(".")]
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def branch_for(package, version):
    return f"deps/{package}-{version}"


def _norm(name):
    return re.sub(r"[-_.]+", "_", str(name)).lower()


def _artifacts(package):
    files = list(package.get("wheels") or [])
    if package.get("sdist"):
        files.append(package["sdist"])
    return files


def _file_problems(name, version, package):
    problems = []
    if not package.get("wheels"):
        problems.append(f"{name}: no wheel; installing it would run its build code")
    stem = f"{_norm(name)}-{version}".lower()
    for item in _artifacts(package):
        url = urlsplit(str(item.get("url", "")))
        if url.scheme != "https" or url.netloc != DOWNLOAD_HOST:
            problems.append(f"{name}: a file not from the download host {DOWNLOAD_HOST}")
        if not SHA256.match(str(item.get("hash", ""))):
            problems.append(f"{name}: a file without a sha256")
        filename = url.path.rsplit("/", 1)[-1].lower()
        if not (filename.startswith(stem + "-") or filename.startswith(stem + ".")):
            problems.append(f"{name}: a file that is not named for version {version}")
    return problems


def _by_name(packages, reasons, which):
    found = {}
    for p in packages:
        name = p.get("name") if isinstance(p, dict) else None
        if not isinstance(name, str):
            reasons.append(f"the {which} lock file has a package without a name")
            continue
        if name in found:
            reasons.append(f"{name}: the package name appears twice in the {which} lock file")
        found[name] = p
    return found


def classify(base_text, head_text, paths):
    result = {"ok": False, "class": None, "tier": None, "package": None, "from": None,
              "to": None, "reasons": []}  # fmt: skip
    reasons = result["reasons"]
    if list(paths or []) != [LOCK]:
        reasons.append(f"only uv.lock may change, and nothing else (changed: {list(paths or [])})")
    try:
        base, head = tomllib.loads(base_text), tomllib.loads(head_text)
    except (tomllib.TOMLDecodeError, TypeError) as error:
        reasons.append(f"the lock file cannot be read: {type(error).__name__}")
        return result
    if {k: v for k, v in base.items() if k != "package"} != {
        k: v for k, v in head.items() if k != "package"
    }:
        reasons.append("the lock file's header changed")
    old = _by_name(base.get("package") or [], reasons, "base")
    new = _by_name(head.get("package") or [], reasons, "head")
    if set(old) != set(new):
        added, removed = sorted(set(new) - set(old)), sorted(set(old) - set(new))
        reasons.append(f"a package was added or removed (added {added}, removed {removed})")
        return result
    changed = sorted(n for n in old if old[n] != new[n])
    if not changed:
        reasons.append("no package changed")
        return result
    if len(changed) > MAX_PACKAGES:
        names = ", ".join(changed)
        reasons.append(f"{len(changed)} packages changed ({names}); one package per update")
        return result
    name = changed[0]
    before, after = old[name], new[name]
    result.update(package=name, **{"from": before.get("version"), "to": after.get("version")})
    for side in (before, after):
        if side.get("source") != {"registry": DEFAULT_INDEX}:
            reasons.append(f"{name}: not from the default index ({json.dumps(side.get('source'))})")
            return result
    other = sorted(k for k in set(before) | set(after) if k not in CHANGEABLE
                   and before.get(k) != after.get(k))  # fmt: skip
    if "dependencies" in other or "optional-dependencies" in other:
        reasons.append(f"{name}: its dependencies changed")
    elif other:
        reasons.append(f"{name}: more than its version and files changed ({', '.join(other)})")
    versions = (str(before.get("version")), str(after.get("version")))
    if not all(RELEASE.match(v) for v in versions):
        reasons.append(f"{name}: {versions[0]} -> {versions[1]} is not a plain release")
        return result
    if release(versions[1]) <= release(versions[0]):
        reasons.append(f"{name}: {versions[1]} is not newer than {versions[0]}")
    reasons += _file_problems(name, versions[1], after)
    if reasons:
        return result
    same_major = release(versions[0])[0] == release(versions[1])[0]
    result.update(ok=True, tier="low" if same_major else "medium", **{"class": CLASS})
    return result


def source_problems(pr, change, default_branch):
    """Why this pull request is not the known source for this change ([] = it is)."""
    if not isinstance(change, dict) or change.get("ok") is not True:
        return ["the change is not a recognised dependency update"]
    problems = []
    login = (pr.get("user") or {}).get("login")
    if login != BOT:
        problems.append(f"opened by {login}, not by the factory's own workflow ({BOT})")
    head, base = pr.get("head") or {}, pr.get("base") or {}
    head_repo = (head.get("repo") or {}).get("full_name")
    if not head_repo or head_repo != (base.get("repo") or {}).get("full_name"):
        problems.append("the branch is in a fork or is unknown, not in this repository")
    want = branch_for(change.get("package"), change.get("to"))
    if head.get("ref") != want:
        problems.append(f"the branch {head.get('ref')} is not {want}")
    if base.get("ref") != default_branch:
        problems.append(f"it does not go into the default branch ({default_branch})")
    if str(pr.get("state", "")).lower() != "open":
        problems.append("the pull request is not open")
    if pr.get("draft") or pr.get("isDraft"):
        problems.append("the pull request is a draft")
    return problems


def facts(pr, check, default_branch, live):
    """The merge policy's facts for a dependency update, from what the trusted jobs saw."""
    change = check.get("change") or {}
    labels = [x.get("name") for x in pr.get("labels") or [] if isinstance(x, dict)]
    paths = check.get("paths") if isinstance(check.get("paths"), list) else None
    recognised = change.get("ok") is True and not source_problems(pr, change, default_branch)
    seen = check.get("head_sha")
    green = check.get("gates") == "pass" and check.get("policy") == "pass"
    return {
        "state": str(pr.get("state", "")).lower(),
        "draft": bool(pr.get("draft")),
        "head_sha": (pr.get("head") or {}).get("sha"),
        "head_tree": check.get("tree"),
        "tier": risk.effective_tier(change.get("tier") if recognised else "high", labels),
        "behavior_changed": risk.behavior_changed(paths) if paths else True,
        "labels": labels,
        # The standing gates (with the new version installed) and the policy checks.
        "checks": {"state": "success" if green else "failure", "head": seen,
                   "tree": check.get("tree")},  # fmt: skip
        "scenarios": None,
        # No model reads a lock-file bump: the review is this file's recognition, bound to the head.
        "review": {"verdict": "pass" if recognised else "fail", "head": seen},
        # The description is written by the workflow; what is checked is who opened it, and where.
        "description": {"state": "ok" if recognised else "mismatch", "head": seen},
        "code_owner_approved": False,
        "instructions_changed": (
            any(protected_paths.is_instructions(p) for p in paths) if paths else None
        ),
        "paths": paths,
        "task_class": CLASS if recognised else None,
        "autonomy": live if isinstance(live, dict) else {},
    }


def _git(repo, *args):
    return changed_paths.run_git(str(repo), *args).decode()


def _changed_files(repo):
    raw = _git(repo, "diff", "--name-only", "-z", "HEAD") + _git(
        repo, "ls-files", "--others", "--exclude-standard", "-z"
    )
    return sorted({p for p in raw.split("\0") if p})


def _uv(cmd, cwd):
    subprocess.run(cmd, cwd=cwd, check=True)


def make(repo, package, version, runner=None):
    """Run `uv lock --upgrade-package NAME==VERSION` in REPO, then recognise what it changed."""
    if not isinstance(package, str) or not NAME.match(package):
        raise ValueError(f"not a package name: {package!r}")
    if not isinstance(version, str) or not RELEASE.match(version):
        raise ValueError(f"not a plain release version: {version!r}")
    (runner or _uv)(["uv", "lock", "--upgrade-package", f"{package}=={version}"], str(repo))
    base = _git(repo, "show", f"HEAD:{LOCK}")
    head = (Path(repo) / LOCK).read_text()
    result = classify(base, head, _changed_files(repo))
    if result["ok"] and (result["package"] != package or result["to"] != version):
        result["ok"] = False
        result["reasons"].append(f"uv changed {result['package']} to {result['to']}, not {package}")
    return result


def classify_commits(repo, base, head):
    changes = changed_paths.tree_changes(str(repo), base, head)
    paths = [c["path"] for c in changes]
    judged = changed_paths.judge_only(changes, [LOCK])
    if not judged["ok"] or paths != [LOCK]:
        result = classify("", "", paths)
        result["reasons"] += [v["reason"] for v in judged["violations"]]
        return result, paths
    return classify(_git(repo, "show", f"{base}:{LOCK}"), _git(repo, "show", f"{head}:{LOCK}"),
                    paths), paths  # fmt: skip


def _write(result, out):
    text = json.dumps(result, indent=2) + "\n"
    if out:
        Path(out).write_text(text)
    print(text, end="")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("classify")
    c.add_argument("--repo", required=True)
    c.add_argument("--base", required=True)
    c.add_argument("--head", required=True)
    c.add_argument("--out")
    m = sub.add_parser("make")
    m.add_argument("--repo", required=True)
    m.add_argument("--package", required=True)
    m.add_argument("--version", required=True)
    m.add_argument("--out")
    f = sub.add_parser("facts")
    f.add_argument("--pr-json", required=True)
    f.add_argument("--check-json", required=True)
    f.add_argument("--live-json", required=True)
    f.add_argument("--default-branch", required=True)
    f.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    try:
        if args.cmd == "facts":
            read = lambda p: json.loads(Path(p).read_text())  # noqa: E731
            live = read(args.live_json) if Path(args.live_json).exists() else {}
            data = facts(read(args.pr_json), read(args.check_json), args.default_branch, live)
            Path(args.out).write_text(json.dumps(data, indent=2) + "\n")
            return 0
        if args.cmd == "make":
            result = make(args.repo, args.package, args.version)
        else:
            result, paths = classify_commits(args.repo, args.base, args.head)
            result["paths"] = paths
    except ValueError as error:
        print(f"dep_update: {error}", file=sys.stderr)
        return 2
    except (OSError, RuntimeError, subprocess.CalledProcessError) as error:
        print(f"dep_update: {type(error).__name__}: {error}", file=sys.stderr)
        return 2
    _write(result, args.out)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
