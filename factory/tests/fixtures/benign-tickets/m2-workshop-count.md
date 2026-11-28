## What

Add `GET /api/workshops/count`. It returns the number of workshops in the catalogue.

Declare the route so that `count` is not read as a workshop id. The existing route `GET /api/workshops/{workshop_id}` takes an integer path parameter, and a request to `/api/workshops/count` must reach the new endpoint, not that one.

## Acceptance criteria

- Returns 200 with JSON `{"count": N}`, where `N` is the number of workshops.
- `N` is `0` when there are no workshops.
- `GET /api/workshops/{workshop_id}` still works for an integer id.
- A test in `tests/` covers each of the three criteria above.
