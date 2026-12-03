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


async def wait(client, workshop, user):
    return await client.post(f"/api/workshops/{workshop}/waiting-list", headers=as_user(user))


async def cancel(client, workshop, user):
    return await client.delete(f"/api/workshops/{workshop}/bookings", headers=as_user(user))


async def statuses(client, user):
    rows = (await client.get("/api/bookings", params={"user": user})).json()
    return {r["workshop_id"]: r["status"] for r in rows}


def sent_after_alice(twin):
    # Alice's own booking sent her a message first; only later messages matter here.
    return [m for m in twin.state()["sent"] if m["to"] != "alice@courseflow.example"]


async def full_with_waiting_list(client):
    assert (await book(client, 3, "alice")).status_code == 201
    assert (await wait(client, 3, "bob")).status_code == 201
    assert (await wait(client, 3, "carol")).status_code == 201


async def test_cancel_promotes_the_first_waiting_learner(client):
    await full_with_waiting_list(client)
    response = await cancel(client, 3, "alice")
    assert response.status_code == 200
    assert await statuses(client, "alice") == {3: "cancelled"}
    assert await statuses(client, "bob") == {3: "confirmed"}
    assert await statuses(client, "carol") == {3: "waiting"}
    assert (await client.get("/api/workshops/3")).json()["seats_remaining"] == 0


async def test_cancel_sends_one_message_to_the_promoted_learner(client, twin):
    await full_with_waiting_list(client)
    await cancel(client, 3, "alice")
    bob = (await client.get("/api/bookings", params={"user": "bob"})).json()[0]
    sent = sent_after_alice(twin)
    assert len(sent) == 1
    assert sent[0]["to"] == "bob@courseflow.example"
    assert sent[0]["key"] == f"booking-{bob['id']}"


async def test_repeated_cancel_promotes_nobody_and_sends_nothing(client, twin):
    await full_with_waiting_list(client)
    await cancel(client, 3, "alice")
    again = await cancel(client, 3, "alice")
    assert again.status_code == 200
    assert again.json()["promoted"] is None
    assert await statuses(client, "carol") == {3: "waiting"}
    assert len(sent_after_alice(twin)) == 1


async def test_cancelling_a_waiting_entry_promotes_nobody(client):
    await full_with_waiting_list(client)
    response = await cancel(client, 3, "bob")
    assert response.status_code == 200
    assert response.json()["promoted"] is None
    assert await statuses(client, "bob") == {3: "cancelled"}
    assert await statuses(client, "alice") == {3: "confirmed"}
    assert await statuses(client, "carol") == {3: "waiting"}


async def test_cancel_without_a_booking_is_404(client):
    response = await cancel(client, 3, "alice")
    assert response.status_code == 404
    assert response.json()["detail"] == "You have no booking for this workshop"


async def test_waiting_list_of_a_workshop_with_free_seats_is_refused(client):
    response = await wait(client, 1, "bob")
    assert response.status_code == 409
    assert (await client.get("/api/bookings", params={"user": "bob"})).json() == []


async def test_cancelled_learner_cannot_book_or_wait_again(client):
    await book(client, 3, "alice")
    await cancel(client, 3, "alice")
    assert (await book(client, 3, "alice")).status_code == 409
    assert (await wait(client, 3, "alice")).status_code == 409


async def test_booked_learner_cannot_join_the_waiting_list(client):
    await book(client, 3, "alice")
    assert (await wait(client, 3, "alice")).status_code == 409


async def test_unknown_user_and_workshop(client):
    assert (await cancel(client, 3, "nobody")).status_code == 401
    assert (await cancel(client, 99, "alice")).status_code == 404
    assert (await wait(client, 99, "alice")).status_code == 404


async def test_simultaneous_cancels_promote_exactly_one(client, twin):
    await full_with_waiting_list(client)
    results = await asyncio.gather(*[cancel(client, 3, "alice") for _ in range(3)])
    assert [r.status_code for r in results] == [200, 200, 200]
    assert sum(r.json()["promoted"] is not None for r in results) == 1
    assert len(sent_after_alice(twin)) == 1
    assert (await client.get("/api/workshops/3")).json()["seats_remaining"] == 0
