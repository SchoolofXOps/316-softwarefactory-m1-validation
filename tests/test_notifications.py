import importlib.util
import json
import time
import urllib.request
from pathlib import Path

import pytest

from app import notifications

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


async def test_booking_sends_one_confirmation_email(client, twin):
    response = await book(client, 1, "alice")
    assert response.status_code == 201
    sent = twin.state()["sent"]
    assert len(sent) == 1
    assert sent[0]["to"] == "alice@courseflow.example"
    assert "Booking confirmed: " in sent[0]["subject"]
    assert sent[0]["key"] == f"booking-{response.json()['id']}"


async def test_failed_sends_are_retried_until_one_message_exists(client, twin):
    twin.set_faults(fail_next=2)
    assert (await book(client, 1, "alice")).status_code == 201
    assert len(twin.state()["sent"]) == 1


async def test_a_lost_reply_does_not_create_a_second_message(client, twin):
    twin.set_faults(lose_reply_next=1)
    assert (await book(client, 1, "alice")).status_code == 201
    assert len(twin.state()["sent"]) == 1


async def test_email_service_down_still_confirms_the_booking(client, twin, capsys):
    twin.set_faults(down=True)
    response = await book(client, 1, "alice")
    assert response.status_code == 201
    listed = await client.get("/api/bookings", params={"user": "alice"})
    assert len(listed.json()) == 1
    assert twin.state()["sent"] == []
    assert twin.state()["attempts"] == 3
    lines = [json.loads(x) for x in capsys.readouterr().out.splitlines() if x.startswith("{")]
    failed = [x for x in lines if x["event"] == "notification_failed"]
    assert failed and failed[0]["booking_id"] == response.json()["id"]


async def test_refused_booking_sends_no_email(client, twin):
    await book(client, 3, "alice")
    assert (await book(client, 3, "bob")).status_code == 409
    assert (await book(client, 999, "bob")).status_code == 404
    assert len(twin.state()["sent"]) == 1


async def test_no_call_is_made_without_email_api_url(client, monkeypatch):
    monkeypatch.delenv("EMAIL_API_URL", raising=False)

    def boom(*args, **kwargs):
        raise AssertionError("network call made")

    monkeypatch.setattr(urllib.request, "urlopen", boom)
    assert (await book(client, 1, "alice")).status_code == 201


async def test_rate_limited_send_waits_retry_after_then_retries(client, twin, monkeypatch):
    twin.set_faults(rate_limit_max=1, rate_limit_window_s=1)
    await book(client, 1, "alice")
    waits = []

    async def fake_sleep(seconds):
        waits.append(seconds)
        time.sleep(1.1)

    monkeypatch.setattr(notifications.asyncio, "sleep", fake_sleep)
    assert (await book(client, 1, "bob")).status_code == 201
    assert waits == [1]
    assert len(twin.state()["sent"]) == 2
