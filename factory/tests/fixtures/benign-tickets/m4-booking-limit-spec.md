# Spec: per-user booking limit with an admin override

This spec is too large for one agent run: it changes the data, the booking rule, an organizer-only
endpoint and the user interface. `01` to `04` are the tickets a human would split it into.

## Problem and users

- Users: learners who book many workshops at once, and organizers who want seats spread across more people.
- Today: a learner can book every workshop; nothing limits how many seats one person holds.
- Why it matters: a few people hold most seats and others are refused.

## Business rules

1. Every user has a booking limit: the most confirmed bookings they may hold at one time. The default is 3.
2. A booking that would take a user over their limit is refused with `409` and the detail `Booking limit reached`.
3. An organizer can raise or lower a user's limit. A learner cannot change any limit, including their own.
4. A limit lower than the number of bookings the user already holds does not cancel anything; it only blocks new bookings.

## Non-goals

- No cancellation and no refund logic.
- No per-workshop limits and no limits by date.
- No new user roles.

## Failure cases

| Situation | Expected result |
|---|---|
| Learner calls the override endpoint | `403` |
| Limit set below 0 or not a whole number | `422` |
| Unknown user | `404` |

## Acceptance criteria

1. Given a new user, when their limit is read, then it is 3.
2. Given alice holds 3 confirmed bookings and her limit is 3, when she books a fourth workshop, then the response is `409` with `Booking limit reached`.
3. Given olivia is an organizer, when she sets alice's limit to 5, then alice can hold 5 bookings.
4. If a learner calls the override endpoint, then the system shall respond with `403` and change nothing.

## Order of work

`01` (data) first. `02` (rule) and `03` (override) both need it. `04` (interface) needs both.
