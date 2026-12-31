"""Reads the arguments of a tool call while the model still writes them.

A provider streams the arguments as fragments of one JSON object, cut anywhere: inside a key,
an escape or a surrogate pair. :class:`ArgumentReader` takes the fragments as they come and
keeps what a person can already read of them:

* a string is its text, with the escapes undone: an argument of its own (``content``), or a
  member of an object (``files`` by file name);
* anything else (a list, a number, an object inside an object) is the JSON as it was written.

What it reads is for showing only. The call itself runs on the finished arguments, parsed as a
whole by the engine: a reader that is content says nothing about whether they are valid.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Generator
from dataclasses import dataclass, field
from enum import StrEnum

_Reading = Generator[None, None, None]
_STOP = re.compile(r'["\\]')
_NEST = re.compile(r'["\[\]{}]')
_SPACE = " \t\r\n"
_ESCAPES = {'"': '"', "\\": "\\", "/": "/", "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t"}
_LOST = "\ufffd"


class ArgumentForm(StrEnum):
    """How the text of an argument is to be read."""

    text = "text"
    json = "json"


@dataclass
class ArgumentText:
    """One argument, or one member of it, as far as it is written."""

    path: tuple[str, ...]
    form: ArgumentForm
    done: bool = False
    #: Characters read, and those :meth:`take` has handed out.
    length: int = 0
    taken: int = 0
    breaks: int = 0
    _told: bool = False
    _parts: list[str] = field(default_factory=list)
    _fresh: list[str] = field(default_factory=list)

    @property
    def text(self) -> str:
        """All of it so far."""

        if len(self._parts) > 1:
            self._parts = ["".join(self._parts)]
        return self._parts[0] if self._parts else ""

    @property
    def lines(self) -> int:
        """The lines so far; an unfinished one counts."""

        ends = bool(self.length) and not (self._parts and self._parts[-1].endswith("\n"))
        return self.breaks + ends

    @property
    def news(self) -> bool:
        """Whether there is anything :meth:`take` has not handed out: a text, or its end."""

        return bool(self._fresh) or self.done is not self._told

    def take(self) -> tuple[int, str]:
        """What came since the last time, and the character it starts at."""

        start, fresh = self.taken, "".join(self._fresh)
        self._fresh.clear()
        self.taken, self._told = self.length, self.done
        return start, fresh

    def _add(self, text: str) -> None:
        if text:
            self._parts.append(text)
            self._fresh.append(text)
            self.length += len(text)
            self.breaks += text.count("\n")


class _UnreadableError(Exception):
    """The text is no JSON object from here on."""


class ArgumentReader:
    """The arguments of one call, read fragment by fragment."""

    def __init__(self) -> None:
        self.fields: list[ArgumentText] = []
        #: The object is closed: nothing more belongs to it.
        self.complete = False
        #: What came is no JSON object. What was read before that stays.
        self.broken = False
        self._buffer, self._at = "", 0
        self._reading = self._arguments()
        next(self._reading)

    def feed(self, fragment: str) -> None:
        """Read the next ``fragment``."""

        if self.complete or self.broken or not fragment:
            return
        self._buffer, self._at = self._buffer[self._at :] + fragment, 0
        try:
            next(self._reading)
        except StopIteration:
            self.complete = True
        except _UnreadableError:
            self.broken = True

    def values(self) -> dict[str, object]:
        """The arguments as read so far, by name: what a person is shown of a call that
        could not run. JSON that is not finished is its text."""

        made: dict[str, object] = {}
        for row in self.fields:
            if len(row.path) == 1:
                made[row.path[0]] = row.text
            else:
                inner = made.setdefault(row.path[0], {})
                assert isinstance(inner, dict)
                inner[row.path[1]] = row.text
        return made

    # -- the grammar; each ``yield`` waits for the next fragment ------------------ #

    def _arguments(self) -> _Reading:
        yield
        if (yield from self._token()) != "{":
            raise _UnreadableError
        yield from self._members((), self._argument)

    def _members(
        self, path: tuple[str, ...], value: Callable[[tuple[str, ...], str], _Reading]
    ) -> _Reading:
        char = yield from self._token()
        while char != "}":
            if char != '"':
                raise _UnreadableError
            key = ArgumentText((), ArgumentForm.text)
            yield from self._string(key)
            if (yield from self._token()) != ":":
                raise _UnreadableError
            first = yield from self._token()
            yield from value((*path, key.text), first)
            char = yield from self._token()
            if char == ",":
                char = yield from self._token()
                if char == "}":
                    raise _UnreadableError
            elif char != "}":
                raise _UnreadableError

    def _argument(self, path: tuple[str, ...], first: str) -> _Reading:
        if first == "{":
            yield from self._members(path, self._member)
        else:
            yield from self._member(path, first)

    def _member(self, path: tuple[str, ...], first: str) -> _Reading:
        form = ArgumentForm.text if first == '"' else ArgumentForm.json
        row = ArgumentText(path, form)
        self.fields.append(row)
        if first == '"':
            yield from self._string(row)
        elif first in "[{":
            yield from self._nested(row, first)
        else:
            yield from self._literal(row, first)
        row.done = True

    def _string(self, row: ArgumentText) -> _Reading:
        while True:
            found = _STOP.search(self._buffer, self._at)
            end = found.start() if found else len(self._buffer)
            row._add(self._buffer[self._at : end])
            self._at = end
            if found is None:
                yield
                continue
            self._at += 1
            if found[0] == '"':
                return
            yield from self._escape(row, (yield from self._char()))

    def _escape(self, row: ArgumentText, char: str) -> _Reading:
        if char != "u":
            if char not in _ESCAPES:
                raise _UnreadableError
            row._add(_ESCAPES[char])
            return
        code = yield from self._code()
        while 0xD800 <= code < 0xDC00:  # the first half of a pair: the other must follow
            if (yield from self._char()) != "\\":
                self._at -= 1
                row._add(_LOST)
                return
            char = yield from self._char()
            if char != "u":
                row._add(_LOST)
                yield from self._escape(row, char)
                return
            second = yield from self._code()
            if 0xDC00 <= second < 0xE000:
                row._add(chr(0x10000 + ((code - 0xD800) << 10) + (second - 0xDC00)))
                return
            row._add(_LOST)
            code = second
        row._add(_LOST if 0xDC00 <= code < 0xE000 else chr(code))

    def _nested(self, row: ArgumentText, first: str) -> _Reading:
        row._add(first)
        depth = 1
        while depth:
            found = _NEST.search(self._buffer, self._at)
            end = found.end() if found else len(self._buffer)
            row._add(self._buffer[self._at : end])
            self._at = end
            if found is None:
                yield
            elif found[0] == '"':
                yield from self._quoted(row)
            else:
                depth += 1 if found[0] in "[{" else -1

    def _quoted(self, row: ArgumentText) -> _Reading:
        """A string inside nested JSON, kept as written."""

        while True:
            found = _STOP.search(self._buffer, self._at)
            end = found.end() if found else len(self._buffer)
            row._add(self._buffer[self._at : end])
            self._at = end
            if found is None:
                yield
            elif found[0] == '"':
                return
            else:
                row._add((yield from self._char()))

    def _literal(self, row: ArgumentText, first: str) -> _Reading:
        char = first
        while char not in ",}]" and char not in _SPACE:
            row._add(char)
            char = yield from self._char()
        self._at -= 1  # it belongs to what is around the number
        if not row.length:
            raise _UnreadableError

    def _code(self) -> Generator[None, None, int]:
        digits = ""
        while len(digits) < 4:
            digits += yield from self._char()
        try:
            return int(digits, 16)
        except ValueError:
            raise _UnreadableError from None

    def _token(self) -> Generator[None, None, str]:
        while (char := (yield from self._char())) in _SPACE:
            pass
        return char

    def _char(self) -> Generator[None, None, str]:
        while self._at >= len(self._buffer):
            yield
        self._at += 1
        return self._buffer[self._at - 1]


__all__ = ["ArgumentForm", "ArgumentReader", "ArgumentText"]
