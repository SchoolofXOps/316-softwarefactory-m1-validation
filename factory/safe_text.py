"""safe_text.py: make text from the agent or from a command safe to print in a workflow log.

A line of workflow output that starts with `::` is a workflow command (`::error::`,
`::add-mask::`, `::stop-commands::`). Text the agent wrote, or that a test printed, must not be
able to issue one. defuse() breaks the leading `::` of any such line and changes nothing else.

neutralise() is for text that goes to a place other people read (a comment, a pull request).

Standard library only.
"""

import re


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


ZWSP = "​"
_CLOSING = re.compile(
    r"\b(clos(?:e|es|ed)|fix(?:es|ed)?|resolv(?:e|es|ed))(\s*:?\s*)((?:[\w.-]+/[\w.-]+)?#\d)",
    re.IGNORECASE,
)
_IMAGE = re.compile(r"!\s*\[")
_URL = re.compile(r"(?i)\b(?:https?|ftp)://\S*|\bwww\.\S+")


def neutralise(text):
    """Text that an agent or a stranger wrote, made harmless for a place other people read:
    an @name does not notify anyone, `Fixes #N` closes nothing, an image or a link does not
    load or fetch, a leading `::` is not a workflow command, and HTML is shown as text.
    Defence in depth: the factory also keeps such text out of public places altogether."""
    text = str(text).replace("\r", "")
    text = _URL.sub("(link removed)", text)
    text = _IMAGE.sub("(image removed) [", text)
    text = _CLOSING.sub(lambda m: m.group(1) + ZWSP + m.group(2) + m.group(3), text)
    text = text.replace("@", "@" + ZWSP).replace("<", "&lt;").replace(">", "&gt;")
    return defuse(text)
