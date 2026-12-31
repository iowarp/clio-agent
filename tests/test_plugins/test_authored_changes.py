"""What ``make_plugin`` takes after a first version: changes to the files CLIO holds.

A change is made exactly or not at all, and what is wrong with one is told with its line, because the
model corrects it from that alone.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from clio_agent.plugins import authored_changes
from clio_agent.plugins.authored import AuthoredError
from clio_agent.plugins.authored_changes import applied, read_changes

PAGE = "views/a.js"
HELD = {
    "plugin.py": "class A(Plugin):\n    pass\n",
    PAGE: "const one = 1;\n  draw(one);\nconst two = 2;\n  draw(two);\n",
}


def test_changes_are_made_in_order_to_what_is_held() -> None:
    changes: list[dict[str, Any]] = [
        {"path": PAGE, "old_string": "const one = 1;", "new_string": "const one = 10;"},
        {"path": PAGE, "old_string": "one = 10", "new_string": "one = 11", "content": None},
        {"path": PAGE, "old_string": "draw(", "new_string": "show(", "replace_all": True},
        {"path": "views/new.css", "content": "p {}"},
        {"path": "plugin.py", "remove": True},
    ]
    after = applied(HELD, read_changes(changes))
    assert after == {
        PAGE: "const one = 11;\n  show(one);\nconst two = 2;\n  show(two);\n",
        "views/new.css": "p {}",
    }
    assert authored_changes.unchanged_characters(HELD, {PAGE: HELD[PAGE] + "x"}) == len(HELD[PAGE])


@pytest.mark.parametrize(
    ("change", "code", "line"),
    [
        ({"old_string": "draw(", "new_string": "show("}, "old_string_not_unique", 2),
        # The lines are there with other spaces, or up to one of them.
        ({"old_string": "const two = 2;\ndraw(two);", "new_string": ""}, "old_string_not_found", 3),
        ({"old_string": "const one = 1;\n  draw(1);", "new_string": ""}, "old_string_not_found", 2),
        ({"old_string": "nowhere", "new_string": ""}, "old_string_not_found", None),
        ({"path": "gone.js", "remove": True}, "file_not_there", None),
        ({"content": "x", "remove": True}, "change_invalid", None),
        ({"old_string": "one"}, "change_invalid", None),
    ],
)
def test_one_change_that_does_not_fit_keeps_all_from_being_made(
    change: dict[str, Any], code: str, line: int | None
) -> None:
    good = {"path": "plugin.py", "old_string": "pass", "new_string": "title = 'A'"}
    with pytest.raises(AuthoredError) as refused:
        applied(HELD, read_changes([good, {"path": PAGE, **change}]))
    assert refused.value.reason == "change_not_applied"
    (finding,) = refused.value.details["findings"]
    assert (finding["change"], finding["code"], finding.get("line")) == (2, code, line), finding
    assert finding["file"] and finding["problem"]


def test_a_version_with_a_mistake_is_held_for_its_conversation(tmp_path: Path) -> None:
    saved = tmp_path / "a"
    saved.mkdir()
    (saved / "plugin.py").write_text("one\n", encoding="utf-8")
    (saved / "logo.png").write_bytes(b"\x89PNG\xff\xfe")

    def held(session: str) -> authored_changes.Held:
        return authored_changes.held_files(tmp_path, "a", session, saved)

    assert held("sess_a") == ({"plugin.py": "one\n"}, False, "")
    authored_changes.hold_draft(tmp_path, "a", "sess_a", saved, HELD, "clio/b")
    assert held("sess_a") == (HELD, True, "clio/b")
    assert not held("sess_b").draft
    # The person changed the file since: what was held is not over that.
    (saved / "plugin.py").write_text("two\n", encoding="utf-8")
    assert held("sess_a") == ({"plugin.py": "two\n"}, False, "")
