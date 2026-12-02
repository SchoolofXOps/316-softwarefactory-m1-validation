#!/usr/bin/env python3
"""supply_chain_check.py: two small checks on what the factory pulls in.

pins   every `uses:` in the workflows, and in this repository's local actions, names a full
       40-character commit (or a docker image by digest, or a path in this repository), and every
       job container and service image has a digest. A tag can be moved after you reviewed it.
       Module 10 adds the images that an action starts from its inputs: an `image:` input, and an
       `image=` option in `driver-opts:`, must be by digest, and setup-qemu-action and
       setup-buildx-action must be given one (their defaults are moving tags).
       It checks the FORM. It does not check that a commit is the version its comment says.
images every image the app's and the factory's own Dockerfiles use (FROM, COPY --from,
       RUN --mount from=) has a digest, is an earlier stage, or is `scratch`. Packages installed
       inside a build (apt, npm) are not covered. Module 11 adds the images that compose files
       start (observe/compose.yaml, gateway/compose.yaml; a `build:` with no pinned image is a
       finding) and every *_IMAGE value in sandbox/images.env.
lock   what changed in uv.lock between two versions. Whole records are compared, so a new URL or
       hash at the same version is a change. In every added or changed record, the source must be
       the default index, and every wheel and source archive needs a sha256 and that index's own
       download host. Any change needs a person (`needs_person`).

Usage:  supply_chain_check.py pins [--workflows .github/workflows]
        supply_chain_check.py images [--root .]
        supply_chain_check.py lock --base FILE --head FILE
Exit:   0 ok, 1 a finding, 2 a file could not be read, or there was nothing to check.
Standard library plus PyYAML (a dev dependency).
"""

import argparse
import json
import re
import sys
import tomllib
from pathlib import Path
from urllib.parse import urlsplit

import yaml

SHA = re.compile(r"^[\w.-]+/[\w.-]+(?:/[\w./-]+)?@[0-9a-f]{40}$")
DIGEST = re.compile(r"^docker://[^@\s]+@sha256:[0-9a-f]{64}$")
IMAGE = re.compile(r"^[^@\s]+@sha256:[0-9a-f]{64}$")
SHA256 = re.compile(r"^sha256:[0-9a-f]{64}$")
DEFAULT_INDEX = "https://pypi.org/simple"
DOWNLOAD_HOST = "files.pythonhosted.org"


def _uses(workflow):
    for job_name, job in (workflow.get("jobs") or {}).items():
        if "uses" in job:
            yield job_name, job["uses"]
        for index, step in enumerate(job.get("steps") or []):
            if "uses" in step:
                yield f"{job_name}/{step.get('name') or step.get('id') or index}", step["uses"]
    for index, step in enumerate((workflow.get("runs") or {}).get("steps") or []):  # local action
        if "uses" in step:
            yield f"step {index}", step["uses"]


def _job_images(workflow):
    for job_name, job in (workflow.get("jobs") or {}).items():
        for image in [job.get("container"), *(job.get("services") or {}).values()]:
            if image:
                yield job_name, image.get("image") if isinstance(image, dict) else image


# Actions that start a container from an image of their own when not told which. Both defaults are
# tags that move, so the input must be given, not just be well formed when it is there.
IMAGE_INPUT_REQUIRED = {
    "docker/setup-qemu-action": "image",
    "docker/setup-buildx-action": "driver-opts",
}


def _action_image_findings(job_name, index, step):
    """Findings for the images an action's `with:` inputs name. `where` is job/step/input."""
    given = step.get("with") or {}
    if not isinstance(given, dict):
        return
    label = step.get("name") or step.get("id") or index
    action = str(step.get("uses", "")).split("@")[0].lower()
    required = IMAGE_INPUT_REQUIRED.get(action)
    if required and required not in given:
        yield f"{job_name}/{label}/{required}", "(not set: the action's default is a moving tag)"
    if "image" in given and not IMAGE.match(str(given["image"]).strip()):
        yield f"{job_name}/{label}/image", str(given["image"])
    if "driver-opts" in given:
        options = [o.strip() for o in str(given["driver-opts"]).splitlines() if o.strip()]
        images = [o.split("=", 1)[1] for o in options if o.startswith("image=")]
        if not images and action == "docker/setup-buildx-action":
            yield f"{job_name}/{label}/driver-opts", "(no image=, so BuildKit's default tag)"
        for image in images:
            if not IMAGE.match(image):
                yield f"{job_name}/{label}/driver-opts", f"image={image}"


def _step_inputs(workflow):
    for job_name, job in (workflow.get("jobs") or {}).items():
        for index, step in enumerate(job.get("steps") or []):
            yield from _action_image_findings(job_name, index, step)
    for index, step in enumerate((workflow.get("runs") or {}).get("steps") or []):  # local action
        yield from _action_image_findings("action", index, step)


def check_pins(name, text):
    findings = []
    workflow = yaml.safe_load(text) or {}
    for where, ref in _uses(workflow):
        ref = str(ref)
        if ref.startswith("./") or SHA.match(ref) or DIGEST.match(ref):
            continue
        findings.append({"workflow": name, "where": where, "uses": ref})
    for where, image in _job_images(workflow):
        if not IMAGE.match(str(image)):
            findings.append({"workflow": name, "where": where, "uses": str(image)})
    for where, value in _step_inputs(workflow):
        findings.append({"workflow": name, "where": where, "uses": value})
    return {"ok": not findings, "findings": findings}


def check_dockerfile(name, text):
    """FROM, COPY --from and RUN --mount=...,from= must name a digest or an earlier stage."""
    findings, stages = [], set()
    for line in re.sub(r"\\\n", " ", text).splitlines():
        words = line.split()
        if not words or words[0].startswith("#"):
            continue
        images = re.findall(r"(?:--from=|\bfrom=)([^\s,]+)", line)
        if words[0].upper() == "FROM":
            images = [next((w for w in words[1:] if not w.startswith("--")), "")]
        for image in images:
            if not (IMAGE.match(image) or image.lower() in stages | {"scratch"} or image == "0"):
                findings.append({"file": name, "image": image})
        if words[0].upper() == "FROM" and len(words) > 3 and words[-2].upper() == "AS":
            stages.add(words[-1].lower())
    return {"ok": not findings, "findings": findings}


def check_compose(name, text):
    """Every service's image needs a digest. A service that is built here has no image to pin."""
    findings = []
    for service, spec in ((yaml.safe_load(text) or {}).get("services") or {}).items():
        image = (spec or {}).get("image")
        if image is None:
            findings.append({"file": name, "image": "build: (no image)", "service": service})
        elif not IMAGE.match(str(image)):
            findings.append({"file": name, "image": str(image), "service": service})
    return {"ok": not findings, "findings": findings}


def check_images_env(name, text):
    findings = []
    for line in text.splitlines():
        key, _, value = line.partition("=")
        if line.startswith("#") or not key.endswith("_IMAGE"):
            continue
        if not IMAGE.match(value.strip()):
            findings.append({"file": name, "image": value.strip()})
    return {"ok": not findings, "findings": findings}


def _packages(text):
    """Whole records by name, version and source: two records of one name are both kept."""
    found = {}
    for p in tomllib.loads(text).get("package", []):
        key = (p["name"], str(p.get("version", "?")), json.dumps(p.get("source"), sort_keys=True))
        found.setdefault(key, []).append(p)
    return found


def _artifact_ok(artifact):
    url = urlsplit(str(artifact.get("url", "")))
    return (
        url.scheme == "https"
        and url.netloc == DOWNLOAD_HOST
        and bool(SHA256.match(str(artifact.get("hash"))))
    )


def _record_findings(name, package):
    source = package.get("source") or {}
    if source in ({"editable": "."}, {"virtual": "."}):  # the project itself
        return
    if source != {"registry": DEFAULT_INDEX}:
        yield f"{name}: source {json.dumps(source)} is not the default index"
        return
    artifacts = list(package.get("wheels") or [])
    if package.get("sdist"):
        artifacts.append(package["sdist"])
    if not artifacts:
        yield f"{name}: no hash in the lock file"
    bad = [a for a in artifacts if not _artifact_ok(a)]
    if bad:
        yield f"{name}: {len(bad)} file(s) without a sha256 or not from {DOWNLOAD_HOST}"


def check_lock(base_text, head_text):
    result = {
        "ok": False,
        "needs_person": False,
        "added": [],
        "changed": [],
        "removed": [],
        "findings": [],
    }
    try:
        base, head = _packages(base_text), _packages(head_text)
    except (tomllib.TOMLDecodeError, KeyError, TypeError, AttributeError) as error:
        result["findings"].append({"reason": f"lock file unreadable: {type(error).__name__}"})
        return result
    old_versions, new_versions = {}, {}
    for key in base:
        old_versions.setdefault(key[0], set()).add(key)
    for key in head:
        new_versions.setdefault(key[0], set()).add(key)
    for key, records in sorted(head.items()):
        if records == base.get(key):
            continue
        name, version, _ = key
        gone = sorted(old_versions.get(name, set()) - new_versions[name])
        if key in base:
            result["changed"].append(f"{name} {version}: its files, hashes or details changed")
        elif gone:
            result["changed"].append(f"{name} {gone[0][1]} -> {version}")
        else:
            result["added"].append(f"{name} {version}")
        for package in records:
            result["findings"] += [{"reason": r} for r in _record_findings(name, package)]
    result["removed"] = [f"{k[0]} {k[1]}" for k in sorted(base) if k[0] not in new_versions]
    dropped = any(k not in head for k in base)
    result["needs_person"] = bool(result["added"] or result["changed"] or dropped)
    result["ok"] = not result["findings"]
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("pins")
    p.add_argument("--workflows", default=".github/workflows")
    i = sub.add_parser("images")
    i.add_argument("--root", default=".")
    k = sub.add_parser("lock")
    k.add_argument("--base", required=True)
    k.add_argument("--head", required=True)
    args = parser.parse_args(argv)
    try:
        if args.cmd == "pins":
            findings = []
            paths = sorted(Path(args.workflows).glob("*.y*ml"))
            if not paths:
                raise OSError(f"no workflow to check in {args.workflows}")
            paths += sorted(Path(args.workflows).parent.glob("actions/**/action.y*ml"))
            for path in paths:
                findings += check_pins(path.name, path.read_text())["findings"]
            for f in findings:
                print(f"UNPINNED {f['workflow']} {f['where']}: {f['uses']}")
            print(f"pins: {'ok' if not findings else 'FAILED'}")
            return 0 if not findings else 1
        if args.cmd == "images":
            root = Path(args.root)
            paths = sorted(
                [
                    *root.glob("Dockerfile"),  # the app image that is delivered (Module 10)
                    *root.glob("factory/*Dockerfile"),
                    *root.glob("sandbox/*Dockerfile"),
                ]
            )
            if not paths:
                raise OSError(f"no Dockerfile to check under {root}")
            findings = []
            for path in paths:
                findings += check_dockerfile(path.name, path.read_text())["findings"]
            for path in sorted(
                [*root.glob("observe/compose.y*ml"), *root.glob("gateway/compose.y*ml")]
            ):
                findings += check_compose(path.name, path.read_text())["findings"]
            for path in root.glob("sandbox/images.env"):
                findings += check_images_env(path.name, path.read_text())["findings"]
            for f in findings:
                print(f"UNPINNED {f['file']}: {f['image']}")
            print(f"images: {'ok' if not findings else 'FAILED'}")
            return 0 if not findings else 1
        result = check_lock(Path(args.base).read_text(), Path(args.head).read_text())
    except (OSError, yaml.YAMLError) as error:
        print(f"supply_chain_check: {error}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
