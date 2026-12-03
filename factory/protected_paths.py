#!/usr/bin/env python3
"""protected_paths.py: the files that decide what the factory may do. One list, two readers.

`changed_paths.py` (the blast-radius check) refuses an unattended change to any of them, `risk.py`
puts any change to them in the high tier, and `scan_gate.py` reports the scanner files as tampering.
All three import this file, so there is one list to change. The first two also share one reader for
git's output and file modes (`changed_paths.tree_changes`): a shared list alone did not stop them
from disagreeing about which files a change holds.

A file is policy when it is a workflow or a hook, the factory's own code, the sandbox, a scanner's
configuration or ignore file, a file that configures the checks (`conftest.py` runs inside pytest,
a nested `ruff.toml` changes what the linter reports), the review rules, the harness instructions
or settings, who owns what (CODEOWNERS is read from `.github/`, the root and `docs/`, so the name
counts at any depth), how the repository treats files (`.gitattributes`, `.gitmodules`), or what it
depends on, or (Module 10) the files that count and log the requests a canary is judged by.
Names are compared in lower case: the file system the agent writes to may not tell `.GitHub` from
`.github`.

Standard library only.
"""

import posixpath

# A folder with this name anywhere in the path.
PROTECTED_DIR_NAMES = {".github", ".claude", ".githooks", ".husky"}
# A top-level folder.
# Module 10: `deploy/` decides what runs in the cluster and `cluster/` which cluster is used.
# Module 11: `observe/` decides what telemetry is kept and `gateway/` what a run may spend.
PROTECTED_TOP_DIRS = {"factory", "sandbox", "scripts", "deploy", "cluster", "observe", "gateway"}
# A scanner's configuration or ignore file, anywhere in the path.
SCANNER_CONFIG_NAMES = {
    ".gitleaks.toml",
    "gitleaks.toml",
    ".gitleaksignore",
    ".semgrepignore",
    ".semgrep.yml",
    ".semgrep.yaml",
    "semgrep.yml",
    "semgrep.yaml",
    "semgrep-rules.yml",
    "versions.json",
}
# Files that configure pytest, Ruff or uv, anywhere in the path.
CHECK_CONFIG_NAMES = {
    "conftest.py",
    "pytest.ini",
    ".pytest.ini",
    "pytest.toml",
    ".pytest.toml",
    "tox.ini",
    "setup.cfg",
    "setup.py",
    "ruff.toml",
    ".ruff.toml",
    "uv.toml",
    ".python-version",
    # Module 12: the type checker's own settings files.
    "mypy.ini",
    ".mypy.ini",
}
# A file with this name anywhere in the path.
PROTECTED_FILE_NAMES = {
    *SCANNER_CONFIG_NAMES,
    *CHECK_CONFIG_NAMES,
    "codeowners",
    "review.md",
    "agents.md",
    "claude.md",
    ".gitmodules",
    ".gitattributes",
    ".mcp.json",
    ".pre-commit-config.yaml",
    "pyproject.toml",
    "uv.lock",
    "dockerfile",
    "compose.yaml",
    "compose.yml",
    "docker-compose.yml",
    ".dockerignore",
    ".gitignore",
}

# Module 10: exact files (repository-relative, lower case). The canary's analysis and the rollout
# watcher read the release's own /metrics and its own request log, so the files that count and log
# requests decide whether the release can report its own failure. A change to them is a person's.
PROTECTED_FILES = {"app/metrics.py", "app/logs.py"}

# Module 12: the factory's own instructions. A change to one of these changes how every later run
# behaves, so it always needs a person's review, whatever the risk tier or the task class says
# (merge_policy.py). They are policy files as well.
INSTRUCTION_FILE_NAMES = {"agents.md", "claude.md", "review.md"}
INSTRUCTION_DIRS = {".claude"}
INSTRUCTION_PREFIXES = ("factory/prompts/", "docs/decisions/")
# AGENTS.md tells every run to read these, and the retro reads the last one first: a change to
# what they say changes what later runs are told, so a person reviews it like AGENTS.md itself.
INSTRUCTION_FILES = {"docs/lessons-learned.md", "docs/architecture.md"}


def is_instructions(path):
    """True if `path` is one of the factory's own instructions (AGENTS.md, prompts, skills)."""
    if not isinstance(path, str) or not path:
        return True
    clean = posixpath.normpath(path.lower().replace("\\", "/"))
    parts = clean.split("/")
    return (
        parts[-1] in INSTRUCTION_FILE_NAMES
        or any(part in INSTRUCTION_DIRS for part in parts[:-1])
        or clean.startswith(INSTRUCTION_PREFIXES)
        or clean in INSTRUCTION_FILES
    )


REASON = (
    "Policy files (workflows, scanners, sandbox, check settings, review rules, ownership, "
    "dependencies) are changed by a person."
)


def is_protected(path):
    """True if `path` (a repository-relative path as git prints it) is a policy file."""
    if not isinstance(path, str) or not path:
        return True  # nothing is not a path we can vouch for
    clean = posixpath.normpath(path.lower().replace("\\", "/"))
    if clean.startswith("/") or clean == ".." or clean.startswith("../"):
        return True
    parts = clean.split("/")
    if parts[0] in PROTECTED_TOP_DIRS and len(parts) > 1:
        return True
    if any(part in PROTECTED_DIR_NAMES for part in parts[:-1]) or parts[-1] in PROTECTED_DIR_NAMES:
        return True
    return clean in PROTECTED_FILES or parts[-1] in PROTECTED_FILE_NAMES
