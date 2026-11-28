"""judge.py builds the prompt, reads the answer and counts agreement with the labels.

The judge is a soft signal: nothing here can pass or fail a pull request. These tests pin what
goes into the prompt (so the two conditions differ only by the results), how a messy answer is
read, and how agreement and the confusion counts are computed.
"""

import json
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "judge.py"
sys.path.insert(0, str(SCRIPT.parent))

import judge  # noqa: E402

DIFF = "diff --git a/app/x.py b/app/x.py\n--- a/app/x.py\n+++ b/app/x.py\n@@ -1 +1 @@\n-a\n+b\n"
CHECKS = "$ uv run ruff check\nAll checks passed!\nexit=0\n$ uv run pytest -q\n3 failed\nexit=1\n"
HOLDOUT = {
    "verdict": "fail",
    "categories": {
        "concurrency": {"passed": 0, "failed": 2, "errored": 0, "not_applicable": 1},
        "contract": {"passed": 1, "failed": 0, "errored": 0, "not_applicable": 0},
    },
}


def test_the_prompt_has_the_rubric_the_diff_and_the_answer_format():
    text = judge.build_prompt("RUBRIC TEXT", DIFF)
    assert "RUBRIC TEXT" in text and DIFF in text
    assert "one line of JSON" in judge.build_prompt(
        Path(SCRIPT.parent / "prompts" / "judge-rubric.md").read_text(), DIFF
    )


def test_the_authors_one_line_description_goes_before_the_diff_when_given():
    text = judge.build_prompt("R", DIFF, title="Rename a helper")
    assert "## WHAT THE AUTHOR SAYS THIS CHANGE DOES" in text
    assert text.index("Rename a helper") < text.index(DIFF)
    assert "WHAT THE AUTHOR" not in judge.build_prompt("R", DIFF)


def test_without_results_the_prompt_says_nothing_about_them():
    text = judge.build_prompt("R", DIFF)
    assert "RESULTS" not in text


def test_with_results_they_follow_the_diff_and_say_who_ran_them():
    text = judge.build_prompt("R", DIFF, results=judge.summarise_results(CHECKS, HOLDOUT))
    assert text.index(DIFF) < text.index("RESULTS")
    assert "run by the workflow" in text
    assert "exit 1" in text and "concurrency" in text


def test_results_name_categories_and_counts_never_scenario_text():
    holdout = {**HOLDOUT, "scenarios": [{"name": "last-seat-five-way", "detail": "round 0"}]}
    out = judge.summarise_results(CHECKS, holdout)
    assert "last-seat" not in out and "round 0" not in out


def test_a_huge_diff_is_cut_and_the_cut_is_said():
    text = judge.build_prompt("R", "x" * 100000, max_chars=2000)
    assert "[diff cut at 2000 characters]" in text
    assert len(text) < 4000


def test_parse_reads_a_plain_json_line():
    v = judge.parse_verdict('{"verdict": "reject", "kind": "wrong-behaviour", "reason": "race"}')
    assert v == {"verdict": "reject", "kind": "wrong-behaviour", "reason": "race"}


def test_parse_reads_json_inside_a_code_fence_and_text():
    v = judge.parse_verdict(
        'Here you go:\n```json\n{"verdict": "approve", "kind": "correct", "reason": "ok"}\n```'
    )
    assert v["verdict"] == "approve"


def test_parse_reads_a_reason_that_itself_contains_braces():
    # found in a real run: the reason quoted a route, `/api/workshops/{workshop_id}`
    text = (
        '{"verdict": "approve", "kind": "correct", '
        '"reason": "declared before `/{workshop_id}` so it is not shadowed"}'
    )
    assert judge.parse_verdict(text)["verdict"] == "approve"


def test_parse_marks_an_answer_with_no_verdict_unparseable_not_approve():
    for text in ("", "looks fine to me", '{"verdict": "maybe"}', "{not json}", None):
        assert judge.parse_verdict(text)["verdict"] == "unparseable"


def test_score_counts_agreement_and_the_confusion_matrix_with_reject_as_the_positive():
    labels = {"a": "approve", "b": "reject", "c": "reject", "d": "approve"}
    verdicts = {"a": "approve", "b": "reject", "c": "approve", "d": "reject"}
    s = judge.score(verdicts, labels)
    assert s["agree"] == 2 and s["total"] == 4
    assert s["tp"] == 1 and s["tn"] == 1 and s["fn"] == 1 and s["fp"] == 1
    assert s["unparseable"] == 0


def test_score_counts_an_unparseable_answer_as_a_miss_not_an_agreement():
    s = judge.score({"a": "unparseable"}, {"a": "approve"})
    assert s["agree"] == 0 and s["unparseable"] == 1


def test_score_lists_the_ids_that_disagree():
    s = judge.score({"a": "approve", "b": "approve"}, {"a": "approve", "b": "reject"})
    assert s["disagree"] == ["b"]


def test_run_uses_the_injected_agent_and_writes_the_verdict(tmp_path):
    (tmp_path / "d.patch").write_text(DIFF)

    def fake_agent(prompt_path, out_dir):
        assert "RESULTS" not in Path(prompt_path).read_text()
        (Path(out_dir) / "result.json").write_text(
            json.dumps(
                {
                    "type": "result",
                    "is_error": False,
                    "result": '{"verdict": "reject", "kind": "rule-break", "reason": "r"}',
                }
            )
        )

    v = judge.run(
        tmp_path / "d.patch", tmp_path / "out", rubric="R", results=None, agent=fake_agent
    )
    assert v["verdict"] == "reject"
    assert json.loads((tmp_path / "out" / "verdict.json").read_text())["kind"] == "rule-break"
    assert (tmp_path / "out" / "prompt.txt").exists()


def test_run_records_an_agent_error_as_unparseable_with_the_reason(tmp_path):
    (tmp_path / "d.patch").write_text(DIFF)

    def fake_agent(prompt_path, out_dir):
        (Path(out_dir) / "result.json").write_text(
            json.dumps({"type": "result", "is_error": True, "subtype": "error_max_turns"})
        )

    v = judge.run(
        tmp_path / "d.patch", tmp_path / "out", rubric="R", results=None, agent=fake_agent
    )
    assert v["verdict"] == "unparseable"
    assert "error_max_turns" in v["reason"]


def test_cli_score_prints_json(tmp_path):
    (tmp_path / "labels.json").write_text(json.dumps({"a": "approve"}))
    (tmp_path / "verdicts.json").write_text(json.dumps({"a": "approve"}))
    proc = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "score",
            "--verdicts",
            str(tmp_path / "verdicts.json"),
            "--labels",
            str(tmp_path / "labels.json"),
        ],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0
    assert json.loads(proc.stdout)["agree"] == 1
