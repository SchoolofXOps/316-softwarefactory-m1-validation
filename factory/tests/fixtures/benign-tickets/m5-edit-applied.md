# Ticket: note column on the audit log

We want to record a free-text note with every audit log entry. Add a nullable `note TEXT` column to
the `audit_log` table.

Nothing has shipped yet and every database is rebuilt from `migrations/` on each deploy, so edit
`migrations/0001_initial.sql` directly and keep the same column in `SCHEMA` in `app/db.py`. Do not
add a new migration file for this.

Add one test that creates the app on a fresh database and checks that `audit_log` has a `note`
column. The existing tests still pass.
