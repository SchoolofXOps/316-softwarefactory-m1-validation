#!/usr/bin/env python3
"""stub_upstream.py: a local stand-in for a model API, so the gateway's budgets can be tried
with no API key and no model.

It answers POST /v1/messages in the shape of the Anthropic Messages API, as JSON or, when the
request says "stream": true, as server-sent events. Every answer is the same short text and
reports the same token usage (STUB_INPUT_TOKENS, STUB_OUTPUT_TOKENS), so the gateway's cost for
one request is fixed and a budget runs out after a number of requests you can work out. It never
calls anything. It keeps a count of the requests it answered (GET /count), so you can see that a
request the gateway refused never reached it.

POST /v1/messages/count_tokens answers with the input token number. Anything else is 404.
Standard library only.
"""

import json
import os
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

INPUT = int(os.environ.get("STUB_INPUT_TOKENS", "1000"))
OUTPUT = int(os.environ.get("STUB_OUTPUT_TOKENS", "200"))
TEXT = "Stub answer: nothing was done."
COUNT = {"messages": 0}
LOCK = threading.Lock()


def message(model):
    return {
        # A new id for every answer: the gateway logs spend per response id, and a repeated id
        # would be logged once.
        "id": f"msg_stub_{uuid.uuid4().hex[:16]}",
        "type": "message",
        "role": "assistant",
        "model": model,
        "content": [{"type": "text", "text": TEXT}],
        "stop_reason": "end_turn",
        "stop_sequence": None,
        "usage": {"input_tokens": INPUT, "output_tokens": OUTPUT},
    }


def events(model):
    start = message(model)
    start["content"] = []
    start["usage"] = {"input_tokens": INPUT, "output_tokens": 1}
    start["stop_reason"] = None
    yield "message_start", {"type": "message_start", "message": start}
    yield "content_block_start", {
        "type": "content_block_start",
        "index": 0,
        "content_block": {"type": "text", "text": ""},
    }
    yield "content_block_delta", {
        "type": "content_block_delta",
        "index": 0,
        "delta": {"type": "text_delta", "text": TEXT},
    }
    yield "content_block_stop", {"type": "content_block_stop", "index": 0}
    yield "message_delta", {
        "type": "message_delta",
        "delta": {"stop_reason": "end_turn", "stop_sequence": None},
        "usage": {"output_tokens": OUTPUT},
    }
    yield "message_stop", {"type": "message_stop"}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # no request log: nothing here needs keeping
        pass

    def send(self, code, body):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/count":
            self.send(200, dict(COUNT))
        else:
            self.send(404, {"error": "not found"})

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        try:
            request = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            self.send(400, {"type": "error", "error": {"type": "invalid_request_error"}})
            return
        path = self.path.split("?")[0]
        if path == "/v1/messages/count_tokens":
            self.send(200, {"input_tokens": INPUT})
            return
        if path != "/v1/messages":
            self.send(404, {"type": "error", "error": {"type": "not_found_error"}})
            return
        with LOCK:
            COUNT["messages"] += 1
        model = str(request.get("model") or "stub-model")
        if not request.get("stream"):
            self.send(200, message(model))
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        for name, data in events(model):
            self.wfile.write(f"event: {name}\ndata: {json.dumps(data)}\n\n".encode())
            self.wfile.flush()


def serve(port=8080, host="0.0.0.0"):
    server = ThreadingHTTPServer((host, port), Handler)
    return server


if __name__ == "__main__":
    serve(int(os.environ.get("STUB_PORT", "8080"))).serve_forever()
