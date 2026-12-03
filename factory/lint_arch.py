#!/usr/bin/env python3
"""Architecture lint for CourseFlow: two rules that are true of the code today.

usage: uv run python factory/lint_arch.py [folder ...]      (default: app)
exit:  0 clean, 1 violations, 2 usage error (a folder that does not exist)

Why a lint and not a paragraph in AGENTS.md: an instruction is read once and weighed against the
ticket. A failing check is read every time, at the moment the agent can still act on it. So each
message below says what to do instead and why, in the words an agent needs to fix the file.

Rules
  write-outside-bookings  Writes to the database (INSERT, UPDATE, DELETE, and any call to
                          .execute) belong in app/bookings.py (app/feedback.py writes only the
                          feedback table). app/db.py holds the schema and the
                          seed data. Route modules only read.
  sqlite-outside-db       Only app/db.py imports sqlite3. Everything else goes through Database.

Standard library only.
"""

import ast
import re
import sys
from dataclasses import dataclass
from pathlib import Path

# Which module under app/ may do what. Keys are file names inside the app folder.
# Module 12: feedback.py writes the feedback table and nothing else.
MAY_WRITE = {"bookings.py", "db.py", "feedback.py"}
MAY_IMPORT_SQLITE = {"db.py"}

EXECUTE_CALLS = {"execute", "executemany", "executescript"}
WRITE_SQL = re.compile(
    r"^\s*(INSERT\s+INTO|REPLACE\s+INTO|UPDATE\s+\w+\s+SET|DELETE\s+FROM)\b", re.IGNORECASE
)

MESSAGES = {
    "write-outside-bookings": (
        "This route or helper writes to the database directly. Move the write into a function in "
        "app/bookings.py (next to book_seat), keep the SQL there, and have the route call that "
        "function and turn a BookingError into the response. Why: bookings.py is the one place "
        "that applies the booking rules and writes the audit_log row, so a write anywhere else "
        "skips both."
    ),
    "sqlite-outside-db": (
        "Only app/db.py talks to sqlite3. Use the Database helper (fetch_all, fetch_one, execute) "
        "instead of importing sqlite3 here. Why: Database opens one short connection per call in a "
        "worker thread, and a second way to connect breaks that."
    ),
    "syntax-error": "This file does not parse. Fix the syntax first; the rules need it.",
}


@dataclass(frozen=True)
class Violation:
    path: str
    line: int
    rule: str

    def format(self):
        return f"{self.path}:{self.line} {self.rule}  {MESSAGES[self.rule]}"


def module_name(path):
    """The file name inside the app folder, or None when the file is not under app/."""
    parts = Path(path).parts
    if "app" not in parts:
        return None
    tail = parts[len(parts) - 1 - parts[::-1].index("app") + 1 :]
    return "/".join(tail)


def docstring_nodes(tree):
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                found.add(id(body[0].value))
    return found


def lint_source(path, source):
    name = module_name(path)
    if name is None:
        return []
    try:
        tree = ast.parse(source)
    except SyntaxError as err:
        return [Violation(str(path), err.lineno or 1, "syntax-error")]

    found = set()
    docstrings = docstring_nodes(tree)
    for node in ast.walk(tree):
        if name not in MAY_WRITE:
            is_call = (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in EXECUTE_CALLS
            )
            is_sql = (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and id(node) not in docstrings
                and WRITE_SQL.match(node.value)
            )
            if is_call or is_sql:
                found.add(Violation(str(path), node.lineno, "write-outside-bookings"))
        if name not in MAY_IMPORT_SQLITE:
            imports = []
            if isinstance(node, ast.Import):
                imports = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                imports = [node.module or ""]
            if any(i == "sqlite3" or i.startswith("sqlite3.") for i in imports):
                found.add(Violation(str(path), node.lineno, "sqlite-outside-db"))
    return sorted(found, key=lambda v: (v.path, v.line, v.rule))


def main(argv):
    folders = argv or ["app"]
    for folder in folders:
        if not Path(folder).is_dir():
            print(f"lint_arch: not a folder: {folder}", file=sys.stderr)
            return 2
    violations = []
    for folder in folders:
        for file in sorted(Path(folder).rglob("*.py")):
            violations += lint_source(file.as_posix(), file.read_text())
    for v in violations:
        print(v.format())
    if violations:
        print(f"lint_arch: {len(violations)} violation(s)")
        return 1
    print("lint_arch: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
