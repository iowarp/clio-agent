"""A comment's quote on a Markdown file is found in the text it was selected in."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from clio_agent.gact.documents.anchors import resolver_for
from clio_agent.gact.documents.models import DocumentAnchor, QuotedText

README = Path(__file__).resolve().parents[2] / "README.md"


def _target(path: Path) -> Any:
    return SimpleNamespace(path=path, profile="markdown", cache={}, name="README.md")


@pytest.mark.parametrize(
    ("quoted_from", "exact", "line"),
    [
        # Selected in Source: with the bold markers, with a link, and over two lines.
        (QuotedText.source, "CLIO is an **AI workspace for scientific data**, part of", 1),
        (QuotedText.source, "**, part of [IOWarp](https://iowarp.org). Work with", 1),
        # Selected on the page: across a link, and over two cells of a table.
        (QuotedText.rendered, "scientific data, part of IOWarp. Work with files", 1),
        (QuotedText.rendered, "Use the appUse the CLIO SDK", 5),
    ],
)
def test_a_quote_is_found_where_it_was_selected(
    tmp_path: Path, quoted_from: QuotedText, exact: str, line: int
) -> None:
    text = README.read_text(encoding="utf-8")
    first = text[: text.index("CLIO is an **AI")].count("\n")
    resolver = resolver_for("markdown", "text-quote")
    assert resolver is not None
    anchor = DocumentAnchor(profile="text-quote", exact=exact, quoted_from=quoted_from)

    found = resolver.resolve(_target(README), anchor)
    assert found.notes == []
    assert str(first + line) in dict(found.lines)["Source"]

    later = tmp_path / "README.md"
    later.write_text(f"# First\n\nNew words.\n\n{text}", encoding="utf-8")
    state, moved = resolver.reanchor(_target(README), _target(later), anchor)
    assert state == "moved"
    assert str(first + line + 4) in dict(resolver.resolve(_target(later), moved).lines)["Source"]

    other = QuotedText.source if quoted_from is QuotedText.rendered else QuotedText.rendered
    wrong = resolver.resolve(_target(README), anchor.model_copy(update={"quoted_from": other}))
    assert wrong.notes
