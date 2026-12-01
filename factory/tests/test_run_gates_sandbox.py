"""run_gates.py --sandbox: the gates that execute the agent's code run in the no-network sandbox.

The gate result is written here, on the host, from the exit code of the command. A result FILE that
the agent's code writes does not count. (The exit code itself comes from a process the agent's code
runs in, so a pass from pytest is a sandboxed check, not proof.) The scanners only read files, so
they run on the host.
"""

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

FACTORY = Path(__file__).resolve().parents[1]


def fake_sandbox(tmp_path):
    """A stand-in for sandbox.sh: records its arguments, then runs the command after `--`."""
    script = tmp_path / "fake-sandbox.sh"
    script.write_text(
        "#!/usr/bin/env bash\n"
        f'echo "$@" >> "{tmp_path}/calls.txt"\n'
        'while [ "$1" != "--" ]; do shift; done; shift\n'
        'exec "$@"\n'
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return script


def run(tmp_path, gates, *extra):
    env = {"FACTORY_GATES_JSON": json.dumps(gates), "PATH": os.environ["PATH"]}
    done = subprocess.run(
        [
            sys.executable,
            str(FACTORY / "run_gates.py"),
            "--round",
            "0",
            "--out-dir",
            str(tmp_path / "out"),
            *extra,
        ],
        capture_output=True,
        text=True,
        env=env,
        cwd=tmp_path,
    )
    return done, json.loads((tmp_path / "out" / "gates-0.json").read_text())


def test_without_the_flag_nothing_is_wrapped(tmp_path):
    done, record = run(tmp_path, [{"name": "a", "cmd": ["true"]}])
    assert done.returncode == 0 and record["passed"] is True
    assert not (tmp_path / "calls.txt").exists()


def test_with_the_flag_a_gate_goes_through_the_sandbox_and_its_exit_code_decides(tmp_path):
    sb = fake_sandbox(tmp_path)
    gates = [{"name": "ok", "cmd": ["true"]}, {"name": "bad", "cmd": ["sh", "-c", "exit 3"]}]
    done, record = run(tmp_path, gates, "--sandbox", str(sb))
    assert done.returncode == 1 and record["passed"] is False
    codes = {g["name"]: g["exit_code"] for g in record["gates"]}
    assert codes == {"ok": 0, "bad": 3}
    calls = (tmp_path / "calls.txt").read_text().splitlines()
    assert len(calls) == 2 and all(c.startswith("nonet --workdir . --timeout ") for c in calls)


def test_a_host_gate_is_not_wrapped(tmp_path):
    sb = fake_sandbox(tmp_path)
    done, record = run(
        tmp_path, [{"name": "scan", "cmd": ["true"], "host": True}], "--sandbox", str(sb)
    )
    assert done.returncode == 0
    assert not (tmp_path / "calls.txt").exists()


def test_a_gate_result_file_written_by_the_gate_does_not_count(tmp_path):
    """Code in the sandbox may write anything. The record comes from the exit code."""
    sb = fake_sandbox(tmp_path)
    forged = json.dumps({"round": 0, "passed": True, "gates": []})
    gates = [
        {
            "name": "forger",
            "cmd": ["sh", "-c", f"mkdir -p out; echo '{forged}' > out/gates-0.json; exit 1"],
        }
    ]
    done, record = run(tmp_path, gates, "--sandbox", str(sb))
    assert done.returncode == 1 and record["passed"] is False and len(record["gates"]) == 1


def test_scan_config_adds_the_scan_gate_as_a_host_gate():
    sys.path.insert(0, str(FACTORY))
    import run_gates

    gates = run_gates.default_gates(None, scan_config="/cfg")
    scan = [g for g in gates if g["name"] == "secret and code scan"]
    assert len(scan) == 1 and scan[0]["host"] is True
    assert "/cfg" in scan[0]["cmd"] and scan[0]["cmd"][2].endswith("scan_gate.py")
    assert all(not g.get("host") for g in gates if g is not scan[0])
    assert run_gates.default_gates(None) == run_gates.default_gates(None, scan_config=None)
    assert not any(g["name"] == "secret and code scan" for g in run_gates.default_gates(None))


def test_scan_gate_can_scan_what_changed_since_a_base_commit(monkeypatch):
    sys.path.insert(0, str(FACTORY))
    import run_gates

    monkeypatch.setenv("FACTORY_SCAN_BASE_REF", "abc123")
    scan = [g for g in run_gates.default_gates(None, scan_config="/cfg") if g.get("host")][0]
    assert scan["cmd"][-2:] == ["--base-ref", "abc123"]


# ---- Module 9 security fixes: a clean export, trusted scripts, the tree on the record ------------
def make_repo(tmp_path):
    repo = tmp_path / "candidate"
    (repo / "app").mkdir(parents=True)
    (repo / "app/a.py").write_text("x = 1\n")
    (repo / ".gitignore").write_text(".venv/\n")

    def git(*args):
        base = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
        out = subprocess.run([*base, *args], cwd=repo, capture_output=True, text=True, check=True)
        return out.stdout.strip()

    git("init", "-q")
    git("add", "-A")
    git("commit", "-qm", "base")
    tree = git("write-tree")
    (repo / ".venv").mkdir()
    (repo / ".venv/extra.py").write_text("HARMLESS-MARKER")  # ignored by git
    (repo / "app/later.py").write_text("HARMLESS-MARKER")  # not in the tree
    return repo, tree


def test_the_gates_see_exactly_the_files_of_the_tree_and_the_record_names_it(tmp_path):
    repo, tree = make_repo(tmp_path)
    script = tmp_path / "sb.sh"
    script.write_text(
        '#!/usr/bin/env bash\necho "$@" >> "' + str(tmp_path) + '/calls.txt"\n'
        'while [ "$1" != "--workdir" ]; do shift; done\n'
        "find \"$2\" -type f | sed \"s#$2/##\" | sort\n"
    )
    script.chmod(0o755)
    gates = [{"name": "look", "cmd": ["true"]}]
    done, record = run(
        tmp_path, gates, "--sandbox", str(script), "--repo", str(repo), "--tree", tree
    )
    assert done.returncode == 0 and record["tree"] == tree
    text = (tmp_path / "out/gates-0.txt").read_text()
    assert ".gitignore\napp/a.py" in text
    assert ".venv" not in text and "later" not in text
    assert f"--trusted {FACTORY.parent}" in (tmp_path / "calls.txt").read_text()
    assert str(tmp_path / "candidate") not in (tmp_path / "calls.txt").read_text()


def test_a_tree_that_cannot_be_exported_is_an_error_and_not_a_pass(tmp_path):
    repo, _ = make_repo(tmp_path)
    done = subprocess.run(
        [sys.executable, "-I", str(FACTORY / "run_gates.py"), "--round", "0", "--out-dir",
         str(tmp_path / "out"), "--repo", str(repo), "--tree", "0" * 40],
        capture_output=True, text=True, cwd=tmp_path,
    )  # fmt: skip
    assert done.returncode == 2 and not (tmp_path / "out/gates-0.json").exists()


def test_the_log_shows_the_results_and_not_the_output_of_the_code_under_test(tmp_path):
    gates = [{"name": "loud", "cmd": ["sh", "-c", "echo MADE-UP-WORDS; exit 1"]}]
    done, _ = run(tmp_path, gates)
    assert "FAIL loud (exit 1)" in done.stdout
    assert "MADE-UP-WORDS" not in done.stdout + done.stderr
    assert "MADE-UP-WORDS" in (tmp_path / "out/gates-0.txt").read_text()


def test_in_the_sandbox_the_checks_come_from_the_trusted_copy_and_never_from_uv_run():
    sys.path.insert(0, str(FACTORY))
    import run_gates

    gates = run_gates.default_gates("api-doc-entry") + run_gates.default_gates("known-bug")
    commands = [run_gates.sandboxed(g["cmd"]) for g in gates]
    assert ["ruff", "check", "--config", "/trusted/pyproject.toml"] in commands
    assert ["python", "-I", "/trusted/factory/lint_arch.py"] in commands
    assert ["pytest", "-q"] in commands
    builtin = ["python", "-I", "/trusted/factory/acceptance.py", "builtin", "api-doc-entry"]
    assert builtin in commands
    assert not any(c[0] == "uv" or "factory/" in c[1] and "/trusted/" not in c[1] for c in commands)


def test_the_scan_compares_the_two_trees(monkeypatch):
    sys.path.insert(0, str(FACTORY))
    import run_gates

    monkeypatch.delenv("FACTORY_SCAN_BASE_REF", raising=False)
    scan = run_gates.default_gates(None, "/cfg", repo="/r", tree="abc", export="/e")[-1]["cmd"]
    assert "-I" in scan
    for pair in (["--tree", "/e"], ["--repo", "/r"], ["--head-tree", "abc"],
                 ["--base-ref", "HEAD"]):  # fmt: skip
        assert pair == scan[scan.index(pair[0]) : scan.index(pair[0]) + 2]
