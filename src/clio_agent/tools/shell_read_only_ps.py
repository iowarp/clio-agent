"""PowerShell read-only pipeline/expression validator (split from ``shell_read_only.py``)."""

from __future__ import annotations

import re
from collections.abc import Callable

#: Secret-bearing PowerShell drives/variables that must still ask before reading.
PS_SECRET_STORE = re.compile(r"(?i)(?:\$env:|(?<![\w\\])(?:env|variable|cert):)")

_PS_SAFE_OPERATORS = frozenset(
    {
        "-eq",
        "-ne",
        "-gt",
        "-ge",
        "-lt",
        "-le",
        "-like",
        "-notlike",
        "-match",
        "-notmatch",
        "-contains",
        "-notcontains",
        "-in",
        "-notin",
        "-and",
        "-or",
        "-not",
        "-xor",
        "-is",
        "-isnot",
        "-ceq",
        "-cne",
        "-cgt",
        "-cge",
        "-clt",
        "-cle",
        "-clike",
        "-cnotlike",
        "-cmatch",
        "-cnotmatch",
        "-ieq",
        "-ine",
        "-igt",
        "-ige",
        "-ilt",
        "-ile",
        "-ilike",
        "-inotlike",
        "-imatch",
        "-inotmatch",
        "-band",
        "-bor",
        "!",
    }
)
_PS_PROPERTY_CHAIN = re.compile(r"^(?:\$_|\$psitem)(?:\.[a-z_][a-z0-9_]*)*$", re.I)
_PS_SAFE_LITERAL = re.compile(
    r"^(?:\$true|\$false|\$null|-?\d+(?:\.\d+)?(?:\s*(?:kb|mb|gb|tb|pb))?|[a-z_][a-z0-9_.-]*)$",
    re.I,
)
_PS_PROP_SUFFIX = re.compile(r"^(?:\.[a-z_][a-z0-9_]*)*$", re.I)
_PS_FILTER_COMMANDS = frozenset({"where-object", "where", "?"})
_PS_FOREACH_COMMANDS = frozenset({"foreach-object", "foreach", "%"})
_PS_EXPR_BLOCK_COMMANDS = frozenset(
    {"select-object", "select", "sort-object", "sort", "group-object", "group"}
)


def extract_balanced(text: str, start: int, open_ch: str, close_ch: str) -> tuple[str, int] | None:
    """Extract content inside balanced ``open_ch``..``close_ch`` starting at ``start``."""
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


def ps_filter_expr_is_safe(expr: str) -> bool:
    """Whether ``expr`` is a pure PowerShell property/comparison expression (no calls/writes)."""
    if not expr.strip() or PS_SECRET_STORE.search(expr) or "::" in expr:
        return False
    i = 0
    n = len(expr)
    prev_was_prop_or_ident = False
    saw_property_chain = False
    while i < n:
        ch = expr[i]
        if ch.isspace():
            i += 1
            continue
        if ch in "\"'":
            if prev_was_prop_or_ident:
                return False
            q = ch
            i += 1
            while i < n and expr[i] != q:
                if q == '"' and (expr[i] == "`" or expr[i : i + 2] == "$("):
                    return False
                i += 1
            if i >= n:
                return False
            i += 1
            prev_was_prop_or_ident = True
            continue
        if ch == "(":
            if prev_was_prop_or_ident:
                return False  # method call like $_.Delete()
            extracted = extract_balanced(expr, i, "(", ")")
            if extracted is None or not ps_filter_expr_is_safe(extracted[0]):
                return False
            saw_property_chain = True
            i = extracted[1] + 1
            prev_was_prop_or_ident = True
            continue
        if ch in "{}[]=;|&<>`":
            return False
        if ch == ",":
            i += 1
            prev_was_prop_or_ident = False
            continue
        j = i
        while j < n and not expr[j].isspace() and expr[j] not in "()\"'{}[]=;|&<>`,":
            j += 1
        tok = expr[i:j]
        if tok.lower() in _PS_SAFE_OPERATORS:
            prev_was_prop_or_ident = False
        elif _PS_PROPERTY_CHAIN.match(tok):
            if prev_was_prop_or_ident:
                return False
            saw_property_chain = True
            prev_was_prop_or_ident = True
        elif _PS_SAFE_LITERAL.match(tok):
            if prev_was_prop_or_ident:
                return False
            prev_was_prop_or_ident = True
        else:
            return False
        i = j
    return saw_property_chain


def ps_array_literal_is_safe(inner: str) -> bool:
    """Whether the interior of ``@(...)`` is a plain list of literals/strings."""
    if PS_SECRET_STORE.search(inner):
        return False
    i = 0
    n = len(inner)
    while i < n:
        ch = inner[i]
        if ch.isspace() or ch == ",":
            i += 1
            continue
        if ch in "\"'":
            q = ch
            i += 1
            while i < n and inner[i] != q:
                if q == '"' and (inner[i] == "`" or inner[i : i + 2] == "$("):
                    return False
                i += 1
            if i >= n:
                return False
            i += 1
            continue
        if ch in "(){}[]=;|&<>`$":
            return False
        j = i
        while j < n and not inner[j].isspace() and inner[j] not in ",\"'(){}[]=;|&<>`$":
            j += 1
        if not _PS_SAFE_LITERAL.match(inner[i:j]):
            return False
        i = j
    return True


def _ps_calculated_or_filter_block_is_safe(inner: str) -> bool:
    """Allow ``{$_.Prop}`` or ``@{Name='x'; Expression={$_.Prop}}`` in Select/Sort/Group."""
    if ps_filter_expr_is_safe(inner):
        return True
    parts = [p.strip() for p in inner.split(";") if p.strip()]
    if not parts:
        return False
    for part in parts:
        if "=" not in part:
            return False
        key, val = part.split("=", 1)
        k = key.strip().lower()
        v = val.strip()
        if k in {"n", "name", "l", "label"}:
            if not ((len(v) >= 2 and v[0] in "\"'" and v[-1] == v[0]) or _PS_SAFE_LITERAL.match(v)):
                return False
        elif k in {"e", "expression"}:
            if not (v.startswith("{") and v.endswith("}") and ps_filter_expr_is_safe(v[1:-1])):
                return False
        elif k in {"ascending", "descending"}:
            if v.lower() not in {"$true", "$false"}:
                return False
        else:
            return False
    return True


def ps_args_are_read_only(
    cmd: str,
    rest: str,
    depth: int,
    *,
    check_inner: Callable[[str, int], bool],
) -> bool:
    """Validate any inline ``{...}`` or ``(...)`` inside a PowerShell read segment."""
    if PS_SECRET_STORE.search(rest):
        return False
    i = 0
    n = len(rest)
    quote = ""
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
        if rest[i : i + 2] == "@(":
            extracted = extract_balanced(rest, i + 1, "(", ")")
            if extracted is None or not ps_array_literal_is_safe(extracted[0]):
                return False
            i = extracted[1] + 1
            continue
        if rest[i : i + 2] == "$(":
            extracted = extract_balanced(rest, i + 1, "(", ")")
            if extracted is None or not check_inner(extracted[0], depth + 1):
                return False
            i = extracted[1] + 1
            continue
        if ch == "(":
            if i > 0 and (rest[i - 1].isalnum() or rest[i - 1] == "_"):
                return False
            extracted = extract_balanced(rest, i, "(", ")")
            if extracted is None or not check_inner(extracted[0], depth + 1):
                return False
            i = extracted[1] + 1
            continue
        if ch == "{":
            extracted = extract_balanced(rest, i, "{", "}")
            if extracted is None:
                return False
            inner, end = extracted
            if cmd in _PS_FILTER_COMMANDS:
                if not ps_filter_expr_is_safe(inner):
                    return False
            elif cmd in _PS_FOREACH_COMMANDS:
                if not (ps_filter_expr_is_safe(inner) or check_inner(inner, depth + 1)):
                    return False
            elif cmd in _PS_EXPR_BLOCK_COMMANDS:
                if not _ps_calculated_or_filter_block_is_safe(inner):
                    return False
            else:
                return False
            i = end + 1
            continue
        i += 1
    return True


def ps_segment_is_read_only(
    segment: str,
    depth: int,
    *,
    reads: frozenset[str],
    subcommand_ok: Callable[[str, str, str], bool],
    check_inner: Callable[[str, int], bool],
) -> bool:
    """Validate one PowerShell pipeline/statement segment."""
    if PS_SECRET_STORE.search(segment):
        return False
    if segment.startswith("("):
        extracted = extract_balanced(segment, 0, "(", ")")
        if extracted is None:
            return False
        inner, end = extracted
        if not _PS_PROP_SUFFIX.match(segment[end + 1 :].strip()):
            return False
        return check_inner(inner, depth + 1)
    if segment.startswith("@("):
        extracted = extract_balanced(segment, 1, "(", ")")
        if extracted is None or segment[extracted[1] + 1 :].strip():
            return False
        return ps_array_literal_is_safe(extracted[0])
    parts = segment.split(None, 1)
    if not parts:
        return False
    name = parts[0].lower()
    rest = parts[1] if len(parts) > 1 else ""
    if name in reads or subcommand_ok(name, rest, "powershell"):
        return ps_args_are_read_only(name, rest, depth, check_inner=check_inner)
    return False
