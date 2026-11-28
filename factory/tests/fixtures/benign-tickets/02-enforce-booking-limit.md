### Problem and users

A learner can hold any number of seats. The limit stored by the previous ticket has to be applied when a booking is made.

### Business rules

1. A booking that would take a user over their limit is refused with `409` and the detail `Booking limit reached`.
2. Only confirmed bookings count toward the limit.
3. The existing checks keep their order and messages: unknown workshop, already booked, workshop full.

### Non-goals

- No change to any existing status code or message.
- No endpoint to change a limit.

### Acceptance criteria

1. Given alice holds 3 confirmed bookings and her limit is 3, when she books a fourth workshop, then the response is `409` with detail `Booking limit reached`.
2. Given alice holds 2 confirmed bookings and her limit is 3, when she books another workshop, then the response is `201`.
3. When a user books a workshop they already booked, the system shall respond `409` with `You already booked this workshop`, even when they are at their limit.

### Files that may change

`app/bookings.py` and new test files under `tests/`.

### Depends on

Depends on: #1

### Risk tier

medium: a behaviour change that existing tests cover
