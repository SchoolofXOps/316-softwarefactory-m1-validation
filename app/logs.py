import json
import time
from datetime import UTC, datetime


def log_event(event: str, **fields) -> None:
    """Print one JSON object per line to stdout."""
    record = {"ts": datetime.now(UTC).isoformat(), "event": event, **fields}
    print(json.dumps(record), flush=True)


class Timer:
    def __init__(self):
        self.start = time.perf_counter()

    def ms(self) -> float:
        return round((time.perf_counter() - self.start) * 1000, 1)
