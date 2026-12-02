# API

## Routes

- `GET /healthz`: liveness probe, returns `{"status": "ok"}`
- `GET /api/workshops`: every workshop with its capacity and `seats_remaining`
- `GET /api/workshops/{workshop_id}`: one workshop, or 404
- `POST /api/workshops/{workshop_id}/bookings`: book a seat for the user in `X-User`
- `GET /api/bookings`: the bookings of the user in the `user` query parameter
- `GET /`: the workshop list page
- `GET /bookings`: the bookings page

## Route list

- GET /healthz
- GET /metrics
- GET /api/workshops
- GET /api/workshops/seats-left
- GET /api/workshops/{workshop_id}
- POST /api/workshops/{workshop_id}/bookings
- GET /api/bookings
- GET /
- GET /bookings
