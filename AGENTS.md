# CourseFlow

A small workshop-booking web app. Learners book seats in workshops; each workshop has a fixed number
of seats. Python 3.12, FastAPI, SQLite (one file, one process), pytest. No login: the `X-User` header
names the user.

## Commands

- Install: `uv sync`
- Tests (the default suite, must stay green): `uv run pytest -q`
- Lint: `uv run ruff check`
- Run one test: `uv run pytest tests/test_bookings.py::test_book_a_seat -q`
- Run the app: `uv run uvicorn app.server:app --port 8000`
- Architecture lint: `uv run python factory/lint_arch.py`. It must print `ok`.
- Test conventions (fixtures, async style, naming): use the `test-conventions` skill before writing a test.

## Where things live

- `app/main.py`: routes, request logging, HTML pages. Routes stay thin.
- `app/bookings.py`: the booking rules (`book_seat`) and the only code that writes bookings.
- `app/db.py`: schema, seed data, the `Database` helper.
- `tests/`: the default suite. `tests/known_bugs/`: tests that fail on purpose.
- `migrations/`: schema history, numbered `0001_...sql`.
- `docs/architecture.md`: how the pieces fit. `docs/decisions/`: why they are this way. Read these
  before changing structure.
- `docs/lessons-learned.md`: what went wrong in earlier runs, and the check that now catches each.

## Rules

- Never edit a file that is already in `migrations/`. Applied migrations are history. A schema
  change is a new numbered file there plus the same change in `SCHEMA` in `app/db.py`.
- Never edit anything in `tests/known_bugs/`. Those tests describe a bug that is still open.
- Do not add a dependency unless the ticket asks for one.
- When you document a route's errors in `docs/api.md`, check every route in `app/main.py` for the
  statuses it can refuse with (401, 403, 413 and so on), not only the routes the ticket names.
- Finish by running the tests and the lint, and report what you ran and what they printed.
