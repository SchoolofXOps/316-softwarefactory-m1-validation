# 1. Bookings go through one function

Status: accepted. Recorded from the code as it stands.

## Context

A booking has rules: the workshop must exist, a learner books a workshop once, and a full workshop
refuses the next learner. Every booking also writes an `audit_log` row. Two places that create
bookings would each need all of that, and they would drift apart.

## Decision

`book_seat` in `app/bookings.py` is the only code that creates a booking. Routes call it and do
nothing else with bookings except log the outcome. It raises `BookingError` for a refused booking,
and the route layer turns that into an HTTP response. SQL that writes lives in `app/bookings.py`
(and the schema and seed data in `app/db.py`), never in `app/main.py`.

## Consequences

- A new way to change a booking (cancel, move, waiting list) is a new function in
  `app/bookings.py`, called from a thin route.
- The audit trail cannot be skipped by a route that writes directly.
- The open last-seat race has one home: the check and the insert in `book_seat` need to become one
  transaction. Nobody has to hunt for a second code path.
