Make one file pass the stricter type check. The file is named in .factory-run/ratchet.md. Read it
first.

The project is moving to `mypy --strict` one file at a time (factory/typecheck.py). The file
named in ratchet.md is on the exception list today. Your job is to make it pass the strict check
so it can come off the list.

How to work:
- Change ONLY that one file. Any change to another file means the whole change is refused.
- Add type annotations and fix what mypy reports. Do not change what the code does. If a strict
  error points at a real bug (a value that can be None where the code assumes it cannot), make the
  smallest change that handles it and say so in your final answer.
- Never add `# type: ignore` or an inline `# mypy:` setting. They are not a fix, and the check
  counts them as findings.
- Check your work with:
    uv run python factory/typecheck.py check --list .factory-run/strict-exceptions.txt
  (that list is the exception list without your file), then uv run pytest -q and
  uv run ruff check.
- Do not commit, push or open a pull request. The workflow does that.
- End with a short summary: what you changed, and what each command printed at the end.
