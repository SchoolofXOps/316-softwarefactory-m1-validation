from app.db import Database


class BookingError(Exception):
    def __init__(self, status_code: int, detail: str):
        self.status_code = status_code
        self.detail = detail


def _book_seat(conn, workshop_id: int, user_id: str) -> dict:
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


async def book_seat(db: Database, workshop_id: int, user_id: str) -> dict:
    # Check and insert run in one write transaction, so concurrent requests are serialized.
    return await db.transaction(lambda conn: _book_seat(conn, workshop_id, user_id))


def _join_waiting_list(conn, workshop_id: int, user_id: str) -> dict:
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
        raise BookingError(409, "This workshop still has free seats; book one")
    cur = conn.execute(
        "INSERT INTO bookings (workshop_id, user_id, status) VALUES (?, ?, 'waiting')",
        (workshop_id, user_id),
    )
    return dict(conn.execute("SELECT * FROM bookings WHERE id = ?", (cur.lastrowid,)).fetchone())


async def join_waiting_list(db: Database, workshop_id: int, user_id: str) -> dict:
    return await db.transaction(lambda conn: _join_waiting_list(conn, workshop_id, user_id))


def _cancel_booking(conn, workshop_id: int, user_id: str) -> dict:
    workshop = conn.execute("SELECT * FROM workshops WHERE id = ?", (workshop_id,)).fetchone()
    if workshop is None:
        raise BookingError(404, "Workshop not found")
    mine = conn.execute(
        "SELECT * FROM bookings WHERE workshop_id = ? AND user_id = ?", (workshop_id, user_id)
    ).fetchone()
    if mine is None:
        raise BookingError(404, "You have no booking for this workshop")
    if mine["status"] == "cancelled":
        return {"booking": dict(mine), "promoted": None}
    conn.execute("UPDATE bookings SET status = 'cancelled' WHERE id = ?", (mine["id"],))
    conn.execute(
        "INSERT INTO audit_log (event, workshop_id, user_id) VALUES ('booking_cancelled', ?, ?)",
        (workshop_id, user_id),
    )
    promoted = None
    if mine["status"] == "confirmed":
        nxt = conn.execute(
            "SELECT id FROM bookings WHERE workshop_id = ? AND status = 'waiting' "
            "ORDER BY id LIMIT 1",
            (workshop_id,),
        ).fetchone()
        if nxt is not None:
            conn.execute("UPDATE bookings SET status = 'confirmed' WHERE id = ?", (nxt["id"],))
            row = conn.execute("SELECT * FROM bookings WHERE id = ?", (nxt["id"],)).fetchone()
            promoted = dict(row)
            conn.execute(
                "INSERT INTO audit_log (event, workshop_id, user_id) "
                "VALUES ('booking_promoted', ?, ?)",
                (workshop_id, promoted["user_id"]),
            )
    cancelled = dict(conn.execute("SELECT * FROM bookings WHERE id = ?", (mine["id"],)).fetchone())
    return {"booking": cancelled, "promoted": promoted}


async def cancel_booking(db: Database, workshop_id: int, user_id: str) -> dict:
    # Cancel and promotion share one write transaction, so repeats and races see one outcome.
    return await db.transaction(lambda conn: _cancel_booking(conn, workshop_id, user_id))
