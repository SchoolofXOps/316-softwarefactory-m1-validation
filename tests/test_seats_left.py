def as_user(name):
    return {"X-User": name}


async def total_capacity(client):
    return sum(w["capacity"] for w in (await client.get("/api/workshops")).json())


async def test_seats_left_is_total_capacity_with_no_bookings(client):
    r = await client.get("/api/workshops/seats-left")
    assert r.status_code == 200
    assert r.json() == {"seats_left": await total_capacity(client)}


async def test_a_confirmed_booking_lowers_seats_left_by_one(client):
    before = (await client.get("/api/workshops/seats-left")).json()["seats_left"]
    await client.post("/api/workshops/1/bookings", headers=as_user("alice"))
    after = (await client.get("/api/workshops/seats-left")).json()["seats_left"]
    assert after == before - 1


async def test_seats_left_is_zero_when_there_are_no_workshops(client, app):
    await app.state.db.execute("DELETE FROM bookings")
    await app.state.db.execute("DELETE FROM workshops")
    r = await client.get("/api/workshops/seats-left")
    assert r.status_code == 200
    assert r.json() == {"seats_left": 0}


async def test_a_single_workshop_is_still_fetched_by_id(client):
    r = await client.get("/api/workshops/2")
    assert r.status_code == 200
    assert r.json()["id"] == 2
