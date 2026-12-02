"""Module 11: `supply_chain_check.py images` also covers the images the factory starts from
compose files (observe/, gateway/) and from the sandbox's pinned list (sandbox/images.env).
"""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "factory"))
import supply_chain_check  # noqa: E402

DIGEST = "@sha256:" + "a" * 64


def test_compose_images_need_a_digest_and_a_build_is_named():
    text = f"""services:
  ok: {{image: "otel/x:1.0{DIGEST}"}}
  tag: {{image: "jaegertracing/jaeger:2.23.0"}}
  built: {{build: .}}
"""
    found = supply_chain_check.check_compose("compose.yaml", text)["findings"]
    assert {f["image"] for f in found} == {"jaegertracing/jaeger:2.23.0", "build: (no image)"}


def test_images_env_values_need_a_digest():
    text = f"# a comment\nA_IMAGE=x/y{DIGEST}\nB_IMAGE=x/y:latest\nRETRIES=1\n"
    found = supply_chain_check.check_images_env("images.env", text)["findings"]
    assert [f["image"] for f in found] == ["x/y:latest"]


def test_the_cli_reads_the_module_11_files_and_fails_on_a_tag(tmp_path):
    (tmp_path / "sandbox").mkdir()
    (tmp_path / "observe").mkdir()
    (tmp_path / "sandbox/candidate.Dockerfile").write_text(f"FROM python{DIGEST}\n")
    (tmp_path / "sandbox/images.env").write_text(f"OTEL_COLLECTOR_IMAGE=otel/c{DIGEST}\n")
    (tmp_path / "observe/compose.yaml").write_text("services:\n  j: {image: 'jaeger:2'}\n")
    cli = [sys.executable, str(ROOT / "factory/supply_chain_check.py"), "images", "--root"]
    done = subprocess.run([*cli, str(tmp_path)], capture_output=True, text=True)
    assert done.returncode == 1 and "UNPINNED compose.yaml: jaeger:2" in done.stdout
    (tmp_path / "observe/compose.yaml").write_text(
        f"services:\n  j: {{image: 'jaeger:2{DIGEST}'}}\n"
    )
    done = subprocess.run([*cli, str(tmp_path)], capture_output=True, text=True)
    assert done.returncode == 0, done.stdout


def test_this_repository_passes():
    done = subprocess.run(
        [
            sys.executable,
            str(ROOT / "factory/supply_chain_check.py"),
            "images",
            "--root",
            str(ROOT),
        ],
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stdout


# --- the telemetry viewer, the gateway and the kill-switch file are a person's change -------------


def test_observe_gateway_and_the_stop_file_are_protected_and_tier_high():
    import protected_paths
    import risk

    for path in ("observe/collector.yaml", "observe/compose.yaml", "gateway/litellm.yaml",
                 "gateway/compose.yaml", "factory/STOP", "sandbox/otel/collector.yaml"):
        assert protected_paths.is_protected(path), path
        assert risk.classify_path(path) == "high", path
    assert not protected_paths.is_protected("app/observe.py")
