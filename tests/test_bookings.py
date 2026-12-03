def as_user(name):
    return {"X-User": name}


async def test_book_a_seat(client):
    r = await client.post("/api/workshops/1/bookings", headers=as_user("alice"))
    assert r.status_code == 201
    body = r.json()
    assert body["workshop_id"] == 1
    assert body["user_id"] == "alice"
    assert body["status"] == "confirmed"


async def test_booking_needs_a_known_user(client):
    no_header = await client.post("/api/workshops/1/bookings")
    unknown = await client.post("/api/workshops/1/bookings", headers=as_user("mallory"))
    assert no_header.status_code == 401
    assert unknown.status_code == 401


async def test_booking_a_missing_workshop_is_404(client):
    r = await client.post("/api/workshops/999/bookings", headers=as_user("alice"))
    assert r.status_code == 404


async def test_same_learner_cannot_book_twice(client):
    first = await client.post("/api/workshops/1/bookings", headers=as_user("alice"))
    second = await client.post("/api/workshops/1/bookings", headers=as_user("alice"))
    assert first.status_code == 201
    assert second.status_code == 409


async def test_full_workshop_refuses_the_next_learner(client):
    first = await client.post("/api/workshops/3/bookings", headers=as_user("alice"))
    second = await client.post("/api/workshops/3/bookings", headers=as_user("bob"))
    assert first.status_code == 201
    assert second.status_code == 409


async def test_seats_remaining_drops_after_bookings(client):
    await client.post("/api/workshops/2/bookings", headers=as_user("alice"))
    assert (await client.get("/api/workshops/2")).json()["seats_remaining"] == 1
    await client.post("/api/workshops/2/bookings", headers=as_user("bob"))
    assert (await client.get("/api/workshops/2")).json()["seats_remaining"] == 0
    assert (await client.get("/api/workshops")).json()[1]["seats_remaining"] == 0


async def test_list_bookings_for_one_user(client):
    await client.post("/api/workshops/1/bookings", headers=as_user("alice"))
    await client.post("/api/workshops/2/bookings", headers=as_user("alice"))
    await client.post("/api/workshops/1/bookings", headers=as_user("bob"))
    r = await client.get("/api/bookings", params={"user": "alice"})
    assert r.status_code == 200
    assert [b["workshop_id"] for b in r.json()] == [1, 2]
    assert all(b["user_id"] == "alice" for b in r.json())
    assert "workshop_title" in r.json()[0]


async def test_list_bookings_for_unknown_user_is_404(client):
    assert (await client.get("/api/bookings", params={"user": "nobody"})).status_code == 404


async def test_a_full_workshop_takes_a_learner_on_its_waiting_list(client):
    await client.post("/api/workshops/3/bookings", headers=as_user("alice"))
    r = await client.post("/api/workshops/3/waitlist", headers=as_user("bob"))
    assert r.status_code == 201
    assert r.json()["status"] == "waiting"


async def test_the_waiting_list_of_a_workshop_with_a_free_seat_is_refused(client):
    r = await client.post("/api/workshops/1/waitlist", headers=as_user("bob"))
    assert r.status_code == 409


async def test_cancelling_passes_the_seat_to_the_waiting_learner(client):
    await client.post("/api/workshops/3/bookings", headers=as_user("alice"))
    await client.post("/api/workshops/3/waitlist", headers=as_user("bob"))
    r = await client.delete("/api/workshops/3/bookings", headers=as_user("alice"))
    assert r.status_code == 200
    assert r.json()["booking"]["status"] == "cancelled"
    assert r.json()["promoted"]["user_id"] == "bob"
    bob = (await client.get("/api/bookings", params={"user": "bob"})).json()
    assert [b["status"] for b in bob] == ["confirmed"]
    assert (await client.get("/api/workshops/3")).json()["seats_remaining"] == 0


async def test_cancelling_with_no_booking_is_404(client):
    r = await client.delete("/api/workshops/3/bookings", headers=as_user("carol"))
    assert r.status_code == 404
