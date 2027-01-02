"""Text quotes on Markdown, LaTeX, plain text and HTML: find them in the source again.

A person selects text in one of two places, and the anchor says which (``quoted_from``). A quote
from the source is matched against the file as it is written, markup included. A quote from what a
page shows (a Markdown preview, an HTML page) is matched against the rendered text: Markdown markup
and HTML tags are dropped. Whitespace is collapsed in both, with a map back to source offsets so
the entry can name the source lines. The quote's exact text, the text before and after it, and its
offset in the text it was selected in pick one occurrence when the text appears more than once.
"""

from __future__ import annotations

import html
import re
from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from typing import Literal

from clio_agent.gact.documents.anchors import (
    AnchorState,
    MarkTarget,
    ResolvedMark,
    register,
)
from clio_agent.gact.documents.comment_settings import context_chars
from clio_agent.gact.documents.models import DocumentAnchor, QuotedText

__all__ = ["TextMap", "find_quote", "quote_lines", "register_builtin", "text_map"]

TextKind = Literal["markdown", "html", "plain"]

#: Text a page shows as it is written, between marks it does not show.
_MD_VERBATIM = re.compile(
    r"^[ \t>]*(?P<fence>`{3,}|~{3,})[^\n]*\n(?P<block>.*?)(?:^[ \t>]*(?P=fence)[`~]*[ \t]*$|\Z)"
    r"|(?<!`)(?P<ticks>`+)(?!`)(?P<code>(?:(?!\n[ \t]*\n).)+?)(?<!`)(?P=ticks)(?!`)"
    r"|\\(?P<escaped>[!-/:-@\[-`{-~])",
    re.MULTILINE | re.DOTALL,
)
_MD_DROP = re.compile(
    r"^[ \t]{0,3}#{1,6}[ \t]+"  # heading markers
    r"|^[ \t]*>[ \t]?"  # block quote markers
    r"|^[ \t]*(?:[-*+]|\d+[.)])[ \t]+"  # list markers
    r"|^[ \t]*\|?(?:[ \t]*:?-+:?[ \t]*\|)+(?:[ \t]*:?-+:?)?[ \t]*$"  # the line under a table's head
    r"|\*\*|__|~~|(?<!\w)[*_](?=\S)|(?<=\S)[*_](?!\w)"  # emphasis
    r"|<!--.*?(?:-->|\Z)|</?[A-Za-z][\w-]*(?:[\s/][^<>]*)?>",  # HTML
    re.MULTILINE | re.DOTALL,
)
_MD_IMAGE = r"!\[[^\[\]]*\]\((?:[^()]|\([^()]*\))*\)"
#: A link keeps its words; an image has none.
_MD_LINK = re.compile(
    rf"{_MD_IMAGE}|\[(?P<words>(?:{_MD_IMAGE}|[^\[\]])*)\]\((?:[^()]|\([^()]*\))*\)"
    r"|<(?P<address>[a-z][a-z0-9+.-]*:[^<>\s]*)>"
)
_MD_TABLE_ROW = re.compile(r"^[ \t]*\|.*\|[ \t]*$", re.MULTILINE)
_HTML_SKIP = re.compile(r"(?is)<(script|style|template)\b.*?</\1\s*>|<!--.*?-->|<[^>]+>")
_HTML_ENTITY = re.compile(r"&(?:#\d+|#x[0-9a-fA-F]+|[A-Za-z][A-Za-z0-9]*);")


@dataclass(frozen=True)
class TextMap:
    """Rendered text with whitespace collapsed, and each character's offset in the source."""

    text: str
    offsets: list[int]
    source: str

    def source_span(self, start: int, end: int) -> tuple[int, int]:
        """The source offsets of rendered characters ``start`` to ``end``."""
        last = max(start, end - 1)
        return self.offsets[start], self.offsets[last] + 1

    def source_lines(self, start: int, end: int) -> tuple[int, int]:
        """1-based first and last source lines of rendered characters ``start`` to ``end``."""
        first, stop = self.source_span(start, end)
        return self.source.count("\n", 0, first) + 1, self.source.count("\n", 0, stop - 1) + 1


def _markdown_spans(source: str) -> list[tuple[int, str]]:
    """What a page shows of Markdown. The markup is looked for in the whole source, so what
    follows a link is not taken for the start of a line, and not within code."""

    dropped: list[tuple[int, int]] = []
    verbatim: list[tuple[int, int]] = []
    for match in _MD_VERBATIM.finditer(source):
        shown = next(
            match.span(name) for name in ("block", "code", "escaped") if match[name] is not None
        )
        verbatim.append(shown)
        dropped += [(match.start(), shown[0]), (shown[1], match.end())]
    starts = [start for start, _end in verbatim]

    def drop(start: int, end: int) -> None:
        held = bisect_right(starts, start) - 1
        if held < 0 or start >= verbatim[held][1]:
            dropped.append((start, end))

    for match in _MD_DROP.finditer(source):
        drop(*match.span())
    for match in _MD_LINK.finditer(source):
        name = match.lastgroup
        if name is None:
            drop(*match.span())
        else:
            drop(match.start(), match.start(name))
            drop(match.end(name), match.end())
            for image in re.finditer(_MD_IMAGE, match[name]):
                drop(match.start(name) + image.start(), match.start(name) + image.end())
    for match in _MD_TABLE_ROW.finditer(source):
        for at in range(*match.span()):
            if source[at] == "|":
                drop(at, at + 1)
    pieces: list[tuple[int, str]] = []
    cursor = 0
    for start, end in sorted(dropped):
        if start > cursor:
            pieces.append((cursor, source[cursor:start]))
        cursor = max(cursor, end)
    pieces.append((cursor, source[cursor:]))
    return pieces


def _kept_spans(source: str, kind: TextKind) -> list[tuple[int, str]]:
    """(source offset, text) pieces that survive rendering, in order."""

    if kind == "plain":
        return [(0, source)]
    if kind == "markdown":
        return _markdown_spans(source)
    pieces: list[tuple[int, str]] = []
    cursor = 0
    for match in _HTML_SKIP.finditer(source):
        pieces.append((cursor, source[cursor : match.start()]))
        pieces.append((match.start(), " "))
        cursor = match.end()
    pieces.append((cursor, source[cursor:]))
    decoded: list[tuple[int, str]] = []
    for offset, text in pieces:
        pos = 0
        for match in _HTML_ENTITY.finditer(text):
            decoded.append((offset + pos, text[pos : match.start()]))
            decoded.append((offset + match.start(), html.unescape(match.group(0))))
            pos = match.end()
        decoded.append((offset + pos, text[pos:]))
    return decoded


def text_map(source: str, kind: TextKind) -> TextMap:
    """The text of ``source`` shown as ``kind`` (``plain``: as it is written), with whitespace
    runs collapsed to one space."""

    chars: list[str] = []
    offsets: list[int] = []
    for offset, text in _kept_spans(source, kind):
        for index, char in enumerate(text):
            if char.isspace():
                if not chars or chars[-1] == " ":
                    continue
                char = " "
            chars.append(char)
            offsets.append(offset + index)
    while chars and chars[-1] == " ":
        chars.pop()
        offsets.pop()
    return TextMap("".join(chars), offsets, source)


def _collapse(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _agreement(text: str, start: int, end: int, prefix: str, suffix: str) -> int:
    """How many characters of ``prefix`` and ``suffix`` agree with the text around a hit."""

    score = 0
    before = text[:start]
    for a, b in zip(reversed(prefix), reversed(before), strict=False):
        if a != b:
            break
        score += 1
    after = text[end:]
    for a, b in zip(suffix, after, strict=False):
        if a != b:
            break
        score += 1
    return score


def _best_hit(text: str, needle: str, prefix: str, suffix: str, near: int | None) -> int | None:
    hits: list[tuple[int, int, int]] = []
    start = text.find(needle)
    while start != -1:
        end = start + len(needle)
        score = _agreement(text, start, end, prefix.rstrip(), suffix.lstrip())
        score += _agreement(text, start, end, prefix, suffix)
        distance = abs(start - near) if near is not None else 0
        hits.append((-score, distance, start))
        start = text.find(needle, start + 1)
    return min(hits)[2] if hits else None


def find_quote(
    mapped: TextMap, exact: str, prefix: str = "", suffix: str = "", near: int | None = None
) -> tuple[int, int] | None:
    """Where ``exact`` sits in the mapped text, or ``None`` when it is not there.

    With several occurrences, the one whose surroundings agree most with ``prefix`` and
    ``suffix`` wins, then the one nearest ``near`` (the selection's offset in the same text).
    Whitespace decides nothing: a selection over two cells of a table, or two lines of a code
    block, has none where the source has some, so a quote that is not there as it reads is
    looked for without it.
    """

    needle = _collapse(exact)
    if not needle:
        return None
    prefix, suffix = _collapse(prefix), _collapse(suffix)
    best = _best_hit(mapped.text, needle, prefix, suffix, near)
    if best is not None:
        return best, best + len(needle)
    kept = [index for index, char in enumerate(mapped.text) if char != " "]
    needle, prefix, suffix = (part.replace(" ", "") for part in (needle, prefix, suffix))
    best = _best_hit(
        mapped.text.replace(" ", ""),
        needle,
        prefix,
        suffix,
        None if near is None else bisect_left(kept, near),
    )
    return None if best is None else (kept[best], kept[best + len(needle) - 1] + 1)


def quote_lines(
    mapped: TextMap, start: int, end: int, *, source_name: str
) -> list[tuple[str, str]]:
    """The Selected, Before, After and Source lines for a quote found at ``start``..``end``."""

    width = context_chars()
    selected = mapped.text[start:end]
    before = mapped.text[max(0, start - width) : start]
    after = mapped.text[end : end + width]
    first, last = mapped.source_lines(start, end)
    where = f"line {first}" if first == last else f"lines {first} to {last}"
    lines = [("Selected", f'"{selected}"')]
    if before:
        lines.append(("Before", f'"{"..." if start > width else ""}{before}"'))
    if after:
        lines.append(("After", f'"{after}{"..." if end + width < len(mapped.text) else ""}"'))
    lines.append(("Source", f"{where} of {source_name}"))
    return lines


def _kind_for(target: MarkTarget) -> TextKind:
    if target.profile == "markdown":
        return "markdown"
    if target.profile == "html-static":
        return "html"
    return "plain"


def _mapped(target: MarkTarget, kind: TextKind) -> TextMap:
    maps: dict[TextKind, TextMap] = target.cache.setdefault("text_maps", {})
    if kind not in maps:
        source = target.path.read_bytes().decode("utf-8", errors="replace")
        maps[kind] = text_map(source, kind)
    return maps[kind]


def _find(target: MarkTarget, anchor: DocumentAnchor) -> tuple[TextMap, int, int] | None:
    """The quote in the text it was selected in, with that text.

    An anchor that does not say where it was selected is looked for in both, in the rendered
    text first: a quote without markup reads the same in either.
    """

    kinds: tuple[TextKind, ...] = (_kind_for(target), "plain")
    if anchor.quoted_from is QuotedText.source:
        kinds = ("plain",)
    elif anchor.quoted_from is QuotedText.rendered:
        kinds = kinds[:1]
    for kind in dict.fromkeys(kinds):
        mapped = _mapped(target, kind)
        found = find_quote(mapped, anchor.exact, anchor.prefix, anchor.suffix, anchor.start)
        if found is not None:
            return mapped, *found
    return None


class TextResolver:
    """Resolve and re-anchor ``text-quote`` anchors on text sources."""

    def resolve(self, target: MarkTarget, anchor: DocumentAnchor) -> ResolvedMark:
        found = _find(target, anchor)
        if found is None:
            selected = _collapse(anchor.exact)
            return ResolvedMark(
                mode="text",
                lines=[("Selected", f'"{selected}"')],
                under=selected,
                notes=["quote_not_found: the selected text is not in this version's source"],
            )
        mapped, start, end = found
        return ResolvedMark(
            mode="text",
            lines=quote_lines(mapped, start, end, source_name=target.name),
            under=mapped.text[start:end],
        )

    def page_image(self, target: MarkTarget, page_index: int | None) -> None:
        return None

    def reanchor(
        self, old: MarkTarget, new: MarkTarget, anchor: DocumentAnchor
    ) -> tuple[AnchorState, DocumentAnchor]:
        found = _find(new, anchor)
        if found is None:
            return "outdated", anchor
        mapped, start, end = found
        width = context_chars()
        return "moved", anchor.model_copy(
            update={
                "start": start,
                "end": end,
                "prefix": mapped.text[max(0, start - width) : start],
                "suffix": mapped.text[end : end + width],
            }
        )


def register_builtin() -> None:
    """Text quotes on every text source the document surface shows."""

    register(("markdown", "latex", "html-static", "binary"), ("text-quote",), TextResolver())
