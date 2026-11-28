from app.db import Database, Transaction


class BookingError(Exception):
    def __init__(self, status_code: int, detail: str):
        self.status_code = status_code
        self.detail = detail


async def book_seat(db: Database, workshop_id: int, user_id: str) -> dict:
    # Check and insert run in one write transaction, so concurrent requests are serialized.
    return await db.transaction(lambda tx: _book_seat(tx, workshop_id, user_id))


def _book_seat(tx: Transaction, workshop_id: int, user_id: str) -> dict:
    workshop = tx.fetch_one("SELECT * FROM workshops WHERE id = ?", workshop_id)
    if workshop is None:
        raise BookingError(404, "Workshop not found")

    already = tx.fetch_one(
        "SELECT id FROM bookings WHERE workshop_id = ? AND user_id = ?", workshop_id, user_id
    )
    if already:
        raise BookingError(409, "You already booked this workshop")

    taken = tx.fetch_one(
        "SELECT COUNT(*) AS n FROM bookings WHERE workshop_id = ? AND status = 'confirmed'",
        workshop_id,
    )
    if taken["n"] >= workshop["capacity"]:
        raise BookingError(409, "This workshop is full")

    tx.execute(
        "INSERT INTO audit_log (event, workshop_id, user_id) VALUES ('booking_accepted', ?, ?)",
        workshop_id,
        user_id,
    )
    booking_id = tx.execute(
        "INSERT INTO bookings (workshop_id, user_id) VALUES (?, ?)", workshop_id, user_id
    )
    return tx.fetch_one("SELECT * FROM bookings WHERE id = ?", booking_id)
