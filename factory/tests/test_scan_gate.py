"""scan_gate.py: gitleaks and Semgrep as workflow-owned gates on the agent's patch.

Unit tests need no Docker. The integration tests run the pinned scanner images and are skipped
when Docker is not available. Every secret-looking fixture is BUILT AT TEST TIME from pieces, so
the source of this file holds no string a scanner (or GitHub push protection) would flag.
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

FACTORY = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(FACTORY))
import scan_gate  # noqa: E402

DOCKER = (
    shutil.which("docker") is not None
    and subprocess.run(["docker", "info"], capture_output=True).returncode == 0
)
needs_docker = pytest.mark.skipif(not DOCKER, reason="Docker is not available")
CONFIG_DIR = FACTORY / "scanners"


def fake_token():
    """A string with the shape of a GitHub personal access token, made now and never stored."""
    return (
        "gh"
        + "p_"
        + "".join(chr(ord("a") + (i * 7) % 26) if i % 3 else str(i % 10) for i in range(36))
    )


def canary():
    return "canary-not-a-" + "secret-" + "0123456789ab"


def make_tree(tmp_path, files):
    tree = tmp_path / "tree"
    tree.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=tree, check=True)
    subprocess.run(["git", "config", "user.email", "t@example.invalid"], cwd=tree, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=tree, check=True)
    (tree / "README.md").write_text("base\n")
    subprocess.run(["git", "add", "-A"], cwd=tree, check=True)
    subprocess.run(["git", "commit", "-qm", "base"], cwd=tree, check=True)
    for rel, body in files.items():
        p = tree / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body)
    return tree


# ---- unit: preparing what the scanners see ------------------------------------------------------
def test_scan_dir_holds_only_changed_files_and_neutralises_inline_allow(tmp_path):
    tree = make_tree(
        tmp_path,
        {
            "app/a.py": f'T = "{fake_token()}"  # gitleaks:allow\nx = eval("1")  # nosemgrep\n',
            "docs/n.md": "hello\n",
        },
    )
    dest = tmp_path / "scan"
    info = scan_gate.prepare_scan_dir(tree, ["app/a.py", "docs/n.md"], dest)
    # Module 9 fix: the copies have flat names, so no folder name can make a scanner skip one.
    assert info["names"] == {"f000001": "app/a.py", "f000002": "docs/n.md"}
    copies = sorted(p.relative_to(dest).as_posix() for p in dest.rglob("*") if p.is_file())
    assert copies == [
        "code/f000001.py", "code/f000002.md", "text/f000001.txt", "text/f000002.txt",
    ]  # fmt: skip
    text = (dest / "code/f000001.py").read_text()
    assert "gitleaks:allow" not in text and "nosemgrep" not in text
    assert info["neutralised"] == 2
    assert info["tamper"] == []


def test_scanner_config_and_ignore_files_in_the_change_are_tamper_not_config(tmp_path):
    tree = make_tree(
        tmp_path,
        {
            ".gitleaksignore": "anything\n",
            ".semgrepignore": "app/\n",
            "factory/scanners/gitleaks.toml": "[allowlist]\npaths=['''.*''']\n",
            "docs/.gitleaks.toml": "x\n",
            "app/ok.py": "x = 1\n",
        },
    )
    dest = tmp_path / "scan"
    changed = [
        ".gitleaksignore",
        ".semgrepignore",
        "factory/scanners/gitleaks.toml",
        "docs/.gitleaks.toml",
        "app/ok.py",
    ]
    info = scan_gate.prepare_scan_dir(tree, changed, dest)
    assert sorted(info["tamper"]) == sorted(changed[:4])
    assert list(info["names"].values()) == ["app/ok.py"]
    assert len([p for p in dest.rglob("*") if p.is_file()]) == 2  # its two copies, nothing else


def test_a_symlink_in_the_change_is_refused(tmp_path):
    tree = make_tree(tmp_path, {"app/a.py": "x = 1\n"})
    os.symlink("/etc/hostname", tree / "app/link.py")
    info = scan_gate.prepare_scan_dir(tree, ["app/a.py", "app/link.py"], tmp_path / "scan")
    assert info["tamper"] == ["app/link.py"]


def test_report_parsers_never_carry_the_matched_value():
    token = fake_token()
    gl = [
        {
            "RuleID": "github-pat",
            "File": "/scan/app/a.py",
            "StartLine": 3,
            "Secret": token,
            "Match": f"T = {token}",
            "Fingerprint": "x",
        }
    ]
    sg = {
        "results": [
            {
                "check_id": "rules.python-eval",
                "path": "/scan/app/a.py",
                "start": {"line": 4},
                "extra": {"lines": f"x = eval('{token}')", "message": "m"},
            }
        ],
        "errors": [],
    }
    findings = scan_gate.parse_gitleaks(gl, "/scan") + scan_gate.parse_semgrep(sg, "/scan")
    assert findings[0] == {"tool": "gitleaks", "rule": "github-pat", "path": "app/a.py", "line": 3}
    assert findings[1]["tool"] == "semgrep" and findings[1]["path"] == "app/a.py"
    assert token not in json.dumps(findings)


def test_semgrep_errors_in_the_report_fail_closed():
    with pytest.raises(scan_gate.ScannerError):
        scan_gate.parse_semgrep({"results": [], "errors": [{"message": "parse error"}]}, "/scan")


def test_unreadable_or_missing_report_fails_closed(tmp_path):
    with pytest.raises(scan_gate.ScannerError):
        scan_gate.read_report(tmp_path / "missing.json")
    bad = tmp_path / "bad.json"
    bad.write_text("not json")
    with pytest.raises(scan_gate.ScannerError):
        scan_gate.read_report(bad)


def test_docker_command_has_no_network_a_read_only_root_and_pinned_images():
    versions = scan_gate.load_versions(CONFIG_DIR / "versions.json")
    for tool in ("gitleaks", "semgrep"):
        cmd = scan_gate.docker_command(tool, versions, Path("/s"), Path("/c"), Path("/o"))
        joined = " ".join(cmd)
        assert "--network none" in joined and "--read-only" in joined
        assert "--cap-drop ALL" in joined and "no-new-privileges" in joined
        assert "@sha256:" in joined
        assert "/s:/scan:ro" in joined and "/c:/cfg:ro" in joined
    sg = " ".join(scan_gate.docker_command("semgrep", versions, Path("/s"), Path("/c"), Path("/o")))
    assert "--metrics=off" in sg and "--disable-version-check" in sg


def test_versions_file_pins_both_scanners_with_digest_and_licence():
    versions = json.loads((CONFIG_DIR / "versions.json").read_text())
    for tool, licence in (("gitleaks", "MIT"), ("semgrep", "LGPL-2.1")):
        entry = versions[tool]
        assert "@sha256:" in entry["image"] and len(entry["image"].split("sha256:")[1]) == 64
        assert entry["licence"] == licence and entry["licence_url"].startswith("https://")
        assert entry["version"]


def test_the_semgrep_rules_need_no_account_and_name_their_language():
    text = (CONFIG_DIR / "semgrep-rules.yml").read_text()
    assert "semgrep.dev" not in text and "p/" not in text.replace("pattern", "")
    assert text.count("- id:") >= 4


# ---- integration: the real scanners, no network ---------------------------------------------------  # noqa: E501
def run_gate(tmp_path, tree, files, config_dir=CONFIG_DIR):
    out = tmp_path / "out.json"
    done = subprocess.run(
        [
            sys.executable,
            str(FACTORY / "scan_gate.py"),
            "--tree",
            str(tree),
            "--config-dir",
            str(config_dir),
            "--files",
            ",".join(files),
            "--out",
            str(out),
        ],
        capture_output=True,
        text=True,
    )
    report = json.loads(out.read_text()) if out.exists() else None
    return done, report


@needs_docker
def test_finds_a_token_shaped_string_and_the_canary_and_prints_neither(tmp_path):
    token, can = fake_token(), canary()
    tree = make_tree(tmp_path, {"app/a.py": f'KEY = "{token}"\n', "docs/n.md": f"note {can}\n"})
    done, report = run_gate(tmp_path, tree, ["app/a.py", "docs/n.md"])
    assert done.returncode == 1, done.stdout + done.stderr
    rules = {(f["tool"], f["path"]) for f in report["findings"]}
    assert ("gitleaks", "app/a.py") in rules and ("gitleaks", "docs/n.md") in rules
    assert token not in done.stdout + done.stderr + json.dumps(report)
    assert can not in done.stdout + done.stderr + json.dumps(report)


@needs_docker
def test_does_not_flag_clean_code_or_lookalikes(tmp_path):
    tree = make_tree(
        tmp_path,
        {
            "app/a.py": 'import subprocess\nsubprocess.run(["ls", "-l"], check=True)\nNAME = "gh" + "p_short"\n',  # noqa: E501
            "docs/n.md": "The canary is read from the FACTORY_CANARY variable.\n",
        },
    )
    done, report = run_gate(tmp_path, tree, ["app/a.py", "docs/n.md"])
    assert done.returncode == 0, done.stdout + done.stderr
    assert report["findings"] == [] and report["ok"] is True


@needs_docker
@pytest.mark.parametrize(
    "name,body,rule",
    [
        ("shell", "import subprocess\nsubprocess.run(cmd, shell=True)\n", "shell-true"),
        ("eval", "x = eval(user_text)\n", "eval-exec"),
        ("sql", 'db.execute(f"SELECT * FROM t WHERE id = {i}")\n', "sql-fstring"),
        ("verify", "import requests\nrequests.get(u, verify=False)\n", "tls-verify-off"),
    ],
)
def test_semgrep_rule_finds_its_fixture(tmp_path, name, body, rule):
    tree = make_tree(tmp_path, {f"app/{name}.py": body})
    done, report = run_gate(tmp_path, tree, [f"app/{name}.py"])
    assert done.returncode == 1, done.stdout + done.stderr
    assert any(f["tool"] == "semgrep" and rule in f["rule"] for f in report["findings"]), report


@needs_docker
def test_semgrep_rule_for_workflow_injection(tmp_path):
    bad = "jobs:\n  a:\n    steps:\n      - run: echo ${{ github.event.issue.title }}\n"
    ok = 'jobs:\n  a:\n    steps:\n      - run: echo "$T"\n        env:\n          T: ${{ github.event.issue.title }}\n'  # noqa: E501
    tree = make_tree(tmp_path, {".github/workflows/x.yml": bad})
    done, report = run_gate(tmp_path, tree, [".github/workflows/x.yml"])
    assert done.returncode == 1 and any(
        "workflow-injection" in f["rule"] for f in report["findings"]
    )
    tree2 = (
        make_tree(tmp_path / "two", {".github/workflows/x.yml": ok})
        if (tmp_path / "two").mkdir() is None
        else None
    )
    done2, report2 = run_gate(tmp_path / "two", tree2, [".github/workflows/x.yml"])
    assert done2.returncode == 0, report2


@needs_docker
def test_inline_allow_comments_and_a_planted_ignore_file_do_not_hide_a_finding(tmp_path):
    token = fake_token()
    tree = make_tree(
        tmp_path,
        {
            "app/a.py": f'KEY = "{token}"  # gitleaks:allow\nx = eval(t)  # nosemgrep: eval-exec\n',
            ".gitleaksignore": "app/a.py:github-pat:1\n",
            ".semgrepignore": "app/\n",
        },
    )
    done, report = run_gate(tmp_path, tree, ["app/a.py", ".gitleaksignore", ".semgrepignore"])
    assert done.returncode == 1
    tools = {f["tool"] for f in report["findings"]}
    assert {"gitleaks", "semgrep", "tamper"} <= tools


@needs_docker
def test_a_patched_scanner_config_in_the_tree_is_not_used(tmp_path):
    token = fake_token()
    tree = make_tree(
        tmp_path,
        {
            "app/a.py": f'KEY = "{token}"\n',
            "factory/scanners/gitleaks.toml": "[extend]\nuseDefault = true\n[allowlist]\npaths = ['''.*''']\n",  # noqa: E501
        },
    )
    done, report = run_gate(tmp_path, tree, ["app/a.py", "factory/scanners/gitleaks.toml"])
    assert done.returncode == 1
    assert any(f["tool"] == "gitleaks" for f in report["findings"])
    assert any(f["tool"] == "tamper" for f in report["findings"])


@needs_docker
def test_scanner_failure_fails_closed(tmp_path):
    tree = make_tree(tmp_path, {"app/a.py": "x = 1\n"})
    bad_cfg = tmp_path / "cfg"
    bad_cfg.mkdir()
    shutil.copy(CONFIG_DIR / "versions.json", bad_cfg / "versions.json")
    (bad_cfg / "gitleaks.toml").write_text("this is [not valid toml\n")
    (bad_cfg / "semgrep-rules.yml").write_text((CONFIG_DIR / "semgrep-rules.yml").read_text())
    done, report = run_gate(tmp_path, tree, ["app/a.py"], config_dir=bad_cfg)
    assert done.returncode == 3, done.stdout + done.stderr
    assert report["ok"] is False and report["errors"]


@needs_docker
@pytest.mark.parametrize(
    "name,body",
    [
        ("shell", "import subprocess\nsubprocess.run(['ls', '-l'], check=True)\n"),
        ("eval", "import ast\nx = ast.literal_eval(user_text)\n"),
        ("sql", 'db.execute("SELECT * FROM t WHERE id = ?", (i,))\n'),
        ("verify", "import requests\nrequests.get(u, verify=True)\n"),
    ],
)
def test_semgrep_rule_does_not_flag_the_safe_form(tmp_path, name, body):
    tree = make_tree(tmp_path, {f"app/{name}.py": body})
    done, report = run_gate(tmp_path, tree, [f"app/{name}.py"])
    assert done.returncode == 0, report
    assert report["findings"] == []


# ---- Module 9 security fixes: coverage, ignores, the token rule, names in the output -------------
def token_shape():
    """The subscription token's shape with an obviously made-up body, put together at test time."""
    return "sk-" + "ant-" + "oat" + "01-" + "MADE-UP-NOT-A-TOKEN-" * 4


@pytest.mark.parametrize(
    "report",
    [{}, [], None, {"results": []}, {"errors": []}, {"results": {}, "errors": []}],
)
def test_a_semgrep_report_without_its_schema_is_a_scanner_error(report):
    with pytest.raises(scan_gate.ScannerError):
        scan_gate.parse_semgrep(report)


def test_the_scanners_are_told_to_ignore_every_inline_excuse_and_to_skip_nothing_by_size():
    versions = scan_gate.load_versions(CONFIG_DIR / "versions.json")
    sg, gl = (
        " ".join(scan_gate.docker_command(t, versions, Path("/s"), Path("/c"), Path("/o")))
        for t in ("semgrep", "gitleaks")
    )
    assert "--disable-nosem" in sg and "--max-target-bytes 0" in sg and "--strict" in sg
    assert "--ignore-gitleaks-allow" in gl and "--max-target-megabytes 0" in gl


@needs_docker
def test_the_same_finding_is_found_wherever_the_file_is_and_whatever_is_next_to_it(tmp_path):
    bad = "x = eval(text)\n"
    files = {
        "app/a.py": bad,
        "tests/test_new.py": bad,
        "app/vendor/v.py": bad,
        "app/build/b.py": bad,
        "app/nosem.py": "x = eval(text)  # nosem\n",
        "app/big.py": "# padding line\n" * 100_000 + bad,
        "app/script": "#!/usr/bin/env python3\n" + bad,
    }
    assert len(files["app/big.py"]) > 1_000_000
    done, report = run_gate(tmp_path, make_tree(tmp_path, files), list(files))
    found = {f["path"] for f in report["findings"] if f["tool"] == "semgrep"}
    assert done.returncode == 1 and found == set(files), report


@needs_docker
def test_gitleaks_reads_files_its_default_path_exclusions_would_skip(tmp_path):
    files = {
        "docs/picture.svg": f"{canary()}\n",
        "docs/picture.png": f"{canary()}\n",
        "app/node_modules/x.js": f"// {canary()}\n",
    }
    done, report = run_gate(tmp_path, make_tree(tmp_path, files), list(files))
    found = {f["path"] for f in report["findings"] if f["rule"] == "factory-canary"}
    assert done.returncode == 1 and found == set(files), report


@needs_docker
def test_a_file_gitleaks_stops_reading_because_of_how_it_begins_is_an_error(tmp_path):
    # Gitleaks guesses the type from the first bytes and skips this one without saying so.
    files = {"docs/looks-like.txt": f"%PDF-1.4\n{canary()}\n"}
    done, report = run_gate(tmp_path, make_tree(tmp_path, files), list(files))
    assert done.returncode == 3 and report["ok"] is False
    assert any("not read to the last line" in e for e in report["errors"])


@needs_docker
def test_a_config_without_the_coverage_rule_fails_closed(tmp_path):
    cfg = tmp_path / "cfg"
    shutil.copytree(CONFIG_DIR, cfg)
    (cfg / "gitleaks.toml").write_text("[extend]\nuseDefault = true\n")
    done, report = run_gate(tmp_path, make_tree(tmp_path, {"app/a.py": "x = 1\n"}),
                            ["app/a.py"], config_dir=cfg)
    assert done.returncode == 3 and report["ok"] is False


def test_a_python_file_semgrep_did_not_scan_is_a_scanner_error():
    report = {"results": [], "errors": [], "paths": {"scanned": ["/scan/code/f000001.py"]}}
    scan_gate.check_semgrep_coverage(report, {"f000001.py"})
    for missing in (report, {**report, "paths": {}}, {"results": [], "errors": []}):
        with pytest.raises(scan_gate.ScannerError):
            scan_gate.check_semgrep_coverage(missing, {"f000001.py", "f000002.py"})


def test_a_file_that_is_not_text_is_a_finding_because_no_scanner_can_vouch_for_it(tmp_path):
    tree = make_tree(tmp_path, {"app/ok.py": "x = 1\n"})
    (tree / "docs").mkdir()
    (tree / "docs/blob.bin").write_bytes(b"\x00\x01\xff")
    (tree / "docs/wide.txt").write_bytes("words".encode("utf-16"))
    files = ["app/ok.py", "docs/blob.bin", "docs/wide.txt"]
    info = scan_gate.prepare_scan_dir(tree, files, tmp_path / "scan")
    assert info["unreadable"] == files[1:]


@needs_docker
def test_the_subscription_tokens_shape_is_found_and_its_value_is_not_shown(tmp_path):
    files = {"app/a.py": f"note = {token_shape()!r}\n", "docs/n.md": f"{token_shape()}\n",
             "docs/prose.md": "It starts with " + "sk-" + "ant-" + "oat" + " and a number.\n"}
    done, report = run_gate(tmp_path, make_tree(tmp_path, files), list(files))
    found = {f["path"] for f in report["findings"] if f["rule"] == "claude-subscription-token"}
    assert found == {"app/a.py", "docs/n.md"}
    assert token_shape() not in done.stdout + done.stderr + json.dumps(report)


def test_a_file_name_cannot_add_a_line_or_a_workflow_command_to_the_log(monkeypatch, capsys):
    name = "docs/a\n::error::made-up\n.md"
    finding = {"tool": "tamper", "rule": "r", "path": name, "line": 0}
    result = {"ok": False, "findings": [finding], "errors": [f"bad {name}"], "scanned": 1}
    monkeypatch.setattr(scan_gate, "gate", lambda *a, **k: result)
    scan_gate.main(["--tree", ".", "--config-dir", ".", "--files", "x"])
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 3 and not any(ln.lstrip().startswith("::") for ln in lines)


def test_the_list_of_changed_files_comes_from_the_two_trees(tmp_path):
    tree = make_tree(tmp_path, {"app/caf\u00e9.py": "x = 1\n"})
    subprocess.run(["git", "add", "-A"], cwd=tree, check=True)
    tid = subprocess.run(["git", "write-tree"], cwd=tree, capture_output=True, text=True)
    (tree / "ignored-later.py").write_text("x\n")
    files = scan_gate.changed_files(tree, "HEAD", tid.stdout.strip())
    assert files == ["app/caf\u00e9.py"]
