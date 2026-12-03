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
