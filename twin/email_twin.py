#!/usr/bin/env python3
"""email_twin.py: a behavioural twin of the email API that CourseFlow calls.

A twin is a small program that behaves like the real service in the ways your code depends on, and
that you can make misbehave on purpose. It is not a canned response: it keeps state (what was sent,
which idempotency keys it has seen) and answers from that state.

The API (the part of an email service that booking confirmations use):

  POST /v1/messages            body {"to", "subject", "body"}; optional header Idempotency-Key
      202 {"id", "status": "queued"}   accepted and recorded
      200 + Idempotent-Replayed: true   the same key and the same body was seen before: the first
                                        answer's id again, nothing recorded twice
      400                               no recipient
      422                               the same key with a different body
      429 + Retry-After                 over the rate limit (a replay never counts)
      500 / 503                         injected failures

Control API (for tests and scenarios; the real service has none of this):

  GET  /_twin/state    {"sent": [...], "attempts": N, "faults": {...}}
  POST /_twin/faults   set faults (JSON object, see FAULTS)
  POST /_twin/reset    forget everything, clear faults

Faults:
  down                  every send answers 503
  fail_next N           the next N sends answer 500 and record nothing
  lose_reply_next N     the next N sends are recorded, then answer 500 (the reply is lost)
  latency_ms N          wait N ms before answering
  record_before_delay   with latency: record first, then wait (a client that gives up still sent it)
  rate_limit_max N, rate_limit_window_s S   at most N new messages per S seconds, then 429

Usage:  uv run python twin/email_twin.py [--port 8025]      (prints the URL and waits)
Standard library only.
"""

import argparse
import json
import math
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

FAULTS = {
    "down": False,
    "fail_next": 0,
    "lose_reply_next": 0,
    "latency_ms": 0,
    "record_before_delay": False,
    "rate_limit_max": 0,
    "rate_limit_window_s": 60,
}


class EmailTwin:
    def __init__(self, host="127.0.0.1", port=0):
        self._lock = threading.Lock()
        self._host, self._port = host, port
        self._server = None
        self._thread = None
        self.reset()

    # --- state ------------------------------------------------------------------------------
    def reset(self):
        with self._lock:
            self.sent = []
            self.attempts = 0
            self._by_key = {}
            self._accepted_at = []
            self.faults = dict(FAULTS)

    def set_faults(self, **faults):
        with self._lock:
            unknown = set(faults) - set(FAULTS)
            if unknown:
                raise ValueError(f"unknown faults: {sorted(unknown)}")
            self.faults.update(faults)

    def state(self):
        with self._lock:
            return {"sent": list(self.sent), "attempts": self.attempts, "faults": dict(self.faults)}

    # --- the send ---------------------------------------------------------------------------
    def handle_send(self, body, key):
        """Return (status, headers, json_body) for one POST /v1/messages."""
        with self._lock:
            self.attempts += 1
            faults = dict(self.faults)
        delay = faults["latency_ms"] / 1000

        if faults["down"]:
            self._sleep(delay)
            return 503, {}, {"error": "service unavailable"}
        if faults["fail_next"] > 0:
            with self._lock:
                self.faults["fail_next"] -= 1
            self._sleep(delay)
            return 500, {}, {"error": "internal error"}

        if not isinstance(body, dict) or not body.get("to"):
            return 400, {}, {"error": "to is required"}

        with self._lock:
            if key and key in self._by_key:
                seen = self._by_key[key]
                if seen["fingerprint"] != _fingerprint(body):
                    return 422, {}, {"error": "idempotency key reused with a different body"}
                replay = (200, {"Idempotent-Replayed": "true"}, seen["answer"])
            else:
                replay = None
                wait = self._rate_limited()
                if wait:
                    return 429, {"Retry-After": str(wait)}, {"error": "rate limited"}
                answer = {"id": f"msg_{uuid.uuid4().hex[:12]}", "status": "queued"}
                self.sent.append(
                    {
                        **{k: body.get(k) for k in ("to", "subject", "body")},
                        "id": answer["id"],
                        "key": key,
                    }
                )
                self._accepted_at.append(time.monotonic())
                if key:
                    self._by_key[key] = {"fingerprint": _fingerprint(body), "answer": answer}
                lose = self.faults["lose_reply_next"] > 0
                if lose:
                    self.faults["lose_reply_next"] -= 1
        if replay:
            self._sleep(delay)
            return replay
        self._sleep(delay)
        if lose:
            return 500, {}, {"error": "internal error"}
        return 202, {}, answer

    def _rate_limited(self):
        """Seconds to wait if the limit is hit (caller holds the lock), else 0."""
        limit, window = self.faults["rate_limit_max"], self.faults["rate_limit_window_s"]
        if not limit:
            return 0
        now = time.monotonic()
        self._accepted_at = [t for t in self._accepted_at if now - t < window]
        if len(self._accepted_at) < limit:
            return 0
        return max(1, math.ceil(window - (now - self._accepted_at[0])))

    @staticmethod
    def _sleep(seconds):
        if seconds > 0:
            time.sleep(seconds)

    # --- the server -------------------------------------------------------------------------
    def start(self):
        twin = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):  # keep test output quiet
                pass

            def _reply(self, status, headers, payload):
                data = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                for name, value in headers.items():
                    self.send_header(name, value)
                self.end_headers()
                try:
                    self.wfile.write(data)
                except (BrokenPipeError, ConnectionResetError):
                    pass  # the client gave up (a timeout); the message is still recorded

            def _json(self):
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                try:
                    return json.loads(raw) if raw else {}
                except ValueError:
                    return None

            def do_GET(self):
                if self.path == "/_twin/state":
                    return self._reply(200, {}, twin.state())
                self._reply(404, {}, {"error": "not found"})

            def do_POST(self):
                body = self._json()
                if self.path == "/v1/messages":
                    if faults_record_first(twin) and body and body.get("to"):
                        return self._send_recording_first(body)
                    status, headers, payload = twin.handle_send(
                        body, self.headers.get("Idempotency-Key")
                    )
                    return self._reply(status, headers, payload)
                if self.path == "/_twin/faults":
                    try:
                        twin.set_faults(**(body or {}))
                    except ValueError as err:
                        return self._reply(400, {}, {"error": str(err)})
                    return self._reply(200, {}, twin.state()["faults"])
                if self.path == "/_twin/reset":
                    twin.reset()
                    return self._reply(200, {}, {"status": "reset"})
                self._reply(404, {}, {"error": "not found"})

            def _send_recording_first(self, body):
                # Record, then wait: the client may have timed out, the message is still sent.
                delay = twin.faults["latency_ms"]
                twin.set_faults(latency_ms=0)
                result = twin.handle_send(body, self.headers.get("Idempotency-Key"))
                twin.set_faults(latency_ms=delay)
                time.sleep(delay / 1000)
                self._reply(*result)

        self._server = ThreadingHTTPServer((self._host, self._port), Handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    @property
    def url(self):
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}"

    def stop(self):
        if self._server:
            self._server.shutdown()
            self._server.server_close()
            self._server = None


def faults_record_first(twin):
    return twin.faults["record_before_delay"] and twin.faults["latency_ms"] > 0


def _fingerprint(body):
    return json.dumps({k: body.get(k) for k in ("to", "subject", "body")}, sort_keys=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=8025)
    args = parser.parse_args()
    twin = EmailTwin(port=args.port).start()
    print(f"email twin listening on {twin.url}", flush=True)
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        twin.stop()


if __name__ == "__main__":
    main()
