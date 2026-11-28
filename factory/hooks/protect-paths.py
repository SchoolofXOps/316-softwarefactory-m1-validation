#!/usr/bin/env python3
"""PreToolUse hook: applied migrations are history, so the agent may add one but never change one.

Claude Code runs this before every tool call and sends one JSON object on stdin
(tool_name, tool_input, cwd, ...). The answer is the exit code:
  0  the call goes ahead
  2  the call is blocked, and what this script prints on stderr is shown to the agent

Standard library only. It must run in the agent container and on a laptop.

What it guards
  - Edit, Write, MultiEdit and NotebookEdit calls whose target is inside a protected folder.
  - Bash commands that visibly write there (redirects, sed -i, tee, rm, mv, cp ...).

What it cannot guard (be honest about this)
  A check on the text of a command is not a sandbox. A variable, a script file, `bash -c '...'` or
  `python -c '...'` can write into the folder and this hook will not see it. The file tools are
  matched exactly; the Bash check is a net with holes. The real backstop for the holes is the
  sandbox (a later module) and a review rule that rejects any pull request touching the folder.

Failure policy: fail CLOSED. If the input cannot be read, or an edit tool arrives without a path,
the hook blocks. Claude Code treats any other non-zero exit as a non-blocking error and carries
on, so a guard that crashes would silently stop guarding. A loud stop after an upgrade is cheaper
than finding out from a rewritten migration.
"""

import json
import os
import re
import shlex
import sys
from pathlib import Path

# Folders (relative to the project root) whose existing files are history.
PROTECTED = ["migrations"]
# A new file in a protected folder is allowed only if it is the next numbered migration.
NEW_FILE_PATTERN = re.compile(r"^\d{4}_[a-z0-9_]+\.sql$")

FILE_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
PATH_KEYS = ("file_path", "notebook_path", "path")

# Commands that change a file given as ANY argument.
WRITES_ANY_ARG = {"rm", "tee", "truncate", "touch", "chmod", "chown", "shred", "unlink", "rmdir"}
# Commands that write only their last argument (the destination).
WRITES_LAST_ARG = {"cp", "install", "ln"}
# mv changes both ends: the source disappears, the destination is replaced.
WRITES_BOTH_ENDS = {"mv"}


def block(message):
    print(message, file=sys.stderr)
    sys.exit(2)


def project_root(payload):
    # CLAUDE_PROJECT_DIR is the root where the session started. The payload's cwd is the fallback.
    root = os.environ.get("CLAUDE_PROJECT_DIR") or payload.get("cwd") or os.getcwd()
    return Path(root).resolve()


def protected_folder(root, path):
    """Return the protected folder that contains path, or None. path is already resolved."""
    for name in PROTECTED:
        folder = (root / name).resolve()
        if path == folder or folder in path.parents:
            return folder
    return None


def next_number(folder):
    matches = [re.match(r"(\d{4})_", p.name) for p in folder.glob("*.sql")]
    numbers = [int(m.group(1)) for m in matches if m]
    return f"{max(numbers, default=0) + 1:04d}"


def explain(root, folder, path):
    name = folder.relative_to(root)
    shown = path.relative_to(root) if root in path.parents else path
    if path.exists():
        what = f"{shown} is an applied migration."
    else:
        what = f"{shown} is not a numbered migration name."
    return (
        f"Blocked: {what} "
        f"Applied migrations are history and are never edited. "
        f"To change the schema, add a new file {name}/{next_number(folder)}_<name>.sql "
        f"(numbered, lower-case, ending in .sql) and put the change there. "
        f"Do not edit, rename or delete any existing file in {name}/."
    )


def check_path(root, raw, cwd=None):
    """Block if raw (a path as the tool spelled it) is a protected, existing or misnamed file."""
    base = cwd if cwd is not None else root
    # resolve() follows symlinks and collapses "..", so spelling tricks do not help.
    path = (base / raw).resolve()
    folder = protected_folder(root, path)
    if folder is None:
        return
    is_new_numbered = (
        path.parent == folder
        and not path.exists()
        and NEW_FILE_PATTERN.match(path.name) is not None
    )
    if not is_new_numbered:
        block(explain(root, folder, path))


def bash_targets(command):
    """Yield (path, kind) for every path a command visibly writes. Heuristic, see the docstring."""
    cwd_hint = ""
    for segment in re.split(r"&&|\|\||;|\||\n", command):
        segment = segment.strip()
        # Redirects: `> file`, `>> file`, `2>file`. Done on the text so `echo x >file` is seen.
        for match in re.finditer(r"\d*>>?\s*([^\s&|;<>]+)", segment):
            yield cwd_hint, match.group(1).strip("'\"")
        try:
            words = shlex.split(segment)
        except ValueError:
            words = segment.split()
        words = [w for w in words if not re.fullmatch(r"\d*>>?.*", w)]  # redirects handled above
        if not words:
            continue
        verb = os.path.basename(words[0])
        args = [w for w in words[1:] if not w.startswith("-") or w == "-"]
        if verb == "cd" and args:
            cwd_hint = os.path.join(cwd_hint, args[0])
            continue
        if verb in WRITES_ANY_ARG:
            targets = args
        elif verb in WRITES_LAST_ARG:
            targets = args[-1:]
        elif verb in WRITES_BOTH_ENDS:
            targets = args
        elif verb in ("sed", "perl", "ruby") and any(
            re.fullmatch(r"-[a-zA-Z]*i[a-zA-Z0-9.]*|--in-place.*", w) for w in words[1:]
        ):
            targets = args
        elif verb == "dd":
            targets = [w[3:] for w in words[1:] if w.startswith("of=")]
        else:
            targets = []
        for target in targets:
            yield cwd_hint, target


def check_bash(root, command):
    for cwd_hint, target in bash_targets(command):
        # Scripts and expressions given to sed/perl are not paths; they never resolve into the
        # folder, so treating every argument as a candidate path is safe.
        check_path(root, target, cwd=(root / cwd_hint).resolve() if cwd_hint else None)


def main():
    try:
        payload = json.load(sys.stdin)
        if not isinstance(payload, dict):
            raise ValueError("not an object")
    except ValueError:
        block("protect-paths: could not read the hook input, so the call is refused (fail closed).")

    tool = payload.get("tool_name", "")
    tool_input = payload.get("tool_input") or {}
    root = project_root(payload)

    if tool in FILE_TOOLS:
        raw = next((tool_input[k] for k in PATH_KEYS if isinstance(tool_input.get(k), str)), None)
        if raw is None:
            block(f"protect-paths: {tool} arrived without a file path, so the call is refused.")
        check_path(root, raw)
    elif tool == "Bash" and isinstance(tool_input.get("command"), str):
        check_bash(root, tool_input["command"])
    sys.exit(0)


if __name__ == "__main__":
    main()
