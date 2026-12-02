#!/usr/bin/env python3
"""set_image.py: write one image name and digest into the GitOps folder, and nothing else.

The deliver workflow runs this in the one job that can push. It edits exactly two lines of
deploy/courseflow/kustomization.yaml, the `newName:` and `digest:` of the single image entry
named `courseflow`, and refuses anything it does not expect:

  a digest that is not sha256 and 64 lower-case hex characters (a tag can be moved later);
  a name outside ghcr.io, or not in lower case (the registry's own rule);
  a name that is not ghcr.io/ plus the repository this run belongs to (--repository OWNER/REPO):
    the workflow's own image is the only image its deploy pull request may name;
  a file with a tag, a second image entry, a second `courseflow` entry, or a missing line.

Usage:  python3 -I factory/set_image.py --file deploy/courseflow/kustomization.yaml \
            --name ghcr.io/OWNER/REPO --repository OWNER/REPO --digest sha256:... [--check]
        --check reads the file and changes nothing.
Exit:   0 written (or unchanged), 2 refused. Standard library only.
"""

import argparse
import re
import sys
from pathlib import Path

DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
NAME = re.compile(r"ghcr\.io/[a-z0-9][a-z0-9_.-]*/[a-z0-9][a-z0-9_.-]*")
REPOSITORY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*")
ENTRY = "  - name: courseflow"


class Refused(Exception):
    pass


def _image_block(lines):
    """Index of the `images:` line and the lines of its entries, or a refusal."""
    if lines.count("images:") != 1:
        raise Refused("expected one `images:` key")
    start = lines.index("images:")
    end = start + 1
    while end < len(lines) and (lines[end].startswith(" ") or not lines[end].strip()):
        end += 1
    return start, end


def edit(text, name, digest, repository):
    if not REPOSITORY.fullmatch(repository or "") or ".." in repository:
        raise Refused("the repository must be OWNER/REPO")
    if name != f"ghcr.io/{repository.lower()}":
        raise Refused(f"the name must be this repository's own image, ghcr.io/{repository.lower()}")
    if not DIGEST.fullmatch(digest or ""):
        raise Refused("the digest must be sha256: followed by 64 lower-case hex characters")
    if not NAME.fullmatch(name or "") or ".." in name:
        raise Refused("the name must be ghcr.io/OWNER/REPO in lower case")
    lines = text.split("\n")
    start, end = _image_block(lines)
    block = [
        line for line in lines[start + 1 : end] if line.strip() and not line.strip().startswith("#")
    ]
    if block[:1] != [ENTRY] or [line for line in block if line.startswith("  - ")] != [ENTRY]:
        raise Refused("expected exactly one image entry, `- name: courseflow`")
    keys = [line.split(":", 1)[0].strip() for line in block[1:]]
    if sorted(keys) != ["digest", "newName"]:
        raise Refused(f"expected newName and digest only, found {', '.join(keys) or 'nothing'}")
    out = list(lines)
    for index in range(start + 1, end):
        if out[index].startswith("    newName:"):
            out[index] = f"    newName: {name}"
        elif out[index].startswith("    digest:"):
            out[index] = f"    digest: {digest}"
    return "\n".join(out)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--file", required=True)
    parser.add_argument("--name", required=True)
    parser.add_argument("--repository", required=True, help="OWNER/REPO the image belongs to")
    parser.add_argument("--digest", required=True)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)
    path = Path(args.file)
    try:
        text = path.read_text()
        new = edit(text, args.name, args.digest, args.repository)
    except (OSError, Refused) as error:
        print(f"set_image: refused: {error}", file=sys.stderr)
        return 2
    if args.check:
        print("set_image: the file has the expected shape")
    elif new == text:
        print(f"set_image: unchanged, already {args.name}@{args.digest}")
    else:
        path.write_text(new)
        print(f"set_image: {path} now names {args.name}@{args.digest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
