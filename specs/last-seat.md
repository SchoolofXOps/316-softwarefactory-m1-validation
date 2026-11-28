# Spec: last-seat-booking

## Problem and users

- Users: learners who book a workshop seat, and organizers who run the workshop in the room.
- Today: `book_seat` in `app/bookings.py` counts confirmed bookings, then inserts the new booking in a separate statement with no transaction or lock. Two requests can both count one free seat and both insert, so the workshop is overbooked. `tests/known_bugs/test_last_seat.py` shows this with two learners racing for the capacity-1 workshop.
- Why it matters: a learner who got a confirmation and then finds no seat is the worst case. The organizer has to sort it out in the room, in front of the group.

## Business rules

1. A workshop never has more confirmed bookings than its `capacity`, at any moment.
2. The free-seat check and the booking insert happen as one atomic step; no other booking can run between them.
3. A learner has at most one booking per workshop.
4. A repeat request from a learner who already holds a booking returns 409 with `You already booked this workshop` and creates no row and changes no row.
5. Two requests from the same learner for the same workshop that arrive at the same moment (for example a double click) produce exactly one booking; the other gets 409 `You already booked this workshop`.
6. A request refused for a full workshop, a duplicate, or a missing workshop writes no booking row and no audit row.
7. The `booking_accepted` audit row is written only in the same transaction as a confirmed booking row, never for a refused or failed request.
8. A confirmed booking is never removed or changed by a booking request.
9. When the database is busy, the request waits for the lock as the existing database layer does; no new status code is introduced.
10. Any index or constraint added to storage must apply to an existing database file without a manual migration.

## Non-goals

- No waiting list.
- No cancellation flow.
- No change to API paths, response fields, status codes, or the user interface.
- No change to the capacity of a workshop; capacity changes are out of scope.
- No schema redesign.

## Failure cases

| Situation | Expected result |
|---|---|
| Two learners request the last free seat at the same moment | One request gets 201 with a confirmed booking; the other gets 409 `This workshop is full`. Confirmed count equals `capacity`. |
| Same learner sends two Book requests at the same moment (double click) | One request gets 201; the other gets 409 `You already booked this workshop`. Exactly one booking row exists for that learner and workshop. |
| Learner repeats a request after already holding a seat | 409 `You already booked this workshop`. No row is created or changed. |
| Workshop is full and a new learner asks for a seat | 409 `This workshop is full`. No booking row and no `booking_accepted` audit row are written. |
| Workshop id does not exist | 404 `Workshop not found`. No booking row and no audit row are written. |
| Database is busy because another writer holds the lock | The request waits for the lock as the existing database layer does (10 second connection timeout in `app/db.py`). No new status code. No partial row or audit row is written. |
| Booking insert fails after the seat check | The whole booking rolls back: no booking row and no `booking_accepted` audit row remain. |

## Constraints

- Files that may change: `app/bookings.py`, `app/db.py`, and new test files under `tests/` (for example `tests/test_booking_race.py`).
- Must not be edited: `tests/known_bugs/test_last_seat.py` (exactly as written), every existing test file under `tests/`, `scripts/reproduce_last_seat.py`, and `app/main.py`.
- The fix must hold under `scripts/reproduce_last_seat.py` in three runs in a row, with no overbooking reported.
- Storage: no schema redesign. An index or constraint is allowed only if an existing database file keeps working with no manual migration.
- No new dependencies.

## Acceptance criteria

Each criterion names how it is checked.

**Given-When-Then examples**

1. Given workshop 3 with capacity 1 and no bookings, when Alice and Bob POST to `/api/workshops/3/bookings` at the same time, then exactly one response is 201, the other is 409, and the confirmed count is 1. Check: `uv run pytest tests/known_bugs/test_last_seat.py`.
2. Given workshop 2 with capacity 2 and Alice already holding a seat, when Alice POSTs again, then the response is 409 `You already booked this workshop` and her booking row is unchanged. Check: `uv run pytest tests/test_booking_race.py -k repeat`.
3. Given workshop 2 with capacity 2, when Alice sends two Book requests at the same moment, then exactly one booking row exists for Alice on workshop 2 and the other response is 409 `You already booked this workshop`. Check: `uv run pytest tests/test_booking_race.py -k double_click`.
4. Given workshop 2 with capacity 2 and no bookings, when Alice, Bob and Carol book at the same time, then exactly two responses are 201, one is 409 `This workshop is full`, and the confirmed count is 2. Check: `uv run pytest tests/test_booking_race.py -k two_seats`.
5. Given workshop 3 is full, when Bob POSTs, then the response is 409 `This workshop is full` and the `audit_log` has no `booking_accepted` row for Bob. Check: `uv run pytest tests/test_booking_race.py -k full_no_audit`.
6. Given a fresh database, when the booking code runs for a confirmed booking, then the `booking_accepted` audit row and the booking row are both present, and neither exists if the booking insert is forced to fail. Check: `uv run pytest tests/test_booking_race.py -k audit_atomic`.
7. Given a database file created before this change, when the app opens it, then bookings work with no migration step. Check: `uv run pytest tests/test_booking_race.py -k existing_db`.

**EARS statements**

- When two booking requests for the last free seat of a workshop arrive at the same moment, the system shall confirm exactly one booking and refuse the other with 409 `This workshop is full`. Check: `for i in 1 2 3; do uv run python scripts/reproduce_last_seat.py || exit 1; done` (each run exits 0).
- When a learner's repeat booking request arrives while the first is still in progress, the system shall create one booking row and answer the other request with 409 `You already booked this workshop`. Check: `uv run pytest tests/test_booking_race.py -k double_click`.
- If the database lock is held by another writer, then the system shall make the booking request wait for the lock and shall not write a partial booking or audit row. Check: `uv run pytest tests/test_booking_race.py -k busy_db`.
- Ongoing: the full test suite stays green. Check: `uv run pytest`.
