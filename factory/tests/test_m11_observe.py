"""Module 11: the laptop viewer (observe/compose.yaml): a collector and a trace viewer that only
this machine can reach, both pinned.
"""

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
COMPOSE = ROOT / "observe" / "compose.yaml"
PINNED = re.compile(r"^[a-z0-9./_-]+(:[\w.-]+)?@sha256:[0-9a-f]{64}$")


def services():
    return yaml.safe_load(COMPOSE.read_text())["services"]


def test_every_published_port_is_bound_to_localhost_only():
    published = 0
    for name, svc in services().items():
        for port in svc.get("ports", []):
            published += 1
            assert str(port).startswith("127.0.0.1:"), (name, port)
        assert svc.get("network_mode") != "host", name
    assert published >= 3  # OTLP in, the trace viewer, the metrics page


def test_images_are_pinned_and_the_collector_is_the_sandbox_one():
    images = {name: svc["image"] for name, svc in services().items()}
    for name, image in images.items():
        assert PINNED.match(image), (name, image)
    pins = dict(
        line.split("=", 1)
        for line in (ROOT / "sandbox" / "images.env").read_text().splitlines()
        if "=" in line and not line.startswith("#")
    )
    assert images["collector"] == pins["OTEL_COLLECTOR_IMAGE"]


def test_nothing_runs_privileged_and_the_inbox_is_read_only():
    for name, svc in services().items():
        assert not svc.get("privileged"), name
        assert "ALL" in svc.get("cap_drop", []), name
        assert svc.get("read_only") is True, name
    volumes = services()["collector"]["volumes"]
    assert any(v.endswith(":/inbox:ro") for v in volumes)


def test_the_viewer_collector_reads_the_run_files_and_exports_nowhere_outside():
    config = yaml.safe_load((ROOT / "observe" / "collector.yaml").read_text())
    receivers = set(config["receivers"])
    # The component names the collector does not call deprecated (it warned on the old aliases
    # `otlpjsonfile` and `otlp` for the exporter, in the live run of v0.166.0).
    wanted = {"otlp", "otlp_json_file/traces", "otlp_json_file/metrics", "otlp_json_file/logs"}
    assert wanted <= receivers
    assert "otlp_grpc/jaeger" in config["exporters"]
    for name, exporter in config["exporters"].items():
        endpoint = str((exporter or {}).get("endpoint", ""))
        assert endpoint in ("", "jaeger:4317", "0.0.0.0:8889"), (name, endpoint)
