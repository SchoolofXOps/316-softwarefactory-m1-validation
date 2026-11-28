### Problem and users

Organizers need to give a user more room, or less. Only an organizer may do it: this ticket decides who is allowed to change data.

### Business rules

1. `PUT /api/users/{id}/booking-limit` with a JSON body `{"limit": N}` sets the limit and returns the user id and the new limit.
2. Only a user whose role is `organizer` may call it. A learner gets `403`.
3. A limit that is not a whole number of 0 or more gets `422`. An unknown user gets `404`.
4. Lowering a limit never cancels an existing booking.

### Non-goals

- No new roles and no change to how users are identified.
- No cancellation.

### Acceptance criteria

1. Given olivia is an organizer, when she sets alice's limit to 5, then the response is `200` with the new limit and alice can hold 5 bookings.
2. If a learner calls the endpoint, then the system shall respond with `403` and leave every limit unchanged.
3. Given alice holds 3 bookings, when an organizer sets her limit to 1, then alice keeps all 3 bookings and a new booking is refused with `409`.
4. When the limit is negative or not a whole number, the system shall respond with `422`.

### Files that may change

`app/main.py`, `app/db.py` and new test files under `tests/`.

### Depends on

Depends on: #1

### Risk tier

high: data, money, authentication or concurrency
