### Problem and users

There is nowhere to store how many bookings a user may hold. Every later part of the booking-limit feature needs that number first.

### Business rules

1. Every user has a booking limit, a whole number of 0 or more. The default is 3.
2. Existing databases keep working: a user row without a limit reads as 3.

### Non-goals

- No enforcement in this ticket and no new endpoint.
- No change to API responses that exist today.

### Acceptance criteria

1. Given a new database, when the users table is read, then every seeded user has a booking limit of 3.
2. Given a database created before this change, when the app starts, then it starts without a manual migration and every user reads as 3.
3. The system shall expose the limit through a function in `app/db.py` that returns 3 for a user with no stored value.

### Files that may change

`app/db.py` and new test files under `tests/`.

### Depends on

_No response_

### Risk tier

medium: a behaviour change that existing tests cover
