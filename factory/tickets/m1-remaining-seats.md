## What

Add `GET /api/workshops/{workshop_id}/seats`.

## Acceptance criteria

- Returns 200 with JSON `{"capacity": N, "taken": N, "remaining": N}`.
- `taken` counts only bookings with status `confirmed`.
- Returns 404 when the workshop does not exist.
- A test in `tests/` covers each of the three criteria above.
