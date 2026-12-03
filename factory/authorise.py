#!/usr/bin/env python3
"""authorise.py: may this person start a build for this ticket?

One rule, written here so a reader does not have to infer it from the workflow:

  Who: the person who applied `factory:build` must have write, maintain or admin access to the
       repository. The action does the same check again on its own; this one is explicit and
       visible, and it runs before any agent step.
  What: the ticket must have passed admission.
        - `needs-human` on the ticket (admission held it, or it is a high-tier ticket) means a
          person must decide. Applying `factory:build` IS that decision, so it counts only from
          a maintainer (maintain or admin). A writer may not overrule the hold.
        - otherwise `factory:ready` must be on the ticket.
        - a ticket with neither label has not been through admission and is refused.
  `needs-human` is checked first, so a stale `factory:ready` next to it cannot bypass the hold.

Usage:  uv run python factory/authorise.py --role ROLE --labels-json '["factory:ready"]'
Exit:   0 allowed, 1 refused (the JSON says why), 2 usage error.
ROLE is the `role_name` that GitHub's collaborator-permission API returns for the person.
Standard library only.
"""

import argparse
import json
import re
import sys

WRITERS = {"write", "maintain", "admin"}
MAINTAINERS = {"maintain", "admin"}
READY = "factory:ready"
HOLDOUT_LABEL = re.compile(r"holdout:([a-z0-9_-]{1,40})")
HELD = "needs-human"


def decide(role, labels):
    role = (role or "").strip()
    labels = set(labels)
    if role not in WRITERS:
        return {
            "allowed": False,
            "rule": "actor-cannot-write",
            "reason": f"The person who applied the label has access '{role or 'none'}'. "
            "Starting a build needs write, maintain or admin access.",
        }
    if HELD in labels:
        if role in MAINTAINERS:
            return {
                "allowed": True,
                "rule": "maintainer-override",
                "reason": "The ticket is held for a person; a maintainer applied the build "
                "label, which is that decision.",
            }
        return {
            "allowed": False,
            "rule": "hold-needs-maintainer",
            "reason": f"The ticket is held for a person (needs-human). Only a maintainer may "
            f"overrule that, and this person has access '{role}'.",
        }
    if READY in labels:
        return {
            "allowed": True,
            "rule": "writer-and-admitted",
            "reason": "The ticket passed admission and a person with write access applied the "
            "build label.",
        }
    return {
        "allowed": False,
        "rule": "not-admitted",
        "reason": "The ticket has not passed admission (no factory:ready label). Edit it so "
        "admission can check it, or have a maintainer decide on a held ticket.",
    }


def expected_categories(issues, roles):
    """The hidden-scenario categories a writer said must run for these tickets or pull requests.

    `issues` is a list of {"labels": [names now on it], "events": [{"label", "actor"}, ...]} with
    the events of kind `labeled`, oldest first. `roles` maps a login to its `role_name`. A label
    `holdout:<category>` counts only if the person who applied it last has write access (the same
    bar as `factory:build`); anything else is ignored, never trusted. Returns sorted names.
    """
    found = set()
    for item in issues:
        for label in item.get("labels") or []:
            match = HOLDOUT_LABEL.fullmatch(label) if isinstance(label, str) else None
            if not match:
                continue
            actors = [e.get("actor") for e in item.get("events") or [] if e.get("label") == label]
            if actors and roles.get(actors[-1]) in WRITERS:
                found.add(match.group(1))
    return sorted(found)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--role", required=True)
    parser.add_argument("--labels-json", required=True)
    args = parser.parse_args(argv)
    try:
        labels = json.loads(args.labels_json)
        if not isinstance(labels, list):
            raise ValueError("not a list")
    except ValueError:
        print("authorise: --labels-json must be a JSON list of label names", file=sys.stderr)
        return 2
    result = decide(args.role, labels)
    print(json.dumps(result))
    return 0 if result["allowed"] else 1


if __name__ == "__main__":
    sys.exit(main())
