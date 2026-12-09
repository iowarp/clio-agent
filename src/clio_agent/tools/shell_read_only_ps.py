"""PowerShell read-only pipeline/expression validator (split from ``shell_read_only.py``)."""

from __future__ import annotations

import re
from collections.abc import Callable

from clio_agent.tools.shell_read_only_ps_ast import ps_ast_is_read_only

#: Secret-bearing PowerShell drives/variables that must still ask before reading.
PS_SECRET_STORE = re.compile(r"(?i)(?:\$env:|(?<![\w\\])(?:env|variable|cert):)")
_PS_PLAIN_VAR_ASSIGN = re.compile(
    r"^\$([a-z_][a-z0-9_]*)\s*(\+?=)\s*(.+)$",
    re.I | re.S,
)
_PS_BLOCKED_ASSIGN_VARS = frozenset(
    {
        "psdefaultparametervalues",
        "executioncontext",
        "profile",
        "home",
        "pwd",
        "pid",
        "pshome",
        "ofs",
        "input",
        "args",
        "myinvocation",
        "pscmdlet",
    }
)
_PS_VAR_EXPR = re.compile(r"^\$[a-z_][a-z0-9_]*(?:\.[a-z_][a-z0-9_]*)*$", re.I)
_PS_IF_RE = re.compile(r"^if\s*\(", re.I)
_PS_FOREACH_STMT_RE = re.compile(r"^foreach\s*\(\s*\$([a-z_][a-z0-9_]*)\s+in\s+", re.I)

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
        "-f",
        "-replace",
        "-split",
        "-join",
        "+",
        "-",
        "*",
        "/",
        "%",
        "!",
    }
)
_PS_PROPERTY_CHAIN = re.compile(
    r"^(?:\$_|\$psitem|\$[a-z_][a-z0-9_]*)(?:\.[a-z_][a-z0-9_]*)*$", re.I
)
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
            if extracted is None or not (
                ps_array_literal_is_safe(extracted[0]) or check_inner(extracted[0], depth + 1)
            ):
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


def _ps_rhs_is_safe(rhs: str, depth: int, check_inner: Callable[[str, int], bool]) -> bool:
    s = rhs.strip()
    if not s or PS_SECRET_STORE.search(s):
        return False
    if (len(s) >= 2 and s[0] == "'" and s[-1] == "'" and "'" not in s[1:-1]) or (
        len(s) >= 2 and s[0] == '"' and s[-1] == '"' and "`" not in s and "$(" not in s
    ):
        return True
    if _PS_SAFE_LITERAL.match(s) or _PS_VAR_EXPR.match(s) or ps_filter_expr_is_safe(s):
        return True
    if s.startswith("@("):
        ext = extract_balanced(s, 1, "(", ")")
        if ext is not None and not s[ext[1] + 1 :].strip():
            inner = ext[0].strip()
            return not inner or ps_array_literal_is_safe(inner) or check_inner(inner, depth + 1)
    if s.startswith("$("):
        ext = extract_balanced(s, 1, "(", ")")
        if ext is not None and not s[ext[1] + 1 :].strip():
            return check_inner(ext[0], depth + 1)
    return check_inner(s, depth + 1)


def _ps_if_or_foreach_is_safe(
    segment: str,
    depth: int,
    check_inner: Callable[[str, int], bool],
) -> bool | None:
    if _PS_IF_RE.match(segment):
        pos = segment.find("(")
        cond_ext = extract_balanced(segment, pos, "(", ")")
        if cond_ext is None:
            return False
        cond, end = cond_ext
        if not (ps_filter_expr_is_safe(cond) or check_inner(cond, depth + 1)):
            return False
        rest = segment[end + 1 :].lstrip()
        if not rest.startswith("{"):
            return False
        body_ext = extract_balanced(rest, 0, "{", "}")
        if body_ext is None or not check_inner(body_ext[0], depth + 1):
            return False
        tail = rest[body_ext[1] + 1 :].strip()
        while tail:
            if re.match(r"^elseif\s*\(", tail, re.I):
                c_pos = tail.find("(")
                c_ext = extract_balanced(tail, c_pos, "(", ")")
                if c_ext is None or not (
                    ps_filter_expr_is_safe(c_ext[0]) or check_inner(c_ext[0], depth + 1)
                ):
                    return False
                r2 = tail[c_ext[1] + 1 :].lstrip()
                b_ext = extract_balanced(r2, 0, "{", "}")
                if b_ext is None or not check_inner(b_ext[0], depth + 1):
                    return False
                tail = r2[b_ext[1] + 1 :].strip()
            elif re.match(r"^else\s*\{", tail, re.I):
                b_pos = tail.find("{")
                b_ext = extract_balanced(tail, b_pos, "{", "}")
                if b_ext is None or not check_inner(b_ext[0], depth + 1):
                    return False
                tail = tail[b_ext[1] + 1 :].strip()
            else:
                return False
        return True

    m = _PS_FOREACH_STMT_RE.match(segment)
    if m:
        var_name = m.group(1).lower()
        if var_name in _PS_BLOCKED_ASSIGN_VARS:
            return False
        pos = segment.find("(")
        hdr_ext = extract_balanced(segment, pos, "(", ")")
        if hdr_ext is None:
            return False
        hdr, end = hdr_ext
        in_match = re.match(r"^\s*\$[a-z_][a-z0-9_]*\s+in\s+(.+)$", hdr, re.I | re.S)
        if not in_match:
            return False
        if not _ps_rhs_is_safe(in_match.group(1), depth, check_inner):
            return False
        rest = segment[end + 1 :].lstrip()
        if not rest.startswith("{"):
            return False
        body_ext = extract_balanced(rest, 0, "{", "}")
        if body_ext is None or rest[body_ext[1] + 1 :].strip():
            return False
        return check_inner(body_ext[0], depth + 1)

    return None


def ps_segment_is_read_only(
    segment: str,
    depth: int,
    *,
    reads: frozenset[str],
    subcommand_ok: Callable[[str, str, str], bool],
    check_inner: Callable[[str, int], bool],
) -> bool:
    """Validate one PowerShell pipeline/statement segment (Python fallback)."""
    if PS_SECRET_STORE.search(segment):
        return False
    block_verdict = _ps_if_or_foreach_is_safe(segment, depth, check_inner)
    if block_verdict is not None:
        return block_verdict
    assign = _PS_PLAIN_VAR_ASSIGN.match(segment)
    if assign:
        var_name, _op, rhs = assign.group(1).lower(), assign.group(2), assign.group(3)
        if var_name in _PS_BLOCKED_ASSIGN_VARS:
            return False
        return _ps_rhs_is_safe(rhs, depth, check_inner)
    if _PS_VAR_EXPR.match(segment):
        return segment.lstrip("$").split(".", 1)[0].lower() not in _PS_BLOCKED_ASSIGN_VARS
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
        inner = extracted[0].strip()
        return not inner or ps_array_literal_is_safe(inner) or check_inner(inner, depth + 1)
    if segment.startswith("$("):
        extracted = extract_balanced(segment, 1, "(", ")")
        if extracted is None or segment[extracted[1] + 1 :].strip():
            return False
        return check_inner(extracted[0], depth + 1)
    parts = segment.split(None, 1)
    if not parts:
        return False
    name = parts[0].lower()
    rest = parts[1] if len(parts) > 1 else ""
    if name in reads or subcommand_ok(name, rest, "powershell"):
        return ps_args_are_read_only(name, rest, depth, check_inner=check_inner)
    return ps_filter_expr_is_safe(segment)


def ps_command_is_read_only(
    command: str,
    depth: int,
    *,
    reads: frozenset[str],
    subcommand_ok: Callable[[str, str, str], bool],
    fallback_segments: Callable[[str], list[str] | None],
    check_inner: Callable[[str, int], bool],
) -> bool:
    """Validate a PowerShell script via PowerShell's AST when available, else Python fallback."""
    if depth == 0:
        ast_verdict = ps_ast_is_read_only(command, reads)
        if ast_verdict is not None:
            return ast_verdict
    segments = fallback_segments(command)
    if not segments:
        return False
    return all(
        ps_segment_is_read_only(
            seg,
            depth,
            reads=reads,
            subcommand_ok=subcommand_ok,
            check_inner=check_inner,
        )
        for seg in segments
    )
