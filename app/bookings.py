from typing import Any

from app.db import Database


class BookingError(Exception):
    def __init__(self, status_code: int, detail: str):
        self.status_code = status_code
        self.detail = detail


def _book_seat(conn: Any, workshop_id: int, user_id: str) -> dict[str, Any]:
    workshop = conn.execute("SELECT * FROM workshops WHERE id = ?", (workshop_id,)).fetchone()
    if workshop is None:
        raise BookingError(404, "Workshop not found")

    already = conn.execute(
        "SELECT id FROM bookings WHERE workshop_id = ? AND user_id = ?", (workshop_id, user_id)
    ).fetchone()
    if already:
        raise BookingError(409, "You already booked this workshop")

    taken = conn.execute(
        "SELECT COUNT(*) AS n FROM bookings WHERE workshop_id = ? AND status = 'confirmed'",
        (workshop_id,),
    ).fetchone()
    if taken["n"] >= workshop["capacity"]:
        raise BookingError(409, "This workshop is full")

    conn.execute(
        "INSERT INTO audit_log (event, workshop_id, user_id) VALUES ('booking_accepted', ?, ?)",
        (workshop_id, user_id),
    )
    cur = conn.execute(
        "INSERT INTO bookings (workshop_id, user_id) VALUES (?, ?)", (workshop_id, user_id)
    )
    return dict(conn.execute("SELECT * FROM bookings WHERE id = ?", (cur.lastrowid,)).fetchone())


def _join_waitlist(conn: Any, workshop_id: int, user_id: str) -> dict[str, Any]:
    workshop = conn.execute("SELECT * FROM workshops WHERE id = ?", (workshop_id,)).fetchone()
    if workshop is None:
        raise BookingError(404, "Workshop not found")
    already = conn.execute(
        "SELECT id FROM bookings WHERE workshop_id = ? AND user_id = ?", (workshop_id, user_id)
    ).fetchone()
    if already:
        raise BookingError(409, "You already have a booking for this workshop")
    taken = conn.execute(
        "SELECT COUNT(*) AS n FROM bookings WHERE workshop_id = ? AND status = 'confirmed'",
        (workshop_id,),
    ).fetchone()
    if taken["n"] < workshop["capacity"]:
        raise BookingError(409, "This workshop has a free seat, book it instead")
    cur = conn.execute(
        "INSERT INTO bookings (workshop_id, user_id, status) VALUES (?, ?, 'waiting')",
        (workshop_id, user_id),
    )
    return dict(conn.execute("SELECT * FROM bookings WHERE id = ?", (cur.lastrowid,)).fetchone())


def _cancel(conn: Any, workshop_id: int, user_id: str) -> dict[str, Any]:
    workshop = conn.execute("SELECT id FROM workshops WHERE id = ?", (workshop_id,)).fetchone()
    if workshop is None:
        raise BookingError(404, "Workshop not found")
    row = conn.execute(
        "SELECT * FROM bookings WHERE workshop_id = ? AND user_id = ?", (workshop_id, user_id)
    ).fetchone()
    if row is None:
        raise BookingError(404, "You have no booking for this workshop")
    if row["status"] == "cancelled":
        return {"booking": dict(row), "promoted": None}

    conn.execute("UPDATE bookings SET status = 'cancelled' WHERE id = ?", (row["id"],))
    promoted = None
    if row["status"] == "confirmed":
        nxt = conn.execute(
            "SELECT id FROM bookings WHERE workshop_id = ? AND status = 'waiting' "
            "ORDER BY id LIMIT 1",
            (workshop_id,),
        ).fetchone()
        if nxt is not None:
            conn.execute("UPDATE bookings SET status = 'confirmed' WHERE id = ?", (nxt["id"],))
            promoted = dict(
                conn.execute("SELECT * FROM bookings WHERE id = ?", (nxt["id"],)).fetchone()
            )
    booking = dict(conn.execute("SELECT * FROM bookings WHERE id = ?", (row["id"],)).fetchone())
    return {"booking": booking, "promoted": promoted}


async def join_waitlist(db: Database, workshop_id: int, user_id: str) -> dict[str, Any]:
    result: dict[str, Any] = await db.transaction(
        lambda conn: _join_waitlist(conn, workshop_id, user_id)
    )
    return result


async def cancel_booking(db: Database, workshop_id: int, user_id: str) -> dict[str, Any]:
    """Cancel and promote the first waiting learner in one write transaction."""
    result: dict[str, Any] = await db.transaction(lambda conn: _cancel(conn, workshop_id, user_id))
    return result


async def book_seat(db: Database, workshop_id: int, user_id: str) -> dict[str, Any]:
    # Check and insert run in one write transaction, so concurrent requests are serialized.
    result: dict[str, Any] = await db.transaction(
        lambda conn: _book_seat(conn, workshop_id, user_id)
    )
    return result
