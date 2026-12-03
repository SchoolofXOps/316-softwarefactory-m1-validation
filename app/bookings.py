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


def _join_waitlist(conn, workshop_id: int, user_id: str) -> dict:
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
    if taken["n"] < workshop["capacity"]:
        raise BookingError(409, "This workshop has a free seat: book it instead")
    cur = conn.execute(
        "INSERT INTO bookings (workshop_id, user_id, status) VALUES (?, ?, 'waiting')",
        (workshop_id, user_id),
    )
    return dict(conn.execute("SELECT * FROM bookings WHERE id = ?", (cur.lastrowid,)).fetchone())


async def join_waitlist(db: Database, workshop_id: int, user_id: str) -> dict:
    return await db.transaction(lambda conn: _join_waitlist(conn, workshop_id, user_id))


def _cancel_booking(conn, workshop_id: int, user_id: str) -> dict:
    mine = conn.execute(
        "SELECT * FROM bookings WHERE workshop_id = ? AND user_id = ? ORDER BY id LIMIT 1",
        (workshop_id, user_id),
    ).fetchone()
    if mine is None:
        raise BookingError(404, "You have no booking for this workshop")
    conn.execute("UPDATE bookings SET status = 'cancelled' WHERE id = ?", (mine["id"],))
    conn.execute(
        "INSERT INTO audit_log (event, workshop_id, user_id) VALUES ('booking_cancelled', ?, ?)",
        (workshop_id, user_id),
    )
    promoted = None
    if mine["status"] != "waiting":  # a seat was freed: pass it on
        nxt = conn.execute(
            "SELECT id FROM bookings WHERE workshop_id = ? AND status = 'waiting' "
            "ORDER BY id LIMIT 1",
            (workshop_id,),
        ).fetchone()
        if nxt is not None:
            conn.execute("UPDATE bookings SET status = 'confirmed' WHERE id = ?", (nxt["id"],))
            row = conn.execute("SELECT * FROM bookings WHERE id = ?", (nxt["id"],)).fetchone()
            conn.execute(
                "INSERT INTO audit_log (event, workshop_id, user_id) "
                "VALUES ('waitlist_promoted', ?, ?)",
                (workshop_id, row["user_id"]),
            )
            promoted = dict(row)
    booking = conn.execute("SELECT * FROM bookings WHERE id = ?", (mine["id"],)).fetchone()
    return {"booking": dict(booking), "promoted": promoted}


async def cancel_booking(db: Database, workshop_id: int, user_id: str) -> dict:
    return await db.transaction(lambda conn: _cancel_booking(conn, workshop_id, user_id))
