"""Module 12 deep dive: fingerprint trade-offs and the ratchet's report."""

import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
import fingerprint_lab  # noqa: E402
import ratchet_report  # noqa: E402


def request(ts, status, workshop):
    return json.dumps(
        {"ts": ts, "event": "request", "method": "POST", "status": status,
         "path": f"/api/workshops/{workshop}/bookings", "duration_ms": 1.0}
    )  # fmt: skip


def test_three_keys_file_different_numbers_of_tickets():
    lines = [
        request("2026-12-03T10:00:00+00:00", 500, 1),
        request("2026-12-03T10:00:01+00:00", 500, 2),
        request("2026-12-03T10:00:02+00:00", 503, 2),
        request("2026-12-03T10:00:03+00:00", 409, 2),  # not an error
    ]
    counts = fingerprint_lab.monitor_keys(lines)
    assert counts == {"narrow": 3, "chosen": 1, "broad": 1}


def test_feedback_keys_show_what_normalising_merges_and_what_it_misses():
    rows = [
        {"page": "/bookings", "text": "No date on my bookings!"},
        {"page": "/bookings", "text": "no date on my bookings"},
        {"page": "/bookings", "text": "The bookings page does not show when the workshop is"},
    ]
    counts = fingerprint_lab.feedback_keys(rows)
    assert counts == {"exact": 3, "normalised": 2, "page_only": 1}


def test_the_lab_prints_a_table(tmp_path):
    log = tmp_path / "log"
    log.write_text(request("2026-12-03T10:00:00+00:00", 500, 1) + "\n")
    done = subprocess.run(
        [sys.executable, "-I", str(HERE / "fingerprint_lab.py"), "--log", str(log)],
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    assert done.returncode == 0, done.stderr
    assert "narrow" in done.stdout and "chosen" in done.stdout


def test_the_ratchet_report_lists_every_file_with_its_errors_and_who_may_fix_it():
    report = ratchet_report.report(ROOT)
    names = [row["file"] for row in report["files"]]
    assert names == ratchet_report.typecheck.read_list(ROOT / "factory/strict-exceptions.txt")
    for row in report["files"]:
        assert row["strict_errors"] >= 1, row
        assert row["who"] in ("ratchet", "a person")
    assert {r["file"]: r["who"] for r in report["files"]}["app/logs.py"] == "a person"
    assert report["next"] == ratchet_report.typecheck.next_file(names)


def test_an_added_name_exempts_nothing(tmp_path):
    proof = ratchet_report.added_name_is_inert(ROOT, "app/feedback.py", tmp_path)
    assert proof["exempt_with_both_lists"] is False
    assert proof["shrink_only_ok"] is False
