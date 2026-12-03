"""Module 12: the feedback button. The app keeps feedback in its own table and never talks to
GitHub. factory/ticket_source.py reads it from GET /api/feedback and files the tickets."""

import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


async def test_feedback_is_stored_and_listed_for_an_organizer(client):
    r = await client.post(
        "/api/feedback", json={"text": "No date on my bookings", "page": "/bookings"},
        headers={"X-User": "alice"},
    )  # fmt: skip
    assert r.status_code == 201
    assert isinstance(r.json()["id"], int)
    r = await client.get("/api/feedback", headers={"X-User": "olivia"})
    assert r.status_code == 200
    [row] = r.json()
    assert row["text"] == "No date on my bookings" and row["page"] == "/bookings"
    assert row["user_id"] == "alice" and row["created_at"]


async def test_feedback_without_a_user_is_accepted(client):
    r = await client.post("/api/feedback", json={"text": "hello", "page": "/"})
    assert r.status_code == 201
    r = await client.get("/api/feedback", headers={"X-User": "olivia"})
    assert r.json()[0]["user_id"] is None


async def test_only_an_organizer_can_read_feedback(client):
    await client.post("/api/feedback", json={"text": "hello", "page": "/"})
    assert (await client.get("/api/feedback")).status_code == 401
    assert (await client.get("/api/feedback", headers={"X-User": "alice"})).status_code == 403


async def test_empty_or_oversized_feedback_is_refused(client):
    for text in ("", "   ", "x" * 2001):
        r = await client.post("/api/feedback", json={"text": text, "page": "/"})
        assert r.status_code == 422, text[:10]
    r = await client.post("/api/feedback", json={"text": "ok", "page": "/" + "p" * 300})
    assert r.status_code == 422


async def test_feedback_after_an_id_lists_only_newer_rows(client):
    for text in ("one", "two", "three"):
        await client.post("/api/feedback", json={"text": text, "page": "/"})
    r = await client.get("/api/feedback?after=1", headers={"X-User": "olivia"})
    assert [row["text"] for row in r.json()] == ["two", "three"]


async def test_every_page_has_the_feedback_button(client):
    for path in ("/", "/bookings"):
        r = await client.get(path)
        assert 'id="feedback-button"' in r.text
        assert "/api/feedback" in r.text


def test_the_feedback_write_lives_in_its_own_module_and_the_architecture_lint_allows_it():
    import subprocess
    import sys

    assert "INSERT INTO feedback" in (ROOT / "app" / "feedback.py").read_text()
    assert "INSERT INTO feedback" not in (ROOT / "app" / "main.py").read_text()
    done = subprocess.run(
        [sys.executable, str(ROOT / "factory" / "lint_arch.py"), str(ROOT / "app")],
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    assert done.returncode == 0, done.stdout


def test_the_schema_change_is_a_new_migration_and_the_same_table_in_schema():
    migration = ROOT / "migrations" / "0002_feedback.sql"
    assert migration.is_file()
    conn = sqlite3.connect(":memory:")
    conn.executescript((ROOT / "migrations" / "0001_initial.sql").read_text())
    conn.executescript(migration.read_text())
    from_migrations = conn.execute("PRAGMA table_info(feedback)").fetchall()
    conn = sqlite3.connect(":memory:")
    from app.db import SCHEMA

    conn.executescript(SCHEMA)
    assert conn.execute("PRAGMA table_info(feedback)").fetchall() == from_migrations


# --- security: size and rate limits on the one endpoint anyone can write to ---------------------


async def test_h2_a_megabyte_body_is_refused_with_413_before_it_is_parsed(client):
    body = '{"text": "' + "x" * (1024 * 1024) + '", "page": "/"}'
    r = await client.post(
        "/api/feedback", content=body, headers={"Content-Type": "application/json"}
    )
    assert r.status_code == 413
    assert (await client.get("/api/feedback", headers={"X-User": "olivia"})).json() == []


async def test_h2_a_body_without_a_length_is_counted_as_it_arrives(client):
    async def chunks():
        for _ in range(64):
            yield b'{"text": "' + b"x" * 1000 + b'"}'

    r = await client.post(
        "/api/feedback", content=chunks(), headers={"Content-Type": "application/json"}
    )
    assert r.status_code == 413


async def test_h2_a_normal_report_is_well_under_the_limit(client):
    r = await client.post("/api/feedback", json={"text": "x" * 2000, "page": "/" + "p" * 190})
    assert r.status_code == 201


async def test_h2_one_client_may_send_a_few_reports_an_hour_and_then_gets_429(client):
    from app import feedback

    codes = [
        (await client.post("/api/feedback", json={"text": f"report {i}"})).status_code
        for i in range(feedback.PER_CLIENT_PER_HOUR + 3)
    ]
    assert codes[: feedback.PER_CLIENT_PER_HOUR] == [201] * feedback.PER_CLIENT_PER_HOUR
    assert codes[feedback.PER_CLIENT_PER_HOUR :] == [429] * 3
    r = await client.post("/api/feedback", json={"text": "once more"})
    assert r.status_code == 429 and int(r.headers["Retry-After"]) > 0
    rows = (await client.get("/api/feedback", headers={"X-User": "olivia"})).json()
    assert len(rows) == feedback.PER_CLIENT_PER_HOUR  # refused reports are not stored


def test_h2_the_limiter_is_per_client_and_forgets_after_the_window():
    from app.feedback import RateLimiter

    clock = [1000.0]
    limiter = RateLimiter(limit=2, window=3600, now=lambda: clock[0])
    assert [limiter.allow("a"), limiter.allow("a"), limiter.allow("a")] == [True, True, False]
    assert limiter.allow("b") is True  # another client has its own allowance
    assert limiter.retry_after("a") > 0
    clock[0] += 3601
    assert limiter.allow("a") is True


def test_h2_the_limiter_does_not_grow_without_bound():
    from app.feedback import RateLimiter

    limiter = RateLimiter(limit=1, window=3600, now=lambda: 0.0, max_clients=100)
    for n in range(1000):
        limiter.allow(f"client-{n}")
    assert len(limiter.seen) <= 100


async def test_h2_all_clients_together_have_an_hourly_cap_too(app, client):
    from app import feedback

    limiter = app.state.feedback_total
    assert limiter.limit == feedback.TOTAL_PER_HOUR
    limiter.limit = 2
    codes = [
        (await client.post("/api/feedback", json={"text": f"r{i}"})).status_code for i in range(4)
    ]
    assert codes == [201, 201, 429, 429]


async def test_l6_the_page_says_that_feedback_may_be_published(client):
    r = await client.get("/")
    assert "Feedback may be published as a public ticket" in r.text
    assert "Do not include personal details" in r.text
