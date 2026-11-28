"""Show the last seat bug against a running server.

Default: start a server on a fresh temporary database, send two bookings
at the same time for the workshop with capacity 1, print the result.
Exit code 1 means overbooking happened. Exit code 0 means it did not.

Use --url to hit a server you started yourself. Its database must be fresh.
"""

import argparse
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_server(db_path: str, port: int) -> subprocess.Popen:
    env = {"COURSEFLOW_DB": db_path, "PATH": "/usr/bin:/bin"}
    cmd = [
        sys.executable,
        "-m",
        "uvicorn",
        "app.server:app",
        "--port",
        str(port),
        "--log-level",
        "error",
    ]
    proc = subprocess.Popen(
        cmd, cwd=ROOT, env={**env, "PYTHONPATH": str(ROOT)}, stdout=subprocess.DEVNULL
    )
    for _ in range(100):
        try:
            if httpx.get(f"http://127.0.0.1:{port}/healthz").status_code == 200:
                return proc
        except httpx.TransportError:
            time.sleep(0.1)
    proc.kill()
    raise SystemExit("server did not start")


def race(url: str) -> bool:
    """Return True if overbooking happened."""
    workshops = httpx.get(f"{url}/api/workshops").json()
    workshop = next(w for w in workshops if w["capacity"] == 1)
    results = {}

    ready = threading.Barrier(2)

    def book(user: str):
        with httpx.Client(base_url=url, headers={"X-User": user}) as client:
            client.get("/healthz")  # open the connection first
            ready.wait()  # then both learners press Book together
            r = client.post(f"/api/workshops/{workshop['id']}/bookings")
            results[user] = r.status_code

    threads = [threading.Thread(target=book, args=(u,)) for u in ("alice", "bob")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    confirmed = 0
    for user in results:
        rows = httpx.get(f"{url}/api/bookings", params={"user": user}).json()
        confirmed += sum(1 for b in rows if b["workshop_id"] == workshop["id"])
    print(
        f"{workshop['title']}: capacity {workshop['capacity']}, "
        f"responses {results}, confirmed {confirmed}"
    )
    overbooked = confirmed > workshop["capacity"]
    print("OVERBOOKED" if overbooked else "ok: no overbooking")
    return overbooked


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", help="use a running server (fresh database)")
    args = parser.parse_args()
    if args.url:
        return 1 if race(args.url.rstrip("/")) else 0
    with tempfile.TemporaryDirectory() as tmp:
        port = free_port()
        proc = start_server(str(Path(tmp) / "repro.db"), port)
        try:
            return 1 if race(f"http://127.0.0.1:{port}") else 0
        finally:
            proc.terminate()
            proc.wait()


if __name__ == "__main__":
    sys.exit(main())
