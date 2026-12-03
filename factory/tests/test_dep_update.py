"""Module 13: how the factory recognises a dependency update (factory/dep_update.py).

A dependency update is recognised from the change itself, never from a label:
  - exactly one file changes, `uv.lock` at the root, edited in place;
  - the lock file's header and its set of packages are the same;
  - exactly one package changes, from the default index, to a newer plain release (no pre-release,
    no local or post version), with the same dependencies, and only its version and its files
    (each from the index's download host with a sha256, at least one wheel, named for that
    version) change;
  - tier low inside one major version, medium across one;
  - it was opened by the factory's own workflow (the Actions bot) from a branch named for it.

Fixtures are built at run time: every hash here is computed, none is written out.
"""

import hashlib
import json
import re
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import dep_update as du  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
INDEX = "https://pypi.org/simple"
HOST = "https://files.pythonhosted.org/packages"


def digest(text):
    return "sha256:" + hashlib.sha256(text.encode()).hexdigest()


def pkg(name, version, deps=(), wheel=True, sdist=True, source=None, host=HOST, filename=None):
    norm = name.replace("-", "_")
    stem = filename or f"{norm}-{version}"
    record = {"name": name, "version": version, "source": source or {"registry": INDEX}}
    if deps:
        record["dependencies"] = [{"name": d} for d in deps]
    if sdist:
        url = f"{host}/aa/{stem}.tar.gz"
        record["sdist"] = {"url": url, "hash": digest(stem + "s"), "size": 10}
    if wheel:
        record["wheels"] = [
            {"url": f"{host}/bb/{stem}-py3-none-any.whl", "hash": digest(stem + "w"), "size": 9}
        ]
    return record


def _value(v):
    if isinstance(v, dict):
        return "{ " + ", ".join(f"{k} = {_value(x)}" for k, x in v.items()) + " }"
    if isinstance(v, list):
        return "[\n" + "".join(f"    {_value(x)},\n" for x in v) + "]"
    if isinstance(v, int):
        return str(v)
    return json.dumps(v)


def lock(*packages, header='version = 1\nrevision = 2\nrequires-python = ">=3.12"\n'):
    out = [header]
    project = {"name": "courseflow", "version": "0.1.0", "source": {"editable": "."}}
    for p in (project, *packages):
        out.append("\n[[package]]\n" + "".join(f"{k} = {_value(v)}\n" for k, v in p.items()))
    return "".join(out)


BASE = [
    pkg("click", "8.5.1"),
    pkg("h11", "0.16.0"),
    pkg("uvicorn", "0.54.0", deps=("click", "h11")),
]


def head_with(*replacements):
    by_name = {p["name"]: p for p in BASE}
    for p in replacements:
        by_name[p["name"]] = p
    return lock(*by_name.values())


def classify(head, paths=("uv.lock",), base=None):
    return du.classify(base or lock(*BASE), head, list(paths))


# --- what is recognised --------------------------------------------------------------------------


def test_a_minor_bump_of_one_existing_package_is_a_low_tier_dependency_update():
    result = classify(head_with(pkg("uvicorn", "0.55.0", deps=("click", "h11"))))
    assert result["ok"] is True, result["reasons"]
    assert result["class"] == "dependency-update"
    assert (result["package"], result["from"], result["to"], result["tier"]) == (
        "uvicorn",
        "0.54.0",
        "0.55.0",
        "low",
    )
    assert result["reasons"] == []


def test_a_patch_bump_is_low_and_a_major_bump_is_medium():
    assert classify(head_with(pkg("click", "8.5.2")))["tier"] == "low"
    assert classify(head_with(pkg("click", "9.0.0")))["tier"] == "medium"
    assert classify(head_with(pkg("h11", "1.0.0")))["tier"] == "medium"


def test_a_wheel_only_update_is_fine_without_a_source_archive():
    assert classify(head_with(pkg("click", "8.5.2", sdist=False)))["ok"] is True


# --- what is not ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "paths,why",
    [
        (("uv.lock", "pyproject.toml"), "only uv.lock"),
        (("pyproject.toml",), "only uv.lock"),
        (("uv.lock", "app/main.py"), "only uv.lock"),
        (("sub/uv.lock",), "only uv.lock"),
        ((), "only uv.lock"),
    ],
)
def test_any_other_file_in_the_change_is_not_a_dependency_update(paths, why):
    result = classify(head_with(pkg("click", "8.5.2")), paths=paths)
    assert result["ok"] is False and result["class"] is None
    assert any(why in r for r in result["reasons"])


@pytest.mark.parametrize(
    "head,why",
    [
        (lambda: head_with(pkg("click", "8.5.0")), "not newer"),
        (lambda: head_with(pkg("click", "8.5.1")), "no package changed"),
        (lambda: head_with(pkg("click", "8.6.0rc1")), "plain release"),
        (lambda: head_with(pkg("click", "8.6.0.dev1")), "plain release"),
        (lambda: head_with(pkg("click", "8.6.0.post1")), "plain release"),
        (lambda: head_with(pkg("click", "8.6.0+local")), "plain release"),
        (lambda: head_with(pkg("click", "1!8.6.0")), "plain release"),
        (lambda: head_with(pkg("click", "8.6.0"), pkg("h11", "0.16.1")), "one package"),
        (lambda: head_with(pkg("uvicorn", "0.55.0", deps=("click",))), "dependencies"),
        (
            lambda: head_with(pkg("uvicorn", "0.55.0", deps=("click", "h11", "anyio"))),
            "dependencies",
        ),
        (lambda: lock(*BASE, pkg("anyio", "4.16.0")), "added or removed"),
        (lambda: lock(*BASE[:2]), "added or removed"),
        (
            lambda: head_with(pkg("click", "8.5.2", source={"git": "https://example.invalid/c"})),
            "default index",
        ),
        (
            lambda: head_with(
                pkg("click", "8.5.2", source={"registry": "https://example.invalid/s"})
            ),
            "default index",
        ),
        (
            lambda: head_with(pkg("click", "8.5.2", host="https://example.invalid/p")),
            "download host",
        ),
        (lambda: head_with(pkg("click", "8.5.2", wheel=False)), "wheel"),
        (lambda: head_with(pkg("click", "8.5.2", filename="click-8.4.0")), "named for"),
        (lambda: head_with(pkg("click", "8.5.2", filename="other-8.5.2")), "named for"),
        (
            lambda: lock(*BASE, header='version = 1\nrevision = 3\nrequires-python = ">=3.12"\n'),
            "header",
        ),
        (lambda: "this is [not toml", "cannot be read"),
    ],
)
def test_anything_else_in_the_lock_file_is_not_a_dependency_update(head, why):
    result = classify(head())
    assert result["ok"] is False and result["class"] is None
    assert any(why in r for r in result["reasons"]), result["reasons"]


def test_a_hash_without_sha256_is_refused():
    bad = pkg("click", "8.5.2")
    bad["wheels"][0]["hash"] = "md5:" + "0" * 32
    result = classify(head_with(bad))
    assert result["ok"] is False and any("sha256" in r for r in result["reasons"])


def test_the_project_itself_never_counts_as_the_updated_package():
    base = lock(*BASE)
    old = 'name = "courseflow"\nversion = "0.1.0"'
    head = base.replace(old, old.replace("0.1.0", "0.2.0"))
    result = classify(head, base=base)
    assert result["ok"] is False


def test_duplicate_package_names_are_refused():
    result = classify(lock(*BASE, pkg("click", "8.6.0")))
    assert result["ok"] is False


# --- versions ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "old,new,newer",
    [
        ("1.0", "1.0.1", True),
        ("1.9", "1.10", True),
        ("1.10", "1.9", False),
        ("2", "2.0", False),
        ("0.54.0", "0.55.0", True),
        ("1.45.2", "1.45.3", True),
    ],
)
def test_release_versions_compare_numerically(old, new, newer):
    assert (du.release(new) > du.release(old)) is newer


# --- the real lock file --------------------------------------------------------------------------


def _bump_in_real_lock(name):
    """Bump `name` by one patch release in this repository's own uv.lock, whatever it holds now."""
    text = (ROOT / "uv.lock").read_text()
    old = re.search(rf'\[\[package\]\]\nname = "{re.escape(name)}"\nversion = "([^"]+)"', text)[1]
    parts = old.split(".")
    new = ".".join(parts[:-1] + [str(int(parts[-1]) + 1)])
    norm = name.replace("-", "_")
    start = text.index(f'[[package]]\nname = "{name}"\nversion = "{old}"')
    end = text.find("[[package]]", start + 10)
    block = text[start:end]
    new_block = block.replace(f'version = "{old}"', f'version = "{new}"').replace(
        f"{norm}-{old}", f"{norm}-{new}"
    )
    lines = []
    for line in new_block.split("\n"):
        if 'hash = "sha256:' in line:
            head, _, rest = line.partition('hash = "sha256:')
            line = head + 'hash = "' + digest(line) + rest[64:]
        lines.append(line)
    return text, text[:start] + "\n".join(lines) + text[end:], old, new


@pytest.mark.parametrize("name", ["opentelemetry-api", "uvicorn"])
def test_a_patch_bump_of_the_lab_packages_is_recognised_on_the_real_lock_file(name):
    # State-tolerant: the lab itself moves these packages (found by the live checks).
    base, head, old, new = _bump_in_real_lock(name)
    result = du.classify(base, head, ["uv.lock"])
    assert result["ok"] is True, result["reasons"]
    got = (result["package"], result["from"], result["to"], result["tier"])
    assert got == (name, old, new, "low")


# --- who opened it -------------------------------------------------------------------------------


TIP = "d" * 40
CHANGE = {"ok": True, "package": "uvicorn", "from": "0.54.0", "to": "0.55.0", "tier": "low"}


def pr(**kw):
    data = {
        "state": "open",
        "draft": False,
        "user": {"login": "github-actions[bot]"},
        "head": {"ref": "deps/uvicorn-0.55.0", "sha": "a" * 40, "repo": {"full_name": "o/r"}},
        "base": {"ref": "main", "repo": {"full_name": "o/r"}},
        "labels": [{"name": "class:dependency-update"}],
    }
    data.update(kw)
    return data


def test_the_known_source_is_the_factorys_own_workflow_on_a_branch_named_for_the_change():
    assert du.source_problems(pr(), CHANGE, "main") == []
    assert du.branch_for("uvicorn", "0.55.0") == "deps/uvicorn-0.55.0"


@pytest.mark.parametrize(
    "kw,why",
    [
        ({"user": {"login": "someone"}}, "opened by"),
        (
            {"head": {"ref": "deps/uvicorn-0.56.0", "sha": "a" * 40, "repo": {"full_name": "o/r"}}},
            "branch",
        ),
        (
            {"head": {"ref": "deps/uvicorn-0.55.0", "sha": "a" * 40, "repo": {"full_name": "x/r"}}},
            "fork",
        ),
        ({"head": {"ref": "deps/uvicorn-0.55.0", "sha": "a" * 40, "repo": None}}, "fork"),
        ({"base": {"ref": "release", "repo": {"full_name": "o/r"}}}, "default branch"),
        ({"state": "closed"}, "open"),
        ({"draft": True}, "draft"),
    ],
)
def test_anyone_or_anything_else_is_not_the_known_source(kw, why):
    problems = du.source_problems(pr(**kw), CHANGE, "main")
    assert any(why in p for p in problems), problems


def test_a_change_that_was_not_recognised_has_no_known_source():
    assert du.source_problems(pr(), {"ok": False}, "main")


# --- the facts the merge policy reads ------------------------------------------------------------


def check(**kw):
    data = {
        "head_sha": "a" * 40,
        "tree": "t" * 40,
        "paths": ["uv.lock"],
        "change": CHANGE,
        "gates": "pass",
        "policy": "pass",
        "release": {"ok": True, "problems": []},
        "default_tip": TIP,
    }
    data.update(kw)
    return data


def test_facts_for_a_recognised_green_update():
    facts = du.facts(pr(), check(), "main", {"provenance_ok": True, "demotions": []}, TIP)
    assert facts["task_class"] == "dependency-update"
    assert facts["tier"] == "low" and facts["behavior_changed"] is False
    assert facts["checks"] == {"state": "success", "head": "a" * 40, "tree": "t" * 40}
    assert facts["review"] == {"verdict": "pass", "head": "a" * 40}
    assert facts["description"]["state"] == "ok"
    assert facts["instructions_changed"] is False and facts["paths"] == ["uv.lock"]
    assert facts["autonomy"] == {"provenance_ok": True, "demotions": []}


@pytest.mark.parametrize(
    "gates,policy", [("fail", "pass"), ("pass", "fail"), ("", ""), (None, None)]
)
def test_a_gate_that_did_not_pass_fails_the_checks_evidence(gates, policy):
    facts = du.facts(pr(), check(gates=gates, policy=policy), "main", {}, TIP)
    assert facts["checks"]["state"] == "failure"


def test_an_unrecognised_change_or_source_has_no_class_and_a_failing_review():
    for p, c in ((pr(user={"login": "x"}), check()), (pr(), check(change={"ok": False}))):
        facts = du.facts(p, c, "main", {}, TIP)
        assert facts["task_class"] is None
        assert facts["review"]["verdict"] == "fail"


def test_a_risk_label_raises_the_tier():
    p = pr(labels=[{"name": "class:dependency-update"}, {"name": "risk:high"}])
    assert du.facts(p, check(), "main", {})["tier"] == "high"


# --- making the change (the fixture script) ------------------------------------------------------


@pytest.mark.parametrize(
    "name,version",
    [
        ("uvicorn;rm", "1.0"),
        ("-x", "1.0"),
        ("uvicorn", "1.0rc1"),
        ("uvicorn", "latest"),
        ("uvicorn", "1.0 --index-url=x"),
        ("", "1.0"),
    ],
)
def test_make_refuses_a_name_or_version_that_is_not_plain(tmp_path, name, version):
    with pytest.raises(ValueError):
        du.make(tmp_path, name, version, runner=lambda *a, **k: pytest.fail("ran uv"))


def test_make_runs_uv_lock_for_exactly_that_package_and_checks_the_result(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    run = lambda *a: subprocess.run(["git", "-C", str(repo), *a], check=True, capture_output=True)  # noqa: E731
    run("init", "-q", "-b", "main")
    (repo / "uv.lock").write_text(lock(*BASE))
    run("add", "uv.lock")
    run("-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "base")
    calls = []

    def fake_uv(cmd, cwd):
        calls.append((cmd, cwd))
        new = head_with(pkg("uvicorn", "0.55.0", deps=("click", "h11")))
        (Path(cwd) / "uv.lock").write_text(new)

    result = du.make(repo, "uvicorn", "0.55.0", runner=fake_uv)
    assert calls == [(["uv", "lock", "--upgrade-package", "uvicorn==0.55.0"], str(repo))]
    assert result["ok"] is True and result["to"] == "0.55.0"


def test_make_fails_when_uv_changed_something_else(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    run = lambda *a: subprocess.run(["git", "-C", str(repo), *a], check=True, capture_output=True)  # noqa: E731
    run("init", "-q", "-b", "main")
    (repo / "uv.lock").write_text(lock(*BASE))
    run("add", "uv.lock")
    run("-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "base")

    def fake_uv(cmd, cwd):
        new = head_with(pkg("uvicorn", "0.55.0"), pkg("h11", "0.17.0"))
        (Path(cwd) / "uv.lock").write_text(new)

    result = du.make(repo, "uvicorn", "0.55.0", runner=fake_uv)
    assert result["ok"] is False


# --- H1: the age and the yank of the release, and a wheel that installs without build code -------

GOOD_AGE = "2026-11-20T10:00:00.000000Z"
NOW = datetime(2026, 12, 3, 10, 0, tzinfo=UTC)


def uploaded(hours_ago):
    return (NOW - timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%S.000000Z")


def release_json(name="foo", version="1.1.0", when=GOOD_AGE, yanked=False, wheels=None, sdist=True):
    stem = f"{name.replace('-', '_')}-{version}"
    files = [
        {
            "filename": w,
            "packagetype": "bdist_wheel",
            "upload_time_iso_8601": when,
            "yanked": yanked,
        }
        for w in (wheels or [f"{stem}-py3-none-any.whl"])
    ]
    if sdist:
        files.append({"filename": f"{stem}.tar.gz", "packagetype": "sdist",
                      "upload_time_iso_8601": when, "yanked": yanked})  # fmt: skip
    return {"info": {"name": name, "version": version, "yanked": False}, "urls": files}


def check_release(meta, min_age="7d", name="foo", version="1.1.0"):
    def fetch(url):
        if isinstance(meta, Exception):
            raise meta
        return meta

    return du.check_release(name, version, min_age, NOW, fetch=fetch)


def test_a_release_old_enough_with_a_wheel_that_installs_passes():
    result = check_release(release_json())
    assert result["ok"] is True, result["problems"]
    assert result["age_seconds"] > 7 * 86400


def test_a_release_younger_than_the_floor_is_refused():
    result = check_release(release_json(when=uploaded(1)))
    assert result["ok"] is False
    assert any("younger" in p for p in result["problems"]), result["problems"]


def test_the_newest_file_sets_the_age_of_the_release():
    meta = release_json()
    meta["urls"][-1]["upload_time_iso_8601"] = uploaded(2)
    assert check_release(meta)["ok"] is False


def test_the_lab_value_zero_days_lets_a_fresh_release_through():
    assert check_release(release_json(when=uploaded(1)), min_age="0d")["ok"] is True


@pytest.mark.parametrize("value", ["", None, "soon", "7", "-1d", "0", "1w", "99999999d", "7d\n"])
def test_an_unreadable_floor_counts_as_seven_days(value):
    assert du.min_age_seconds(value) == 7 * 86400
    assert check_release(release_json(when=uploaded(1)), min_age=value)["ok"] is False


@pytest.mark.parametrize(
    "value,seconds", [("0d", 0), ("12h", 43200), ("7d", 604800), ("3d", 259200)]
)
def test_the_floor_reads_hours_and_days(value, seconds):
    assert du.min_age_seconds(value) == seconds


def test_a_yanked_file_or_release_is_refused():
    assert check_release(release_json(yanked=True))["ok"] is False
    meta = release_json()
    meta["info"]["yanked"] = True
    result = check_release(meta)
    assert result["ok"] is False and any("yanked" in p for p in result["problems"])
    meta = release_json()
    meta["urls"][-1]["yanked"] = True  # one yanked file is enough
    assert check_release(meta)["ok"] is False


def test_a_release_with_no_wheel_for_the_gate_image_is_refused():
    result = check_release(release_json(wheels=["foo-1.1.0-cp312-cp312-win_amd64.whl"]))
    assert result["ok"] is False
    assert any("wheel" in p for p in result["problems"]), result["problems"]


@pytest.mark.parametrize(
    "wheels,ok",
    [
        (["foo-1.1.0-py3-none-any.whl"], True),
        (["foo-1.1.0-py2.py3-none-any.whl"], True),
        (["foo-1.1.0-cp312-cp312-manylinux_2_17_x86_64.manylinux2014_x86_64.whl"], True),
        (["foo-1.1.0-cp311-abi3-manylinux2014_x86_64.whl"], True),
        (["foo-1.1.0-py3-none-manylinux_2_17_x86_64.manylinux2014_x86_64.whl"], True),
        (["foo-1.1.0-py3-none-manylinux_2_17_aarch64.whl"], False),
        (["foo-1.1.0-cp313-cp313-manylinux_2_17_x86_64.whl"], False),
        (["foo-1.1.0-cp311-cp311-manylinux_2_17_x86_64.whl"], False),
        (["foo-1.1.0-cp312-cp312-manylinux_2_17_aarch64.whl"], False),
        (["foo-1.1.0-cp312-cp312-macosx_11_0_arm64.whl"], False),
        (["foo-1.1.0-cp312-cp312-win_amd64.whl"], False),
        (["foo-1.1.0-cp312-cp312-musllinux_1_2_x86_64.whl"], False),
        (["foo-1.1.1-py3-none-any.whl"], False),
        (["bar-1.1.0-py3-none-any.whl"], False),
        (["foo-1.1.0.zip"], False),
        (["foo-1.1.0-py3-none-any.whl.exe"], False),
    ],
)
def test_which_wheels_install_in_the_gate_image_with_no_build(wheels, ok):
    assert (du.installable_wheel("foo", "1.1.0", wheels[0]) is not None) is ok


def test_an_index_answer_that_is_not_what_was_asked_for_is_refused():
    assert check_release(release_json(version="1.1.1"))["ok"] is False
    assert check_release(release_json(name="other"))["ok"] is False
    assert check_release({"info": {}, "urls": []})["ok"] is False
    assert check_release({"urls": "x"})["ok"] is False
    assert check_release([])["ok"] is False


@pytest.mark.parametrize("when", [None, "", "yesterday", "2026-12-03T11:00:00.000000Z", 5])
def test_a_missing_or_impossible_upload_time_is_refused(when):
    meta = release_json()
    meta["urls"][0]["upload_time_iso_8601"] = when
    assert check_release(meta)["ok"] is False


@pytest.mark.parametrize("error", [OSError("no network"), TimeoutError("slow"), ValueError("json")])
def test_any_error_asking_the_index_fails_closed(error):
    result = check_release(error)
    assert result["ok"] is False and result["problems"]


@pytest.mark.parametrize(
    "name,version",
    [
        ("foo\n", "1.1.0"),
        ("fo/o", "1.1.0"),
        ("foo", "1.1.0\n"),
        ("foo", "1.1.0rc1"),
        ("", "1.1.0"),
        ("../x", "1.1.0"),
    ],
)
def test_a_name_or_version_that_is_not_plain_never_reaches_the_index(name, version):
    calls = []
    result = du.check_release(name, version, "7d", NOW, fetch=lambda url: calls.append(url))
    assert result["ok"] is False and not calls


def test_the_index_is_asked_at_the_json_address_of_that_release():
    urls = []
    du.check_release("foo-bar", "1.1.0", "7d", NOW,
                     fetch=lambda url: urls.append(url) or release_json("foo-bar"))  # fmt: skip
    assert urls == ["https://pypi.org/pypi/foo-bar/1.1.0/json"]


def test_the_release_command_exits_one_for_a_young_release_and_writes_the_result(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(du, "fetch_json", lambda url: release_json(when=uploaded(1)))
    out = tmp_path / "release.json"

    def run(age):
        argv = [
            "release",
            "--package",
            "foo",
            "--version",
            "1.1.0",
            "--min-age",
            age,
            "--out",
            str(out),
        ]
        return du.main(argv)

    assert run("7d") == 1
    assert json.loads(out.read_text())["ok"] is False
    assert run("0d") == 0
    assert json.loads(out.read_text())["ok"] is True


def _only_wheels(record, names):
    record["wheels"] = [{"url": f"{HOST}/bb/{n}", "hash": digest(n), "size": 9} for n in names]
    return record


def test_a_lock_entry_whose_only_wheel_is_for_windows_is_not_a_dependency_update():
    bad = _only_wheels(pkg("click", "8.5.2"), ["click-8.5.2-cp312-cp312-win_amd64.whl"])
    result = classify(head_with(bad))
    assert result["ok"] is False
    assert any("wheel" in r for r in result["reasons"]), result["reasons"]


def test_a_lock_entry_with_a_wheel_for_the_gate_image_among_others_is_fine():
    good = _only_wheels(
        pkg("click", "8.5.2"),
        [
            "click-8.5.2-cp312-cp312-win_amd64.whl",
            "click-8.5.2-cp312-cp312-manylinux_2_17_x86_64.manylinux2014_x86_64.whl",
        ],
    )
    assert classify(head_with(good))["ok"] is True


def test_a_lock_entry_with_no_wheel_for_this_python_is_refused():
    bad = _only_wheels(pkg("click", "8.5.2"), ["click-8.5.2-cp311-cp311-manylinux_2_17_x86_64.whl"])
    assert classify(head_with(bad))["ok"] is False


def test_every_registry_package_in_this_repositorys_lock_installs_with_no_build():
    # The gate image is built with `--no-build`: a package with no wheel would stop it.
    import tomllib

    packages = tomllib.loads((ROOT / "uv.lock").read_text())["package"]
    for p in packages:
        if (p.get("source") or {}).get("registry"):
            names = [w["url"].rsplit("/", 1)[-1] for w in p.get("wheels") or []]
            assert any(du.installable_wheel(p["name"], p["version"], n) for n in names), p["name"]


# --- L6: the file names must name exactly the target version -------------------------------------


def test_a_wheel_of_another_version_with_the_same_prefix_is_refused():
    bad = pkg("click", "1.2", filename="click-1.2.9")
    base = lock(*[p for p in BASE if p["name"] != "click"], pkg("click", "1.0"))
    head = lock(*[p for p in BASE if p["name"] != "click"], bad)
    result = du.classify(base, head, ["uv.lock"])
    assert result["ok"] is False, result["reasons"]


def test_a_file_that_is_not_a_wheel_listed_as_a_wheel_is_refused():
    bad = _only_wheels(pkg("click", "8.5.2"), ["click-8.5.2.zip"])
    assert classify(head_with(bad))["ok"] is False


def test_a_source_archive_of_another_version_is_refused():
    bad = pkg("click", "8.5.2")
    bad["sdist"]["url"] = f"{HOST}/aa/click-8.5.2.1.tar.gz"
    assert classify(head_with(bad))["ok"] is False


# --- L3: a 0.x minor release is low in this lab, on purpose --------------------------------------


def test_a_zero_x_minor_bump_is_low_in_this_lab_and_medium_when_the_switch_is_on(monkeypatch):
    head = head_with(pkg("uvicorn", "0.55.0", deps=("click", "h11")))
    assert classify(head)["tier"] == "low"
    monkeypatch.setattr(du, "ZERO_MINOR_IS_MEDIUM", True)
    assert classify(head)["tier"] == "medium"
    assert classify(head_with(pkg("uvicorn", "0.54.1", deps=("click", "h11"))))["tier"] == "low"
    assert classify(head_with(pkg("click", "8.6.0")))["tier"] == "low"


# --- the facts: release, and the default branch must not have moved since the check ---------------


def test_a_release_the_check_did_not_clear_fails_the_review_and_says_why():
    bad = {"ok": False, "problems": ["foo 1.1.0 is younger than the floor"]}
    facts = du.facts(pr(), check(release=bad), "main", {}, TIP)
    assert facts["review"]["verdict"] == "fail"
    assert any("younger" in b for b in facts["blockers"])


@pytest.mark.parametrize("release", [None, {}, {"ok": "yes"}, {"ok": False}, "ok"])
def test_no_release_check_means_no_merge(release):
    data = check()
    data["release"] = release
    facts = du.facts(pr(), data, "main", {}, TIP)
    assert facts["review"]["verdict"] == "fail" and facts["blockers"]


def test_a_default_branch_that_moved_since_the_check_blocks_the_merge():
    facts = du.facts(pr(), check(), "main", {}, "e" * 40)
    assert any("moved" in b for b in facts["blockers"]), facts["blockers"]


@pytest.mark.parametrize("tip", [None, ""])
def test_an_unknown_tip_blocks_the_merge(tip):
    assert du.facts(pr(), check(), "main", {}, tip)["blockers"]


def test_a_check_that_recorded_no_tip_blocks_the_merge():
    data = check()
    del data["default_tip"]
    assert du.facts(pr(), data, "main", {}, TIP)["blockers"]


def test_nothing_blocks_a_green_update_on_an_unmoved_branch():
    assert du.facts(pr(), check(), "main", {}, TIP)["blockers"] == []


# --- I1: a trailing newline is not a plain name, version or login --------------------------------


def test_a_trailing_newline_is_not_a_plain_name_or_version():
    for bad in ("foo\n",):
        with pytest.raises(ValueError):
            du.make(".", bad, "1.1.0", runner=lambda *a: None)
    with pytest.raises(ValueError):
        du.make(".", "foo", "1.1.0\n", runner=lambda *a: None)
