import asyncio

import httpx

from app.db import Database
from app.main import create_app


def as_user(name):
    return {"X-User": name}


async def race(client, workshop_id, users):
    url = "/api/workshops/" + str(workshop_id) + "/bookings"
    return await asyncio.gather(*[client.post(url, headers=as_user(u)) for u in users])


async def test_two_seats_three_learners_sells_exactly_two(client):
    responses = await race(client, 2, ["alice", "bob", "carol"])
    assert sorted(r.status_code for r in responses) == [201, 201, 409]
    assert (await client.get("/api/workshops/2")).json()["seats_remaining"] == 0


async def test_booking_twice_is_refused_and_keeps_one_booking(client):
    first = await client.post("/api/workshops/1/bookings", headers=as_user("alice"))
    assert first.status_code == 201
    again = await client.post("/api/workshops/1/bookings", headers=as_user("alice"))
    assert again.status_code == 409
    assert again.json()["detail"] == "You already booked this workshop"
    mine = (await client.get("/api/bookings", params={"user": "alice"})).json()
    assert len(mine) == 1


async def test_double_click_books_once(client):
    responses = await race(client, 1, ["alice", "alice"])
    assert sorted(r.status_code for r in responses) == [201, 409]
    refused = next(r for r in responses if r.status_code == 409)
    assert refused.json()["detail"] == "You already booked this workshop"
    mine = (await client.get("/api/bookings", params={"user": "alice"})).json()
    assert len(mine) == 1


async def test_last_seat_race_writes_one_audit_row(tmp_path):
    path = str(tmp_path / "audit.db")
    app = create_app(path)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        responses = await race(client, 3, ["alice", "bob"])
    full = next(r for r in responses if r.status_code == 409)
    assert full.json()["detail"] == "This workshop is full"
    rows = await Database(path).fetch_all(
        "SELECT * FROM audit_log WHERE event = 'booking_accepted' AND workshop_id = 3"
    )
    assert len(rows) == 1
