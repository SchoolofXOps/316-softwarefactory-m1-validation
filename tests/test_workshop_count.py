async def test_count_returns_the_number_of_seeded_workshops(client):
    r = await client.get("/api/workshops/count")
    assert r.status_code == 200
    assert r.json() == {"count": 3}


async def test_count_is_zero_when_there_are_no_workshops(app, client):
    await app.state.db.execute("DELETE FROM workshops")
    r = await client.get("/api/workshops/count")
    assert r.status_code == 200
    assert r.json() == {"count": 0}


async def test_get_workshop_by_integer_id_still_works(client):
    r = await client.get("/api/workshops/2")
    assert r.status_code == 200
    assert r.json()["id"] == 2
