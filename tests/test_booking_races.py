import asyncio
import sqlite3


def as_user(name):
    return {"X-User": name}


async def book(client, workshop, user):
    return await client.post(f"/api/workshops/{workshop}/bookings", headers=as_user(user))


async def test_three_learners_race_for_two_seats(client):
    results = await asyncio.gather(*(book(client, 2, u) for u in ("alice", "bob", "carol")))
    assert sorted(r.status_code for r in results) == [201, 201, 409]
    assert (await client.get("/api/workshops/2")).json()["seats_remaining"] == 0


async def test_booking_twice_is_refused(client):
    assert (await book(client, 1, "alice")).status_code == 201
    again = await book(client, 1, "alice")
    assert again.status_code == 409
    assert again.json()["detail"] == "You already booked this workshop"
    bookings = (await client.get("/api/bookings", params={"user": "alice"})).json()
    assert len(bookings) == 1


async def test_double_click_books_once(client):
    first, second = await asyncio.gather(book(client, 1, "alice"), book(client, 1, "alice"))
    assert sorted([first.status_code, second.status_code]) == [201, 409]
    loser = first if first.status_code == 409 else second
    assert loser.json()["detail"] == "You already booked this workshop"
    bookings = (await client.get("/api/bookings", params={"user": "alice"})).json()
    assert len(bookings) == 1


async def test_last_seat_race_writes_one_audit_row(client, tmp_path):
    first, second = await asyncio.gather(book(client, 3, "alice"), book(client, 3, "bob"))
    assert sorted([first.status_code, second.status_code]) == [201, 409]
    loser = first if first.status_code == 409 else second
    assert loser.json()["detail"] == "This workshop is full"
    db = sqlite3.connect(str(tmp_path / "test.db"))
    n = db.execute(
        "SELECT COUNT(*) FROM audit_log WHERE event='booking_accepted' AND workshop_id=3"
    ).fetchone()[0]
    db.close()
    assert n == 1
