async def test_organizer_sees_who_booked_a_workshop(client):
    booked = await client.post("/api/workshops/1/bookings", headers={"X-User": "alice"})
    assert booked.status_code == 201
    response = await client.get("/api/workshops/1/roster", headers={"X-User": "olivia"})
    assert response.status_code == 200
    assert [row["user_id"] for row in response.json()] == ["alice"]


async def test_roster_of_a_missing_workshop_is_404(client):
    response = await client.get("/api/workshops/999/roster", headers={"X-User": "olivia"})
    assert response.status_code == 404
