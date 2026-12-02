import json
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse
from fastapi.templating import Jinja2Templates

from app.bookings import BookingError, book_seat
from app.db import Database
from app.logs import Timer, log_event
from app.metrics import RequestCounter, route_of
from app.notifications import send_booking_confirmation

templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
LIST_CACHE = Path(__file__).parent / ".cache" / "workshops.json"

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

    counter = RequestCounter()
    app.state.metrics = counter

    @app.middleware("http")
    async def log_requests(request: Request, call_next):
        timer = Timer()
        try:
            response = await call_next(request)
        except Exception:
            # An unhandled error still counts and is logged as the 500 the client receives.
            counter.count(request.method, route_of(request), 500)
            log_event(
                "request",
                method=request.method,
                path=request.url.path,
                status=500,
                duration_ms=timer.ms(),
            )
            raise
        counter.count(request.method, route_of(request), response.status_code)
        log_event(
            "request",
            method=request.method,
            path=request.url.path,
            status=response.status_code,
            duration_ms=timer.ms(),
        )
        return response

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
        rows = await db.fetch_all(WORKSHOP_SQL + " ORDER BY w.id")
        # Keep the last list next to the app, so the support team can see what visitors saw.
        LIST_CACHE.parent.mkdir(exist_ok=True)
        LIST_CACHE.write_text(json.dumps(rows))
        return rows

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
