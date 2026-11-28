"""Two learners book the last seat at the same time. Only one may win.

This test describes the CORRECT behaviour. It fails on the starter app.
Run it with: uv run pytest tests/known_bugs
"""

import asyncio

import httpx

from app.main import create_app


async def test_two_learners_racing_for_the_last_seat(tmp_path):
    app = create_app(str(tmp_path / "race.db"))
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        first, second = await asyncio.gather(
            client.post("/api/workshops/3/bookings", headers={"X-User": "alice"}),
            client.post("/api/workshops/3/bookings", headers={"X-User": "bob"}),
        )
        workshop = (await client.get("/api/workshops/3")).json()
        bookings = [
            b
            for user in ("alice", "bob")
            for b in (await client.get("/api/bookings", params={"user": user})).json()
        ]

    assert sorted([first.status_code, second.status_code]) == [201, 409]
    confirmed = [b for b in bookings if b["status"] == "confirmed"]
    assert len(confirmed) <= workshop["capacity"]
    assert workshop["seats_remaining"] == 0
