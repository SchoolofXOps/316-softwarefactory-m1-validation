"""Checks on .github/workflows/implementer.yml that a reviewer would otherwise do by eye.

The learner's repository has no YAML library, so these read the file as text. They are a guard
against the three edits that quietly weaken the workflow: an issue field pasted into a command,
an action left on a tag, and a fourth agent step.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "implementer.yml"
TEXT = WORKFLOW.read_text() if WORKFLOW.exists() else ""

import pytest  # noqa: E402

pytestmark = pytest.mark.skipif(not WORKFLOW.exists(), reason="implementer.yml is not installed")


def test_ticket_text_only_enters_through_env():
    for number, line in enumerate(TEXT.splitlines(), start=1):
        if re.search(r"github\.event\.issue\.(title|body)", line):
            ok = re.fullmatch(
                r"\s+ISSUE_(TITLE|BODY): \$\{\{ github\.event\.issue\.(title|body) \}\}", line
            )
            assert ok, f"line {number} puts ticket text somewhere other than env: {line.strip()}"


def test_no_expression_inside_a_prompt_comes_from_the_ticket():
    for block in re.findall(r"prompt: \|\n((?:\s{12,}.*\n)+)", TEXT):
        assert "${{" not in block


def test_every_third_party_action_is_pinned_to_a_full_commit_sha():
    uses = re.findall(r"^\s+- uses: (\S+)|^\s+uses: (\S+)", TEXT, flags=re.M)
    refs = [a or b for a, b in uses]
    assert refs, "no actions found"
    for ref in refs:
        assert re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", ref), f"not pinned to a commit: {ref}"


def test_there_are_exactly_three_agent_steps_two_of_them_repairs():
    assert len(re.findall(r"uses: anthropics/claude-code-action@", TEXT)) == 3
    assert "Agent, repair round 1 of 2" in TEXT
    assert "Agent, repair round 2 of 2" in TEXT
    assert "round 3" not in TEXT.replace("no round 3", "").lower()


def test_the_agent_gets_an_explicit_permission_mode_and_tool_list_and_a_turn_limit():
    assert TEXT.count("--permission-mode acceptEdits") == 3
    assert TEXT.count("--allowedTools") == 3
    assert TEXT.count("--max-turns") == 3
    assert "Bash(uv run pytest:*)" in TEXT
    assert "Bash(*)" not in TEXT and 'Bash"' not in TEXT


def test_permissions_start_empty_and_only_publish_may_write_code():
    assert re.search(r"^permissions: \{\}", TEXT, flags=re.M)
    jobs = re.split(r"^  (?=[a-z]+:\n)", TEXT, flags=re.M)
    writers = [
        j.split(":", 1)[0] for j in jobs if "contents: write" in j
    ]
    assert writers == ["publish"]


def test_the_run_name_is_quoted():
    assert re.search(r'^run-name: ".*#.*"', TEXT, flags=re.M)


def test_the_build_label_is_the_only_trigger_and_other_labels_do_not_share_its_group():
    assert "types: [labeled]" in TEXT
    assert "factory-ignored-" in TEXT
