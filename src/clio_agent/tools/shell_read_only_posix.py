"""POSIX bash read-only script classifier.

Supports plain variable assignments (``var=value``, ``var=$(...)``), pipes (``|``),
boolean/statement lists (``&&``, ``||``, ``;``, newlines), subshells (``(...)``),
command substitutions (``$(...)``), and ``if ... fi`` / ``for ... done`` over known
read-only commands. Fails closed on unknown commands, writes, file redirections,
backticks, backgrounding, ``eval``/``exec``/``source``/``.``, ``export``, and inline
env assignments (``X=1 cmd``).
"""

from __future__ import annotations

import re
from collections.abc import Callable

_MAX_DEPTH = 8

_HARMLESS_POSIX_REDIRECT = re.compile(
    r"(?<![\w>&])2>\s*(?:&1|/dev/null)(?=$|[\s|;&)])",
)
_PLAIN_ASSIGN_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$", re.S)
_PLAIN_VAR_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_BLOCKED_POSIX_ASSIGN_VARS = frozenset(
    {"PATH", "IFS", "LD_PRELOAD", "LD_LIBRARY_PATH", "ENV", "BASH_ENV", "CDPATH"}
)

_FIND_WRITE_FLAGS = frozenset(
    {"-delete", "-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprint0", "-fprintf", "-fls"}
)


def _extract_balanced(text: str, start: int, open_ch: str, close_ch: str) -> tuple[str, int] | None:
    if start >= len(text) or text[start] != open_ch:
        return None
    depth = 0
    quote = ""
    i = start
    n = len(text)
    while i < n:
        ch = text[i]
        if quote:
            if ch == quote:
                quote = ""
            i += 1
            continue
        if ch in "\"'":
            quote = ch
            i += 1
            continue
        if ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return text[start + 1 : i], i
        i += 1
    return None


def _check_substitutions(text: str, depth: int, check_inner: Callable[[str, int], bool]) -> bool:
    """Validate every ``$(...)`` inside ``text`` (outside single quotes); reject backticks."""
    i = 0
    n = len(text)
    quote = ""
    while i < n:
        ch = text[i]
        if quote == "'":
            if ch == "'":
                quote = ""
            i += 1
            continue
        if ch == "`" or ch == "\x00":
            return False
        if quote == '"':
            if ch == '"':
                quote = ""
                i += 1
                continue
            if text[i : i + 2] == "$(":
                ext = _extract_balanced(text, i + 1, "(", ")")
                if ext is None or not check_inner(ext[0], depth + 1):
                    return False
                i = ext[1] + 1
                continue
            i += 1
            continue
        if ch in "\"'":
            quote = ch
            i += 1
            continue
        if ch in "<>\\":
            return False
        if text[i : i + 2] == "$(":
            ext = _extract_balanced(text, i + 1, "(", ")")
            if ext is None or not check_inner(ext[0], depth + 1):
                return False
            i = ext[1] + 1
            continue
        i += 1
    return quote == ""


def _split_top_level(script: str) -> list[str] | None:
    """Split a POSIX script into top-level segments on ``|``, ``&&``, ``||``, ``;``, newlines.

    Keeps ``if ... fi`` and ``for ... done`` blocks intact as single segments.
    """
    segments: list[str] = []
    cur: list[str] = []
    quote = ""
    paren_depth = 0
    block_depth = 0
    saw_pipe_or_logic = False
    i = 0
    n = len(script)

    def _word_at(pos: int) -> tuple[str, int]:
        j = pos
        while j < n and (script[j].isalnum() or script[j] == "_"):
            j += 1
        return script[pos:j], j

    while i < n:
        ch = script[i]
        if quote:
            if ch == quote:
                quote = ""
            elif quote == '"' and ch == "`":
                return None
            cur.append(ch)
            i += 1
            continue
        if ch in "\"'":
            quote = ch
            cur.append(ch)
            i += 1
            continue
        if ch == "#" and paren_depth == 0 and (i == 0 or script[i - 1] in " \t\n\r;|"):
            while i < n and script[i] not in "\n\r":
                i += 1
            continue
        if ch in "<>`\\\x00{}":
            return None
        if ch == "(":
            paren_depth += 1
            cur.append(ch)
            i += 1
            continue
        if ch == ")":
            if paren_depth == 0:
                return None
            paren_depth -= 1
            cur.append(ch)
            i += 1
            continue
        if paren_depth == 0:
            # Track if..fi / for..done nesting on word boundaries.
            if (ch.isalpha() or ch == "_") and (i == 0 or script[i - 1] in " \t\n\r;|&("):
                word, end = _word_at(i)
                if end == n or script[end] in " \t\n\r;|&)":
                    if word in {"if", "for"}:
                        block_depth += 1
                    elif word in {"fi", "done"}:
                        if block_depth == 0:
                            return None
                        block_depth -= 1
                    cur.append(word)
                    i = end
                    continue
        if paren_depth == 0 and block_depth == 0:
            two = script[i : i + 2]
            if two in ("&&", "||"):
                seg = "".join(cur).strip()
                if not seg:
                    return None
                segments.append(seg)
                saw_pipe_or_logic = True
                cur = []
                i += 2
                continue
            if ch == "|":
                seg = "".join(cur).strip()
                if not seg:
                    return None
                segments.append(seg)
                saw_pipe_or_logic = True
                cur = []
                i += 1
                continue
            if ch == "&":
                return None  # background operator
            if ch in ";\n\r":
                seg = "".join(cur).strip()
                if seg:
                    segments.append(seg)
                    saw_pipe_or_logic = False
                cur = []
                i += 1
                continue
        cur.append(ch)
        i += 1

    if quote or paren_depth != 0 or block_depth != 0:
        return None
    tail = "".join(cur).strip()
    if tail:
        segments.append(tail)
    elif saw_pipe_or_logic:
        return None
    return segments


def _tokenize_simple(segment: str) -> list[str] | None:
    """Split a simple command into shell words, preserving quotes and ``$(...)``."""
    tokens: list[str] = []
    cur: list[str] = []
    quote = ""
    i = 0
    n = len(segment)
    while i < n:
        ch = segment[i]
        if quote:
            cur.append(ch)
            if ch == quote:
                quote = ""
            i += 1
            continue
        if ch.isspace():
            if cur:
                tokens.append("".join(cur))
                cur = []
            i += 1
            continue
        if ch in "\"'":
            quote = ch
            cur.append(ch)
            i += 1
            continue
        if segment[i : i + 2] == "$(":
            ext = _extract_balanced(segment, i + 1, "(", ")")
            if ext is None:
                return None
            cur.append(segment[i : ext[1] + 1])
            i = ext[1] + 1
            continue
        cur.append(ch)
        i += 1
    if quote:
        return None
    if cur:
        tokens.append("".join(cur))
    return tokens


def _validate_if_block(seg: str, depth: int, check_inner: Callable[[str, int], bool]) -> bool:
    """Validate ``if <cond>; then <body> [elif ... then ...] [else ...] fi``."""
    if not (re.match(r"^if\b", seg) and re.search(r"\bfi$", seg)):
        return False
    inner = seg[2:-2].strip()
    # Split on top-level keywords then / elif / else (respecting nested blocks/quotes).
    clauses: list[tuple[str, str]] = []
    kw = "if"
    buf: list[str] = []
    quote = ""
    paren = 0
    nest = 0
    i = 0
    n = len(inner)
    while i < n:
        ch = inner[i]
        if quote:
            if ch == quote:
                quote = ""
            buf.append(ch)
            i += 1
            continue
        if ch in "\"'":
            quote = ch
            buf.append(ch)
            i += 1
            continue
        if ch == "(":
            paren += 1
            buf.append(ch)
            i += 1
            continue
        if ch == ")":
            paren -= 1
            buf.append(ch)
            i += 1
            continue
        if paren == 0 and (ch.isalpha() or ch == "_") and (i == 0 or inner[i - 1] in " \t\n\r;"):
            j = i
            while j < n and (inner[j].isalnum() or inner[j] == "_"):
                j += 1
            word = inner[i:j]
            if j == n or inner[j] in " \t\n\r;":
                if word in {"if", "for"}:
                    nest += 1
                elif word in {"fi", "done"}:
                    nest -= 1
                elif nest == 0 and word in {"then", "elif", "else"}:
                    clauses.append((kw, "".join(buf).strip()))
                    kw = word
                    buf = []
                    i = j
                    continue
            buf.append(word)
            i = j
            continue
        buf.append(ch)
        i += 1
    clauses.append((kw, "".join(buf).strip()))
    if len(clauses) < 2 or not any(k == "then" for k, _ in clauses):
        return False
    for _, body in clauses:
        clean = body.strip(" ;\n\r\t")
        if not clean or not check_inner(clean, depth + 1):
            return False
    return True


def _validate_for_block(seg: str, depth: int, check_inner: Callable[[str, int], bool]) -> bool:
    """Validate ``for <var> in <words>; do <body> done``."""
    m = re.match(r"^for\s+([A-Za-z_][A-Za-z0-9_]*)\s+in\s+(.*)$", seg, re.S)
    if not m or not re.search(r"\bdone$", seg):
        return False
    var_name = m.group(1)
    if var_name in _BLOCKED_POSIX_ASSIGN_VARS:
        return False
    rest = m.group(2)[:-4].strip()
    # Find top-level `do` keyword.
    quote = ""
    paren = 0
    nest = 0
    i = 0
    n = len(rest)
    do_pos = -1
    while i < n:
        ch = rest[i]
        if quote:
            if ch == quote:
                quote = ""
            i += 1
            continue
        if ch in "\"'":
            quote = ch
            i += 1
            continue
        if ch == "(":
            paren += 1
            i += 1
            continue
        if ch == ")":
            paren -= 1
            i += 1
            continue
        if paren == 0 and (ch.isalpha() or ch == "_") and (i == 0 or rest[i - 1] in " \t\n\r;"):
            j = i
            while j < n and (rest[j].isalnum() or rest[j] == "_"):
                j += 1
            word = rest[i:j]
            if j == n or rest[j] in " \t\n\r;":
                if word in {"if", "for"}:
                    nest += 1
                elif word in {"fi", "done"}:
                    nest -= 1
                elif nest == 0 and word == "do":
                    do_pos = i
                    break
            i = j
            continue
        i += 1
    if do_pos < 0:
        return False
    words_part = rest[:do_pos].strip(" ;\n\r\t")
    body_part = rest[do_pos + 2 :].strip(" ;\n\r\t")
    if not words_part or not body_part:
        return False
    if not _check_substitutions(words_part, depth, check_inner):
        return False
    return check_inner(body_part, depth + 1)


def _special_posix_cmd_is_read_only(name: str, args: list[str]) -> bool:
    if name == "sort":
        return not any(
            a == "-o" or a.startswith("-o") or a == "--output" or a.startswith("--output=")
            for a in args
        )
    if name == "find":
        return not any(a in _FIND_WRITE_FLAGS for a in args)
    if name == "tree":
        return not any(a == "-o" or a.startswith("-o") for a in args)
    if name == "uniq":
        pos = [a for a in args if not a.startswith("-")]
        return len(pos) <= 1
    if name == "printf":
        return not any(a == "-v" or a.startswith("-v") for a in args)
    return False


def posix_command_is_read_only(
    command: str,
    depth: int,
    *,
    reads: frozenset[str],
    subcommand_ok: Callable[[str, str, str], bool],
) -> bool:
    """Validate a POSIX bash script recursively."""
    if depth > _MAX_DEPTH or not command.strip():
        return False

    cleaned = _HARMLESS_POSIX_REDIRECT.sub(" ", command)
    segments = _split_top_level(cleaned)
    if not segments:
        return False

    def _check_inner(inner: str, d: int) -> bool:
        return posix_command_is_read_only(inner, d, reads=reads, subcommand_ok=subcommand_ok)

    for seg in segments:
        if seg.startswith("("):
            ext = _extract_balanced(seg, 0, "(", ")")
            if ext is None or seg[ext[1] + 1 :].strip():
                return False
            if not _check_inner(ext[0], depth + 1):
                return False
            continue
        if re.match(r"^if\b", seg):
            if not _validate_if_block(seg, depth, _check_inner):
                return False
            continue
        if re.match(r"^for\b", seg):
            if not _validate_for_block(seg, depth, _check_inner):
                return False
            continue

        tokens = _tokenize_simple(seg)
        if not tokens:
            return False

        # Standalone plain variable assignment: `var=value` or `var=$(read_cmd)`.
        # Inline env prefix (`X=1 ls`) has len(tokens) > 1 and fails closed below.
        if len(tokens) == 1:
            assign = _PLAIN_ASSIGN_RE.match(tokens[0])
            if assign:
                var_name, rhs = assign.group(1), assign.group(2)
                if not _PLAIN_VAR_NAME_RE.match(var_name) or var_name in _BLOCKED_POSIX_ASSIGN_VARS:
                    return False
                if not _check_substitutions(rhs, depth, _check_inner):
                    return False
                continue

        name = tokens[0]
        args = tokens[1:]
        rest = " ".join(args)
        if not all(_check_substitutions(tok, depth, _check_inner) for tok in tokens):
            return False
        if name in reads:
            continue
        if _special_posix_cmd_is_read_only(name, args):
            continue
        if subcommand_ok(name, rest, "posix"):
            continue
        return False

    return True
