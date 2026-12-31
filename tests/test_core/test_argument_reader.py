"""The arguments of a call read as a provider sends them: JSON, cut anywhere."""

from __future__ import annotations

import json
from typing import Any

import pytest

from clio_agent.lm.argument_reader import ArgumentForm, ArgumentReader

ARGUMENTS: dict[str, Any] = {
    "path": 'views/"scan".js',
    "content": "const a = '\\n';\n\t// é 😀 \u2028 \b\n",
    "files": {"plugin.py": "x = 1\n", "size": [1, {"q": '}]\\"'}]},
    "components": [{"id": "root", "title": "Beam\n"}],
    "retries": 12.5,
    "overwrite": True,
    "note": "",
    "options": {},
}


def read(text: str, size: int) -> tuple[ArgumentReader, dict[tuple[str, ...], str]]:
    """``text`` in pieces of ``size``; what a client puts together from the parts."""

    reader = ArgumentReader()
    shown: dict[tuple[str, ...], str] = {}
    for start in range(0, len(text), size):
        reader.feed(text[start : start + size])
        for row in reader.fields:
            offset, new = row.take()
            assert offset == len(shown.get(row.path, ""))
            shown[row.path] = shown.get(row.path, "") + new
    return reader, shown


@pytest.mark.parametrize("ascii_only", [True, False])  # \\u escapes and surrogate pairs, or none
def test_every_cut_reads_the_same(ascii_only: bool) -> None:
    text = json.dumps(ARGUMENTS, ensure_ascii=ascii_only)
    for size in range(1, len(text) + 1):
        reader, shown = read(text, size)
        assert reader.complete and not reader.broken
        for row in reader.fields:
            value: Any = ARGUMENTS
            for key in row.path:
                value = value[key]
            assert row.done
            assert row.form is (ArgumentForm.text if isinstance(value, str) else ArgumentForm.json)
            assert (shown[row.path] if row.form == "text" else json.loads(shown[row.path])) == value
        assert {row.path for row in reader.fields} >= {("files", "plugin.py"), ("components",)}


@pytest.mark.parametrize(
    ("text", "content"),
    [
        (r'{"content": "one\ntwo\u00', "one\ntwo"),  # cut inside an escape
        (r'{"content": "one\ud83d', "one"),  # and between the halves of a pair
        (r'{"content": "\ud83d and \ude00', "\ufffd and \ufffd"),  # halves that never meet
        (r'{"content": "a \x b"}', "a "),  # no JSON from there on
        ('{"content": "a" "path": "b"}', "a"),
        ('["content"]', None),
    ],
)
def test_what_is_not_finished_or_no_json(text: str, content: str | None) -> None:
    reader, shown = read(text, 1)
    assert not reader.complete
    assert shown.get(("content",)) == content
