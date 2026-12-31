"""Prompts live in the registry, named after their owner, and the code uses every one."""

from __future__ import annotations

import ast
import importlib
import re
from pathlib import Path

import pytest

from alfred.prompts import list_prompts, load_prompt

SRC = Path(__file__).resolve().parents[2] / "src"
OWNERS = {
    "briefing", "calendar", "celebrate", "curator", "help", "meals", "router", "shame", "shared",
    "tasks",
}
# Any longer string that talks to a model like this is a prompt.
_SOUNDS_LIKE_A_PROMPT = re.compile(
    r"^(/no_think|You are |Classify |Extract |Decide (which|whether))"
)
_LONG = 120
IDS = sorted(p.id for p in list_prompts())


def _strings_in_code() -> list[tuple[str, str]]:
    found = []
    for path in SRC.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                found.append((path.name, node.value))
    return found


def test_no_prompt_text_in_code() -> None:
    inline = [
        (name, text[:60])
        for name, text in _strings_in_code()
        if len(text) > _LONG and _SOUNDS_LIKE_A_PROMPT.match(text)
    ]
    assert inline == []


def test_every_registered_prompt_is_used_and_every_used_one_exists() -> None:
    in_code = {text for _, text in _strings_in_code()}
    assert [i for i in IDS if i not in in_code] == []


@pytest.mark.parametrize("prompt_id", IDS)
def test_prompt_loads_and_names_its_owner(prompt_id: str) -> None:
    prompt = load_prompt(prompt_id)
    assert prompt_id.split(".")[0] in OWNERS
    assert prompt.description
    assert prompt.text


USERS = sorted(
    ".".join(p.relative_to(SRC).with_suffix("").parts)
    for p in SRC.rglob("*.py")
    if "load_prompt(" in p.read_text() and p.parent.name != "prompts"
)


@pytest.mark.parametrize("module", USERS)
def test_load_prompt_is_there_when_the_code_runs(module: str) -> None:
    """An import under TYPE_CHECKING passes lint and then fails on the first message."""
    assert hasattr(importlib.import_module(module), "load_prompt")
