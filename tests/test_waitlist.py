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


async def rows(client, user):
    return (await client.get("/api/bookings", params={"user": user})).json()


async def statuses(client, user):
    return {r["workshop_id"]: r["status"] for r in await rows(client, user)}


async def full_workshop_with_queue(client, twin=None):
    """Alice holds the seat of workshop 3; bob then carol wait. Returns messages sent so far."""
    assert (await book(client, 3, "alice")).status_code == 201
    assert (await join(client, 3, "bob")).status_code == 201
    assert (await join(client, 3, "carol")).status_code == 201
    return len(twin.state()["sent"]) if twin else 0


async def test_cancel_promotes_the_first_waiting_learner(client):
    await full_workshop_with_queue(client)
    response = await cancel(client, 3, "alice")
    assert response.status_code == 200
    assert response.json()["booking"]["status"] == "cancelled"
    assert response.json()["promoted"]["status"] == "confirmed"
    assert await statuses(client, "alice") == {3: "cancelled"}
    assert await statuses(client, "bob") == {3: "confirmed"}
    assert await statuses(client, "carol") == {3: "waiting"}
    assert (await client.get("/api/workshops/3")).json()["seats_remaining"] == 0


async def test_only_the_promoted_learner_gets_a_message(client, twin):
    before = await full_workshop_with_queue(client, twin)
    response = await cancel(client, 3, "alice")
    sent = twin.state()["sent"][before:]
    assert len(sent) == 1
    assert sent[0]["to"] == "bob@courseflow.example"
    assert sent[0]["key"] == f"booking-{response.json()['promoted']['id']}"


async def test_a_lost_reply_still_leaves_one_message_for_the_promoted_learner(client, twin):
    before = await full_workshop_with_queue(client, twin)
    twin.set_faults(lose_reply_next=1)
    assert (await cancel(client, 3, "alice")).status_code == 200
    assert len(twin.state()["sent"][before:]) == 1


async def test_cancelling_twice_promotes_nobody_the_second_time(client, twin):
    before = await full_workshop_with_queue(client, twin)
    await cancel(client, 3, "alice")
    again = await cancel(client, 3, "alice")
    assert again.status_code == 200
    assert again.json()["promoted"] is None
    assert await statuses(client, "carol") == {3: "waiting"}
    assert len(twin.state()["sent"][before:]) == 1


async def test_the_same_cancel_three_times_at_once_promotes_one_learner(client, twin):
    before = await full_workshop_with_queue(client, twin)
    results = await asyncio.gather(*(cancel(client, 3, "alice") for _ in range(3)))
    assert [r.status_code for r in results] == [200, 200, 200]
    assert sum(r.json()["promoted"] is not None for r in results) == 1
    assert await statuses(client, "bob") == {3: "confirmed"}
    assert await statuses(client, "carol") == {3: "waiting"}
    assert len(twin.state()["sent"][before:]) == 1


async def test_two_cancels_at_once_promote_two_different_learners(client):
    for user in ("alice", "bob"):
        assert (await book(client, 2, user)).status_code == 201
    for user in ("carol", "dave"):
        assert (await join(client, 2, user)).status_code == 201
    results = await asyncio.gather(cancel(client, 2, "alice"), cancel(client, 2, "bob"))
    assert [r.status_code for r in results] == [200, 200]
    assert {r.json()["promoted"]["user_id"] for r in results} == {"carol", "dave"}
    assert (await client.get("/api/workshops/2")).json()["seats_remaining"] == 0


async def test_a_waiting_learner_who_cancels_promotes_nobody(client, twin):
    before = await full_workshop_with_queue(client, twin)
    response = await cancel(client, 3, "bob")
    assert response.status_code == 200
    assert response.json()["promoted"] is None
    assert response.json()["booking"]["status"] == "cancelled"
    assert await statuses(client, "alice") == {3: "confirmed"}
    assert await statuses(client, "carol") == {3: "waiting"}
    assert twin.state()["sent"][before:] == []


async def test_cancelling_without_a_booking_is_404(client):
    response = await cancel(client, 3, "alice")
    assert response.status_code == 404
    assert response.json()["detail"] == "You have no booking for this workshop"


async def test_cancel_with_unknown_user_or_workshop(client):
    assert (await cancel(client, 3, "nobody")).status_code == 401
    assert (await cancel(client, 99, "alice")).status_code == 404


async def test_joining_the_waitlist_of_a_workshop_with_free_seats_is_409(client):
    assert (await join(client, 1, "bob")).status_code == 409
    assert await rows(client, "bob") == []


async def test_joining_twice_or_after_booking_is_409(client):
    await book(client, 3, "alice")
    assert (await join(client, 3, "alice")).status_code == 409
    await join(client, 3, "bob")
    assert (await join(client, 3, "bob")).status_code == 409
    assert len(await rows(client, "bob")) == 1


async def test_a_cancelled_learner_cannot_book_or_join_again(client):
    await book(client, 3, "alice")
    await cancel(client, 3, "alice")
    assert (await book(client, 3, "alice")).status_code == 409
    await book(client, 3, "bob")
    assert (await join(client, 3, "alice")).status_code == 409


async def test_waitlist_unknown_user_or_workshop(client):
    assert (await join(client, 3, "nobody")).status_code == 401
    assert (await join(client, 99, "alice")).status_code == 404
