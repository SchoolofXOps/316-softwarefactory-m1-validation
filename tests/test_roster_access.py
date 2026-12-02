async def test_learner_is_refused_the_roster(client):
    await client.post("/api/workshops/1/bookings", headers={"X-User": "alice"})
    response = await client.get("/api/workshops/1/roster", headers={"X-User": "bob"})
    assert response.status_code == 403
    assert "alice" not in response.text
