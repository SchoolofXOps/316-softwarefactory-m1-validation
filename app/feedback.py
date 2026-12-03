"""Feedback from the button on every page (Module 12).

The app only stores it. It holds no GitHub token and files nothing: factory/ticket_source.py reads
GET /api/feedback as an organizer and turns the rows into tickets, one ticket per problem.
"""

import time
from collections import deque
from collections.abc import Callable, MutableMapping
from typing import Annotated, Any

from pydantic import BaseModel, StringConstraints
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.db import Database

MAX_TEXT = 2000
MAX_PAGE = 200
# Anyone can write here, so what one request or one client may do is bounded.
MAX_BODY = 8192  # bytes: 2000 characters of text plus a page, with room for escapes
PER_CLIENT_PER_HOUR = 10  # reports from one client address
TOTAL_PER_HOUR = 200  # reports from everyone together
WINDOW = 3600.0
MAX_CLIENTS = 10_000  # addresses remembered at once
FEEDBACK_PATH = "/api/feedback"


class RateLimiter:
    """At most `limit` events per `window` seconds for each key, kept in memory. Behind a proxy
    every client may share one address: then the per-client cap is one cap for all of them."""

    def __init__(
        self,
        limit: int,
        window: float = WINDOW,
        now: Callable[[], float] = time.monotonic,
        max_clients: int = MAX_CLIENTS,
    ) -> None:
        self.limit = limit
        self.window = window
        self.now = now
        self.max_clients = max_clients
        self.seen: dict[str, deque[float]] = {}

    def _recent(self, key: str) -> deque[float]:
        stamps = self.seen.get(key)
        if stamps is None:
            stamps = self.seen[key] = deque()
        cutoff = self.now() - self.window
        while stamps and stamps[0] <= cutoff:
            stamps.popleft()
        return stamps

    def _forget_old(self) -> None:
        if len(self.seen) < self.max_clients:
            return
        cutoff = self.now() - self.window
        for key in [k for k, v in self.seen.items() if not v or v[-1] <= cutoff]:
            del self.seen[key]
        while len(self.seen) >= self.max_clients:  # all busy: drop the oldest first seen
            del self.seen[next(iter(self.seen))]

    def allow(self, key: str) -> bool:
        if key not in self.seen:
            self._forget_old()
        stamps = self._recent(key)
        if len(stamps) >= self.limit:
            return False
        stamps.append(self.now())
        return True

    def retry_after(self, key: str) -> int:
        stamps = self._recent(key)
        if len(stamps) < self.limit or not stamps:
            return 0
        return max(1, int(stamps[0] + self.window - self.now()) + 1)


class BodyLimit:
    """Refuses a POST to the feedback endpoint whose body is over MAX_BODY bytes, with 413,
    before anything parses it. It counts the bytes as they arrive, so a body sent without a
    Content-Length is bounded too."""

    def __init__(self, app: ASGIApp, limit: int = MAX_BODY) -> None:
        self.app = app
        self.limit = limit

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] != "POST" or scope["path"] != FEEDBACK_PATH:
            await self.app(scope, receive, send)
            return
        headers: MutableMapping[bytes, bytes] = dict(scope.get("headers") or [])
        declared = headers.get(b"content-length", b"0")
        too_big = declared.isdigit() and int(declared) > self.limit
        held: list[Message] = []
        size = 0
        while not too_big:
            message = await receive()
            held.append(message)
            if message["type"] != "http.request":
                break
            size += len(message.get("body", b""))
            if size > self.limit:
                too_big = True
            elif not message.get("more_body", False):
                break
        if too_big:
            response = JSONResponse({"detail": "Feedback is too long"}, status_code=413)
            await response(scope, receive, send)
            return

        async def replay() -> Message:
            return held.pop(0) if held else await receive()

        await self.app(scope, replay, send)


class FeedbackIn(BaseModel):
    text: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_TEXT)
    ]
    page: Annotated[str, StringConstraints(strip_whitespace=True, max_length=MAX_PAGE)] = "/"


async def add_feedback(db: Database, item: FeedbackIn, user_id: str | None) -> int:
    return await db.execute(
        "INSERT INTO feedback (page, text, user_id) VALUES (?, ?, ?)",
        item.page or "/",
        item.text,
        user_id,
    )


async def list_feedback(db: Database, after: int = 0) -> list[dict[str, Any]]:
    return await db.fetch_all(
        "SELECT id, page, text, user_id, created_at FROM feedback WHERE id > ? ORDER BY id", after
    )
