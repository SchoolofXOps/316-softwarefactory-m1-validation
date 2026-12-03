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
                from the index's download host with a sha256 and is named EXACTLY for the new
                version (the file name is parsed, not prefix-matched), and at least one wheel
                installs in the gate image with no build step (Python 3.12, Linux x86_64, or
                `any`). The gate image is built with `--no-build`, so a package with no such wheel
                would stop the build instead of running its build code.
  the release   asked of the index BEFORE anything installs or builds it (the `release` command):
                no file of the release is yanked, the newest file is at least FACTORY_DEP_MIN_AGE
                old (real value 7 days; an unreadable value counts as 7 days), and the index lists
                a wheel for the gate image. Any error asking the index counts as no.
  the tier      low inside one major version (1.4 -> 1.5, 0.54 -> 0.55), medium across one.
                A 0.x minor release counts as low in this lab on purpose (the lab's second update
                is 0.54 -> 0.55); ZERO_MINOR_IS_MEDIUM below makes it medium. A `risk:` label on
                the pull request can only raise it.
  the source    opened by the Actions bot (this repository's own workflow), from this repository,
                on the branch `deps/<package>-<version>`, into the default branch, open, not draft.

What this does not tell you: whether the new version behaves the same. The gates decide that, with
the new version installed (dependency-update.yml), and the sampling audit and the revert rule
catch what the gates miss.

Usage:
  dep_update.py classify --repo DIR --base SHA --head SHA [--out F]
  dep_update.py make     --repo DIR --package NAME --version X.Y.Z [--out F]
  dep_update.py release  --package NAME --version X.Y.Z [--min-age 7d] [--out F]
  dep_update.py facts    --pr-json F --check-json F --live-json F --default-branch B --tip SHA
                         --out F
Exit: 0 written (classify/make/release: the result says ok or not), 1 not recognised or not
cleared (classify, make, release), 2 usage error. Standard library only. `release` is the only
command that uses the network (one read-only request to the index).
"""

import argparse
import json
import re
import subprocess
import sys
import tomllib
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
import changed_paths  # noqa: E402
import protected_paths  # noqa: E402
import risk  # noqa: E402

CLASS = "dependency-update"
LOCK = "uv.lock"
DEFAULT_INDEX = "https://pypi.org/simple"
DOWNLOAD_HOST = "files.pythonhosted.org"
SHA256 = re.compile(r"^sha256:[0-9a-f]{64}$")
RELEASE = re.compile(r"[0-9]+(?:\.[0-9]+){0,4}")
NAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9._-]{0,98}[A-Za-z0-9])?")
INDEX_JSON = "https://pypi.org/pypi/{name}/{version}/json"
DEFAULT_MIN_AGE = 7 * 86400
MIN_AGE = re.compile(r"(0|[1-9][0-9]{0,3})([hd])")
# The gate image: Python 3.12 on Linux x86_64 (glibc). A wheel must install there with no build.
GATE_PYTHON = 12
WHEEL = re.compile(
    r"(?P<name>[A-Za-z0-9_.]+)-(?P<version>[0-9][^-]*)(?:-(?P<build>[0-9][^-]*))?"
    r"-(?P<python>[^-]+)-(?P<abi>[^-]+)-(?P<platform>[^-]+)\.whl"
)
SDIST = re.compile(r"(?P<name>[A-Za-z0-9_.]+)-(?P<version>[0-9][^-]*)\.(?:tar\.gz|zip)")
# A 0.x minor release can break anything (SemVer). It counts as low here because the lab's own
# second update is 0.54 -> 0.55; set True to make it medium (a person reads it).
ZERO_MINOR_IS_MEDIUM = False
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


def _same_release(a, b):
    return bool(RELEASE.fullmatch(a) and RELEASE.fullmatch(b)) and release(a) == release(b)


def _tags(value):
    return set(str(value).split("."))


def installable_wheel(name, version, filename):
    """The parsed wheel if FILENAME is a wheel of exactly NAME VERSION that installs in the gate
    image with no build (pure Python, or Linux x86_64 for Python 3.12), else None."""
    match = WHEEL.fullmatch(str(filename))
    if not match or _norm(match["name"]) != _norm(name):
        return None
    if not _same_release(match["version"], str(version)):
        return None
    python, abi, platform = (_tags(match[k]) for k in ("python", "abi", "platform"))
    pure = platform == {"any"} and abi == {"none"} and bool(python & {"py3", "py312", "cp312"})
    linux = any(re.fullmatch(r"manylinux[0-9a-z_]*_x86_64", t) for t in platform)
    own = python == {f"cp3{GATE_PYTHON}"} and abi <= {f"cp3{GATE_PYTHON}", "abi3"}
    stable = (
        abi == {"abi3"}
        and len(python) == 1
        and all(re.fullmatch(r"cp3[0-9]+", t) and int(t[3:]) <= GATE_PYTHON for t in python)
    )
    plain = abi == {"none"} and bool(python & {"py3", "py312"})  # e.g. ruff: py3-none-manylinux
    native = linux and (own or stable or plain)
    return dict(match.groupdict()) if pure or native else None


def _is_sdist_of(name, version, filename):
    match = SDIST.fullmatch(str(filename))
    return bool(match and _norm(match["name"]) == _norm(name)
                and _same_release(match["version"], str(version)))  # fmt: skip


def _file_problems(name, version, package):
    problems = []
    wheels = package.get("wheels") or []
    names = [str(w.get("url", "")).rsplit("/", 1)[-1] for w in wheels if isinstance(w, dict)]
    if not any(installable_wheel(name, version, n) for n in names):
        problems.append(
            f"{name}: no wheel that installs in the gate image with no build (Python 3.12, "
            "Linux x86_64 or any); installing it would run its build code"
        )
    for item in _artifacts(package):
        url = urlsplit(str(item.get("url", "")))
        if url.scheme != "https" or url.netloc != DOWNLOAD_HOST:
            problems.append(f"{name}: a file not from the download host {DOWNLOAD_HOST}")
        if not SHA256.match(str(item.get("hash", ""))):
            problems.append(f"{name}: a file without a sha256")
        filename = url.path.rsplit("/", 1)[-1]
        if item is package.get("sdist"):
            named = _is_sdist_of(name, version, filename)
        else:
            parsed = WHEEL.fullmatch(filename)
            named = bool(parsed and _norm(parsed["name"]) == _norm(name)
                         and _same_release(parsed["version"], str(version)))  # fmt: skip
        if not named:
            problems.append(f"{name}: a file that is not named for version {version}")
    return problems


def min_age_seconds(value):
    """`12h`, `7d`, `0d`. Unset or unreadable: 7 days (a longer wait is the safe mistake)."""
    match = MIN_AGE.fullmatch(str(value)) if isinstance(value, str) else None
    if not match:
        return DEFAULT_MIN_AGE
    return int(match[1]) * {"h": 3600, "d": 86400}[match[2]]


def fetch_json(url):
    """One read-only request to the index; raises OSError or ValueError on any trouble."""
    if not url.startswith("https://pypi.org/pypi/"):
        raise ValueError("not the index")
    headers = {"Accept": "application/json", "User-Agent": "dep-update-release-check"}
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=20) as answer:  # noqa: S310 (https, fixed host)
        return json.loads(answer.read(8_000_000).decode())


def _upload_time(value):
    if not isinstance(value, str):
        raise ValueError("no upload time")
    when = datetime.fromisoformat(value)
    if when.tzinfo is None:
        raise ValueError("an upload time without a time zone")
    return when


def check_release(name, version, min_age, now, fetch=None):
    """Ask the index about NAME VERSION before anything installs or builds it.

    ok only if: no file is yanked, the newest file is at least MIN_AGE old, and a wheel for the
    gate image is listed. Anything unexpected, or any error, is a problem (fail closed).
    """
    floor = min_age_seconds(min_age)
    result = {"ok": False, "package": name, "version": version, "problems": [],
              "age_seconds": None, "min_age_seconds": floor}  # fmt: skip
    problems = result["problems"]
    if not isinstance(name, str) or not NAME.fullmatch(name):
        problems.append(f"not a package name: {name!r}")
    if not isinstance(version, str) or not RELEASE.fullmatch(version):
        problems.append(f"not a plain release version: {version!r}")
    if problems:
        return result
    try:
        url = INDEX_JSON.format(name=quote(name, safe=""), version=quote(version, safe=""))
        meta = (fetch or fetch_json)(url)
    except (OSError, ValueError) as error:
        problems.append(f"the index could not be asked ({type(error).__name__}): not cleared")
        return result
    info = meta.get("info") if isinstance(meta, dict) else None
    files = meta.get("urls") if isinstance(meta, dict) else None
    if not isinstance(info, dict) or not isinstance(files, list) or not files:
        problems.append("the index answer is not a release with files")
        return result
    if _norm(info.get("name")) != _norm(name) or not _same_release(
        str(info.get("version")), version
    ):
        problems.append(f"the index answered for {info.get('name')} {info.get('version')}")
        return result
    if info.get("yanked") or any(isinstance(f, dict) and f.get("yanked") for f in files):
        problems.append(f"{name} {version} is yanked (a file of the release, or all of it)")
    newest = None
    for item in files:
        try:
            when = _upload_time(
                item.get("upload_time_iso_8601") if isinstance(item, dict) else None
            )
        except ValueError:
            problems.append("a file of the release has no readable upload time")
            continue
        newest = when if newest is None or when > newest else newest
    if newest is not None:
        age = (now - newest).total_seconds()
        result["age_seconds"] = int(age)
        result["newest_upload"] = newest.isoformat()
        if age < 0:
            problems.append("the newest file was uploaded in the future: not cleared")
        elif age < floor:
            problems.append(
                f"{name} {version} is younger than the floor: {int(age // 3600)} hours old, "
                f"the floor is {floor // 3600} hours"
            )
    if not any(isinstance(f, dict) and f.get("packagetype") == "bdist_wheel"
               and installable_wheel(name, version, f.get("filename")) for f in files):  # fmt: skip
        problems.append(f"the index lists no wheel for the gate image for {name} {version}")
    result["ok"] = not problems
    return result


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
    if not all(RELEASE.fullmatch(v) for v in versions):
        reasons.append(f"{name}: {versions[0]} -> {versions[1]} is not a plain release")
        return result
    if release(versions[1]) <= release(versions[0]):
        reasons.append(f"{name}: {versions[1]} is not newer than {versions[0]}")
    reasons += _file_problems(name, versions[1], after)
    if reasons:
        return result
    old, new = release(versions[0]), release(versions[1])
    if ZERO_MINOR_IS_MEDIUM and old[0] == 0 and new[0] == 0:
        same_major = (old + (0,))[:2] == (new + (0,))[:2]
    else:
        same_major = old[0] == new[0]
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


def facts(pr, check, default_branch, live, tip=None):
    """The merge policy's facts for a dependency update, from what the trusted jobs saw.

    `tip` is the default branch's tip now. The check recorded the tip it saw; if the two differ
    the combination that would merge was never tested, and `blockers` says so.
    """
    change = check.get("change") or {}
    labels = [x.get("name") for x in pr.get("labels") or [] if isinstance(x, dict)]
    paths = check.get("paths") if isinstance(check.get("paths"), list) else None
    recognised = change.get("ok") is True and not source_problems(pr, change, default_branch)
    seen = check.get("head_sha")
    green = check.get("gates") == "pass" and check.get("policy") == "pass"
    cleared = check.get("release")
    cleared = cleared if isinstance(cleared, dict) and cleared.get("ok") is True else None
    blockers = []
    if not cleared:
        said = (
            (check.get("release") or {}).get("problems")
            if isinstance(check.get("release"), dict)
            else None
        )
        blockers += (
            [str(x) for x in said]
            if isinstance(said, list) and said
            else ["the release was not checked for age and yanking: not cleared"]
        )
    recorded = check.get("default_tip")
    if not tip or not recorded or tip != recorded:
        blockers.append(
            "the default branch moved since the check, or its tip is not known: "
            "check again (-f pr=N)"
        )
    return {
        "state": str(pr.get("state", "")).lower(),
        "draft": bool(pr.get("draft")),
        "head_sha": (pr.get("head") or {}).get("sha"),
        "head_tree": check.get("tree"),
        "tier": risk.effective_tier(change.get("tier") if recognised else "high", labels),
        "behavior_changed": risk.behavior_changed(paths) if paths else True,
        "labels": labels,
        # The standing gates (with the new version installed) and the policy checks.
        "checks": {
            "state": "success" if green else "failure",
            "head": seen,
            "tree": check.get("tree"),
        },  # fmt: skip
        "scenarios": None,
        # No model reads a lock-file bump: the review is this file's recognition (and the
        # release's age and yank check), bound to the head.
        "review": {"verdict": "pass" if recognised and cleared else "fail", "head": seen},
        # The description is written by the workflow; what is checked is who opened it, and where.
        "description": {"state": "ok" if recognised else "mismatch", "head": seen},
        "blockers": blockers,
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
    if not isinstance(package, str) or not NAME.fullmatch(package):
        raise ValueError(f"not a package name: {package!r}")
    if not isinstance(version, str) or not RELEASE.fullmatch(version):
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
    r = sub.add_parser("release")
    r.add_argument("--package", required=True)
    r.add_argument("--version", required=True)
    r.add_argument("--min-age", default="")
    r.add_argument("--out")
    f = sub.add_parser("facts")
    f.add_argument("--pr-json", required=True)
    f.add_argument("--check-json", required=True)
    f.add_argument("--live-json", required=True)
    f.add_argument("--default-branch", required=True)
    f.add_argument("--tip", default="")
    f.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    try:
        if args.cmd == "facts":
            read = lambda p: json.loads(Path(p).read_text())  # noqa: E731
            live = read(args.live_json) if Path(args.live_json).exists() else {}
            data = facts(read(args.pr_json), read(args.check_json), args.default_branch, live,
                         args.tip)  # fmt: skip
            Path(args.out).write_text(json.dumps(data, indent=2) + "\n")
            return 0
        if args.cmd == "release":
            result = check_release(args.package, args.version, args.min_age,
                                   datetime.now(UTC), fetch=fetch_json)  # fmt: skip
        elif args.cmd == "make":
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
