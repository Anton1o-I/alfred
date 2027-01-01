"""Code, not the model, decides what counts as a yes."""

from __future__ import annotations

import pytest

from alfred.agents.meals.approval import approves_draft, confirms_delete


@pytest.mark.parametrize(
    ("text", "draft", "delete"),
    [
        ("yes", True, True),
        ("Yep, delete it please", True, True),
        ("looks good, save it", True, False),
        ("save it and add it to the shopping list", True, False),
        ("delete it", False, True),
        ("ok", True, True),
        ("ok, we also need milk", True, False),
        ("no", False, False),
        ("yes but leave out the salt", False, False),
        ("looks good, don't save it yet", False, False),
        ("did you save it?", False, False),
        ("save https://example.com/rice", False, False),
        ("delete the milk from the list", False, False),
        ("what's on the list", False, False),
    ],
)
def test_what_counts_as_a_yes(text: str, draft: bool, delete: bool) -> None:
    assert (approves_draft(text), confirms_delete(text)) == (draft, delete)
