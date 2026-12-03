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
