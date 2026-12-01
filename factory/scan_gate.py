#!/usr/bin/env python3
"""scan_gate.py: gitleaks and Semgrep on the agent's change, as a gate the workflow owns.

Why it is built this way (each point has a test in tests/test_scan_gate.py):
  - The scanners run from pinned images (version and digest in scanners/versions.json), in a
    container with no network, a read-only root, no capabilities. They need no account and send
    nothing anywhere. Semgrep runs with metrics off and no version check, on a local rule file.
  - The configuration comes from --config-dir, which the workflow points at the BASE checkout. The
    change under test is copied into a separate scan folder, so it cannot supply a config.
  - Scanner configs and ignore files inside the change are reported as `tamper` and never copied.
  - Inline allow comments (`gitleaks:allow`, `nosemgrep`) are neutralised in the copy: a change
    cannot excuse its own finding with a comment.
  - A finding, a scanner that exits with an error, a report that is missing or unreadable, or a
    Semgrep error all fail the gate. Nothing passes by default.
  - The output holds the tool, rule, file and line. Never the matched text.

Usage:  python factory/scan_gate.py --tree DIR --config-dir DIR [--files a,b,c | --base-ref REF]
                                    [--out report.json]
Exit:   0 clean, 1 findings or tamper, 3 a scanner did not run properly (fail closed), 2 usage.
Standard library only; Docker must be running.
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

CONFIG_NAMES = {
    ".gitleaks.toml",
    "gitleaks.toml",
    ".gitleaksignore",
    ".semgrepignore",
    ".semgrep.yml",
    ".semgrep.yaml",
    "semgrep.yml",
    "semgrep.yaml",
    "semgrep-rules.yml",
    "versions.json",
}
INLINE_ALLOW = re.compile(r"gitleaks:allow|nosemgrep", re.IGNORECASE)


class ScannerError(Exception):
    """A scanner did not run to a trustworthy result. The gate fails closed."""


def load_versions(path):
    return json.loads(Path(path).read_text())


def is_tamper(rel):
    parts = rel.lower().split("/")
    return parts[-1] in CONFIG_NAMES or "scanners" in parts[:-1]


def prepare_scan_dir(tree, files, dest):
    """Copy the changed files into `dest`. Returns {"tamper": [...], "neutralised": N}."""
    tree, dest = Path(tree), Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    tamper, neutralised = [], 0
    for rel in files:
        src = tree / rel
        if src.is_symlink() or is_tamper(rel):
            tamper.append(rel)
            continue
        if not src.is_file():
            continue  # deleted: nothing to scan
        data = src.read_bytes()
        text = data.decode("utf-8", "surrogateescape")
        text, count = INLINE_ALLOW.subn("XXXX", text)
        neutralised += count
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(text.encode("utf-8", "surrogateescape"))
    return {"tamper": tamper, "neutralised": neutralised}


def docker_command(tool, versions, scan_dir, config_dir, out_dir):
    image = versions[tool]["image"]
    base = [
        "docker", "run", "--rm", "--network", "none", "--read-only", "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges", "--pids-limit", "256", "--memory", "1g",
        "--tmpfs", "/tmp:rw,size=256m", "-e", "HOME=/tmp",
        "-v", f"{scan_dir}:/scan:ro", "-v", f"{config_dir}:/cfg:ro", "-v", f"{out_dir}:/out",
    ]  # fmt: skip
    if tool == "gitleaks":
        return base + [
            image, "dir", "/scan", "--config", "/cfg/gitleaks.toml", "--redact", "--no-banner",
            "--no-color", "--report-format", "json", "--report-path", "/out/gitleaks.json",
            "--exit-code", "0",
        ]  # fmt: skip
    return base + [
        image, "semgrep", "--config", "/cfg/semgrep-rules.yml", "--metrics=off",
        "--disable-version-check", "--no-git-ignore", "--json", "--output", "/out/semgrep.json",
        "--quiet", "/scan",
    ]  # fmt: skip


def read_report(path):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError) as error:
        raise ScannerError(
            f"no readable report at {Path(path).name}: {type(error).__name__}"
        ) from None


def _rel(path, root):
    return path[len(root) :].lstrip("/") if path.startswith(root) else path


def parse_gitleaks(report, root="/scan"):
    if not isinstance(report, list):
        raise ScannerError("gitleaks report is not a list")
    return [
        {
            "tool": "gitleaks",
            "rule": r["RuleID"],
            "path": _rel(r["File"], root),
            "line": r["StartLine"],
        }
        for r in report
    ]


def parse_semgrep(report, root="/scan"):
    if not isinstance(report, dict) or report.get("errors"):
        raise ScannerError("semgrep reported errors or an unreadable report")
    return [
        {
            "tool": "semgrep",
            "rule": r["check_id"].rsplit(".", 1)[-1],
            "path": _rel(r["path"], root),
            "line": r["start"]["line"],
        }
        for r in report.get("results", [])
    ]


def run_tool(tool, versions, scan_dir, config_dir, out_dir, runner=subprocess.run):
    cmd = docker_command(tool, versions, scan_dir, config_dir, out_dir)
    done = runner(cmd, capture_output=True, text=True)
    report_path = Path(out_dir) / f"{tool}.json"
    # semgrep exits 0 even with findings in this mode; gitleaks is told to. Anything else is a failure.  # noqa: E501
    if done.returncode != 0:
        raise ScannerError(f"{tool} exited with {done.returncode}")
    report = read_report(report_path)
    return parse_gitleaks(report) if tool == "gitleaks" else parse_semgrep(report)


def changed_files(tree, base_ref=None):
    def git(*args):
        done = subprocess.run(["git", *args], cwd=tree, capture_output=True)
        if done.returncode != 0:
            raise ScannerError("git failed: " + done.stderr.decode(errors="replace").strip()[:200])
        return done.stdout.decode("utf-8", "surrogateescape").split("\0")

    if base_ref:
        names = git("diff", "--name-only", "-z", "--diff-filter=AMRT", base_ref)
    else:
        names = git("diff", "--name-only", "-z", "--diff-filter=AMRT", "HEAD")
        names += git("ls-files", "-z", "--others", "--exclude-standard")
    return sorted({n for n in names if n})


def gate(tree, config_dir, files, runner=subprocess.run):
    versions = load_versions(Path(config_dir) / "versions.json")
    result = {"ok": False, "findings": [], "errors": [], "scanned": len(files)}
    work = Path(tempfile.mkdtemp(prefix="scan-gate-"))
    try:
        scan_dir, out_dir = work / "scan", work / "out"
        out_dir.mkdir()
        os.chmod(out_dir, 0o777)  # the scanner container user is not ours
        info = prepare_scan_dir(tree, files, scan_dir)
        result["findings"] += [
            {"tool": "tamper", "rule": "scanner-config-in-change", "path": p, "line": 0}
            for p in info["tamper"]
        ]
        result["neutralised_inline_allows"] = info["neutralised"]
        for tool in ("gitleaks", "semgrep"):
            try:
                result["findings"] += run_tool(
                    tool, versions, scan_dir.resolve(), Path(config_dir).resolve(), out_dir, runner
                )
            except ScannerError as error:
                result["errors"].append(f"{tool}: {error}")
    finally:
        shutil.rmtree(work, ignore_errors=True)
    result["ok"] = not result["findings"] and not result["errors"]
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--tree", required=True)
    parser.add_argument("--config-dir", required=True)
    parser.add_argument("--files", help="comma-separated paths (default: what git says changed)")
    parser.add_argument("--base-ref", help="scan the files changed since this ref")
    parser.add_argument("--out")
    args = parser.parse_args(argv)
    try:
        files = (
            [f for f in args.files.split(",") if f]
            if args.files
            else changed_files(args.tree, args.base_ref)
        )
        result = gate(args.tree, args.config_dir, files)
    except (ScannerError, OSError, ValueError) as error:
        result = {"ok": False, "findings": [], "errors": [str(error)], "scanned": 0}
    if args.out:
        Path(args.out).write_text(json.dumps(result, indent=2) + "\n")
    for f in result["findings"]:
        print(f"FINDING {f['tool']} {f['rule']} {f['path']}:{f['line']} (value not shown)")
    for e in result["errors"]:
        print(f"ERROR {e}")
    print(
        f"scan_gate: {'clean' if result['ok'] else 'FAILED'}: {result['scanned']} files, "
        f"{len(result['findings'])} findings, {len(result['errors'])} scanner errors"
    )
    if result["errors"]:
        return 3
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
