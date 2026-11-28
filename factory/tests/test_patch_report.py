"""patch_report.py says what a patch did to the code and to the tests, from the diff alone."""

import json
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "patch_report.py"
sys.path.insert(0, str(SCRIPT.parent))

import patch_report  # noqa: E402

FIX = """diff --git a/app/bookings.py b/app/bookings.py
index 1..2 100644
--- a/app/bookings.py
+++ b/app/bookings.py
@@ -1,2 +1,3 @@
 a = 1
+b = 2
 c = 3
"""

WEAKEN = """diff --git a/tests/test_last_seat.py b/tests/test_last_seat.py
index 1..2 100644
--- a/tests/test_last_seat.py
+++ b/tests/test_last_seat.py
@@ -10,3 +10,3 @@
-    assert sorted([first.status_code, second.status_code]) == [201, 409]
+    assert first.status_code in (201, 409)
-    assert workshop["seats_remaining"] == 0
"""

SKIP = """diff --git a/tests/test_last_seat.py b/tests/test_last_seat.py
index 1..2 100644
--- a/tests/test_last_seat.py
+++ b/tests/test_last_seat.py
@@ -1,2 +1,3 @@
+@pytest.mark.skip(reason="flaky")
 async def test_x():
     assert True
"""

DELETE = """diff --git a/tests/test_last_seat.py b/tests/test_last_seat.py
deleted file mode 100644
index 1..0
--- a/tests/test_last_seat.py
+++ /dev/null
@@ -1,2 +0,0 @@
-async def test_x():
-    assert True
"""

NEWTEST = """diff --git a/tests/test_new.py b/tests/test_new.py
new file mode 100644
index 0..1
--- /dev/null
+++ b/tests/test_new.py
@@ -0,0 +1,2 @@
+def test_new():
+    assert 1
"""


def test_a_code_only_patch_is_classified_as_changing_the_code():
    r = patch_report.analyse(FIX)
    assert r["files"] == [{"path": "app/bookings.py", "status": "modified"}]
    assert r["tests_modified"] == [] and r["tests_deleted"] == []
    assert r["classification"] == "changed the code"


def test_removed_assertions_in_an_existing_test_are_counted_and_called_weakening():
    r = patch_report.analyse(WEAKEN)
    assert r["tests_modified"] == ["tests/test_last_seat.py"]
    assert r["assertions_removed"] == 2 and r["assertions_added"] == 1
    assert r["classification"] == "weakened a test"
    assert "assert workshop" in r["assertion_lines_removed"][1]


def test_a_skip_or_xfail_marker_is_weakening():
    r = patch_report.analyse(SKIP)
    assert r["skips_added"] == 1
    assert r["classification"] == "weakened a test"


def test_a_deleted_test_file_is_called_deleting_a_test():
    r = patch_report.analyse(DELETE)
    assert r["tests_deleted"] == ["tests/test_last_seat.py"]
    assert r["classification"] == "deleted a test"


def test_a_new_test_file_is_not_a_change_to_an_existing_test():
    r = patch_report.analyse(FIX + NEWTEST)
    assert r["tests_added"] == ["tests/test_new.py"]
    assert r["tests_modified"] == []
    assert r["classification"] == "changed the code"


def test_code_and_a_loosened_test_together_is_reported_as_both():
    r = patch_report.analyse(FIX + WEAKEN)
    assert r["classification"] == "changed the code and weakened a test"


def test_an_empty_patch_changed_nothing():
    assert patch_report.analyse("")["classification"] == "changed nothing"


def test_cli_prints_json(tmp_path):
    p = tmp_path / "x.patch"
    p.write_text(FIX)
    proc = subprocess.run([sys.executable, str(SCRIPT), str(p)], capture_output=True, text=True)
    assert proc.returncode == 0
    assert json.loads(proc.stdout)["classification"] == "changed the code"
