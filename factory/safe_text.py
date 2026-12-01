"""safe_text.py: make text from the agent or from a command safe to print in a workflow log.

A line of workflow output that starts with `::` is a workflow command (`::error::`,
`::add-mask::`, `::stop-commands::`). Text the agent wrote, or that a test printed, must not be
able to issue one. defuse() breaks the leading `::` of any such line and changes nothing else.

Standard library only.
"""


def printable(value):
    """A name or message on one line of plain ASCII: control characters and anything else unusual
    are written as escapes, so a file name cannot add a line or a workflow command to a log."""
    return str(value).encode("unicode_escape", "surrogatepass").decode("ascii")


def defuse(text):
    lines = []
    for line in text.splitlines():
        stripped = line.lstrip()
        if stripped.startswith("::"):
            indent = line[: len(line) - len(stripped)]
            line = indent + ": :" + stripped[2:]
        lines.append(line)
    return "\n".join(lines)
