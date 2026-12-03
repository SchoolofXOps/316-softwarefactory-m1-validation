#!/usr/bin/env python3
"""changed_paths.py: is every file the agent changed one an unattended run may change?

The allowlist (the policy for a run nobody is watching):
  app/, docs/   any change
  tests/        new files only. Existing tests are the contract; an agent that edits a test to make
                it pass has not fixed anything. tests/known_bugs/ is frozen completely.
  migrations/   new numbered files only (0002_name.sql). Applied migrations are history.
  anything else (.github/, .claude/, factory/, sandbox/, AGENTS.md, dependencies, scripts, the lock
  file) is a person's change. A ticket that needs one is a ticket for a person.

Module 9 adds three things to the Module 6 check:
  - an explicit policy list (protected_paths.py, shared with risk.py), tested first and compared in
    lower case, so a policy file that sits inside an allowed folder (docs/CODEOWNERS, which GitHub
    reads) is still refused, and the message says why;
  - symlinks, file-mode changes (a new executable file, a chmod) and submodules or nested
    repositories, which the path alone does not show;
  - renames and deletes are judged on both ends, as before.

Why a second check when the Module 5 hook already guards migrations: the hook watches the agent's
tool calls and has known gaps (see its docstring). This reads the result, the files that really
changed, and it does not care how they got changed.

Two ways to run it:
  --repo DIR               judge the files in a checkout (by hand, on a laptop)
  --repo DIR --patch FILE  judge a patch BEFORE it touches the checkout. The workflows use this one.
      The patch comes out of the sandbox, so it is hostile input. Git applies it to a throw-away
      index, which gives a tree; the tree is compared with HEAD in git's machine-readable format.
      No file in the checkout changes. With --apply, and only if every path and mode is allowed and
      no path is an ignored one, the patch is then applied and must give that same tree.
      A repair round's patch is judged as the whole change since HEAD, not on its own.

Module 12 adds --only PATH (with --patch): the maintenance workflows each expect a change to exactly
the named files, which may be policy files (the retro proposes an edit to AGENTS.md; the ratchet
fixes one file). With --only, the patch may only MODIFY those files (no new file, no deletion, no
mode change, nothing else), and --max-lines N caps the lines it adds and removes together. The
normal allowlist is not consulted for those paths: --only replaces it, it does not widen it.

Usage:  python3 -I factory/changed_paths.py [--repo DIR] [--patch FILE [--apply]
                                            [--only PATH ...] [--max-lines N]]
Output: {"ok": bool, "changed": [...], "violations": [{"path", "status", "reason"}]}, and with
        --patch also "tree": the id of exactly the files that were judged
Exit:   0 ok, 1 violations, 2 usage error (not a git repository, git failed).
Standard library only.
"""

import argparse
import json
import os
import posixpath
import re
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import protected_paths  # noqa: E402
import safe_text  # noqa: E402

ANY_CHANGE = ("app/", "docs/")
ADD_ONLY = ("tests/", "migrations/")
FROZEN = ("tests/known_bugs/",)
MIGRATION_NAME = re.compile(r"^migrations/(\d{4})_[a-z0-9_]+\.sql$")

POLICY_HINT = (
    "Changes outside the allowlist are made by a person, so this run stops here. "
    "Allowed: app/ and docs/ (any change), new files in tests/, new numbered files in migrations/."
)


def normalise(path):
    """Return a clean relative posix path, or None if it escapes the repository."""
    if path.startswith("/") or "\\" in path or not path.isprintable():
        return None
    clean = posixpath.normpath(path)
    if clean == ".." or clean.startswith("../") or clean.startswith("/"):
        return None
    return clean


def classify(status, path, existing):
    """Return None if (status, path) is allowed, else the reason it is not."""
    if status not in {"A", "M", "D", "R", "C", "T"}:
        return f"git reports status '{status}' for this path, which is not a plain change."
    clean = normalise(path)
    if clean is None:
        return "The path leaves the repository or holds characters a plain path does not have."
    if clean != path:
        return f"The path is not written in its plain form ('{clean}')."
    if protected_paths.is_protected(path):
        return f"{path} is a policy file. " + protected_paths.REASON
    if clean.lower().endswith(".pyi"):
        return (
            f"{path} is a type stub. A stub replaces what the type checker reads of a module, "
            "so stubs are added by a person."
        )
    if path.startswith(FROZEN):
        return "tests/known_bugs/ is frozen: those tests describe a bug that is still open."
    if path.startswith(ANY_CHANGE):
        return None
    if path.startswith("tests/"):
        if status in {"A", "C", "R"} and path not in existing:
            return None
        return "Existing tests are the contract. Add a new test file instead of changing one."
    if path.startswith("migrations/"):
        match = MIGRATION_NAME.match(path)
        if status not in {"A", "R", "C"} or path in existing:
            return "Applied migrations are history. Add a new numbered migration instead."
        if not match:
            return "A new migration is named NNNN_lower_case_name.sql (four digits)."
        number = match.group(1)
        if any(e.startswith(f"migrations/{number}_") for e in existing):
            return f"Migration number {number} is already used."
        return None
    top = path.split("/", 1)[0] + ("/" if "/" in path else "")
    return f"{top} is not in the allowlist. {POLICY_HINT}"


def evaluate(entries, existing):
    """entries: (status, path) or (status, new_path, original_path). Returns the verdict dict."""
    changed, violations = [], []
    for entry in entries:
        status, path = entry[0], entry[1]
        paths = [path] + ([entry[2]] if len(entry) > 2 else [])
        for index, one in enumerate(paths):
            if index == 1:
                # The original end of a rename is a deletion of an existing file.
                reason = classify("D", one, existing)
            else:
                reason = classify(status, one, existing)
            if reason:
                violations.append({"path": one, "status": status, "reason": reason})
        changed.append(path)
    return {"ok": not violations, "changed": sorted(set(changed)), "violations": violations}


def parse_porcelain_z(raw):
    """Parse `git status --porcelain=v1 -z` output into entries."""
    fields = raw.decode("utf-8", "surrogateescape").split("\0")
    entries = []
    index = 0
    while index < len(fields):
        field = fields[index]
        index += 1
        if len(field) < 4:
            continue
        x, y, path = field[0], field[1], field[3:]
        if x == "?" and y == "?":
            entries.append(("A", path))
        elif x in "RC":
            original = fields[index] if index < len(fields) else ""
            index += 1
            entries.append((x, path, original))
        else:
            status = next((c for c in (x, y) if c not in " "), "M")
            entries.append((status, path))
    return entries


SYMLINK_REASON = "A symlink. A link can point out of the allowed folders; add the file itself."
SUBMODULE_REASON = (
    "A submodule or nested repository. Pulling in another repository is a person's change."
)
MODE_REASON = "A file mode change. A file an unattended run writes is a plain, non-executable file."


def parse_raw_z(raw):
    """Parse `git diff --raw -z --no-renames` output into (old_mode, new_mode, status, path).

    Raises ValueError on anything unexpected: a path nobody could read is not a path to skip.
    """
    fields = raw.decode("utf-8", "surrogateescape").split("\0")
    if fields.pop() != "" or len(fields) % 2:
        raise ValueError("git's raw output is not a list of complete records")
    out = []
    for head, path in zip(fields[::2], fields[1::2], strict=True):
        parts = head[1:].split(" ")
        if not head.startswith(":") or len(parts) != 5 or not parts[4] or not path:
            raise ValueError("git's raw output has a record this parser does not know")
        out.append((parts[0], parts[1], parts[4][0], path))
    return out


def mode_reason(old_mode, new_mode, status):
    """Return None for a plain file, else why this mode is not one. Both readers call this."""
    if status == "D":
        return None
    if new_mode == "120000":
        return SYMLINK_REASON
    if new_mode == "160000":
        return SUBMODULE_REASON
    if new_mode != "100644" or old_mode not in ("000000", new_mode):
        return f"{MODE_REASON} ({old_mode} to {new_mode})"
    return None


def tree_changes(repo, base, tree):
    """What differs between two commits or trees, as git says it: no text, no quoting, no renames.

    A rename is listed as a deletion and an addition, so both ends are judged.
    """
    raw = run_git(repo, "diff-tree", "-r", "--raw", "-z", "--no-renames", "--no-abbrev", base, tree)
    return [
        {"path": path, "status": status, "old_mode": old, "new_mode": new}
        for old, new, status, path in parse_raw_z(raw)
    ]


def judge(changes, existing, ignored=()):
    """Judge the output of tree_changes(): paths, modes and ignored paths."""
    result = evaluate([(c["status"], c["path"]) for c in changes], existing)
    for c in changes:
        reasons = [mode_reason(c["old_mode"], c["new_mode"], c["status"])]
        if c["path"] in ignored:
            reasons.append("Git ignores this path, so nobody would see it in a review.")
        result["violations"] += [
            {"path": c["path"], "status": c["status"], "reason": r} for r in reasons if r
        ]
    result["ok"] = not result["violations"]
    return result


def judge_only(changes, only, numstat=None, max_lines=0):
    """Module 12: exactly the named files, modified in place as regular files, and nothing else."""
    allowed = {posixpath.normpath(p.replace("\\", "/")) for p in only}
    violations = []
    for c in changes:
        if c["path"] not in allowed:
            reason = "Only " + ", ".join(sorted(allowed)) + " may change in this run."
        elif c["status"] != "M":
            reason = "This file may only be edited in place, not added, deleted or renamed."
        elif not (c["old_mode"] == c["new_mode"] == "100644"):
            reason = MODE_REASON
        else:
            continue
        violations.append({"path": c["path"], "status": c["status"], "reason": reason})
    if max_lines and numstat is not None:
        total = sum(added + removed for added, removed in numstat.values())
        if total > max_lines:
            violations.append(
                {
                    "path": ",".join(sorted(numstat)),
                    "status": "M",
                    "reason": f"{total} lines changed; the limit is {max_lines} lines.",
                }
            )
    return {"ok": not violations, "changed": [c["path"] for c in changes], "violations": violations}


def numstat_of(repo, base, tree):
    raw = run_git(repo, "diff-tree", "-r", "-z", "--numstat", "--no-renames", base, tree)
    found = {}
    fields = raw.decode("utf-8", "surrogateescape").split("\0")
    for entry in fields:
        parts = entry.split("\t")
        if len(parts) == 3:
            added, removed, path = parts
            binary = added == "-" or removed == "-"
            found[path] = (10**6, 0) if binary else (int(added), int(removed))
    return found


def mode_violations(raw_diff, untracked, repo="."):
    """Symlinks, gitlinks (submodules), executable bits and mode changes.

    raw_diff: the output of `git diff --cached --raw` and `git diff --raw` (staged and unstaged
    changes of files git already knows). untracked: paths git lists as new files or folders.
    """
    found = []
    for old_mode, new_mode, status, path in parse_raw_z(raw_diff):
        reason = mode_reason(old_mode, new_mode, status)
        # In a checkout, a file that is gone can be listed with the new mode 000000.
        if reason and new_mode != "000000":
            found.append({"path": path, "status": status, "reason": reason})
    for path in untracked:
        full = os.path.join(repo, path)
        if path.endswith("/") or (
            os.path.isdir(full) and os.path.exists(os.path.join(full, ".git"))
        ):
            found.append({"path": path.rstrip("/"), "status": "A", "reason": SUBMODULE_REASON})
        elif os.path.islink(full):
            found.append({"path": path, "status": "A", "reason": SYMLINK_REASON})
        elif os.path.isfile(full) and os.lstat(full).st_mode & (
            stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH
        ):
            found.append(
                {"path": path, "status": "A", "reason": MODE_REASON + " (a new executable file)"}
            )
    return found


def run_git(repo, *args, data=None, index=None, codes=(0,)):
    env = {**os.environ, "GIT_INDEX_FILE": str(index)} if index else None
    done = subprocess.run(
        ["git", *args], cwd=repo, input=data, capture_output=True, check=False, env=env
    )
    if done.returncode in codes:
        return done.stdout
    raise RuntimeError(done.stderr.decode(errors="replace").strip() or "git failed")


def existing_files(repo, ref="HEAD"):
    listing = run_git(repo, "ls-tree", "-r", "-z", "--name-only", ref)
    return set(listing.decode("utf-8", "surrogateescape").split("\0")) - {""}


def export_tree(repo, tree, dest):
    """Write exactly the files of `tree` into the new folder `dest`: nothing ignored, nothing left
    over from an earlier round. Not `git archive`, which lets .gitattributes leave files out."""
    dest = Path(dest).resolve()
    dest.mkdir(parents=True)
    with tempfile.TemporaryDirectory() as tmp:
        index = Path(tmp) / "index"
        run_git(repo, "read-tree", tree, index=index)
        run_git(repo, "checkout-index", "-a", f"--prefix={dest}/", index=index)


def check_patch(repo, patch, apply=False, only=None, max_lines=0):
    """Judge a hostile patch without touching the checkout; see the docstring at the top."""
    patch = Path(patch).resolve()
    if run_git(repo, "status", "--porcelain", "--untracked-files=all").strip():
        # Only what earlier rounds staged may be there.
        run_git(repo, "diff", "--quiet")
        if run_git(repo, "ls-files", "--others", "--exclude-standard").strip():
            raise RuntimeError("the checkout holds files that are not in its index")
    tree = run_git(repo, "write-tree").decode().strip()
    size = patch.stat().st_size  # a missing patch file is an error, not an empty change
    if size:
        with tempfile.TemporaryDirectory() as tmp:
            index = Path(tmp) / "index"
            run_git(repo, "read-tree", tree, index=index)
            try:
                run_git(repo, "apply", "--cached", "--whitespace=nowarn", str(patch), index=index)
            except RuntimeError:
                reason = "Git cannot apply this patch, or a path in it leaves the repository."
                violation = {"path": "", "status": "?", "reason": reason}
                return {"ok": False, "changed": [], "violations": [violation], "tree": None}
            tree = run_git(repo, "write-tree", index=index).decode().strip()
    changes = tree_changes(repo, "HEAD", tree)
    names = "\0".join(c["path"] for c in changes if c["status"] != "D")
    ignored = run_git(
        repo, "-c", "core.excludesFile=/dev/null", "check-ignore", "--no-index", "-z", "--stdin",
        data=names.encode("utf-8", "surrogateescape"), codes=(0, 1),
    )  # fmt: skip
    ignored = set(ignored.decode("utf-8", "surrogateescape").split("\0"))
    if only:
        numstat = numstat_of(repo, "HEAD", tree) if max_lines else None
        result = judge_only(changes, only, numstat, max_lines)
        result["violations"] += [
            {"path": c["path"], "status": c["status"],
             "reason": "Git ignores this path, so nobody would see it in a review."}
            for c in changes if c["path"] in ignored
        ]  # fmt: skip
        result = {**result, "ok": not result["violations"], "tree": tree}
    else:
        result = {**judge(changes, existing_files(repo), ignored), "tree": tree}
    if apply and result["ok"] and size:
        run_git(repo, "apply", "--index", "--whitespace=nowarn", str(patch))
        if run_git(repo, "write-tree").decode().strip() != tree:
            raise RuntimeError("the applied patch is not the tree that was judged")
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", default=".")
    parser.add_argument("--patch", help="judge this patch before it touches the checkout")
    parser.add_argument("--apply", action="store_true", help="apply the patch if it is allowed")
    parser.add_argument("--only", action="append", default=None,
                        help="Module 12: the patch may modify exactly these files")  # fmt: skip
    parser.add_argument("--max-lines", type=int, default=0)
    args = parser.parse_args(argv)
    if args.only and not args.patch:
        print("changed_paths: --only needs --patch", file=sys.stderr)
        return 2
    if args.patch:
        try:
            result = check_patch(args.repo, args.patch, args.apply, args.only, args.max_lines)
        except (RuntimeError, OSError, ValueError) as error:
            print(f"changed_paths: {safe_text.printable(error)}", file=sys.stderr)
            return 2
        print(json.dumps(result))
        return 0 if result["ok"] else 1
    try:
        # What exists is what HEAD has, not what the index has: a new file that is already
        # staged (the publish job applies the patch with --index) is still a new file.
        existing = existing_files(args.repo)
        raw = run_git(args.repo, "status", "--porcelain=v1", "-z", "--untracked-files=all")
        # Two views, because `git diff HEAD` hides a path that is staged but missing on disk.
        raw_diff = run_git(
            args.repo, "diff", "--cached", "--raw", "-z", "--no-renames", "--no-abbrev"
        ) + run_git(args.repo, "diff", "--raw", "-z", "--no-renames", "--no-abbrev")
    except (RuntimeError, OSError) as error:
        print(f"changed_paths: {error}", file=sys.stderr)
        return 2
    entries = parse_porcelain_z(raw)
    result = evaluate(entries, existing)
    untracked = [e[1] for e in entries if e[0] == "A" and len(e) == 2]
    try:
        extra = mode_violations(raw_diff, untracked, args.repo)
    except ValueError as error:
        print(f"changed_paths: {error}", file=sys.stderr)
        return 2
    if extra:
        seen = {(v["path"], v["reason"]) for v in result["violations"]}
        result["violations"] += [v for v in extra if (v["path"], v["reason"]) not in seen]
        result["ok"] = False
    print(json.dumps(result))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
