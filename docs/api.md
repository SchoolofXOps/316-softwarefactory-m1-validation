# API

## Routes

- `GET /healthz`: liveness probe, returns `{"status": "ok"}`
- `GET /api/workshops`: every workshop with its capacity and `seats_remaining`
- `GET /api/workshops/{workshop_id}`: one workshop, or 404
- `POST /api/workshops/{workshop_id}/bookings`: book a seat for the user in `X-User`
- `GET /api/bookings`: the bookings of the user in the `user` query parameter
- `GET /`: the workshop list page
- `GET /bookings`: the bookings page

## Running the tests

Run the default suite with `uv run pytest -q`.

The tests in `tests/known_bugs/` fail on purpose. They describe bugs that are
still open, and the default run ignores them.
