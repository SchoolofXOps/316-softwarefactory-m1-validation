"""safe_text.py: make text from the agent or from a command safe to print in a workflow log.

A line of workflow output that starts with `::` is a workflow command (`::error::`,
`::add-mask::`, `::stop-commands::`). Text the agent wrote, or that a test printed, must not be
able to issue one. defuse() breaks the leading `::` of any such line and changes nothing else.

Standard library only.
"""


def defuse(text):
    lines = []
    for line in text.splitlines():
        stripped = line.lstrip()
        if stripped.startswith("::"):
            indent = line[: len(line) - len(stripped)]
            line = indent + ": :" + stripped[2:]
        lines.append(line)
    return "\n".join(lines)
