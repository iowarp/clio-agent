"""Typed diagnostics from a Tectonic build (LaTeX plan, "Diagnostics"; ledger L4, L5, L5a, L5c).

Tectonic prints its own ``error: <file>:<line>: ...`` and ``warning: <file>:<line>: ...`` lines,
and writes the TeX ``.log`` and BibTeX's ``.blg`` with ``--keep-logs``. It does not always
write the ``.log`` (ledger L4), so its own lines come first and the logs add what only they
hold: undefined references and citations, and BibTeX's missing style files. Undefined keys
carry no file in the log, so each is located in the project's sources by its ``\\ref`` or
``\\cite``.

A build is failed when it has an ``error``, a missing file or package, or an unsupported
package, even when Tectonic exited cleanly. Undefined references and citations are LaTeX
warnings: Tectonic still builds the PDF with ``?`` in their place, so they are reported in
diagnostics without failing the build.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass

__all__ = [
    "FAILING_KINDS",
    "SHELL_ESCAPE_PACKAGES",
    "Diagnostic",
    "build_failed",
    "missing_typefaces",
    "parse_diagnostics",
]

#: Packages that need shell escape, which builds never enable (ledger L5a).
SHELL_ESCAPE_PACKAGES = ("minted", "pythontex", "gnuplottex")

#: Kinds that make a build fail.
FAILING_KINDS = frozenset(
    {
        "error",
        "missing_file",
        "missing_package",
        "shell_escape_unsupported",
        "unsupported_bibliography_backend",
    }
)
# "undefined_reference", "undefined_citation", "overfull_box", "font_warning", and "warning"
# are reported in diagnostics without failing a build that produced a PDF.

# Files TeX loads from the bundle, as opposed to the project's own files.
_PACKAGE_SUFFIXES = (
    ".sty",
    ".cls",
    ".bst",
    ".bbx",
    ".cbx",
    ".def",
    ".fd",
    ".clo",
    ".cfg",
    ".tfm",
    ".otf",
    ".ttf",
    ".pfb",
    ".map",
    ".enc",
)

_LOCATED = re.compile(r"^(error|warning): (?P<file>[^\s:][^:]*):(?P<line>\d+): (?P<message>.*)$")
_PLAIN_ERROR = re.compile(r"^error: (?P<message>.*)$")
_FILE_NOT_FOUND = re.compile(r"File `(?P<name>[^']+)' not found")
_PICTURE = re.compile(r"Unable to load picture or PDF file '(?P<name>[^']+)'")
_OVERFULL = re.compile(r"Overfull \\[hv]box \((?P<amount>[\d.]+pt) too (?:wide|high)\)")
_UNDEFINED = re.compile(
    r"LaTeX Warning: (?P<what>Reference|Citation) `(?P<key>[^']+)' on page (?P<page>\d+) undefined"
)
_FONT = re.compile(r"(?:LaTeX )?Font Warning: (?P<message>.*)")
#: The lines under a warning that belong to it: ``(Font)              using ...``.
_CONTINUED = re.compile(r"^\(\w+\) {2,}\S")
_SUBSTITUTED = re.compile(
    r"Font shape `(?P<wanted>[^/']+/(?P<family>[^/']+)/[^']+)' undefined\s+"
    r"(?:\(Font\)\s+)?using `[^/']+/(?P<used>[^/']+)/"
)
_BST = re.compile(r"I couldn't open style file (?P<name>\S+)")
_BIBER = "Running external tool biber"
_FETCH_FAILED = re.compile(r'failure fetching "(?P<name>[^"]+)" from network')
_BUNDLE_UNREACHABLE = "this bundle isn't cached, and we couldn't get it from the internet"
# Tectonic's summary and engine-noise lines, which carry no diagnosis of their own.
_NOISE = (
    "something bad happened inside XeTeX",
    "the XeTeX engine had an unrecoverable error",
    "warnings were issued by the TeX engine",
    "errors were issued by BibTeX",
    "Requested font",
    "open of input",
)
_MISSING_PACKAGE_MESSAGE = (
    "{name} could not be downloaded, so the build needs network access the first time "
    "this package is used."
)


@dataclass(frozen=True)
class Diagnostic:
    """One typed build finding, tied to a project file and line when the build said so."""

    kind: str
    message: str
    file: str = ""
    line: int = 0
    page: int = 0
    detail: str = ""
    log_entry: str = ""

    def as_dict(self) -> dict[str, object]:
        """The diagnostic as plain data for tool results and the UI."""
        return {key: value for key, value in asdict(self).items() if value not in ("", 0)}


_LOG_LINE_REF = re.compile(r"^l\.(\d+)\b")
_LOG_STANZA_END = (
    "No pages of output.",
    "Output written on ",
    "Transcript written on ",
    "Here is how much of TeX's memory",
)
_LOG_CONTINUATION_PREFIXES = (
    "See the LaTeX manual",
    "Type  ",
    " ...",
    "Your command was ignored",
    "Try typing",
    "<",
    "I suspect ",
    "The control sequence ",
    "I've ",
    "A ",
    "To ",
    "If ",
)
_MAX_LOG_ENTRY_LINES = 25
_MAX_LOG_ENTRY_CHARS = 2000


def _is_log_stanza_continuation(line: str) -> bool:
    """Whether ``line`` continues a TeX ``! `` error stanza after a blank separator."""
    if _LOG_LINE_REF.match(line):
        return True
    if line.startswith((" ", "\t")) and line.strip():
        return True
    return line.startswith(_LOG_CONTINUATION_PREFIXES)


def _extract_error_stanzas(log: str) -> list[tuple[str, int, str]]:
    """Extract ``(header, line_number, full_stanza)`` entries for each ``! `` error in a ``.log``."""
    if not log:
        return []
    lines = log.splitlines()
    stanzas: list[tuple[str, int, str]] = []
    i = 0
    total = len(lines)
    while i < total:
        raw = lines[i].rstrip()
        if not raw.startswith("! "):
            i += 1
            continue
        header = raw.removeprefix("! ").strip().rstrip(".")
        collected: list[str] = [raw]
        line_num = 0
        i += 1
        while i < total and len(collected) < _MAX_LOG_ENTRY_LINES:
            curr = lines[i].rstrip()
            if curr.startswith("! ") or curr.startswith(_LOG_STANZA_END):
                break
            if curr.startswith(("LaTeX Warning:", "LaTeX Font Warning:", "Overfull \\")):
                break
            if not curr.strip():
                # Look ahead past blank lines to see if TeX's l.<N> or help text follows.
                j = i + 1
                while j < total and not lines[j].strip():
                    j += 1
                if j < total and _is_log_stanza_continuation(lines[j].rstrip()):
                    if collected[-1] != "":
                        collected.append("")
                    i = j
                    continue
                break
            if not line_num:
                m = _LOG_LINE_REF.match(curr)
                if m:
                    line_num = int(m.group(1))
            collected.append(curr)
            i += 1
        while collected and not collected[-1].strip():
            collected.pop()
        text = "\n".join(collected)
        if len(text) > _MAX_LOG_ENTRY_CHARS:
            text = text[:_MAX_LOG_ENTRY_CHARS].rstrip() + "\n…"
        stanzas.append((header, line_num, text))
    return stanzas


def _collect_warning_stanza(lines: list[str], start: int) -> str:
    """Collect a ``LaTeX Warning:`` / ``Overfull`` stanza and its wrapped continuation lines."""
    collected = [lines[start].rstrip()]
    i = start + 1
    total = len(lines)
    while i < total and len(collected) < 8:
        curr = lines[i].rstrip()
        if not curr.strip():
            break
        if _CONTINUED.match(curr):
            collected.append(curr)
            i += 1
            continue
        if curr.startswith(("! ", "LaTeX ", "Package ", "Overfull \\", "Underfull \\", "(", "[")):
            break
        if curr.startswith(_LOG_STANZA_END):
            break
        if curr.startswith((" ", "\t")) or len(lines[i - 1].rstrip()) >= 75:
            collected.append(curr)
            i += 1
            continue
        break
    return "\n".join(collected)


def _match_error_stanza(
    stanzas: list[tuple[str, int, str]],
    used: set[int],
    *,
    message: str,
    line: int,
) -> str:
    """Match a located or plain error to its verbatim TeX ``.log`` stanza, if present."""
    if not stanzas:
        return ""
    msg_norm = message.strip().rstrip(".").lower()
    # 1. Exact line + message overlap.
    if line > 0:
        for idx, (header, s_line, text) in enumerate(stanzas):
            if idx in used:
                continue
            hdr = header.lower()
            if s_line == line and (hdr in msg_norm or msg_norm in hdr):
                used.add(idx)
                return text
        # 2. Exact line match alone.
        for idx, (_header, s_line, text) in enumerate(stanzas):
            if idx in used:
                continue
            if s_line == line:
                used.add(idx)
                return text
    # 3. Message overlap alone (for unlocated errors or shifted line numbers).
    for idx, (header, _s_line, text) in enumerate(stanzas):
        if idx in used:
            continue
        hdr = header.lower()
        if hdr and msg_norm and (hdr in msg_norm or msg_norm in hdr):
            used.add(idx)
            return text
    return ""


def _with_log_entry(item: Diagnostic, log_entry: str) -> Diagnostic:
    if not log_entry or item.log_entry:
        return item
    return Diagnostic(
        kind=item.kind,
        message=item.message,
        file=item.file,
        line=item.line,
        page=item.page,
        detail=item.detail,
        log_entry=log_entry,
    )


def _source_file(name: str, sources: Iterable[str]) -> str:
    """The project file Tectonic named, which drops the ``.tex`` of an ``\\input`` file."""
    known = set(sources)
    for candidate in (name, f"{name}.tex"):
        clean = candidate.removeprefix("./")
        if clean in known:
            return clean
    return name.removeprefix("./")


def _locate_key(key: str, command: str, texts: Mapping[str, str]) -> tuple[str, int]:
    """The first ``\\ref``-like or ``\\cite``-like use of ``key`` in the project's sources."""
    pattern = re.compile(
        r"\\(?:"
        + command
        + r")\*?(?:\[[^\]]*\])*\{[^}]*(?<![\w:.-])"
        + re.escape(key)
        + r"(?![\w:.-])[^}]*\}"
    )
    for name, text in texts.items():
        for number, line in enumerate(text.splitlines(), start=1):
            code = line.split("%", 1)[0]
            if pattern.search(code):
                return name, number
    return "", 0


def _referenced(name: str, texts: Mapping[str, str]) -> bool:
    """Whether the project's sources ask for ``name`` (a figure, an input, a data file)."""
    stem = name.rsplit("/", 1)[-1].rsplit(".", 1)[0]
    return any(name in text or (stem and f"{{{stem}}}" in text) for text in texts.values())


def _missing(
    name: str,
    *,
    file: str,
    line: int,
    offline: bool,
    severity: str = "error",
    texts: Mapping[str, str] | None = None,
) -> Diagnostic:
    """A file TeX could not find: the project's, a package, or one TeX went on without."""
    sources = texts or {}
    if not name.lower().endswith(_PACKAGE_SUFFIXES) and (_referenced(name, sources) or not sources):
        return Diagnostic("missing_file", f"{name} is not in the project.", file, line, detail=name)
    if severity != "error":
        return Diagnostic(
            "warning", f"{name} was not found; TeX went on without it.", file, line, detail=name
        )
    stem = name.rsplit(".", 1)[0].lower()
    if name.lower().endswith((".sty", ".cls")):
        # TeX names the line it was reading when it gave up, often the one after the
        # \usepackage (it looks ahead for an optional argument); the request is the line.
        asked = _locate_key(
            name.rsplit(".", 1)[0], r"usepackage|RequirePackage|documentclass", sources
        )
        if asked[0]:
            file, line = asked
    if stem in SHELL_ESCAPE_PACKAGES:
        # Fetching it would not help: the package runs programs, and builds never may.
        return Diagnostic(
            "shell_escape_unsupported",
            f"{stem} needs shell escape, which builds never enable.",
            file,
            line,
            detail=stem,
        )
    message = (
        _MISSING_PACKAGE_MESSAGE.format(name=name)
        if offline
        else f"{name} is not in the TeX bundle."
    )
    return Diagnostic("missing_package", message, file, line, detail=name)


def parse_diagnostics(
    output: str,
    *,
    log: str = "",
    blg: str = "",
    texts: Mapping[str, str] | None = None,
    offline: bool = False,
) -> list[Diagnostic]:
    """Typed diagnostics from Tectonic's output and logs.

    Args:
        output: Tectonic's standard output and error.
        log: the TeX ``.log`` when written.
        blg: BibTeX's ``.blg`` when written.
        texts: the project's text sources by project-relative path, for locating keys.
        offline: the build could not reach the bundle, so a missing package means network
            is needed rather than that the bundle lacks it.
    """
    sources = texts or {}
    # Tectonic says when the bundle's hosts were unreachable; a missing package then means
    # network is needed, not that the bundle lacks it (ledger L5c).
    offline = offline or _BUNDLE_UNREACHABLE in output or bool(_FETCH_FAILED.search(output))
    error_stanzas = _extract_error_stanzas(log)
    used_stanzas: set[int] = set()
    log_lines = log.splitlines() if log else []
    found: list[Diagnostic] = []
    seen: set[tuple[object, ...]] = set()

    def add(item: Diagnostic) -> None:
        # One entry per missing name, keeping the one that says where it was asked for.
        if item.kind in {"missing_package", "missing_file"} and item.detail:
            for index, existing in enumerate(found):
                if existing.kind == item.kind and existing.detail == item.detail:
                    if item.file and not existing.file:
                        found[index] = _with_log_entry(item, existing.log_entry)
                    elif item.log_entry and not existing.log_entry:
                        found[index] = _with_log_entry(existing, item.log_entry)
                    return
        key = (item.kind, item.file, item.line, item.detail or item.message)
        if key not in seen:
            seen.add(key)
            found.append(item)

    for raw in output.splitlines():
        line = raw.rstrip()
        if any(noise in line for noise in _NOISE):
            continue
        if _BUNDLE_UNREACHABLE in line:
            add(
                Diagnostic(
                    "missing_package",
                    "The TeX bundle is not cached and could not be downloaded, so the build "
                    "needs network access the first time it runs.",
                    detail="bundle",
                )
            )
            continue
        if _FETCH_FAILED.search(line):
            # Only marks the bundle unreachable; the file-not-found line that follows names
            # the file and where it was asked for.
            continue
        if _BIBER in line:
            add(
                Diagnostic(
                    "unsupported_bibliography_backend",
                    "This paper uses biblatex with biber, which this build does not ship. "
                    "Switch the paper to BibTeX (backend=bibtex or natbib).",
                    detail="biber",
                )
            )
            continue
        located = _LOCATED.match(line)
        if located:
            severity, message = located.group(1), located.group("message")
            file = _source_file(located.group("file"), sources)
            number = int(located.group("line"))
            message = message.removeprefix("! ").strip()
            log_entry = (
                _match_error_stanza(error_stanzas, used_stanzas, message=message, line=number)
                if severity == "error"
                else ""
            )
            if "-shell-escape" in message or "shell escape" in message.lower():
                package = next((p for p in SHELL_ESCAPE_PACKAGES if p in message), "")
                # The package's check fires at \begin{document}; the cause is its \usepackage.
                asked = _locate_key(package, r"usepackage|RequirePackage", sources)
                if package and asked[0]:
                    file, number = asked
                add(
                    Diagnostic(
                        "shell_escape_unsupported",
                        f"{package or 'This package'} needs shell escape, which builds never "
                        "enable.",
                        file,
                        number,
                        detail=package,
                        log_entry=log_entry,
                    )
                )
                continue
            if missing := _FILE_NOT_FOUND.search(message) or _PICTURE.search(message):
                add(
                    _with_log_entry(
                        _missing(
                            missing.group("name"),
                            file=file,
                            line=number,
                            offline=offline,
                            severity=severity,
                            texts=sources,
                        ),
                        log_entry,
                    )
                )
                continue
            if overfull := _OVERFULL.search(message):
                ov_log = ""
                for idx, log_line in enumerate(log_lines):
                    if message in log_line:
                        ov_log = _collect_warning_stanza(log_lines, idx)
                        break
                add(
                    Diagnostic(
                        "overfull_box",
                        message,
                        file,
                        number,
                        detail=overfull.group("amount"),
                        log_entry=ov_log,
                    )
                )
                continue
            if font := _FONT.search(message):
                font_log = ""
                for idx, log_line in enumerate(log_lines):
                    if font.group("message") in log_line:
                        font_log = _collect_warning_stanza(log_lines, idx)
                        break
                add(
                    Diagnostic(
                        "font_warning",
                        font.group("message"),
                        file,
                        number,
                        log_entry=font_log,
                    )
                )
                continue
            if severity == "error":
                add(Diagnostic("error", message, file, number, log_entry=log_entry))
            continue
        plain = _PLAIN_ERROR.match(line)
        if plain and not plain.group("message").startswith("No such file or directory"):
            plain_msg = plain.group("message").strip()
            plain_log = _match_error_stanza(error_stanzas, used_stanzas, message=plain_msg, line=0)
            add(Diagnostic("error", plain_msg, log_entry=plain_log))

    for idx, raw in enumerate(log_lines):
        if undefined := _UNDEFINED.search(raw):
            key, what = undefined.group("key"), undefined.group("what")
            command = (
                "ref|eqref|autoref|cref|Cref|pageref|nameref"
                if what == "Reference"
                else (r"cite[a-zA-Z]*|nocite")
            )
            file, number = _locate_key(key, command, sources)
            add(
                Diagnostic(
                    "undefined_reference" if what == "Reference" else "undefined_citation",
                    f"{what} {key} is undefined.",
                    file,
                    number,
                    page=int(undefined.group("page")),
                    detail=key,
                    log_entry=_collect_warning_stanza(log_lines, idx),
                )
            )
        elif font := _FONT.search(raw):
            add(
                Diagnostic(
                    "font_warning",
                    font.group("message").strip(),
                    log_entry=_collect_warning_stanza(log_lines, idx),
                )
            )
    for raw in blg.splitlines():
        if style := _BST.search(raw):
            add(
                _with_log_entry(
                    _missing(style.group("name"), file="", line=0, offline=offline, texts=sources),
                    raw.rstrip(),
                )
            )
    return found


def build_failed(diagnostics: Iterable[Diagnostic]) -> bool:
    """Whether these diagnostics make the build a failure (an error or missing/unsupported asset)."""
    return any(item.kind in FAILING_KINDS for item in diagnostics)


def missing_typefaces(diagnostics: Iterable[Mapping[str, object]]) -> dict[str, str]:
    """The typefaces the paper asks for that the build does not have, by NFSS family, each with
    the family set in its place.

    A shape a typeface lacks (no bold italic, say) is another shape of the same typeface, and is
    not one of these.

    Args:
        diagnostics: A build's findings, as :meth:`Diagnostic.as_dict` gives them.
    """
    missing: dict[str, str] = {}
    for item in diagnostics:
        if item.get("kind") != "font_warning":
            continue
        found = _SUBSTITUTED.search(str(item.get("log_entry") or item.get("message") or ""))
        if found and found.group("used") != found.group("family"):
            missing.setdefault(found.group("family"), found.group("used"))
    return missing
