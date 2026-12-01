#!/usr/bin/env python3
"""scan_gate.py: gitleaks and Semgrep on the agent's change, as a gate the workflow owns.

Why it is built this way (each point has a test in tests/test_scan_gate.py):
  - The scanners run from pinned images (version and digest in scanners/versions.json), in a
    container with no network, a read-only root, no capabilities. They need no account and send
    nothing anywhere. Semgrep runs with metrics off and no version check, on a local rule file.
  - The configuration comes from --config-dir, which the workflow points at the BASE checkout. The
    change under test is copied into a separate scan folder, so it cannot supply a config.
  - Scanner configs and ignore files inside the change are reported as `tamper` and never copied.
  - Inline excuses (`gitleaks:allow`, `nosemgrep`, `nosem`) are switched off in both scanners and
    removed from the copies.
  - Each scanner skips files by itself: some folders (`tests/`, `vendor/`), names, types and sizes.
    The copies get flat, plain names so that no folder or name excuses a file, and the size limits
    are switched off. Then coverage is CHECKED. Gitleaks must report a marker on the last line of
    every copy, and Semgrep must list every Python and YAML copy as scanned.
  - A finding, a scanner that exits with an error, a report that is missing or has the wrong shape,
    a Semgrep error, or a file that was not covered fails the gate. A file that is not UTF-8 text
    is a finding: no scanner here can vouch for it, so a person looks at it.
  - The output holds the tool, rule, file and line. Never the matched text. Unusual characters in a
    file name are escaped.

What it does not do: judge code that no rule describes, or read a value that was encoded or split.

Usage:  python3 -I factory/scan_gate.py --tree DIR --config-dir DIR [--out report.json]
        [--files a,b,c | [--repo DIR] --base-ref REF [--head-tree TREE]]
Exit:   0 clean, 1 findings or tamper, 3 a scanner did not run properly (fail closed), 2 usage.
Standard library only; Docker must be running.
"""

import argparse
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import changed_paths  # noqa: E402
from protected_paths import SCANNER_CONFIG_NAMES as CONFIG_NAMES  # noqa: E402
from safe_text import printable  # noqa: E402

INLINE_ALLOW = re.compile(r"gitleaks:allow|nosem(?:grep)?", re.IGNORECASE)
COVERAGE_RULE = "factory-scan-coverage"
SEMGREP_SUFFIXES = (".py", ".yml", ".yaml")  # what the rules in semgrep-rules.yml apply to


class ScannerError(Exception):
    """A scanner did not run to a trustworthy result. The gate fails closed."""


def load_versions(path):
    return json.loads(Path(path).read_text())


def is_tamper(rel):
    parts = rel.lower().split("/")
    return parts[-1] in CONFIG_NAMES or "scanners" in parts[:-1]


def is_text(data):
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return b"\0" not in data


def flat_suffix(rel, data):
    """The extension to scan this file under. A script with no extension is Python if it says so."""
    suffix = Path(rel).suffix.lower()
    if not suffix and data.startswith(b"#!") and b"python" in data.split(b"\n", 1)[0]:
        return ".py"
    return suffix if re.fullmatch(r"\.[a-z0-9]{1,8}", suffix) else ".txt"


def write_marked(folder, name, data):
    """Write a copy for gitleaks that ends in a marker line. Returns that line's number."""
    folder.mkdir(parents=True, exist_ok=True)
    marker = f"{COVERAGE_RULE}-{secrets.token_hex(8)}".encode()
    (folder / f"{name}.txt").write_bytes(data + b"\n" + marker + b"\n")
    return data.count(b"\n") + 2


def prepare_scan_dir(tree, files, dest):
    """Copy the changed files into `dest` under flat names.

    code/NAME.ext  what Semgrep reads, and gitleaks too (a few of its rules look at the extension)
    text/NAME.txt  the same content plus a marker line, which shows that gitleaks read it all
    Returns tamper and unreadable (lists of paths), neutralised (a count), names {NAME: path} and
    marked {NAME: line number of the marker}.
    """
    tree, dest = Path(tree), Path(dest)
    (dest / "code").mkdir(parents=True, exist_ok=True)
    info = {"tamper": [], "unreadable": [], "neutralised": 0, "names": {}, "marked": {}}
    for rel in files:
        src = tree / rel
        if src.is_symlink() or src.is_dir() or is_tamper(rel):
            info["tamper"].append(rel)
            continue
        if not src.is_file():
            continue  # deleted: nothing to scan
        data = src.read_bytes()
        if not is_text(data):
            info["unreadable"].append(rel)
            continue
        text, count = INLINE_ALLOW.subn("XXXX", data.decode("utf-8"))
        info["neutralised"] += count
        data = text.encode("utf-8")
        name = f"f{len(info['names']) + 1:06d}"
        info["names"][name] = rel
        (dest / "code" / f"{name}{flat_suffix(rel, data)}").write_bytes(data)
        info["marked"][name] = write_marked(dest / "text", name, data)
    return info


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
            "--exit-code", "0", "--ignore-gitleaks-allow", "--max-target-megabytes", "0",
        ]  # fmt: skip
    return base + [
        image, "semgrep", "--config", "/cfg/semgrep-rules.yml", "--metrics=off",
        "--disable-version-check", "--no-git-ignore", "--json", "--output", "/out/semgrep.json",
        "--quiet", "--strict", "--disable-nosem", "--max-target-bytes", "0", "/scan/code",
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
    if (
        not isinstance(report, dict)
        or not isinstance(report.get("results"), list)
        or report.get("errors") != []
    ):
        raise ScannerError("semgrep reported errors, or its report does not have the known shape")
    return [
        {
            "tool": "semgrep",
            "rule": r["check_id"].rsplit(".", 1)[-1],
            "path": _rel(r["path"], root),
            "line": r["start"]["line"],
        }
        for r in report["results"]
    ]


def check_gitleaks_coverage(findings, marked):
    """Every marked copy must have its marker reported, on its last line."""
    seen = {(Path(f["path"]).stem, f["line"]) for f in findings if f["rule"] == COVERAGE_RULE}
    missing = [name for name, line in marked.items() if (name, line) not in seen]
    if missing:
        raise ScannerError(f"{len(missing)} file(s) were not read to the last line")


def check_semgrep_coverage(report, expected):
    scanned = (report.get("paths") or {}).get("scanned")
    if not isinstance(scanned, list):
        raise ScannerError("semgrep's report does not say which files it scanned")
    missing = set(expected) - {Path(p).name for p in scanned}
    if missing:
        raise ScannerError(f"semgrep did not scan {len(missing)} file(s) it has rules for")


def run_tool(tool, versions, scan_dir, config_dir, out_dir, marked, runner=subprocess.run):
    cmd = docker_command(tool, versions, scan_dir, config_dir, out_dir)
    done = runner(cmd, capture_output=True, text=True)
    report_path = Path(out_dir) / f"{tool}.json"
    # semgrep exits 0 even with findings in this mode; gitleaks is told to. Anything else is a failure.  # noqa: E501
    if done.returncode != 0:
        raise ScannerError(f"{tool} exited with {done.returncode}")
    report = read_report(report_path)
    if tool == "semgrep":
        findings = parse_semgrep(report)
        code = (Path(scan_dir) / "code").iterdir()
        check_semgrep_coverage(report, {p.name for p in code if p.suffix in SEMGREP_SUFFIXES})
        return findings
    findings = parse_gitleaks(report)
    check_gitleaks_coverage(findings, marked)
    return [f for f in findings if f["rule"] != COVERAGE_RULE]


def scan_texts(views, config_dir):
    """Run gitleaks over {name: [bytes, ...]}. Returns {name: [rules]} for names with a finding.

    Used by outbox.py. Raises ScannerError when the scan cannot be trusted.
    """
    versions = load_versions(Path(config_dir) / "versions.json")
    names, marked = {}, {}
    work = Path(tempfile.mkdtemp(prefix="scan-texts-"))
    try:
        scan_dir, out_dir = work / "scan", work / "out"
        out_dir.mkdir()
        os.chmod(out_dir, 0o777)  # the scanner container user is not ours
        for name, texts in views.items():
            for data in texts:
                flat = f"f{len(names) + 1:06d}"
                names[flat] = name
                marked[flat] = write_marked(scan_dir / "text", flat, data)
        if not names:
            return {}
        config = Path(config_dir).resolve()
        found = {}
        args = ("gitleaks", versions, scan_dir.resolve(), config, out_dir, marked)
        for f in run_tool(*args):
            found.setdefault(names[Path(f["path"]).stem], set()).add(f["rule"])
        return {name: sorted(rules) for name, rules in found.items()}
    finally:
        shutil.rmtree(work, ignore_errors=True)


def changed_files(tree, base_ref=None, head_tree=None):
    if head_tree:
        try:
            changes = changed_paths.tree_changes(tree, base_ref or "HEAD", head_tree)
        except (RuntimeError, ValueError) as error:
            raise ScannerError(f"git failed: {error}") from None
        return sorted(c["path"] for c in changes if c["status"] != "D")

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
        ] + [
            {"tool": "scan_gate", "rule": "not-text-a-person-must-look", "path": p, "line": 0}
            for p in info["unreadable"]
        ]
        result["neutralised_inline_allows"] = info["neutralised"]
        for tool in ("gitleaks", "semgrep"):
            try:
                args = (tool, versions, scan_dir.resolve(), Path(config_dir).resolve(), out_dir)
                for f in run_tool(*args, info["marked"], runner):
                    f["path"] = info["names"].get(Path(f["path"]).stem, f["path"])
                    if f not in result["findings"]:  # gitleaks reads two copies of each file
                        result["findings"].append(f)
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
    parser.add_argument("--head-tree", help="the tree to compare with --base-ref (default HEAD)")
    parser.add_argument("--repo", help="where git can read both (default: --tree)")
    parser.add_argument("--out")
    args = parser.parse_args(argv)
    try:
        files = (
            [f for f in args.files.split(",") if f]
            if args.files
            else changed_files(args.repo or args.tree, args.base_ref, args.head_tree)
        )
        result = gate(args.tree, args.config_dir, files)
    except (ScannerError, OSError, ValueError) as error:
        result = {"ok": False, "findings": [], "errors": [str(error)], "scanned": 0}
    if args.out:
        Path(args.out).write_text(json.dumps(result, indent=2) + "\n")
    for f in result["findings"]:
        where = f"{printable(f['path'])}:{f['line']}"
        print(f"FINDING {f['tool']} {f['rule']} {where} (value not shown)")
    for e in result["errors"]:
        print(f"ERROR {printable(e)}")
    print(
        f"scan_gate: {'clean' if result['ok'] else 'FAILED'}: {result['scanned']} files, "
        f"{len(result['findings'])} findings, {len(result['errors'])} scanner errors"
    )
    if result["errors"]:
        return 3
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
