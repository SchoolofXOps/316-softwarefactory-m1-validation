"""Wire the Module 10 request counter into your own app/main.py.

Module 10 adds app/metrics.py, which counts and logs every request. This script makes the two
edits that connect it to your app, and leaves everything else in main.py alone, including code that
an agent run of an earlier module added:

  1. replaces the request-logging middleware of Module 5 with
     `counter = request_metrics.install(app)`
     (and adds the import, and drops the `Timer` import that nothing uses any more);
  2. adds the `/metrics` route after `/healthz` (and the `PlainTextResponse` import).

It finds its places by text that every repository of this course has. If one is missing it stops
before it writes anything and says which. Run twice, the second run changes nothing.

Usage, from the repository root:  python factory/wire_metrics.py [app/main.py]
"""

import re
import sys
from pathlib import Path

INSTALL = (
    "    counter = request_metrics.install(app)"
    "  # counts and logs every request (a policy file)\n\n"
)
IMPORT = "from app import metrics as request_metrics\n"
ROUTE = (
    '    @app.get("/metrics", response_class=PlainTextResponse)\n'
    "    async def metrics():\n"
    '        return PlainTextResponse(counter.render(), media_type="text/plain; version=0.0.4")\n'
    "\n"
)

MIDDLEWARE = re.compile(
    r'    @app\.middleware\("http"\)\n    async def log_requests\(.*?\n        return response\n\n',
    re.DOTALL,
)
HEALTHZ = re.compile(
    r'    @app\.get\("/healthz"\)\n    async def healthz\(\):\n'
    r'        return \{"status": "ok"\}\n\n'
)
BOOKINGS_IMPORT = re.compile(r"^from app\.bookings import ", re.MULTILINE)
RESPONSES_IMPORT = re.compile(r"^from fastapi\.responses import (.+)$", re.MULTILINE)
LOGS_IMPORT = re.compile(r"^from app\.logs import (.+)$", re.MULTILINE)


class Missing(Exception):
    pass


def wire(text: str) -> str:
    missing = []

    if "request_metrics.install(" not in text:
        text, n = MIDDLEWARE.subn(lambda _: INSTALL, text, count=1)
        if not n:
            missing.append(
                'the Module 5 middleware: `@app.middleware("http")` + `async def log_requests(`'
                " ... `return response`"
            )
    if "import metrics as request_metrics" not in text:
        found = BOOKINGS_IMPORT.search(text)
        if found:
            text = text[: found.start()] + IMPORT + text[found.start() :]
        else:
            missing.append("the import line `from app.bookings import ...`")

    if '"/metrics"' not in text:
        text, n = HEALTHZ.subn(lambda m: m.group(0) + ROUTE, text, count=1)
        if not n:
            missing.append(
                'the `/healthz` route (`@app.get("/healthz")` ... `return {"status": "ok"}`)'
            )

    if not re.search(
        r"^from fastapi\.responses import .*\bPlainTextResponse\b", text, re.MULTILINE
    ):
        found = RESPONSES_IMPORT.search(text)
        if found:
            names = sorted({n.strip() for n in found.group(1).split(",")} | {"PlainTextResponse"})
            text = (
                text[: found.start()]
                + "from fastapi.responses import "
                + ", ".join(names)
                + text[found.end() :]
            )
        else:
            missing.append("the import line `from fastapi.responses import ...`")

    found = LOGS_IMPORT.search(text)
    if found and "Timer" in {n.strip() for n in found.group(1).split(",")}:
        if not re.search(r"\bTimer\b", text[: found.start()] + text[found.end() :]):
            names = [n.strip() for n in found.group(1).split(",") if n.strip() != "Timer"]
            text = (
                text[: found.start()]
                + "from app.logs import "
                + ", ".join(names)
                + text[found.end() :]
            )

    if missing:
        raise Missing("\n".join(f"  - {m}" for m in missing))
    return text


def main(argv: list[str]) -> int:
    path = Path(argv[1] if len(argv) > 1 else "app/main.py")
    if not path.is_file():
        print(
            f"wire_metrics: {path} not found. Run this from the repository root.", file=sys.stderr
        )
        return 2
    before = path.read_text()
    try:
        after = wire(before)
    except Missing as err:
        print(
            f"wire_metrics: cannot wire {path}: it does not have\n{err}\n"
            f"{path} was not changed. Make the two edits by hand: replace your request-logging "
            "middleware with `counter = request_metrics.install(app)` (import "
            "`from app import metrics as request_metrics`), and add the `/metrics` route that "
            "returns `PlainTextResponse(counter.render(), "
            'media_type="text/plain; version=0.0.4")`.',
            file=sys.stderr,
        )
        return 2
    if after == before:
        print(f"wire_metrics: {path} is already wired; nothing changed")
        return 0
    path.write_text(after)
    print(f"wire_metrics: wired {path} (request counter installed, /metrics route added)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
