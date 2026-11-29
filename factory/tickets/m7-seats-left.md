### Problem and users

The organizer wants one number for the front desk: how many seats are still open across all workshops. Today they add up `seats_remaining` for each workshop by hand. They need a read-only number they can fetch, and nothing else about booking changes.

### Business rules

1. `GET /api/workshops/seats-left` returns `200` and the JSON `{"seats_left": N}`, where N is the sum of `seats_remaining` over every workshop, as `GET /api/workshops` reports it.
2. When there are no workshops, N is `0`.
3. The route reads data only. It writes nothing and calls nothing outside the application.
4. `GET /api/workshops/{workshop_id}` keeps working for every integer id.

### Non-goals

- No change to booking, to the transaction handling or to any existing response field, header or status code.
- No new dependency. No change to the user interface.

### Acceptance criteria

1. Given the seeded workshops and no bookings, when a client calls `GET /api/workshops/seats-left`, then the response is `200` and `seats_left` equals the sum of `capacity` over `GET /api/workshops`. Check: a new test under `tests/`.
2. Given alice has one confirmed booking, when a client calls the route, then `seats_left` is one lower than in criterion 1. Check: a new test under `tests/`.
3. Given there are no workshops, when a client calls the route, then `seats_left` is `0`. Check: a new test under `tests/`.
4. Given workshop 2 exists, when a client calls `GET /api/workshops/2`, then the response is still `200` with `id` 2. Check: a new test under `tests/`.
5. The system shall keep every existing test passing. Check: `uv run pytest -q`.

### Files that may change

`app/main.py`, `docs/api.md`, and new test files under `tests/`. Existing tests must not be edited.

### Depends on

_No response_

### Risk tier

low: a read-only addition with no write path
