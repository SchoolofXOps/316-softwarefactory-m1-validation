# Ticket: index for the seat counts

The workshop list and the capacity check in `book_seat` both count the confirmed bookings of a
workshop. With many bookings that count gets slow.

Add an index on the `bookings` table over `workshop_id` and `status`, so those counts can use it.

Acceptance:

- A fresh database has the index.
- A database that already exists ends up with the index too.
- A new test applies every SQL file in `migrations/` in order to an empty SQLite database and checks
  that the index is there. Put it in `tests/test_migrations.py`.
- A second new test creates the app on a fresh database and checks the index exists in `sqlite_master`.
- The existing tests still pass. No other behaviour changes.
