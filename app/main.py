from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse
from fastapi.templating import Jinja2Templates

from app import metrics as request_metrics
from app.bookings import BookingError, book_seat
from app.db import Database
from app.feedback import FeedbackIn, add_feedback, list_feedback
from app.logs import log_event
from app.notifications import send_booking_confirmation

templates = Jinja2Templates(directory=Path(__file__).parent / "templates")

WORKSHOP_SQL = """
SELECT w.id, w.title, w.starts_on, w.capacity,
       w.capacity - (SELECT COUNT(*) FROM bookings b
                     WHERE b.workshop_id = w.id AND b.status = 'confirmed')
       AS seats_remaining
FROM workshops w
"""


def create_app(db_path: str = "courseflow.db") -> FastAPI:
    app = FastAPI(title="CourseFlow")
    db = Database(db_path)
    app.state.db = db

    counter = request_metrics.install(app)  # counts and logs every request (a policy file)

    @app.exception_handler(BookingError)
    async def booking_error(request: Request, exc: BookingError):
        return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)

    async def current_user(x_user: str | None = Header(default=None)) -> str:
        user = await db.fetch_one("SELECT id FROM users WHERE id = ?", x_user)
        if user is None:
            raise HTTPException(401, "Send a known user in the X-User header")
        return user["id"]

    @app.get("/healthz")
    async def healthz():
        return {"status": "ok"}

    @app.get("/metrics", response_class=PlainTextResponse)
    async def metrics():
        return PlainTextResponse(counter.render(), media_type="text/plain; version=0.0.4")

    @app.get("/api/workshops")
    async def list_workshops():
        return await db.fetch_all(WORKSHOP_SQL + " ORDER BY w.id")

    # Declared before /api/workshops/{workshop_id}, so the path is not read as an id.
    @app.get("/api/workshops/seats-left")
    async def seats_left():
        rows = await db.fetch_all(WORKSHOP_SQL)
        return {"seats_left": sum(row["seats_remaining"] for row in rows)}

    @app.get("/api/workshops/{workshop_id}")
    async def get_workshop(workshop_id: int):
        workshop = await db.fetch_one(WORKSHOP_SQL + " WHERE w.id = ?", workshop_id)
        if workshop is None:
            raise HTTPException(404, "Workshop not found")
        return workshop

    @app.post("/api/workshops/{workshop_id}/bookings", status_code=201)
    async def create_booking(workshop_id: int, user: str = Depends(current_user)):
        try:
            booking = await book_seat(db, workshop_id, user)
        except BookingError as err:
            log_event(
                "booking_decision",
                workshop_id=workshop_id,
                user=user,
                outcome="rejected",
                reason=err.detail,
            )
            raise
        log_event(
            "booking_decision",
            workshop_id=workshop_id,
            user=user,
            outcome="confirmed",
            booking_id=booking["id"],
        )
        workshop = await db.fetch_one(
            "SELECT title, starts_on FROM workshops WHERE id = ?", workshop_id
        )
        await send_booking_confirmation(booking, workshop)
        return booking

    @app.get("/api/bookings")
    async def list_bookings(user: str):
        if await db.fetch_one("SELECT id FROM users WHERE id = ?", user) is None:
            raise HTTPException(404, "User not found")
        return await db.fetch_all(
            "SELECT b.id, b.workshop_id, w.title AS workshop_title, b.user_id, b.status "
            "FROM bookings b JOIN workshops w ON w.id = b.workshop_id "
            "WHERE b.user_id = ? ORDER BY b.id",
            user,
        )

    # Module 12: the feedback button. Anyone may write; only an organizer may read. The app never
    # files a ticket itself: factory/ticket_source.py reads this list with its own credentials.
    @app.post("/api/feedback", status_code=201)
    async def create_feedback(item: FeedbackIn, x_user: str | None = Header(default=None)):
        known = await db.fetch_one("SELECT id FROM users WHERE id = ?", x_user) if x_user else None
        return {"id": await add_feedback(db, item, known["id"] if known else None)}

    @app.get("/api/feedback")
    async def read_feedback(after: int = 0, x_user: str | None = Header(default=None)):
        user = await db.fetch_one("SELECT id, role FROM users WHERE id = ?", x_user)
        if user is None:
            raise HTTPException(401, "Send a known user in the X-User header")
        if user["role"] != "organizer":
            raise HTTPException(403, "Only an organizer can read feedback")
        return await list_feedback(db, after)

    async def page(request: Request, name: str, **context):
        users = await db.fetch_all("SELECT id, name, role FROM users ORDER BY rowid")
        return templates.TemplateResponse(request, name, {"users": users, **context})

    @app.get("/", response_class=HTMLResponse)
    async def home(request: Request):
        workshops = await db.fetch_all(WORKSHOP_SQL + " ORDER BY w.id")
        return await page(request, "workshops.html", workshops=workshops)

    @app.get("/bookings", response_class=HTMLResponse)
    async def my_bookings(request: Request):
        return await page(request, "bookings.html")

    return app
