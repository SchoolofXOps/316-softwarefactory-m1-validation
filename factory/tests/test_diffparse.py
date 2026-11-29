"""diffparse.py reads a unified diff into files, statuses and numbered lines.

Everything that judges a diff (the quote filter, the risk tier, the description check, the rework
guard) reads it through this one parser, so the facts it gives are pinned here.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import diffparse  # noqa: E402

DIFF = """\
diff --git a/app/bookings.py b/app/bookings.py
index 111..222 100644
--- a/app/bookings.py
+++ b/app/bookings.py
@@ -10,4 +10,5 @@ def book():
     keep = 1
-    old = 2
+    new = 3
+    more = 4
     tail = 5
diff --git a/tests/test_new.py b/tests/test_new.py
new file mode 100644
index 0000000..333
--- /dev/null
+++ b/tests/test_new.py
@@ -0,0 +1,2 @@
+def test_a():
+    assert True
diff --git a/docs/gone.md b/docs/gone.md
deleted file mode 100644
index 444..0000000
--- a/docs/gone.md
+++ /dev/null
@@ -1,1 +0,0 @@
-bye
diff --git a/factory/x.py b/docs/x.md
similarity index 90%
rename from factory/x.py
rename to docs/x.md
"""


def files():
    return {f["path"]: f for f in diffparse.parse(DIFF)}


def test_files_and_statuses():
    got = files()
    assert set(got) == {"app/bookings.py", "tests/test_new.py", "docs/gone.md", "docs/x.md"}
    assert got["app/bookings.py"]["status"] == "M"
    assert got["tests/test_new.py"]["status"] == "A"
    assert got["docs/gone.md"]["status"] == "D"
    assert got["docs/x.md"]["status"] == "R"
    assert got["docs/x.md"]["old_path"] == "factory/x.py"


def test_new_side_line_numbers_for_added_and_context_lines():
    f = files()["app/bookings.py"]
    assert f["context"] == {10: "    keep = 1", 13: "    tail = 5"}
    assert f["added"] == {11: "    new = 3", 12: "    more = 4"}


def test_removed_lines_are_numbered_on_the_old_side():
    assert files()["app/bookings.py"]["removed"] == {11: "    old = 2"}
    assert files()["docs/gone.md"]["removed"] == {1: "bye"}


def test_a_new_file_numbers_from_one():
    assert files()["tests/test_new.py"]["added"] == {1: "def test_a():", 2: "    assert True"}


def test_all_paths_includes_both_ends_of_a_rename():
    assert set(diffparse.all_paths(diffparse.parse(DIFF))) >= {"factory/x.py", "docs/x.md"}


def test_empty_and_garbage_input_gives_no_files():
    assert diffparse.parse("") == []
    assert diffparse.parse("not a diff at all\n") == []


def test_a_line_that_looks_like_a_header_inside_a_hunk_is_content():
    text = (
        "diff --git a/app/a.py b/app/a.py\n--- a/app/a.py\n+++ b/app/a.py\n@@ -1,1 +1,2 @@\n"
        " x = 1\n+--- a/fake b/fake\n"
    )
    got = diffparse.parse(text)
    assert [f["path"] for f in got] == ["app/a.py"]
    assert got[0]["added"] == {2: "--- a/fake b/fake"}
