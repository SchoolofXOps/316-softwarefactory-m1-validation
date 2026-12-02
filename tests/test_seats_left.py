async def test_seats_left_is_the_sum_of_remaining_seats(client):
    workshops = (await client.get("/api/workshops")).json()
    r = await client.get("/api/workshops/seats-left")
    assert r.status_code == 200
    assert r.json() == {"seats_left": sum(w["capacity"] for w in workshops)}


async def test_a_booking_lowers_seats_left_by_one(client):
    before = (await client.get("/api/workshops/seats-left")).json()["seats_left"]
    booked = await client.post("/api/workshops/1/bookings", headers={"X-User": "alice"})
    assert booked.status_code == 201
    after = (await client.get("/api/workshops/seats-left")).json()["seats_left"]
    assert after == before - 1


async def test_no_workshops_means_zero(app, client):
    await app.state.db.execute("DELETE FROM workshops")
    r = await client.get("/api/workshops/seats-left")
    assert r.json() == {"seats_left": 0}


async def test_a_workshop_by_id_still_works(client):
    r = await client.get("/api/workshops/2")
    assert r.status_code == 200 and r.json()["id"] == 2
