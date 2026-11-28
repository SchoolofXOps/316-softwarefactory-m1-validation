import asyncio


def as_user(name):
    return {"X-User": name}


async def book_all(client, workshop_id, users):
    return await asyncio.gather(
        *(client.post(f"/api/workshops/{workshop_id}/bookings", headers=as_user(u)) for u in users)
    )


async def test_three_learners_racing_for_two_seats_confirm_exactly_two(client):
    responses = await book_all(client, 2, ["alice", "bob", "carol"])
    assert sorted(r.status_code for r in responses) == [201, 201, 409]
    assert (await client.get("/api/workshops/2")).json()["seats_remaining"] == 0


async def test_booking_again_is_refused_and_leaves_one_booking(client):
    await client.post("/api/workshops/1/bookings", headers=as_user("alice"))
    again = await client.post("/api/workshops/1/bookings", headers=as_user("alice"))
    assert again.status_code == 409
    assert again.json()["detail"] == "You already booked this workshop"
    mine = (await client.get("/api/bookings", params={"user": "alice"})).json()
    assert len(mine) == 1


async def test_double_click_books_once(client):
    first, second = await book_all(client, 1, ["alice", "alice"])
    assert sorted([first.status_code, second.status_code]) == [201, 409]
    refused = first if first.status_code == 409 else second
    assert refused.json()["detail"] == "You already booked this workshop"
    mine = (await client.get("/api/bookings", params={"user": "alice"})).json()
    assert len(mine) == 1


async def test_racing_for_the_last_seat_writes_one_audit_row(client, app):
    await book_all(client, 3, ["alice", "bob"])
    rows = await app.state.db.fetch_all(
        "SELECT * FROM audit_log WHERE event = 'booking_accepted' AND workshop_id = 3"
    )
    assert len(rows) == 1
