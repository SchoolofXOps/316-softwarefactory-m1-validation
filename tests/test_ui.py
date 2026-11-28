async def test_home_page_lists_workshops_with_seats_and_book_buttons(client):
    await client.post("/api/workshops/2/bookings", headers={"X-User": "alice"})
    r = await client.get("/")
    assert r.status_code == 200
    assert "text/html" in r.headers["content-type"]
    for title in ("Python Basics", "Docker Fundamentals", "Code Review Clinic"):
        assert title in r.text
    assert "1 of 2 seats left" in r.text
    assert r.text.count(">Book</button>") == 3


async def test_user_picker_offers_every_seeded_user(client):
    r = await client.get("/")
    for user in ("alice", "bob", "carol", "dave", "olivia"):
        assert f'value="{user}"' in r.text


async def test_my_bookings_page_loads(client):
    r = await client.get("/bookings")
    assert r.status_code == 200
    assert "My bookings" in r.text
