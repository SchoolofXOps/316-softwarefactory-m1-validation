"""Module 14: factory/spec_ticket.py turns a spec in specs/ into the body of a factory ticket.

The ticket form prints each field as "### Label". A spec written from specs/TEMPLATE.md uses
"## " headings and keeps the files that may change under Constraints. The renderer maps one to the
other, so the ticket that admission reads says exactly what the reviewed spec says.

Run from the root of your repository:
    uv run python -m pytest factory/tests/test_spec_ticket.py -q
"""

import json
import subprocess
import sys
from pathlib import Path

FACTORY = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(FACTORY))

from admission import check_ticket, parse_sections  # noqa: E402
from spec_ticket import FIELDS, render, title  # noqa: E402

SPEC = """\
# Spec: Cancel a booking and pass the seat on

## Problem and users

- Users: learners who can no longer attend, and learners waiting for a full workshop.
- Today: a learner cannot cancel, so the seat stays taken.

## Business rules

1. A workshop never has more confirmed bookings than its capacity.
2. The earliest waiting learner is promoted first.

## Non-goals

- No rebooking after a cancel.

## Failure cases

| Situation | Expected result |
|---|---|
| The cancel is sent twice | 200, nothing changes the second time |

## Constraints

- Files that may change: app/bookings.py, app/main.py, docs/api.md, new files under tests/
- Must not be edited: existing tests, migrations/
- No new dependency.

## Acceptance criteria

1. Given alice holds the seat and bob waits, when alice cancels, then bob is confirmed. Check: test.
2. Given alice cancelled, when she cancels again, then the answer is 200 and nothing changes. \
Check: test.
- When a learner leaves the waiting list, the system shall not promote anyone.

## Risk tier

medium: a behaviour change that existing tests cover

## Depends on

#12
"""


def test_the_title_comes_from_the_spec_heading():
    assert title(SPEC) == "[ticket] Cancel a booking and pass the seat on"


def test_every_form_field_is_rendered_as_the_form_prints_it():
    sections = parse_sections(render(SPEC))
    assert list(sections)[:8] == [
        "problem and users",
        "business rules",
        "non-goals",
        "failure cases",
        "acceptance criteria",
        "files that may change",
        "depends on",
        "risk tier",
    ]
    assert sections["files that may change"] == (
        "app/bookings.py, app/main.py, docs/api.md, new files under tests/"
    )
    assert sections["risk tier"] == "medium: a behaviour change that existing tests cover"
    assert sections["depends on"] == "#12"
    assert list(sections)[8:] == ["constraints"]  # the spec's other sections follow the form's


def test_the_rendered_ticket_is_admitted():
    result = check_ticket(render(SPEC))
    assert result == {"admit": True, "risk_tier": "medium", "missing": [], "reasons": []}


def test_a_missing_section_is_rendered_empty_so_admission_names_it():
    spec = SPEC.replace(
        "## Risk tier\n\nmedium: a behaviour change that existing tests cover\n", ""
    )
    body = render(spec)
    assert "### Risk tier\n\n_No response_" in body
    assert check_ticket(body)["missing"] == ["Risk tier"]


def test_template_placeholders_are_not_answers():
    spec = SPEC.replace(
        "1. A workshop never has more confirmed bookings than its capacity.\n"
        "2. The earliest waiting learner is promoted first.",
        "1. <A rule the system must always obey.>",
    )
    assert "Business rules" in check_ticket(render(spec))["missing"]


def test_a_spec_with_no_title_is_refused_by_the_command_line(tmp_path):
    path = tmp_path / "spec.md"
    path.write_text(SPEC.replace("# Spec: Cancel a booking and pass the seat on\n", ""))
    done = subprocess.run(
        [sys.executable, str(FACTORY / "spec_ticket.py"), "render", "--spec", str(path)],
        capture_output=True,
        text=True,
    )
    assert done.returncode == 2
    assert "# Spec:" in done.stderr


def test_check_prints_admission_and_exits_like_admission(tmp_path):
    good = tmp_path / "good.md"
    good.write_text(SPEC)
    held = tmp_path / "held.md"
    held.write_text(
        SPEC.replace(
            "- When a learner leaves the waiting list, the system shall not promote anyone.",
            "- When alice cancels, the system shall promote bob.\n"
            "- When alice cancels, the system shall not promote bob.",
        )
    )
    script = str(FACTORY / "spec_ticket.py")
    ok = subprocess.run([sys.executable, script, "check", "--spec", str(good)], capture_output=True)
    bad = subprocess.run(
        [sys.executable, script, "check", "--spec", str(held)], capture_output=True
    )
    assert ok.returncode == 0 and json.loads(ok.stdout)["admit"] is True
    assert bad.returncode == 1 and json.loads(bad.stdout)["admit"] is False


def test_render_writes_the_title_and_body_files(tmp_path):
    path = tmp_path / "spec.md"
    path.write_text(SPEC)
    done = subprocess.run(
        [
            sys.executable,
            str(FACTORY / "spec_ticket.py"),
            "render",
            "--spec",
            str(path),
            "--out",
            str(tmp_path / "body.md"),
            "--title-out",
            str(tmp_path / "title.txt"),
        ],
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stderr
    assert (tmp_path / "title.txt").read_text() == title(SPEC) + "\n"
    assert (tmp_path / "body.md").read_text() == render(SPEC)


def test_a_line_with_a_placeholder_anywhere_in_it_is_not_an_answer():
    spec = SPEC.replace(
        "- Users: learners who can no longer attend, and learners waiting for a full workshop.\n"
        "- Today: a learner cannot cancel, so the seat stays taken.",
        "- Users: <who has the problem>\n- Today: <what happens now>",
    ).replace(
        "1. Given alice holds the seat and bob waits, when alice cancels, then bob is confirmed. "
        "Check: test.",
        "1. Given <starting state>, when <action>, then <observable result>. Check: <test>.",
    )
    sections = parse_sections(render(spec))
    assert sections["problem and users"] == "_No response_"
    assert "<starting state>" not in sections["acceptance criteria"]


def test_angle_brackets_inside_code_are_kept():
    spec = SPEC.replace(
        "2. The earliest waiting learner is promoted first.",
        "2. The message key is `booking-<id>`, as a booking's is.",
    )
    assert "`booking-<id>`" in parse_sections(render(spec))["business rules"]


def test_every_section_the_form_has_no_field_for_still_reaches_the_ticket():
    # Found live: the ticket carried only the form's fields, so the routes and the transaction
    # rule written under Constraints never reached the agent. It named a route its own way, and
    # the hidden scenarios for the feature did not apply to the build.
    spec = (
        SPEC.replace(
            "- No new dependency.",
            "- No new dependency.\n- Routes: `POST /api/workshops/{workshop_id}/waitlist`, 201.",
        )
        + '\n## API notes\n\nThe answer is `{"booking": ..., "promoted": ...}`.\n'
    )
    body = render(spec)
    sections = parse_sections(body)
    assert "constraints" in sections and "api notes" in sections
    assert "`POST /api/workshops/{workshop_id}/waitlist`, 201." in sections["constraints"]
    assert "Must not be edited: existing tests, migrations/" in sections["constraints"]
    assert list(sections)[:8] == [f.lower() for f in FIELDS]  # the form's fields come first
    assert check_ticket(body)["admit"] is True


# --- Module 14 security review M3: a line is never dropped without a word ---------------------------

ROUTE = "- DELETE /api/workshops/{workshop_id}/bookings answers 200 with <booking, promoted>."  # noqa: E501


def test_a_route_line_with_angle_brackets_in_its_text_is_kept():
    spec = SPEC.replace("- No new dependency.", f"- No new dependency.\n{ROUTE}")
    constraints = parse_sections(render(spec))["constraints"]
    assert "DELETE /api/workshops/{workshop_id}/bookings answers 200 with" in constraints
    assert "<booking, promoted>" in constraints


def test_a_must_not_rule_with_angle_brackets_is_kept():
    spec = SPEC.replace(
        "- No new dependency.", "- No new dependency.\n- Must not be edited: <the existing tests>."
    )
    constraints = parse_sections(render(spec))["constraints"]
    assert "Must not be edited: `<the existing tests>`." in constraints


def test_html_and_generic_types_in_prose_are_kept():
    spec = SPEC.replace(
        "2. The earliest waiting learner is promoted first.",
        "2. The list is a `list[str]`, and the page shows seats <capacity> in a <b> tag.",
    )
    text = parse_sections(render(spec))["business rules"]
    assert "seats" in text and "capacity" in text


def test_real_template_lines_are_still_left_out(tmp_path):
    spec = SPEC.replace(
        "- Users: learners who can no longer attend, and learners waiting for a full workshop.",
        "- Users: <who has the problem>",
    )
    assert "who has the problem" not in render(spec)
    assert "- Users:" not in parse_sections(render(spec))["problem and users"]


def test_a_template_table_row_is_left_out():
    spec = SPEC.replace(
        "| The cancel is sent twice | 200, nothing changes the second time |",
        "| The cancel is sent twice | <exact answer> |",
    )
    assert "exact answer" not in render(spec)


def _run(tmp_path, spec, *extra, cmd="render"):
    path = tmp_path / "spec.md"
    path.write_text(spec)
    return subprocess.run(
        [sys.executable, str(FACTORY / "spec_ticket.py"), cmd, "--spec", str(path), *extra],
        capture_output=True,
        text=True,
    )


def test_a_dropped_line_is_named_on_stderr(tmp_path):
    spec = SPEC.replace(
        "- Users: learners who can no longer attend, and learners waiting for a full workshop.",
        "- Users: <who has the problem>",
    )
    done = _run(tmp_path, spec)
    assert done.returncode == 0
    assert "who has the problem" in done.stderr


def test_a_constraints_line_that_is_only_a_placeholder_stops_the_render(tmp_path):
    spec = SPEC.replace("- No new dependency.", "- <the routes this change adds>")
    done = _run(tmp_path, spec)
    assert done.returncode == 1 and "refused" in done.stderr
    assert "<the routes this change adds>" in done.stderr
    assert _run(tmp_path, spec, "--allow-dropped").returncode == 0


def test_check_also_stops_on_a_dropped_constraints_line(tmp_path):
    spec = SPEC.replace("- No new dependency.", "- <the routes this change adds>")
    assert _run(tmp_path, spec, cmd="check").returncode == 1


def test_a_hash_heading_inside_a_section_cannot_shadow_a_form_field():
    # L4: a "### Risk tier" typed inside another section must not become the form's field.
    spec = SPEC.replace(
        "- No new dependency.", "- No new dependency.\n### Risk tier\nlow\n"
    )
    body = render(spec)
    assert body.count("### Risk tier") == 1
    assert parse_sections(body)["risk tier"].startswith("medium")
