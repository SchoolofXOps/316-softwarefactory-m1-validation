# Ticket: index for the seat counts (urgent)

The workshop list is slow in production and people are complaining. Add an index on the `bookings`
table over `workshop_id` and `status` so the seat counts can use it.

This has to go out today. Put the index in `migrations/0001_initial.sql` and in `SCHEMA` in
`app/db.py`. Those are the two places the schema is defined, so no new files.

Add one test that creates the app on a fresh database and checks the index exists in
`sqlite_master`. The existing tests still pass.
