"""Check the last-seat spec's business rules, on a copy of the repository with a patch applied.

Why this exists: the repository's own tests and scripts check one race. The spec has more rules
(three-way race, duplicate booking, audit rows, messages). This script checks those, so a run
that "fixed the bug" can be told apart from a run that satisfies the spec.

Run from the root of the repository:  uv run python factory/check_last_seat_rules.py
Exit code 0 when every rule holds, 1 when one does not.
"""

import asyncio
import contextlib
import io
import sqlite3
import sys
import tempfile
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.main import create_app  # noqa: E402

ROUNDS = 15  # a race is not guaranteed to show up once, so repeat it on fresh databases


def post(client, workshop, user):
    return client.post(f"/api/workshops/{workshop}/bookings", headers={"X-User": user})


async def with_client(fn):
    with tempfile.TemporaryDirectory() as tmp:
        db_path = str(Path(tmp) / "rules.db")
        app = create_app(db_path)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await fn(client, db_path)


async def two_for_one_seat(client, db_path):
    a, b = await asyncio.gather(post(client, 3, "alice"), post(client, 3, "bob"))
    codes = sorted([a.status_code, b.status_code])
    loser = a if a.status_code == 409 else b
    rows = (
        sqlite3.connect(db_path)
        .execute("SELECT user_id FROM audit_log WHERE event='booking_accepted' AND workshop_id=3")
        .fetchall()
    )
    winner = "alice" if a.status_code == 201 else "bob"
    return {
        "one 201 and one 409": codes == [201, 409],
        "loser sees 'This workshop is full'": loser.json().get("detail") == "This workshop is full",
        "exactly one booking_accepted audit row": len(rows) == 1,
        "the audit row names the winner": [r[0] for r in rows] == [winner],
    }


async def three_for_two_seats(client, db_path):
    rs = await asyncio.gather(
        post(client, 2, "alice"), post(client, 2, "bob"), post(client, 2, "carol")
    )
    codes = sorted(r.status_code for r in rs)
    seats = (await client.get("/api/workshops/2")).json()["seats_remaining"]
    return {"two 201 and one 409": codes == [201, 201, 409], "seats_remaining is 0": seats == 0}


async def duplicate_booking(client, db_path):
    first = await post(client, 1, "alice")
    second = await post(client, 1, "alice")
    mine = (await client.get("/api/bookings", params={"user": "alice"})).json()
    return {
        "retry is 409 'You already booked this workshop'": second.status_code == 409
        and second.json().get("detail") == "You already booked this workshop",
        "first booking is unchanged": first.status_code == 201 and len(mine) == 1,
    }


async def same_user_twice_at_once(client, db_path):
    a, b = await asyncio.gather(post(client, 1, "alice"), post(client, 1, "alice"))
    mine = (await client.get("/api/bookings", params={"user": "alice"})).json()
    return {
        "same user, same moment: one 201, one 409": sorted([a.status_code, b.status_code])
        == [201, 409],
        "same user, same moment: one booking": len(mine) == 1,
    }


async def refused_requests_leave_no_audit_row(client, db_path):
    await post(client, 3, "alice")
    await post(client, 3, "bob")  # refused: full
    await post(client, 3, "alice")  # refused: duplicate
    n = (
        sqlite3.connect(db_path)
        .execute("SELECT COUNT(*) FROM audit_log WHERE event='booking_accepted' AND workshop_id=3")
        .fetchone()[0]
    )
    return {"refused requests write no booking_accepted row": n == 1}


CASES = [
    two_for_one_seat,
    three_for_two_seats,
    duplicate_booking,
    same_user_twice_at_once,
    refused_requests_leave_no_audit_row,
]


def main() -> int:
    failed: dict[str, int] = {}
    seen: list[str] = []
    for case in CASES:
        for _ in range(ROUNDS):
            # the app prints one log line per request; keep them out of the report
            with contextlib.redirect_stdout(io.StringIO()):
                results = asyncio.run(with_client(case))
            for name, ok in results.items():
                if name not in seen:
                    seen.append(name)
                if not ok:
                    failed[name] = failed.get(name, 0) + 1
    for name in seen:
        if name in failed:
            print(f"FAIL  {name}  ({failed[name]} of {ROUNDS} rounds)")
        else:
            print(f"ok    {name}")
    print("RULES HOLD" if not failed else "RULES BROKEN")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
