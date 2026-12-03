"""Feedback from the button on every page (Module 12).

The app only stores it. It holds no GitHub token and files nothing: factory/ticket_source.py reads
GET /api/feedback as an organizer and turns the rows into tickets, one ticket per problem.
"""

from typing import Annotated, Any

from pydantic import BaseModel, StringConstraints

from app.db import Database

MAX_TEXT = 2000
MAX_PAGE = 200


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
