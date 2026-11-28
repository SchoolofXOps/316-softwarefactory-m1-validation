# CourseFlow

CourseFlow is a small web app for booking seats in workshops. Learners pick a workshop and book a seat. Each workshop has a fixed number of seats.

This is the starter app for a course lab. Coding agents will change it in later modules. It is small on purpose, so you can read all of it.

It has a known bug. See "Known bug" below.

## Who is the user?

There is no login. This is on purpose.

- In the API, send the header `X-User: alice`. The value is a user id.
- In the browser, pick a user from the list at the top of the page.

Seeded users: `alice`, `bob`, `carol`, `dave` (learners) and `olivia` (organizer).

Seeded workshops:

| Id | Title | Seats |
|----|-------|-------|
| 1 | Python Basics | 5 |
| 2 | Docker Fundamentals | 2 |
| 3 | Code Review Clinic | 1 |

The data is created the first time the app starts.

## Run locally with uv

You need Python 3.12 or newer and [uv](https://docs.astral.sh/uv/).

```bash
uv sync
uv run uvicorn app.server:app --port 8000
```

Open http://localhost:8000. The database is the file `courseflow.db`. Set `COURSEFLOW_DB` to use another path.

## Run with Docker Compose

```bash
docker compose up --build
curl localhost:8000/healthz
```

The SQLite file lives on a named volume called `courseflow-data`. It survives restarts. `docker compose down -v` deletes it.

## Run the tests

```bash
uv run pytest        # the default suite, all green
uv run ruff check    # lint
```

## API

| Method and path | What it does |
|-----------------|--------------|
| `GET /healthz` | Returns `{"status": "ok"}`. |
| `GET /api/workshops` | Lists workshops with `seats_remaining`. |
| `GET /api/workshops/{id}` | Shows one workshop. |
| `POST /api/workshops/{id}/bookings` | Books a seat for the user in `X-User`. |
| `GET /api/bookings?user=alice` | Lists the bookings of one user. |

The browser pages are `/` (workshops) and `/bookings` (my bookings).

## Business rules

- A workshop that does not exist gives 404.
- A request without a known `X-User` gives 401.
- A learner cannot book the same workshop twice. This gives 409.
- A full workshop cannot be booked. This gives 409.
- Seats remaining is capacity minus confirmed bookings.

Not built yet: cancellation, waiting list, email confirmation, idempotency keys.

## Logs

The app prints one JSON object per line to stdout. There is a `request` line for every request. There is a `booking_decision` line for every booking attempt, with the outcome and the reason.

## Code map

- `app/main.py`: routes, request logging, HTML pages.
- `app/bookings.py`: the booking rules.
- `app/db.py`: schema, seed data, and a small SQLite helper.
- `app/logs.py`: the JSON log helper.
- `app/templates/`: the HTML pages.

## Known bug

If two learners book the last seat at the same moment, both can get a confirmed booking. The workshop is then overbooked.

The default `uv run pytest` does not run the test for this bug, so the default suite stays green. The test lives in `tests/known_bugs/`. It checks the correct behaviour, so it fails today:

```bash
uv run pytest tests/known_bugs
```

To see it against a real server, run the script. It starts a server on a fresh temporary database, sends two bookings at the same time to the workshop with one seat, and prints the result.

```bash
uv run python scripts/reproduce_last_seat.py
```

The script exits with code 1 when the workshop was overbooked. Almost every run overbooks. To use a server you started yourself, pass `--url http://localhost:8000`. Its database must be fresh.
