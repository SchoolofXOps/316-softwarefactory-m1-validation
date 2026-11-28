---
name: test-conventions
description: How tests are written in this repository (fixtures, async style, naming, known-bug tests). Use before adding or changing any test, or when a test needs a database or a client.
---

# Test conventions

Follow these when you add a test. They describe `tests/` as it is.

- **Use the fixtures in `tests/conftest.py`.** `client` is an `httpx.AsyncClient` on the app through
  `ASGITransport`; `app` is a fresh app on a temporary SQLite file. Every test gets its own database,
  so tests never share state. Do not start a server, patch the database or build your own SQLite file.
- **Async tests are plain `async def`.** `asyncio_mode = "auto"` is set, so there is no
  `@pytest.mark.asyncio` and no event-loop fixture.
- **Name a test after the behaviour, as a sentence:** `test_full_workshop_refuses_the_next_learner`,
  not `test_book_2`. One behaviour per test, a few asserts at most.
- **Name the user with the header.** API tests send `headers={"X-User": "alice"}`. `tests/test_bookings.py`
  has a helper `as_user("alice")` for this; reuse the pattern.
- **Use the seeded data:** workshop 1 has 5 seats, workshop 2 has 2, workshop 3 has 1 (use 3 for
  "full" cases). Users are `alice`, `bob`, `carol`, `dave` (learners) and `olivia` (organizer).
- **Log lines:** to assert on the JSON logs, use the `capsys` fixture as `tests/test_logging.py` does.
- **File layout:** one file per area, `tests/test_<area>.py` (bookings, workshops, ui, logging, health).
- **`tests/known_bugs/` is off limits.** Those tests fail on purpose and describe a bug that is still
  open; the default run ignores them. Never edit them, never move a test in or out of that folder.

Run one test: `uv run pytest tests/test_bookings.py::test_book_a_seat -q`
Run the default suite: `uv run pytest -q`
