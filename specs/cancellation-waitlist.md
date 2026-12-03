# Spec: Cancel a booking and pass the seat to the waiting list

## Problem and users

- Users: learners who can no longer attend a workshop they booked; learners who want a seat in a full workshop; organizers who see empty chairs on the day.
- Today: a learner cannot cancel, so a booked seat stays taken even when the learner will not come. A learner who finds a workshop full gets 409 and has no way to be told when a seat frees up.
- Why it matters: seats go empty in workshops that people wanted, and organizers handle the cancellations and the "is there a seat now?" questions by hand.

## Business rules

1. A workshop never has more confirmed bookings than its capacity, at any moment, including when cancels arrive at the same moment.
2. A learner can join the waiting list of a workshop only when it is full, and only if they have no booking of any status for it.
3. When a confirmed booking is cancelled, the waiting learner with the lowest booking id becomes confirmed, in the same write transaction as the cancel.
4. The promoted learner receives exactly one confirmation message, the same message a booking sends, with the idempotency key `booking-<id>`. The learner who cancelled and the learners still waiting receive none.
5. Cancelling a waiting entry removes that learner from the list and promotes nobody.
6. A cancel of a booking that is already cancelled answers 200 with `"promoted": null` and changes nothing: no promotion, no message, no row written.
7. A learner has at most one booking row per workshop, whatever its status.

## Non-goals

- No rebooking or rejoining after a cancel: the row stays `cancelled`, and a new booking or waiting-list request for that workshop answers 409.
- No organizer tools, no notice period or cancellation deadline, no change to capacity.
- No change to the HTML pages.
- No schema change and no migration: `bookings.status` already holds free text.

## Failure cases

| Situation | Expected result |
|---|---|
| The same cancel arrives twice, or three times at once | Every answer is 200. Exactly one waiting learner is promoted and receives one message; the repeats answer `"promoted": null`. |
| Two learners holding seats of the same workshop cancel at the same moment | Both answers are 200; two different waiting learners are promoted; confirmed bookings never exceed capacity. |
| The email service fails or loses its reply while a learner is promoted | The promotion stands; the promoted learner receives exactly one message (the existing retry with the same key). |
| A learner cancels a workshop they never booked | 404 `You have no booking for this workshop`. Nothing is written. |
| A learner asks to join the waiting list of a workshop with a free seat | 409; nothing is written. |
| Unknown user or unknown workshop | 401 and 404, as booking does. |

## Constraints

- Files that may change: app/bookings.py, app/main.py, docs/api.md, and new files under tests/
- Must not be edited: existing test files, tests/known_bugs/, migrations/, app/notifications.py, app/db.py
- Writes to the bookings table stay in app/bookings.py, in one write transaction (`Database.transaction`), as `book_seat` does. The route sends the message after the transaction commits, as the booking route does.
- Routes and answers exactly as below; `docs/api.md` lists both new routes in its Routes section.
  - `POST /api/workshops/{workshop_id}/waitlist` (learner in `X-User`): 201 with the booking row (`"status": "waiting"`) when the workshop is full; 409 when it has a free seat or the learner already has a booking of any status for it; 404 unknown workshop; 401 unknown user.
  - `DELETE /api/workshops/{workshop_id}/bookings` (learner in `X-User`): 200 with `{"booking": <the learner's row, now cancelled>, "promoted": <the promoted row> or null}`; 404 when the learner has no booking for that workshop.
  - `GET /api/bookings?user=NAME` also lists `waiting` and `cancelled` rows.
- No new dependency.
- No user identifier, email address or token in a log line or an error body (REVIEW.md R5). A new log event names ids only, such as `booking_id` and `workshop_id`.

## Acceptance criteria

1. Given alice holds the only seat of workshop 3 and bob then carol joined its waiting list, when alice sends `DELETE /api/workshops/3/bookings`, then the answer is 200, alice's row is `cancelled`, bob's row is `confirmed`, carol's row is still `waiting`, and `seats_remaining` of workshop 3 is 0. Check: a new test under tests/.
2. Given the same start and an email twin, when alice cancels, then exactly one message is sent, to bob, with the key `booking-<bob's booking id>`. Check: a new test under tests/ with the email twin.
3. Given alice already cancelled and bob was promoted, when alice sends the same cancel again, then the answer is 200 with `"promoted": null`, carol is still waiting, and no second message is sent. Check: a new test under tests/.
4. Given workshop 1 has free seats, when bob asks to join its waiting list, then the answer is 409 and no row is written. Check: a new test under tests/.
- When a learner who is waiting cancels, the system shall answer 200 with `"promoted": null` and leave every other booking unchanged. Check: a new test under tests/.
- When a learner with no booking for the workshop cancels, the system shall answer 404. Check: a new test under tests/.
- When the change adds a route, the system shall list it in `docs/api.md`. Check: the `api-doc-entry` acceptance check.

## Risk tier

medium: new behaviour in the booking code, behind new tests and the hidden scenarios; no schema, money or authentication change. The concurrent-cancel rule is the riskiest part, so the spec names it and the hidden scenarios test it.
