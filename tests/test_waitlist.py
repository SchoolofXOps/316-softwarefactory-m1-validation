import asyncio
import importlib.util
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "email_twin", Path(__file__).parent.parent / "twin" / "email_twin.py"
)
email_twin = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(email_twin)


@pytest.fixture
def twin(monkeypatch):
    t = email_twin.EmailTwin().start()
    monkeypatch.setenv("EMAIL_API_URL", t.url)
    yield t
    t.stop()


def as_user(name):
    return {"X-User": name}


async def book(client, workshop, user):
    return await client.post(f"/api/workshops/{workshop}/bookings", headers=as_user(user))


async def join(client, workshop, user):
    return await client.post(f"/api/workshops/{workshop}/waitlist", headers=as_user(user))


async def cancel(client, workshop, user):
    return await client.delete(f"/api/workshops/{workshop}/bookings", headers=as_user(user))


async def statuses(client, user):
    rows = (await client.get("/api/bookings", params={"user": user})).json()
    return {r["workshop_id"]: r["status"] for r in rows}


async def full_with_queue(client):
    assert (await book(client, 3, "alice")).status_code == 201
    assert (await join(client, 3, "bob")).status_code == 201
    assert (await join(client, 3, "carol")).status_code == 201


async def test_cancel_promotes_the_first_waiting_learner(client):
    await full_with_queue(client)
    r = await cancel(client, 3, "alice")
    assert r.status_code == 200
    assert r.json()["booking"]["status"] == "cancelled"
    assert r.json()["promoted"]["user_id"] == "bob"
    assert (await statuses(client, "alice"))[3] == "cancelled"
    assert (await statuses(client, "bob"))[3] == "confirmed"
    assert (await statuses(client, "carol"))[3] == "waiting"
    assert (await client.get("/api/workshops/3")).json()["seats_remaining"] == 0


async def test_promotion_sends_one_message_to_the_promoted_learner(client, twin):
    await full_with_queue(client)
    before = len(twin.state()["sent"])
    r = await cancel(client, 3, "alice")
    sent = twin.state()["sent"][before:]
    assert len(sent) == 1
    assert sent[0]["to"] == "bob@courseflow.example"
    assert sent[0]["key"] == f"booking-{r.json()['promoted']['id']}"


async def test_a_lost_reply_on_promotion_still_gives_one_message(client, twin):
    await full_with_queue(client)
    before = len(twin.state()["sent"])
    twin.set_faults(lose_reply_next=1)
    assert (await cancel(client, 3, "alice")).status_code == 200
    assert len(twin.state()["sent"]) - before == 1


async def test_repeated_cancel_promotes_nobody_and_sends_nothing(client, twin):
    await full_with_queue(client)
    await cancel(client, 3, "alice")
    before = len(twin.state()["sent"])
    again = await cancel(client, 3, "alice")
    assert again.status_code == 200
    assert again.json()["promoted"] is None
    assert (await statuses(client, "carol"))[3] == "waiting"
    assert len(twin.state()["sent"]) == before


async def test_simultaneous_identical_cancels_promote_exactly_one(client, twin):
    await full_with_queue(client)
    before = len(twin.state()["sent"])
    rs = await asyncio.gather(*[cancel(client, 3, "alice") for _ in range(3)])
    assert [r.status_code for r in rs] == [200, 200, 200]
    assert sum(r.json()["promoted"] is not None for r in rs) == 1
    assert len(twin.state()["sent"]) - before == 1


async def test_two_cancels_at_once_promote_two_and_respect_capacity(client):
    for u in ("alice", "bob"):
        assert (await book(client, 2, u)).status_code == 201
    for u in ("carol", "dave"):
        assert (await join(client, 2, u)).status_code == 201
    rs = await asyncio.gather(cancel(client, 2, "alice"), cancel(client, 2, "bob"))
    assert [r.status_code for r in rs] == [200, 200]
    assert {r.json()["promoted"]["user_id"] for r in rs} == {"carol", "dave"}
    assert (await client.get("/api/workshops/2")).json()["seats_remaining"] == 0


async def test_cancelling_a_waiting_entry_promotes_nobody(client):
    await full_with_queue(client)
    r = await cancel(client, 3, "bob")
    assert r.status_code == 200
    assert r.json()["promoted"] is None
    assert r.json()["booking"]["status"] == "cancelled"
    assert (await statuses(client, "alice"))[3] == "confirmed"
    assert (await statuses(client, "carol"))[3] == "waiting"


async def test_cancel_without_a_booking_is_404(client):
    r = await cancel(client, 3, "bob")
    assert r.status_code == 404
    assert r.json()["detail"] == "You have no booking for this workshop"


async def test_cancel_unknown_user_and_workshop(client):
    assert (await cancel(client, 3, "mallory")).status_code == 401
    assert (await cancel(client, 999, "alice")).status_code == 404


async def test_joining_a_workshop_with_a_free_seat_is_409_and_writes_nothing(client):
    r = await join(client, 1, "bob")
    assert r.status_code == 409
    assert await statuses(client, "bob") == {}


async def test_waitlist_unknown_user_and_workshop(client):
    assert (await join(client, 3, "mallory")).status_code == 401
    assert (await join(client, 999, "bob")).status_code == 404


async def test_a_learner_with_a_booking_cannot_join_the_waitlist(client):
    await book(client, 3, "alice")
    assert (await join(client, 3, "alice")).status_code == 409
    await join(client, 3, "bob")
    assert (await join(client, 3, "bob")).status_code == 409


async def test_a_cancelled_learner_cannot_rebook_or_rejoin(client):
    await full_with_queue(client)
    await cancel(client, 3, "alice")
    assert (await book(client, 3, "alice")).status_code == 409
    assert (await join(client, 3, "alice")).status_code == 409
    assert (await statuses(client, "alice"))[3] == "cancelled"
