#!/usr/bin/env python3
"""outbox.py: the one door that text takes out of a job.

Text that the agent influenced can hold anything the agent could read, including its own
credential: its answer, test output, a patch that was refused, a host name in the proxy log. An
artifact, an output or a comment in a public repository is public. So a job collects its files in
a private folder, and a file moves to the outbox only after gitleaks, with the trusted
configuration, has read it to the end and found nothing. JSON is also scanned with its strings
decoded.

Withheld: a file with a finding, a link, a file that is not plain text, and a patch with a binary
part (a scanner cannot read one). If the scan itself fails, EVERY file is withheld. `withheld.json`
says which files and why, never what was in them.

What this cannot do: no scan catches every encoding. A value that was reversed, split or encrypted
gets through. That is why the files that matter hold numbers and fixed words (see `slim` in
run_state.py), and why the credential being readable inside the sandbox is still a risk.

Usage:  python3 -I outbox.py --from DIR --to DIR --config-dir DIR [--required NAME]...
                 [--text NAME --github-output FILE] PATTERN...
        --text     write this file as the step output `text`, or a fixed sentence if it was withheld
        --required fail when this file was withheld or is missing
Exit:   0 done (files may have been withheld), 1 a required file is not in the outbox,
        2 usage error, 3 the scan failed and everything was withheld.
Standard library only; Docker must be running.
"""

import argparse
import json
import shutil
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import scan_gate  # noqa: E402

WITHHELD = (
    "The details were withheld: a scan found something in them that must not be posted, or could "
    "not read them. `withheld.json` in the run's artifact names the file and the rule."
)


def strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from strings(item)


def views(data):
    """What the scanner reads for one file: its bytes and, for JSON, its decoded strings."""
    try:
        decoded = "\n".join(strings(json.loads(data)))
    except (ValueError, RecursionError):
        return [data]
    return [data, decoded.encode("utf-8", "replace")]


def problem(path, data):
    if not scan_gate.is_text(data):
        return "not plain text"
    if path.suffix == ".patch" and b"GIT binary patch" in data:
        return "a patch with a binary part"
    return None


def collect(source, patterns):
    """Returns ({name: bytes}, [{"file", "why"}]) for the files that match."""
    files, withheld = {}, []
    matches = {p for pattern in patterns for p in source.glob(pattern)}
    for path in sorted(matches):
        name = path.relative_to(source).as_posix()
        if path.is_symlink() or not path.resolve().is_relative_to(source.resolve()):
            withheld.append({"file": name, "why": "a link"})
        elif path.is_file():
            data = path.read_bytes()
            why = problem(path, data)
            if why:
                withheld.append({"file": name, "why": why})
            else:
                files[name] = data
    return files, withheld


def write_text_output(path, text):
    delimiter = f"EOF_{uuid.uuid4().hex}"
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(f"text<<{delimiter}\n{text}\n{delimiter}\n")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--from", dest="source", type=Path, required=True)
    parser.add_argument("--to", dest="dest", type=Path, required=True)
    parser.add_argument("--config-dir", required=True)
    parser.add_argument("--required", action="append", default=[])
    parser.add_argument("--text")
    parser.add_argument("--github-output")
    parser.add_argument("patterns", nargs="+")
    args = parser.parse_args(argv)

    files, withheld = collect(args.source, args.patterns)
    failed = False
    try:
        found = scan_gate.scan_texts({n: views(d) for n, d in files.items()}, args.config_dir)
    except (scan_gate.ScannerError, OSError, ValueError, KeyError) as error:
        failed = True
        print(f"outbox: the scan failed, so everything is withheld ({type(error).__name__})")
        found = {name: ["the scan failed"] for name in files}
    withheld += [{"file": n, "why": ", ".join(rules)} for n, rules in sorted(found.items())]

    shutil.rmtree(args.dest, ignore_errors=True)
    args.dest.mkdir(parents=True)
    sent = {name: data for name, data in files.items() if name not in found}
    for name, data in sent.items():
        target = args.dest / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    (args.dest / "withheld.json").write_text(json.dumps(withheld, indent=2) + "\n")
    if args.text and args.github_output:
        text = sent[args.text].decode("utf-8") if args.text in sent else WITHHELD
        write_text_output(args.github_output, text)
    print(f"outbox: {len(sent)} file(s) passed the scan, {len(withheld)} withheld")
    if failed:
        return 3
    return 1 if set(args.required) - set(sent) else 0


if __name__ == "__main__":
    sys.exit(main())
