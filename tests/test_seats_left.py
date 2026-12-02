async def total_capacity(client):
    workshops = (await client.get("/api/workshops")).json()
    return sum(w["capacity"] for w in workshops)


async def test_seats_left_is_total_capacity_with_no_bookings(client):
    r = await client.get("/api/workshops/seats-left")
    assert r.status_code == 200
    assert r.json() == {"seats_left": await total_capacity(client)}


async def test_seats_left_drops_by_one_after_a_booking(client):
    before = (await client.get("/api/workshops/seats-left")).json()["seats_left"]
    booked = await client.post("/api/workshops/1/bookings", headers={"X-User": "alice"})
    assert booked.status_code == 201
    after = (await client.get("/api/workshops/seats-left")).json()["seats_left"]
    assert after == before - 1


async def test_seats_left_is_zero_without_workshops(app, client):
    await app.state.db.execute("DELETE FROM bookings")
    await app.state.db.execute("DELETE FROM workshops")
    r = await client.get("/api/workshops/seats-left")
    assert r.status_code == 200
    assert r.json() == {"seats_left": 0}


async def test_single_workshop_route_still_works(client):
    r = await client.get("/api/workshops/2")
    assert r.status_code == 200
    assert r.json()["id"] == 2
