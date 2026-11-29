async def _capacity_total(client):
    return sum(w["capacity"] for w in (await client.get("/api/workshops")).json())


async def test_seats_left_equals_total_capacity_with_no_bookings(client):
    response = await client.get("/api/workshops/seats-left")
    assert response.status_code == 200
    assert response.json() == {"seats_left": await _capacity_total(client)}


async def test_seats_left_drops_by_one_after_a_booking(client):
    before = (await client.get("/api/workshops/seats-left")).json()["seats_left"]
    booked = await client.post("/api/workshops/1/bookings", headers={"X-User": "alice"})
    assert booked.status_code == 201
    after = (await client.get("/api/workshops/seats-left")).json()["seats_left"]
    assert after == before - 1


async def test_seats_left_is_zero_when_there_are_no_workshops(client, app):
    await app.state.db.execute("DELETE FROM workshops")
    response = await client.get("/api/workshops/seats-left")
    assert response.status_code == 200
    assert response.json() == {"seats_left": 0}


async def test_single_workshop_route_still_works(client):
    response = await client.get("/api/workshops/2")
    assert response.status_code == 200
    assert response.json()["id"] == 2
