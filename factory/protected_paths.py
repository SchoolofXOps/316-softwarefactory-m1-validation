#!/usr/bin/env python3
"""protected_paths.py: the files that decide what the factory may do. One list, two readers.

`changed_paths.py` (the blast-radius check) refuses an unattended change to any of them.
`risk.py` puts any change to them in the high tier. Both import this file, so they cannot drift.

A file is policy when it is a workflow or a hook, the factory's own code, the sandbox, a scanner's
configuration or ignore file, the review rules, the harness instructions or settings, who owns
what (CODEOWNERS is read from `.github/`, the root and `docs/`, so the name counts at any depth),
how the repository treats files (`.gitattributes`, `.gitmodules`), or what it depends on.
Names are compared in lower case: the file system the agent writes to may not tell `.GitHub` from
`.github`.

Standard library only.
"""

import posixpath

# A folder with this name anywhere in the path.
PROTECTED_DIR_NAMES = {".github", ".claude", ".githooks", ".husky"}
# A top-level folder.
PROTECTED_TOP_DIRS = {"factory", "sandbox", "scripts"}
# A file with this name anywhere in the path.
PROTECTED_FILE_NAMES = {
    "codeowners",
    "review.md",
    "agents.md",
    "claude.md",
    ".gitleaks.toml",
    ".gitleaksignore",
    ".semgrepignore",
    ".semgrep.yml",
    ".semgrep.yaml",
    "semgrep.yml",
    "semgrep.yaml",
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

REASON = (
    "Policy files (workflows, scanners, sandbox, review rules, ownership, dependencies) "
    "are changed by a person."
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
    return parts[-1] in PROTECTED_FILE_NAMES
