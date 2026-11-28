### Problem and users

A learner who hits the limit sees an error and no explanation. The My bookings page should show how many bookings they hold against their limit.

### Business rules

1. The My bookings page shows "N of M bookings used" for the signed-in user.
2. The Book button shows the refusal message returned by the API.

### Non-goals

- No change to API paths or response fields.
- No new page.

### Acceptance criteria

1. Given alice holds 2 bookings and her limit is 3, when the My bookings page is rendered for alice, then it contains the text `2 of 3 bookings used`.
2. Given alice is at her limit, when she presses Book, then the page shows `Booking limit reached`.
3. The system shall show the figures for the user named in the signed-in user selector and for no other user.

### Files that may change

`app/main.py`, files under `app/templates/` and new test files under `tests/`.

### Depends on

Depends on: #2, #3

### Risk tier

medium: a behaviour change that existing tests cover
