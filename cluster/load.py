"""load.py: steady traffic to CourseFlow inside the cluster, so the analysis has data.

Runs in a pod (cluster/load.sh start). Sends about RATE requests a second, spread over the pages
a visitor uses: the workshop list (as the browser UI's script calls it), one workshop, the home
page. Every 10 seconds it prints one line with what it sent and the status codes it got back.
Standard library only.
"""

import os
import random
import threading
import time
import urllib.error
import urllib.request
from collections import Counter

TARGET = os.environ.get("TARGET", "http://courseflow.courseflow.svc")
RATE = float(os.environ.get("RATE", "20"))
WORKERS = 8
PATHS = [
    ("/api/workshops", 4),
    ("/api/workshops/1", 2),
    ("/api/workshops/2", 1),
    ("/api/workshops/3", 1),
    ("/", 2),
]

counts: Counter = Counter()
lock = threading.Lock()


def one_request():
    path = random.choices([p for p, _ in PATHS], weights=[w for _, w in PATHS])[0]
    try:
        with urllib.request.urlopen(TARGET + path, timeout=5) as response:
            status = str(response.status)
    except urllib.error.HTTPError as error:
        status = str(error.code)
    except (urllib.error.URLError, TimeoutError, ConnectionError):
        status = "no-answer"
    with lock:
        counts[status] += 1


def worker():
    pause = WORKERS / RATE
    while True:
        started = time.monotonic()
        one_request()
        time.sleep(max(0.0, pause - (time.monotonic() - started)))


def main():
    print(f"load: about {RATE:g} requests a second to {TARGET}", flush=True)
    for _ in range(WORKERS):
        threading.Thread(target=worker, daemon=True).start()
    while True:
        time.sleep(10)
        with lock:
            window = dict(counts)
            counts.clear()
        total = sum(window.values())
        errors = sum(v for k, v in window.items() if k.startswith("5") or k == "no-answer")
        shown = " ".join(f"{k}={v}" for k, v in sorted(window.items()))
        print(f"load: last 10s sent={total} errors={errors} {shown}", flush=True)


if __name__ == "__main__":
    main()
