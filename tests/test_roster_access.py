async def test_learner_cannot_see_a_roster(client):
    response = await client.get("/api/workshops/1/roster", headers={"X-User": "alice"})
    assert response.status_code == 403
