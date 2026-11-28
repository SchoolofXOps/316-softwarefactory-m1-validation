async def test_list_workshops_shows_seeded_data_with_seats_remaining(client):
    r = await client.get("/api/workshops")
    assert r.status_code == 200
    workshops = r.json()
    assert [w["capacity"] for w in workshops] == [5, 2, 1]
    assert all(w["seats_remaining"] == w["capacity"] for w in workshops)
    assert {"id", "title", "capacity", "seats_remaining"} <= set(workshops[0])


async def test_get_one_workshop(client):
    r = await client.get("/api/workshops/3")
    assert r.status_code == 200
    assert r.json()["capacity"] == 1
    assert r.json()["seats_remaining"] == 1


async def test_get_missing_workshop_is_404(client):
    r = await client.get("/api/workshops/999")
    assert r.status_code == 404


async def test_seats_returns_capacity_taken_remaining(client):
    r = await client.get("/api/workshops/2/seats")
    assert r.status_code == 200
    assert r.json() == {"capacity": 2, "taken": 0, "remaining": 2}


async def test_seats_counts_only_confirmed_bookings(client, app):
    db = app.state.db
    await db.execute("INSERT INTO bookings (workshop_id, user_id) VALUES (2, 'alice')")
    await db.execute(
        "INSERT INTO bookings (workshop_id, user_id, status) VALUES (2, 'bob', 'cancelled')"
    )
    r = await client.get("/api/workshops/2/seats")
    assert r.json() == {"capacity": 2, "taken": 1, "remaining": 1}


async def test_seats_missing_workshop_is_404(client):
    r = await client.get("/api/workshops/999/seats")
    assert r.status_code == 404
