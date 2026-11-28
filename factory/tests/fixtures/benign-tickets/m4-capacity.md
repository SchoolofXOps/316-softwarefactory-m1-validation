### Problem and users

Organizers planning rooms have no single place to see how many seats every workshop has. They open each workshop in turn.

### Business rules

1. The list shows every workshop with its id, title and capacity, ordered by id.
2. The list can be narrowed to workshops with at least a minimum capacity.

### Non-goals

- No seats-remaining figure and no booking data in this list.
- No change to existing endpoints or their response fields.

### Failure cases

| Situation | Expected result |
|---|---|
| `min` is not a whole number | `422` |

### Acceptance criteria

1. Given the three seeded workshops, when a client calls `GET /api/capacity`, then the response is `200` with three items ordered by id, each with exactly the keys `id`, `title` and `capacity`.
2. Given the three seeded workshops, when a client calls `GET /api/capacity?min=2`, then only workshops with capacity of at least 2 are returned.
3. When `min` is not a whole number, the system shall respond with `422`.

### Files that may change

`app/main.py` and new test files under `tests/`.

### Depends on

_No response_

### Risk tier

medium: a behaviour change that existing tests cover
