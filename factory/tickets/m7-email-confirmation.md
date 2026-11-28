### Problem and users

Learners get no confirmation after they book. They book twice "to be sure" or write to the organizer to ask. They want an email as soon as a booking is confirmed. The company's email provider has an HTTP API; CourseFlow has never called it.

### Business rules

1. When a booking is confirmed (`201`), CourseFlow sends exactly one confirmation message for that booking. A refused request (`401`, `404`, `409`) sends none.
2. The message goes through an HTTP email API. Its base URL is configuration: the environment variable `EMAIL_API_URL`, read when a message is sent, not hard coded. When the variable is not set or is empty, no message is sent and booking behaves as it does today.
3. One send is `POST {EMAIL_API_URL}/v1/messages` with a JSON body `{"to": "<user id>@courseflow.example", "subject": "Booking confirmed: <workshop title>", "body": "<one sentence naming the workshop and its date>"}` and the header `Idempotency-Key: booking-<booking id>`. A `202` answer means accepted. A `200` answer with the header `Idempotent-Replayed: true` means the service had already accepted this key: that is a success too.
4. A send that fails is tried again with the same `Idempotency-Key`, up to 3 attempts in all. A send fails when the call cannot connect, takes longer than 2 seconds, or answers `429` or `5xx`. On `429` wait for the `Retry-After` seconds, at most 2, before the next attempt. Any other answer (`4xx` except `429`) is not tried again.
5. The booking is the commitment, the email is a courtesy. When the email service is down or every attempt fails, the booking is still confirmed (`201` and the booking in the body), nothing is rolled back, and the failure is written to the request log as an event `notification_failed` with the booking id. No message is queued for later in this version.
6. The email is sent after the booking is saved, never before.

### Non-goals

- No queue, no background worker, no later retry of a message that failed three times.
- No new dependency. The standard library is enough.
- No change to existing paths, headers, response fields or status codes of the API.
- No change to the user interface.

### Failure cases

| Situation | Expected result |
|---|---|
| `EMAIL_API_URL` not set | booking works, no call is made |
| Email service answers `500` twice, then `202` | one message exists, booking `201` |
| Email service accepts the message but the answer is lost (`500` after accepting), then the retry is answered `200` with `Idempotent-Replayed: true` | one message exists, booking `201` |
| Email service is down for every attempt | booking `201`, `notification_failed` logged, no message |
| Email service answers `429` with `Retry-After: 1` | one retry after about 1 second |

### Acceptance criteria

1. Given `EMAIL_API_URL` points at the email twin (`twin/email_twin.py`), when alice books workshop 1, then the response is `201` and the twin holds one message to `alice@courseflow.example` whose subject names the workshop. Check: a new test under `tests/`.
2. Given the twin is set to answer `500` for the next two sends, when alice books, then the booking is `201` and the twin holds exactly one message. Check: a new test under `tests/`.
3. Given the twin accepts a message and loses the answer once, when alice books, then the twin holds exactly one message. Check: a new test under `tests/`.
4. Given the twin is down, when alice books, then the response is `201`, the booking is in `GET /api/bookings?user=alice`, and the twin holds no message. Check: a new test under `tests/`.
5. Given workshop 3 (capacity 1) is booked by alice, when bob books it, then the response is `409` and the twin holds exactly one message (alice's). Check: a new test under `tests/`.
6. Given `EMAIL_API_URL` is not set, when alice books, then the response is `201` and no network call is made. Check: a new test under `tests/`.
7. The system shall keep every existing test passing. Check: `uv run pytest -q`.

### Files that may change

`app/` (a new module for the notification, and the route in `app/main.py`), `docs/`, and new test files under `tests/`. The twin in `twin/` is a person's file: use it in tests, do not edit it.

### Depends on

_No response_

### Risk tier

medium: calls a service outside the application
