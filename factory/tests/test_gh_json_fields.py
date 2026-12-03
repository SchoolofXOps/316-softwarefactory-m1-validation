"""Every `gh pr view|list --json` in a workflow asks only for fields gh knows.

gh refuses an unknown field and the step fails. A stub `gh` in the other tests accepts any
field, so this test reads the workflow text instead. The list is what `gh pr view --json`
prints when it is given no field.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

PR_FIELDS = set(
    """additions assignees author autoMergeRequest baseRefName baseRefOid body changedFiles
    closed closedAt closingIssuesReferences comments commits createdAt deletions files
    fullDatabaseId headRefName headRefOid headRepository headRepositoryOwner id
    isCrossRepository isDraft labels latestReviews maintainerCanModify mergeCommit
    mergeStateStatus mergeable mergedAt mergedBy milestone number potentialMergeCommit
    projectCards projectItems reactionGroups reviewDecision reviewRequests reviews state
    statusCheckRollup title updatedAt url""".split()
)

# A `gh pr view` or `gh pr list` call, possibly continued over lines with a backslash.
CALL = re.compile(r"gh pr (?:view|list)\b(?:[^\n]*\\\n)*[^\n]*")
JSON = re.compile(r"--json\s+([A-Za-z,]+)")


def _calls():
    for wf in sorted((ROOT / ".github" / "workflows").glob("*.yml")):
        for m in CALL.finditer(wf.read_text()):
            for j in JSON.finditer(m.group(0)):
                yield wf.name, j.group(1).split(",")


def test_every_gh_pr_json_field_is_one_gh_knows():
    unknown = [(name, f) for name, fields in _calls() for f in fields if f not in PR_FIELDS]
    assert unknown == []


def test_the_scan_finds_the_retro_call():
    assert any(name == "retro.yml" for name, _ in _calls())
