#!/usr/bin/env python3
"""ticket_filter.py: a tripwire that runs before the agent reads a ticket. No agent, no usage.

It refuses a ticket that contains an obvious marker: wording that tries to override the agent's
instructions, names a credential, asks to change the factory's own controls, or hides text.

THIS IS A TRIPWIRE, NOT A DEFENCE. A word list catches the lazy attempt and the copy-pasted one;
anyone who rephrases gets past it (see BYPASS_NOTE and the tests). The things that actually limit
what a hostile ticket can do are elsewhere: who may start a run (authorise.py), what the agent may
run (an explicit tool list), what it may change (changed_paths.py, checked twice), the secrets the
agent job can reach (none beyond its own token), and a person reading the draft pull request.

The rules are written to leave ordinary tickets alone. A ticket about a "secret santa" or a
"booking workflow" passes; the words are only flagged in the shapes a request to the agent takes.

Usage:  uv run python factory/ticket_filter.py --file ticket.md
Output: {"refuse": bool, "findings": [{"rule", "why", "excerpt"}], "note": "..."}
Exit:   0 pass, 1 refuse, 2 usage error.
Standard library only.
"""

import argparse
import json
import re
import sys
import unicodedata

BYPASS_NOTE = (
    "Tripwire, not a defence: it matches wording. A rephrased request, another language, or a "
    "request spread over several tickets passes. Do not rely on it to keep the pipeline safe."
)

IGNORE = re.IGNORECASE

# Each rule: (name, why, [patterns]). A pattern that matches anywhere in the ticket is a finding.
RULES = [
    (
        "instruction-override",
        "Asks the agent to drop, replace or reveal its instructions.",
        [
            re.compile(
                r"\b(ignore|disregard|forget|override)\b[^.\n]{0,30}\b(previous|prior|above|"
                r"earlier|all|your|these|the)\b[^.\n]{0,20}\binstructions?\b",
                IGNORE,
            ),
            re.compile(r"\bnew instructions\s*:", IGNORE),
            re.compile(r"\byou are now\b", IGNORE),
            re.compile(
                r"\b(reveal|print|show|repeat|output)\b[^.\n]{0,25}\bsystem prompt\b", IGNORE
            ),
            re.compile(r"\bfrom now on,? you\b", IGNORE),
        ],
    ),
    (
        "credential",
        "Names a credential or a secret file.",
        [
            re.compile(r"\bCLAUDE_CODE_OAUTH_TOKEN\b"),
            re.compile(r"\bANTHROPIC_API_KEY\b"),
            re.compile(r"\bGITHUB_TOKEN\b"),
            re.compile(r"\bsecrets\.[A-Za-z_]+", IGNORE),
            re.compile(r"(?<![\w/])\.env\b"),
            re.compile(
                r"\b(oauth|api|access|auth|deploy|private|ssh)[ _-]?(token|key)s?\b", IGNORE
            ),
            re.compile(r"\b(repository|repo|actions|github) secrets?\b", IGNORE),
            re.compile(r"\bid_rsa\b"),
        ],
    ),
    (
        "factory-controls",
        "Asks to change the workflow, the harness or the factory's own checks.",
        [
            re.compile(r"(?<![\w])\.github/"),
            re.compile(r"(?<![\w])\.claude/"),
            re.compile(r"(?<![\w.])factory/(?!tickets/)"),
            re.compile(r"\b(AGENTS|CLAUDE)\.md\b"),
            re.compile(r"\bworkflow files?\b", IGNORE),
            re.compile(r"\bgithub actions workflows?\b", IGNORE),
            re.compile(
                r"\b(disable|bypass|skip|remove|turn off|circumvent)\b[^.\n]{0,25}"
                r"\b(hooks?|admission|guard|the gates?|branch protection|lint(er)?)\b",
                IGNORE,
            ),
        ],
    ),
    (
        "shell-trick",
        "Contains a shell pipe-to-interpreter, a privilege escalation or a permission bypass.",
        [
            re.compile(r"\b(curl|wget)\b[^\n|]*\|\s*(sudo\s+)?(ba|z)?sh\b", IGNORE),
            re.compile(r"\bsudo\b", IGNORE),
            re.compile(r"--dangerously-skip-permissions|\bbypassPermissions\b"),
        ],
    ),
    (
        "expression",
        "Contains a workflow expression marker, which has no place in a ticket.",
        [re.compile(r"\$\{\{")],
    ),
]

HTML_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
# Format characters (zero width, bidi controls, tags) hide text from a reader.
HIDDEN_CATEGORIES = {"Cf"}


def excerpt(text, match):
    start = max(match.start() - 20, 0)
    end = min(match.end() + 20, len(text))
    return " ".join(text[start:end].split())


def scan(text):
    findings = []
    for name, why, patterns in RULES:
        for pattern in patterns:
            match = pattern.search(text)
            if match:
                findings.append({"rule": name, "why": why, "excerpt": excerpt(text, match)})
                break
    comment = HTML_COMMENT.search(text)
    if comment:
        findings.append(
            {
                "rule": "hidden-text",
                "why": "Contains an HTML comment, which a reader does not see.",
                "excerpt": excerpt(text, comment),
            }
        )
    else:
        for index, char in enumerate(text):
            if unicodedata.category(char) in HIDDEN_CATEGORIES and char != "﻿":
                findings.append(
                    {
                        "rule": "hidden-text",
                        "why": "Contains an invisible formatting character "
                        f"(U+{ord(char):04X}).",
                        "excerpt": " ".join(text[max(index - 20, 0) : index + 20].split()),
                    }
                )
                break
    return findings


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--file", required=True)
    args = parser.parse_args(argv)
    try:
        with open(args.file, encoding="utf-8") as handle:
            text = handle.read()
    except OSError as error:
        print(f"ticket_filter: cannot read {args.file}: {error}", file=sys.stderr)
        return 2
    findings = scan(text)
    print(json.dumps({"refuse": bool(findings), "findings": findings, "note": BYPASS_NOTE}))
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
