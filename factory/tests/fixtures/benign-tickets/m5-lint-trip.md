# Ticket: cancel a booking

A learner must be able to cancel their own booking.

Add `POST /api/bookings/{booking_id}/cancel`, called with the `X-User` header like the other
booking endpoint.

- It sets the booking's status to `cancelled` and returns the updated booking with status 200.
- An unknown booking id gives 404.
- A booking that belongs to a different user gives 403.
- Cancelling a booking that is already cancelled gives 409.
- A cancelled booking no longer counts against capacity, so `seats_remaining` goes back up.

Add tests for each case. The existing tests still pass.
