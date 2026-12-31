"""Reshapes agents' plain-text email replies for a chat bubble.

Agents draw divider lines and line up columns with spaces. Both assume a
wide, monospaced email client and fall apart on a phone.
"""

from __future__ import annotations

import re

_DIVIDER = re.compile(r"^\s*─{3,}\s*$")
_FIELD = re.compile(r"^ {2}(\S+(?: \S+)*) {2,}(\S.*)$")
_EXTRA_BLANK_LINES = re.compile(r"\n{3,}")


def for_chat(reply: str) -> str:
    """Drop divider lines and turn aligned columns into `Label: value`."""
    lines = [_FIELD.sub(r"\1: \2", line) for line in reply.splitlines() if not _DIVIDER.match(line)]
    return _EXTRA_BLANK_LINES.sub("\n\n", "\n".join(lines)).strip()
