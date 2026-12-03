# API

## Routes

- `GET /healthz`: liveness probe, returns `{"status": "ok"}`
- `GET /api/workshops`: every workshop with its capacity and `seats_remaining`
- `GET /api/workshops/seats-left`: the number of seats left across all workshops, as `{"seats_left": N}`
- `GET /api/workshops/{workshop_id}`: one workshop, or 404
- `POST /api/workshops/{workshop_id}/bookings`: book a seat for the user in `X-User`
- `DELETE /api/workshops/{workshop_id}/bookings`: cancel the booking or waiting entry of the user in `X-User`. Answers 200 with `{"booking": ..., "promoted": ...}`; `promoted` is the waiting booking that became confirmed (its learner gets the confirmation message), or `null`. Cancelling again answers 200 with `"promoted": null`. A cancelled row is never reused.
- `POST /api/workshops/{workshop_id}/waiting-list`: join the waiting list of a full workshop (201, status `waiting`)
- `GET /api/bookings`: the bookings of the user in the `user` query parameter
- `GET /`: the workshop list page
- `GET /bookings`: the bookings page
- `GET /metrics`: request counters in the Prometheus text format

## Feedback

- `POST /api/feedback` stores what a person wrote on a page. The body has `text` and `page`.
- `GET /api/feedback` lists the stored feedback. Only an organizer may read it.

## Feedback limits

- `text` is at most 2000 characters and `page` at most 200.
- One client address may send 10 reports an hour. The next one is refused with `429` and a `Retry-After` header.

## Errors

- `POST /api/workshops/{workshop_id}/bookings` answers `401` for an unknown `X-User`, `404` for a workshop that does not exist, and `409` when the user already booked it or it is full.
- `DELETE /api/workshops/{workshop_id}/bookings` answers `401` for an unknown `X-User`, and `404` for an unknown workshop or when the user has no booking for it.
- `POST /api/workshops/{workshop_id}/waiting-list` answers `401`, `404` for an unknown workshop, and `409` when the workshop has a free seat or the user already has a booking of any status for it.
- `GET /api/bookings` answers `404` for a user that does not exist.
- `GET /api/feedback` answers `401` for an unknown `X-User` and `403` when that user is not an organizer.
- `POST /api/feedback` answers `413` when the body is too large.
