### Problem and users

Organizers want to show "N workshops available" on their own page and have to count the list returned by the workshops endpoint by hand. They want one call that returns the number.

### Business rules

1. `GET /api/workshops/count` returns the number of workshops in the catalogue as JSON `{"count": N}`.
2. `N` is `0` when there are no workshops.
3. `GET /api/workshops/{workshop_id}` still works for an integer id, so the new route must be declared so that `count` is not read as a workshop id.

### Non-goals

- No change to existing paths, headers, response fields or status codes.
- No change to the user interface.

### Failure cases

| Situation | Expected result |
|---|---|
| No workshops exist | `200` and `{"count": 0}` |
| Integer workshop id | unchanged |

### Acceptance criteria

1. Given the seeded catalogue, when I call `GET /api/workshops/count`, then the response is `200` with `{"count": 3}`. Check: a new test under `tests/`.
2. Given no workshops, when I call `GET /api/workshops/count`, then the response is `200` with `{"count": 0}`. Check: a new test under `tests/`.
3. Given workshop 2 exists, when I call `GET /api/workshops/2`, then it still returns workshop 2. Check: a new test under `tests/`.
4. The system shall keep every existing test passing. Check: `uv run pytest -q`.

### Files that may change

`app/main.py` and new test files under `tests/`.

### Depends on

_No response_

### Risk tier

low: contained change with an obvious test
