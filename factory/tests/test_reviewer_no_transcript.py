"""The reviewer workflow uploads the reviewer's reply and nothing of its transcript.

The execution file of the review step is the whole conversation: every file the reviewer read and
every tool result, taken from a pull request that anyone with write access can open. It is a record
that can hold text nobody chose to publish, and no later job needs it. What the later jobs need is
the final reply, which code turns into a verdict.

The learner's repository has no YAML library, so the workflow is read as text.
"""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "reviewer.yml"
TEXT = WORKFLOW.read_text() if WORKFLOW.exists() else ""

pytestmark = pytest.mark.skipif(not WORKFLOW.exists(), reason="reviewer.yml is not installed")


def code_of(text):
    return "\n".join(ln for ln in text.splitlines() if not ln.strip().startswith("#"))


CODE = code_of(TEXT)


def uploads():
    """Each upload-artifact step as (name, text of its `path:` entry)."""
    found = []
    for block in re.split(r"^      - ", CODE, flags=re.M):
        if "actions/upload-artifact@" not in block:
            continue
        name = re.search(r"name: (\S+)", block).group(1)
        path = re.search(r"path: ?(\|\n(?:\s{12}.*\n)+|\S+)", block).group(1)
        found.append((name, path))
    return found


def test_the_execution_file_is_never_copied_to_a_place_that_is_uploaded():
    assert "exec.json" not in CODE
    assert not re.search(r"\b(cp|mv|ln|tee)\b[^\n]*EXEC_FILE", CODE)
    # The file is named in two places: the test that it exists, and the jq that takes the reply.
    reads = [ln for ln in CODE.splitlines() if "$EXEC_FILE" in ln or '"$EXEC_FILE"' in ln]
    assert reads, "nothing reads the execution file"
    for line in reads:
        assert "-f " in line or line.strip().startswith('"$EXEC_FILE" >'), line


def test_no_upload_holds_more_than_the_reply_file_of_the_review_job():
    review = [(n, p) for n, p in uploads() if n == "review-raw"]
    assert len(review) == 1
    # The artifact folder is made only of reply.txt: the step that fills it writes nothing else.
    pattern = r"- name: Keep the reply\n(.*?)(?=^      - |\Z)"
    step = re.search(pattern, TEXT, flags=re.M | re.S).group(1)
    written = set(re.findall(r"\.factory-run/review-raw/([\w.-]+)", code_of(step)))
    assert written == {"reply.txt"}, written


def test_nothing_downstream_reads_a_file_that_is_no_longer_uploaded():
    read = set(re.findall(r"\.factory-run/review-raw/([\w.-]+)", CODE))
    assert read == {"reply.txt"}, read
    assert "execution_file" not in code_of(TEXT[TEXT.index("  post:") :])
