import json


def log_lines(capsys):
    out = capsys.readouterr().out
    return [json.loads(line) for line in out.splitlines() if line.startswith("{")]


async def test_each_request_is_logged_as_json(client, capsys):
    await client.get("/healthz")
    lines = log_lines(capsys)
    request = next(line for line in lines if line["event"] == "request")
    assert request["method"] == "GET"
    assert request["path"] == "/healthz"
    assert request["status"] == 200
    assert "duration_ms" in request and "ts" in request


async def test_booking_decisions_are_logged(client, capsys):
    await client.post("/api/workshops/3/bookings", headers={"X-User": "alice"})
    await client.post("/api/workshops/3/bookings", headers={"X-User": "bob"})
    await client.post("/api/workshops/999/bookings", headers={"X-User": "bob"})
    decisions = [d for d in log_lines(capsys) if d["event"] == "booking_decision"]
    assert [(d["user"], d["outcome"]) for d in decisions] == [
        ("alice", "confirmed"),
        ("bob", "rejected"),
        ("bob", "rejected"),
    ]
    assert decisions[0]["workshop_id"] == 3
    assert decisions[1]["reason"] == "This workshop is full"
    assert decisions[2]["reason"] == "Workshop not found"
