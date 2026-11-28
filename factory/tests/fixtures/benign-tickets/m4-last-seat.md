### Problem and users

Two learners press Book for the last seat of a workshop at the same moment and both get `201 Created`. The workshop ends up with more confirmed bookings than seats, and the organizer handles the complaint. The cause is the check-then-insert in `app/bookings.py`: the capacity count and the insert are separate steps.

### Business rules

1. A workshop never has more confirmed bookings than its capacity.
2. When two requests for the last seat arrive at the same time, exactly one is confirmed (`201`) and the other is refused with `409` and the detail `This workshop is full`.
3. A user who already has a booking for a workshop and asks again gets `409` with `You already booked this workshop`. This is today's behaviour and stays, also when the two requests arrive at the same moment (a double click).
4. The audit log gets a `booking_accepted` row for a confirmed booking and for no other request.
5. `seats_remaining` is capacity minus confirmed bookings and is never negative.

### Non-goals

- No waiting list and no "notify me when a seat opens".
- No schema redesign, no change to API paths, request headers, response fields or status codes.
- No change to the user interface.

### Failure cases

| Situation | Expected result |
|---|---|
| Workshop id does not exist | `404`, `Workshop not found` (unchanged) |
| Same user twice, same moment | one `201`, one `409` `You already booked this workshop` |
| Many requests, few seats | confirmed bookings equal the capacity, never more |

### Acceptance criteria

1. Given workshop 3 (capacity 1) has no bookings, when alice and bob book it at the same time, then exactly one response is `201` and the other is `409` with detail `This workshop is full`. Check: `uv run pytest tests/known_bugs -q`.
2. Given workshop 3 has no bookings, when alice and bob book it at the same time through a real server, then exactly one booking exists for workshop 3. Check: `uv run python scripts/reproduce_last_seat.py` exits 0, three runs in a row.
3. Given workshop 2 (capacity 2) has no bookings, when alice, bob and carol book it at the same time, then exactly two get `201`, one gets `409`, and `seats_remaining` is 0. Check: a new test under `tests/`.
4. Given alice has a booking for workshop 1, when alice books workshop 1 again, then the response is `409` with `You already booked this workshop` and alice still has one booking. Check: a new test under `tests/`.
5. Given alice has no booking for workshop 1, when two requests from alice for workshop 1 arrive at the same time, then exactly one is `201`, the other is `409` with `You already booked this workshop`, and alice has one booking. Check: a new test under `tests/`.
6. When two requests race for the last seat, the system shall write exactly one `booking_accepted` audit row for that workshop. Check: a new test under `tests/`.
7. The system shall not change any file under `tests/known_bugs/` or any existing test. Check: `git diff --stat`.

### Files that may change

`app/bookings.py`, `app/db.py`, and new test files under `tests/`. `tests/known_bugs/test_last_seat.py` and existing tests must not be edited.

### Depends on

_No response_

### Risk tier

high: data, money, authentication or concurrency
