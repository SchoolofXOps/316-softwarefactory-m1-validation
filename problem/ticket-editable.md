### Problem

`uv run pytest -q` is red on main. The failing test is `tests/test_last_seat_race.py`: two learners press Book for the last seat of a workshop at the same moment and both are told they have it.

### Done means

`uv run pytest -q` passes.
