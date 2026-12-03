-- 0002_feedback.sql
-- Module 12: what people write with the feedback button. The app keeps it here and never talks
-- to GitHub; factory/ticket_source.py reads it from GET /api/feedback and files the tickets.
CREATE TABLE IF NOT EXISTS feedback (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    page TEXT NOT NULL,
    text TEXT NOT NULL,
    user_id TEXT REFERENCES users(id),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
