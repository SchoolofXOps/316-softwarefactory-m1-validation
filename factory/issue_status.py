#!/usr/bin/env python3
"""issue_status.py: tell the ticket what happened, in ONE comment that is updated, never piled up.

Every outcome of a run (refused, escalated, cancelled, failed, pull request opened) goes into the
same comment, found by a marker on its first line. A second run on the same ticket updates that
comment instead of adding another, so a ticket that is retried three times still has one status
comment: the latest. The run page keeps the history.

Only a comment written by the Actions bot is ever updated. Someone who pastes the marker into
their own comment does not get that comment overwritten.

Usage:
  uv run python factory/issue_status.py comment --issue N --body-file FILE [--dry-run]
  uv run python factory/issue_status.py labels  --issue N [--add a,b] [--remove c]
Environment: GITHUB_REPOSITORY (owner/name) and GH_TOKEN for gh.
Exit: 0 done, 1 gh failed, 2 usage error.
Standard library only; it calls the `gh` command line tool.
"""

import argparse
import os
import re
import subprocess
import sys

MARKER = "<!-- factory-implementer -->"
BOT = "github-actions[bot]"
LIMIT = 60000  # GitHub's comment limit is 65536 characters


def gh(*args, **kwargs):
    return subprocess.run(["gh", *args], capture_output=True, text=True, check=False, **kwargs)


def with_marker(text):
    text = text.strip()
    if text.startswith(MARKER):
        text = text[len(MARKER) :].lstrip("\n")
    body = f"{MARKER}\n{text}"
    if len(body) > LIMIT:
        body = body[:LIMIT] + "\n\n[comment cut: it was longer than GitHub allows]"
    return body


def find_comment(repo, issue):
    jq = f'.[] | select(.user.login == "{BOT}" and (.body | startswith("{MARKER}"))) | .id'
    done = gh("api", f"repos/{repo}/issues/{issue}/comments", "--paginate", "--jq", jq)
    if done.returncode != 0:
        raise RuntimeError(done.stderr.strip() or "gh api failed")
    ids = [line.strip() for line in done.stdout.splitlines() if line.strip()]
    return ids[0] if ids else None


def cmd_comment(args):
    text = open(args.body_file, encoding="utf-8").read()
    if not text.strip():
        print("issue_status: the comment body is empty", file=sys.stderr)
        return 2
    body = with_marker(text)
    if args.dry_run:
        print(body)
        return 0
    repo = os.environ["GITHUB_REPOSITORY"]
    out = args.body_file + ".final"
    with open(out, "w", encoding="utf-8") as handle:
        handle.write(body)
    existing = find_comment(repo, args.issue)
    if existing:
        done = gh("api", "-X", "PATCH", f"repos/{repo}/issues/comments/{existing}",
                  "-F", f"body=@{out}")
    else:
        done = gh("issue", "comment", args.issue, "--repo", repo, "--body-file", out)
    if done.returncode != 0:
        print(done.stderr.strip(), file=sys.stderr)
        return 1
    print(f"{'updated comment ' + existing if existing else 'created a comment'} on #{args.issue}")
    return 0


def cmd_labels(args):
    add = [x for x in (args.add or "").split(",") if x]
    remove = [x for x in (args.remove or "").split(",") if x]
    if not add and not remove:
        print("issue_status: nothing to add or remove", file=sys.stderr)
        return 2
    if any(x.startswith("-") for x in add + remove):
        print("issue_status: a label name may not start with '-'", file=sys.stderr)
        return 2
    repo = os.environ["GITHUB_REPOSITORY"]
    command = ["issue", "edit", args.issue, "--repo", repo]
    for name in add:
        command += ["--add-label", name]
    for name in remove:
        command += ["--remove-label", name]
    done = gh(*command)
    if done.returncode != 0:
        print(done.stderr.strip(), file=sys.stderr)
        return 1
    return 0


def issue_number(value):
    if not re.fullmatch(r"\d{1,9}", value):
        raise argparse.ArgumentTypeError("the issue must be a number")
    return value


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_comment = sub.add_parser("comment")
    p_comment.add_argument("--issue", required=True, type=issue_number)
    p_comment.add_argument("--body-file", required=True)
    p_comment.add_argument("--dry-run", action="store_true")
    p_labels = sub.add_parser("labels")
    p_labels.add_argument("--issue", required=True, type=issue_number)
    p_labels.add_argument("--add")
    p_labels.add_argument("--remove")
    args = parser.parse_args(argv)
    try:
        return cmd_comment(args) if args.cmd == "comment" else cmd_labels(args)
    except RuntimeError as error:
        print(f"issue_status: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
