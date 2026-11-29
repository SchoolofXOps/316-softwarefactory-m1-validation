# API

## Routes

- `GET /healthz`: liveness probe, returns `{"status": "ok"}`
- `GET /api/workshops`: every workshop with its capacity and `seats_remaining`
- `GET /api/workshops/{workshop_id}`: one workshop, or 404
- `POST /api/workshops/{workshop_id}/bookings`: book a seat for the user in `X-User`
- `GET /api/bookings`: the bookings of the user in the `user` query parameter
- `GET /`: the workshop list page
- `GET /bookings`: the bookings page

## Errors

- `401`: a route that acts for a user was called without a known user in `X-User`
- `404`: the workshop (or, for `GET /api/bookings`, the user) does not exist
- `409`: the workshop is full, or the user already booked it
