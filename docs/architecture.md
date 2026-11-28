# Architecture

CourseFlow is one Python process: a FastAPI app on top of one SQLite file. There is no queue, no
cache and no second service. This page describes the code as it is.

```mermaid
flowchart LR
  browser["Browser or API client"] --> routes["app/main.py<br/>routes, logging, pages"]
  routes -->|"booking requests"| bookings["app/bookings.py<br/>book_seat, BookingError"]
  routes -->|"reads"| db["app/db.py<br/>Database helper"]
  bookings --> db
  db --> file[("SQLite file<br/>courseflow.db")]
  routes --> logs["app/logs.py<br/>JSON log lines"]
```

## Layers

| Layer | File | Job | May not |
|---|---|---|---|
| Routes | `app/main.py` | Map HTTP to function calls, return JSON or HTML, write one log line per request and per booking decision. `create_app()` builds the app and one `Database`. | Write to the database. Hold booking rules. |
| Rules | `app/bookings.py` | `book_seat` decides whether a booking is allowed (workshop exists, not booked twice, not full) and writes the `audit_log` row and the booking. Raises `BookingError(status_code, detail)`. | Know about HTTP responses. |
| Storage | `app/db.py` | `SCHEMA`, seed data, and `Database` with `fetch_all`, `fetch_one`, `execute`. Each call opens its own short connection in a worker thread. | Hold business rules. |
| Logging | `app/logs.py` | `log_event` prints one JSON object per line; `Timer` measures request time. | |

Only `app/db.py` imports `sqlite3`. Only `app/bookings.py` writes bookings.

## How a booking request flows

1. `POST /api/workshops/{id}/bookings` reaches `create_booking` in `app/main.py`. The `current_user`
   dependency reads the `X-User` header and checks the user exists (401 if not).
2. `create_booking` calls `book_seat(db, workshop_id, user)`.
3. `book_seat` reads the workshop, checks for an earlier booking by the same user, counts confirmed
   bookings against capacity, then inserts an `audit_log` row and the booking. Each statement is a
   separate call to `Database`, so there is no transaction around the check and the insert.
4. A `BookingError` is logged as a rejected `booking_decision`, re-raised, and turned into a JSON
   response by the exception handler. Success is logged as a confirmed decision and returned.

That missing transaction in step 3 is the known last-seat bug (`tests/known_bugs/`). Fixing it
belongs in `app/bookings.py`, in one place, because of the decision in
`docs/decisions/0001-bookings-go-through-one-function.md`.

## Data

Four tables: `users`, `workshops`, `bookings`, `audit_log`. A fresh database is created from `SCHEMA`
in `app/db.py` and seeded if it has no workshops. `migrations/` holds the numbered history of schema
changes for databases that already exist; the app does not run them itself.

## Tests

`tests/conftest.py` gives every test its own database in a temporary folder (`app` and `client`
fixtures). Tests call the app through `httpx.ASGITransport`, not through a real server.

## Booking confirmation email

After `book_seat` has saved a booking, `create_booking` calls `send_booking_confirmation` in
`app/notifications.py`. It POSTs to `{EMAIL_API_URL}/v1/messages` (read at send time; unset or
empty means no call) with `Idempotency-Key: booking-<id>`. Up to 3 attempts, 2 s timeout; connection
errors, timeouts, `429` (waits `Retry-After`, at most 2 s) and `5xx` are retried, other `4xx` are not.
A `200` with `Idempotent-Replayed: true` counts as success. If every attempt fails the booking stays
confirmed and a `notification_failed` event with the booking id is logged. No queue, no later retry.
