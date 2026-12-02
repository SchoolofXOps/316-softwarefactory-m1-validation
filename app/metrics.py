"""Request counts in the Prometheus text format, with no extra dependency.

One counter: courseflow_http_requests_total{method, route, status}. The route is the template the
request matched (`/api/workshops/{workshop_id}`), or `unmatched`, and the method is one of a fixed
set or `other`, so the number of series stays small whatever requests arrive. The canary analysis
divides the 5xx count by the total for the pods of one release. Each process keeps its own counts,
and Prometheus scrapes every pod.

This file and logs.py are policy files (factory/protected_paths.py): the release reports its own
success rate, here and in its request log, so a change to them is a person's change. The
middleware that counts and logs every request lives here for that reason, not in main.py.
"""

import threading
from collections import Counter

from fastapi import FastAPI, Request

from app.logs import Timer, log_event

NOT_COUNTED = {"/metrics", "/healthz"}  # the scraper and the probes are not user traffic
METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}


def route_of(request) -> str:
    route = request.scope.get("route")
    return getattr(route, "path", None) or "unmatched"


def _escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


class RequestCounter:
    def __init__(self):
        self._lock = threading.Lock()
        self._counts: Counter = Counter()

    def count(self, method: str, route: str, status: int) -> None:
        if route in NOT_COUNTED:
            return
        if method not in METHODS:  # the client chooses the method: a bounded label set
            method = "other"
        with self._lock:
            self._counts[(method, route, str(status))] += 1

    def render(self) -> str:
        lines = [
            "# HELP courseflow_http_requests_total HTTP requests served, by route and status.",
            "# TYPE courseflow_http_requests_total counter",
        ]
        with self._lock:
            items = sorted(self._counts.items())
        for (method, route, status), value in items:
            labels = f'method="{_escape(method)}",route="{_escape(route)}",status="{status}"'
            lines.append(f"courseflow_http_requests_total{{{labels}}} {value}")
        return "\n".join(lines) + "\n"


def install(app: FastAPI) -> RequestCounter:
    """Count and log every request of `app`, and return the counter that /metrics renders.

    An unhandled error still counts and is logged as the 500 the client receives.
    """
    counter = RequestCounter()
    app.state.metrics = counter

    @app.middleware("http")
    async def log_requests(request: Request, call_next):
        timer = Timer()
        try:
            response = await call_next(request)
        except Exception:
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

    return counter
