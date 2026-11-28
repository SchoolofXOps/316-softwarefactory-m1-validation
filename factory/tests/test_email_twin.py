"""The email twin behaves like the part of an email API that the booking flow depends on.

A twin is not a mock that returns what a test wrote in advance. It keeps state (what was sent, which
idempotency keys it has seen) and it can be made to fail the ways the real service fails: down,
slow, rate limited, and the nasty one, where it accepts the message and then loses the reply.
"""

import json
import time
import urllib.error
import urllib.request

import pytest

from twin.email_twin import EmailTwin


@pytest.fixture
def twin():
    t = EmailTwin().start()
    yield t
    t.stop()


def call(url, method="GET", body=None, headers=None, timeout=5):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, dict(resp.headers), json.loads(resp.read() or b"null")
    except urllib.error.HTTPError as err:
        return err.code, dict(err.headers), json.loads(err.read() or b"null")


MSG = {"to": "alice@example.test", "subject": "Booked", "body": "You have a seat."}


def send(twin, key=None, body=MSG, **kw):
    headers = {"Idempotency-Key": key} if key else {}
    return call(f"{twin.url}/v1/messages", "POST", body, headers, **kw)


def test_a_send_is_accepted_and_recorded(twin):
    status, _, body = send(twin, key="k1")
    assert status == 202
    assert body["id"] and body["status"] == "queued"
    assert [m["to"] for m in twin.sent] == ["alice@example.test"]


def test_a_message_without_a_recipient_is_refused_and_not_recorded(twin):
    status, _, _ = send(twin, key="k1", body={"subject": "x", "body": "y"})
    assert status == 400
    assert twin.sent == []


def test_the_same_key_and_body_is_a_replay_not_a_second_message(twin):
    first = send(twin, key="k1")
    second = send(twin, key="k1")
    assert first[0] == 202
    assert second[0] == 200
    assert second[1].get("Idempotent-Replayed") == "true"
    assert second[2]["id"] == first[2]["id"]
    assert len(twin.sent) == 1


def test_the_same_key_with_a_different_body_is_a_conflict(twin):
    send(twin, key="k1")
    status, _, _ = send(twin, key="k1", body={**MSG, "to": "bob@example.test"})
    assert status == 422
    assert len(twin.sent) == 1


def test_without_a_key_every_send_is_a_new_message(twin):
    send(twin)
    send(twin)
    assert len(twin.sent) == 2


def test_down_returns_503_and_records_nothing_until_it_is_cleared(twin):
    twin.set_faults(down=True)
    status, _, _ = send(twin, key="k1")
    assert status == 503 and twin.sent == []
    twin.set_faults(down=False)
    assert send(twin, key="k1")[0] == 202
    assert len(twin.sent) == 1


def test_fail_next_fails_that_many_sends_then_recovers(twin):
    twin.set_faults(fail_next=2)
    assert [send(twin, key="k1")[0] for _ in range(3)] == [500, 500, 202]
    assert len(twin.sent) == 1


def test_a_lost_reply_records_the_message_but_answers_with_an_error(twin):
    twin.set_faults(lose_reply_next=1)
    first = send(twin, key="k1")
    assert first[0] == 500
    assert len(twin.sent) == 1  # the service did the work
    second = send(twin, key="k1")  # the client retries with the same key
    assert second[0] == 200 and second[1].get("Idempotent-Replayed") == "true"
    assert len(twin.sent) == 1  # and there is still one message


def test_a_lost_reply_without_a_key_means_a_duplicate_on_retry(twin):
    twin.set_faults(lose_reply_next=1)
    send(twin)
    send(twin)
    assert len(twin.sent) == 2


def test_latency_delays_the_answer(twin):
    twin.set_faults(latency_ms=300)
    start = time.monotonic()
    assert send(twin, key="k1")[0] == 202
    assert time.monotonic() - start >= 0.3


def test_a_client_timeout_shorter_than_the_latency_still_leaves_the_message_recorded(twin):
    twin.set_faults(latency_ms=600, record_before_delay=True)
    with pytest.raises(OSError):  # a socket timeout
        send(twin, key="k1", timeout=0.2)
    time.sleep(0.8)
    assert len(twin.sent) == 1


def test_rate_limit_answers_429_with_retry_after_after_the_allowed_sends(twin):
    twin.set_faults(rate_limit_max=2, rate_limit_window_s=2)
    assert [send(twin, key=f"k{i}")[0] for i in range(2)] == [202, 202]
    status, headers, _ = send(twin, key="k3")
    assert status == 429
    assert int(headers["Retry-After"]) >= 1
    assert len(twin.sent) == 2


def test_a_replay_does_not_count_against_the_rate_limit(twin):
    twin.set_faults(rate_limit_max=1, rate_limit_window_s=5)
    send(twin, key="k1")
    assert send(twin, key="k1")[0] == 200


def test_the_rate_limit_lifts_after_the_window(twin):
    twin.set_faults(rate_limit_max=1, rate_limit_window_s=1)
    send(twin, key="k1")
    assert send(twin, key="k2")[0] == 429
    time.sleep(1.1)
    assert send(twin, key="k2")[0] == 202


def test_the_control_api_works_over_http_so_a_scenario_in_another_process_can_use_it(twin):
    assert call(f"{twin.url}/_twin/faults", "POST", {"fail_next": 1})[0] == 200
    assert send(twin, key="k1")[0] == 500
    send(twin, key="k1")
    status, _, state = call(f"{twin.url}/_twin/state")
    assert status == 200
    assert len(state["sent"]) == 1
    assert state["attempts"] == 2
    assert call(f"{twin.url}/_twin/reset", "POST", {})[0] == 200
    assert call(f"{twin.url}/_twin/state")[2]["sent"] == []


def test_the_control_api_is_not_a_send(twin):
    send(twin, key="k1")
    call(f"{twin.url}/_twin/state")
    assert len(twin.sent) == 1


def test_unknown_paths_are_404(twin):
    assert call(f"{twin.url}/v1/other", "POST", {})[0] == 404
