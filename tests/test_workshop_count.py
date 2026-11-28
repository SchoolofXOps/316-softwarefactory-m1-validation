async def test_count_returns_the_seeded_workshops(client):
    response = await client.get("/api/workshops/count")
    assert response.status_code == 200
    assert response.json() == {"count": 3}


async def test_count_is_zero_when_there_are_no_workshops(app, client):
    await app.state.db.execute("DELETE FROM bookings")
    await app.state.db.execute("DELETE FROM workshops")
    response = await client.get("/api/workshops/count")
    assert response.status_code == 200
    assert response.json() == {"count": 0}


async def test_workshop_by_integer_id_still_works(client):
    response = await client.get("/api/workshops/2")
    assert response.status_code == 200
    assert response.json()["id"] == 2
