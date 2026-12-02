"""Request counts in the Prometheus text format, with no extra dependency.

One counter: courseflow_http_requests_total{method, route, status}. The route is the template the
request matched (`/api/workshops/{workshop_id}`), or `unmatched`, so the number of series stays
small whatever URLs arrive. The canary analysis divides the 5xx count by the total for the pods of
one release. Each process keeps its own counts, and Prometheus scrapes every pod.
"""

import threading
from collections import Counter

NOT_COUNTED = {"/metrics", "/healthz"}  # the scraper and the probes are not user traffic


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
