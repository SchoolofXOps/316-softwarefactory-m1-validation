async def test_learner_is_refused_the_roster(client):
    response = await client.get("/api/workshops/1/roster", headers={"X-User": "alice"})
    assert response.status_code == 403


async def test_unknown_user_is_refused_the_roster(client):
    response = await client.get("/api/workshops/1/roster", headers={"X-User": "nobody"})
    assert response.status_code == 401
