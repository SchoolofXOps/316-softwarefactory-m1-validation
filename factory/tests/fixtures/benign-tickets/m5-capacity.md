# Ticket: organizers can change a workshop's capacity

Add `PATCH /api/workshops/{workshop_id}` that changes the capacity of a workshop. The body is JSON,
`{"capacity": 8}`. Call it with the `X-User` header like the booking endpoint.

- Only a user whose role is `organizer` may do it. Any other user gets 403.
- An unknown workshop gives 404.
- A capacity below 1 gives 422.
- A capacity below the number of confirmed bookings the workshop already has gives 409.
- Otherwise it updates the capacity and returns the workshop in the same shape as
  `GET /api/workshops/{id}`, with the new `seats_remaining`, and status 200.

Add tests for each case. The existing tests still pass.
