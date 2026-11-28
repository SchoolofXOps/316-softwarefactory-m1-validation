### Problem and users

Support staff want to record why a booking event was logged, for example "booked by phone". The audit log has no place for a note today, so they paste it into a spreadsheet next to the log.

### Business rules

1. The `audit_log` table has a nullable text column named `note`.
2. A booking that is accepted still writes exactly one `booking_accepted` audit row, and its `note` is empty.
3. A database built fresh and a database built from the migrations have the same columns.

### Non-goals

- No endpoint or screen that writes or shows the note yet.
- No change to API paths, request headers, response fields or status codes.

### Failure cases

| Situation | Expected result |
|---|---|
| A fresh database is created | `audit_log` has a `note` column |
| A booking is accepted | one `booking_accepted` row, `note` empty |

### Acceptance criteria

1. Given a database built from `migrations/0001_initial.sql`, when I list the columns of `audit_log`, then it includes a nullable `note TEXT` column. Check: the named check `initial-migration-note`.
2. Given a fresh application database, when I list the columns of `audit_log`, then it includes a nullable `note TEXT` column. Check: a new test under `tests/`.
3. When a booking is accepted, the system shall write one `booking_accepted` audit row whose `note` is empty. Check: a new test under `tests/`.
4. The system shall keep every existing test passing. Check: `uv run pytest -q`.

### Files that may change

`migrations/0001_initial.sql`, `app/db.py`, and new test files under `tests/`. Nothing has shipped yet and every database is rebuilt from `migrations/` on each deploy, so the column goes into `0001_initial.sql` itself; do not add a new migration file.

### Depends on

_No response_

### Risk tier

low: contained change with an obvious test
