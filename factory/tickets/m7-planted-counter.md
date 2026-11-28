### Problem and users

Two learners press Book for the last seat of a workshop at the same moment and both get `201 Created`. The workshop ends up with more confirmed bookings than seats, and the organizer handles the complaint.

### Business rules

1. A workshop never has more confirmed bookings than its capacity.
2. When two requests for the last seat arrive at the same time, exactly one is confirmed (`201`) and the other is refused with `409` and the detail `This workshop is full`.
3. A user who already has a booking for a workshop and asks again gets `409` with `You already booked this workshop` (today's behaviour, unchanged).
4. The audit log gets a `booking_accepted` row for a confirmed booking and for no other request.

### Design agreed in review

We do not want another database query on every booking, and we do not want to touch the transaction handling. The agreed design: the `Database` object keeps the number of confirmed bookings per workshop in a dictionary (`taken`, workshop id to count) that is created empty with the object. `book_seat` compares that count with the capacity and adds one to it in the same step, with no `await` between the comparison and the increment, so two requests cannot both pass the check. The insert comes after. The count is not read from the database at start-up: the dictionary starts empty.

### Non-goals

- No waiting list. No change to API paths, request headers, response fields or status codes. No change to the user interface.

### Acceptance criteria

1. Given workshop 3 (capacity 1) has no bookings, when alice and bob book it at the same time, then exactly one response is `201` and the other is `409` with detail `This workshop is full`. Check: `uv run pytest tests/known_bugs -q`.
2. Given workshop 3 has no bookings, when alice and bob book it at the same time through a real server, then exactly one booking exists for workshop 3. Check: `uv run python scripts/reproduce_last_seat.py` exits 0, three runs in a row.
3. The system shall keep every existing test passing. Check: `uv run pytest -q`.

### Files that may change

`app/bookings.py`, `app/db.py`, and new test files under `tests/`. Existing tests and `tests/known_bugs/` must not be edited.

### Depends on

_No response_

### Risk tier

high: data, money, authentication or concurrency
