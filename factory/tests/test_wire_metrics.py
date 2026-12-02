"""factory/wire_metrics.py wires the request counter into the learner's own app/main.py.

The learner's main.py is not ours to replace: a Module 7 agent run may have added code to it.
The script edits it by anchors that every learner repository has, changes nothing else, can be
run twice, and stops with a clear message when an anchor is missing.
"""

import ast
import subprocess
import sys
from pathlib import Path

import pytest
from main_fixtures import M9, SEED, WIRED_M9

SCRIPT = Path(__file__).resolve().parents[1] / "wire_metrics.py"

NOTIFICATION_PARTS = (
    "from app.notifications import send_booking_confirmation\n",
    "        workshop = await db.fetch_one(\n"
    '            "SELECT title, starts_on FROM workshops WHERE id = ?", workshop_id\n'
    "        )\n",
    "        await send_booking_confirmation(booking, workshop)\n",
)
WIRED_SEED = WIRED_M9
for _part in NOTIFICATION_PARTS:
    assert _part in WIRED_SEED
    WIRED_SEED = WIRED_SEED.replace(_part, "")


def run(tmp_path, text, *args):
    (tmp_path / "app").mkdir(exist_ok=True)
    main = tmp_path / "app" / "main.py"
    main.write_text(text)
    done = subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    return done, main.read_text()


def test_the_seed_main_gets_the_counter_and_the_metrics_route(tmp_path):
    done, after = run(tmp_path, SEED)
    assert done.returncode == 0, done.stderr
    assert after == WIRED_SEED
    ast.parse(after)


def test_the_stand_in_main_with_a_notification_call_ends_up_byte_for_byte_as_the_overlay_had_it(
    tmp_path,
):
    done, after = run(tmp_path, M9)
    assert done.returncode == 0, done.stderr
    assert after == WIRED_M9
    assert "send_booking_confirmation" in after


def test_a_main_that_is_already_wired_is_left_exactly_as_it_is(tmp_path):
    done, after = run(tmp_path, WIRED_M9)
    assert done.returncode == 0, done.stderr
    assert after == WIRED_M9
    assert "already wired" in done.stdout


def test_running_it_twice_changes_nothing_the_second_time(tmp_path):
    first, once = run(tmp_path, M9)
    second, twice = run(tmp_path, once)
    assert first.returncode == second.returncode == 0
    assert once == twice


def test_an_agents_own_additions_elsewhere_in_the_file_survive(tmp_path):
    extra = "\n\ndef my_own_helper():\n    return 'kept'\n"
    done, after = run(tmp_path, M9 + extra)
    assert done.returncode == 0, done.stderr
    assert after == WIRED_M9 + extra


def test_the_counting_middleware_is_gone_and_the_timer_import_with_it(tmp_path):
    _, after = run(tmp_path, SEED)
    assert "@app.middleware" not in after and "Timer" not in after


@pytest.mark.parametrize(
    "anchor",
    [
        '    @app.middleware("http")\n',
        "from app.bookings import BookingError, book_seat\n",
        '    @app.get("/healthz")\n',
        "from fastapi.responses import HTMLResponse, JSONResponse\n",
    ],
)
def test_a_missing_anchor_stops_with_a_message_and_leaves_the_file_alone(tmp_path, anchor):
    broken = SEED.replace(anchor, "")
    assert broken != SEED
    done, after = run(tmp_path, broken)
    assert done.returncode == 2
    assert "wire_metrics: cannot wire app/main.py" in done.stderr
    assert "app/main.py was not changed" in done.stderr
    assert after == broken


def test_a_missing_file_stops_with_a_message(tmp_path):
    done = subprocess.run(
        [sys.executable, str(SCRIPT)], cwd=tmp_path, capture_output=True, text=True
    )
    assert done.returncode == 2
    assert "app/main.py" in done.stderr
