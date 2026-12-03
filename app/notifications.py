"""Booking confirmation email: one POST to an HTTP email API, retried with an idempotency key."""

import asyncio
import json
import os
import urllib.error
import urllib.request
from typing import Any

from app.logs import log_event

MAX_ATTEMPTS = 3
TIMEOUT_S = 2
MAX_RETRY_AFTER_S = 2


def _post(url: str, payload: dict[str, str], key: str) -> tuple[bool, bool, float]:
    """One call. Returns (ok, retryable, wait_seconds)."""
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode(),
        method="POST",
        headers={"Content-Type": "application/json", "Idempotency-Key": key},
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
            return 200 <= response.status < 300, False, 0
    except urllib.error.HTTPError as err:
        if err.code == 429:
            try:
                wait = float(err.headers.get("Retry-After", 0))
            except ValueError:
                wait = 0
            return False, True, min(max(wait, 0), MAX_RETRY_AFTER_S)
        return False, err.code >= 500, 0
    except (OSError, ValueError):  # cannot connect, timeout, dropped connection
        return False, True, 0


async def send_booking_confirmation(booking: dict[str, Any], workshop: dict[str, Any]) -> bool:
    """Send the confirmation for a saved booking. Never raises; failure is logged."""
    base = os.environ.get("EMAIL_API_URL", "").strip()
    if not base:
        return False
    payload = {
        "to": f"{booking['user_id']}@courseflow.example",
        "subject": f"Booking confirmed: {workshop['title']}",
        "body": f"You are booked for {workshop['title']} on {workshop['starts_on']}.",
    }
    url = f"{base.rstrip('/')}/v1/messages"
    key = f"booking-{booking['id']}"
    for attempt in range(1, MAX_ATTEMPTS + 1):
        ok, retryable, wait = await asyncio.to_thread(_post, url, payload, key)
        if ok:
            return True
        if not retryable:
            break
        if attempt < MAX_ATTEMPTS and wait:
            await asyncio.sleep(wait)
    log_event("notification_failed", booking_id=booking["id"])
    return False
