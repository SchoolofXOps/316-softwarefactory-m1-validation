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


async def test_count_workshops(client):
    r = await client.get("/api/workshops/count")
    assert r.status_code == 200
    assert r.json() == {"count": 3}


async def test_count_workshops_is_zero_when_empty(app, client):
    await app.state.db.execute("DELETE FROM workshops")
    r = await client.get("/api/workshops/count")
    assert r.status_code == 200
    assert r.json() == {"count": 0}


async def test_get_workshop_by_id_still_works_with_count_route(client):
    r = await client.get("/api/workshops/1")
    assert r.status_code == 200
    assert r.json()["id"] == 1
