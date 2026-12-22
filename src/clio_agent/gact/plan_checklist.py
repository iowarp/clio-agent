"""The plan's acceptance checklist, and the evidence the agent gives for each item.

The checklist is the plan's own section: a Markdown heading, or a line that is only bold
text, whose name starts with "Acceptance checklist" (an optional number before it, like
``8.``). Its items are that section's top-level list items (``-``, ``*``, ``+``, ``1.``,
``- [ ]``) or table rows, up to the next heading of the same or a higher level. This is a
declared format contract (``plan_update``'s description states it), not a reading of the
agent's prose: a plan without such a section has no checklist and closes as it always has.

Closing a plan ``done`` needs evidence for every item. The agent judges what counts as
evidence; CLIO only checks that each item was answered and, if not, says which ones in plain
words. Evidence is kept on ``session.metadata`` (no new store) keyed by the item's text, so
it survives a retry and a rewrite that keeps the item, and is given as
``[{"item": <number>, "evidence": "..."}]``.
"""

from __future__ import annotations

import json
import re
from typing import Any

__all__ = [
    "EVIDENCE_KEY",
    "checklist_items",
    "clear_evidence",
    "evidence_of",
    "parse_evidence",
    "record_evidence",
    "refuse_bound_evidence",
    "missing_lines",
    "rows_with",
    "unanswered_items",
    "unanswered_message",
]

#: ``session.metadata`` key: ``{item text: evidence}`` for the current plan's checklist.
EVIDENCE_KEY = "plan_checklist_evidence"

_FENCE = re.compile(r"^\s{0,3}(```|~~~)")
_HEADING = re.compile(r"^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$")
_BOLD_LINE = re.compile(r"^\s{0,3}(?:\*\*|__)(.+?)(?:\*\*|__)\s*:?\s*$")
_NUMBER = re.compile(r"^(?:\d+|[ivxlcdm]+|[a-z])[.)]\s+", re.IGNORECASE)
_ITEM = re.compile(r"^( {0,3})(?:[-*+]|\d+[.)])\s+(?:\[[ xX]\]\s+)?(.*)$")
_TABLE_RULE = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?\s*$")
_NAME = "acceptance checklist"


def _section_name(line: str) -> tuple[int, str] | None:
    """``(level, name)`` when the line opens a section: a heading, or a bold-only line (7)."""
    heading = _HEADING.match(line)
    if heading:
        return len(heading.group(1)), heading.group(2)
    bold = _BOLD_LINE.match(line)
    if bold:
        return 7, bold.group(1)
    return None


def _is_checklist_name(name: str) -> bool:
    plain = _NUMBER.sub("", name.strip().strip("*_").strip()).strip().rstrip(":").strip()
    return plain.lower().startswith(_NAME)


def _section_lines(text: str) -> list[str] | None:
    """The lines of the plan's acceptance checklist section, or ``None`` when it has none."""
    lines = text.splitlines()
    fenced = False
    start = level = None
    for index, line in enumerate(lines):
        if _FENCE.match(line):
            fenced = not fenced
            continue
        if fenced:
            continue
        opened = _section_name(line)
        if opened is None:
            continue
        if start is None:
            if _is_checklist_name(opened[1]):
                start, level = index + 1, opened[0]
            continue
        if level is not None and (opened[0] <= level or level == 7):
            return lines[start:index]
    return None if start is None else lines[start:]


def _table_items(rows: list[str]) -> list[str]:
    cells = [row.strip().strip("|") for row in rows]
    if len(cells) >= 2 and _TABLE_RULE.match(rows[1]):
        cells = cells[2:]  # the header row and its rule
    items = []
    for cell in cells:
        if _TABLE_RULE.match(cell):
            continue
        text = " | ".join(part.strip() for part in cell.split("|")).strip(" |")
        if text:
            items.append(text)
    return items


def checklist_items(text: str) -> list[str]:
    """The checklist items of a plan, in order (empty when it has no checklist)."""
    section = _section_lines(text)
    if not section:
        return []
    items: list[str] = []
    table: list[str] = []
    fenced = False
    for line in section:
        if table and not line.lstrip().startswith("|"):
            items.extend(_table_items(table))
            table = []
        if _FENCE.match(line):
            fenced = not fenced
            if items:
                items[-1] += "\n" + line.strip()
            continue
        if not fenced and line.lstrip().startswith("|"):
            table.append(line)
            continue
        item = None if fenced else _ITEM.match(line)
        if item and len(item.group(1)) < 2:
            items.append(item.group(2).strip())
        elif items and line.strip():
            items[-1] += "\n" + line.strip()
    if table:
        items.extend(_table_items(table))
    return [item for item in items if item]


def evidence_of(session: Any) -> dict[str, str]:
    """``{item text: evidence}`` already given for the session's plan."""
    stored = (getattr(session, "metadata", None) or {}).get(EVIDENCE_KEY)
    return {str(k): str(v) for k, v in stored.items()} if isinstance(stored, dict) else {}


def parse_evidence(evidence: Any, items: list[str]) -> dict[str, str]:
    """``{item text: evidence}`` from ``[{"item": n, "evidence": "..."}]``; refuses a bad entry."""
    from clio_agent.gact.session_plan import PlanError  # noqa: PLC0415

    if evidence is None:
        return {}
    if isinstance(evidence, str):  # a provider that sends the array as its JSON text
        try:
            evidence = json.loads(evidence)
        except ValueError as exc:
            raise PlanError(
                f'evidence is a list of {{"item": <number>, "evidence": "..."}}; '
                f"its text is not JSON ({exc}).",
                "plan_evidence_invalid",
            ) from exc
    if not isinstance(evidence, list):
        raise PlanError(
            'evidence is a list of {"item": <number>, "evidence": "..."}.',
            "plan_evidence_invalid",
        )
    given: dict[str, str] = {}
    for entry in evidence:
        number = entry.get("item") if isinstance(entry, dict) else None
        said = entry.get("evidence") if isinstance(entry, dict) else None
        if isinstance(number, str) and number.strip().isdigit():
            number = int(number.strip())
        if not isinstance(number, int) or isinstance(number, bool) or not isinstance(said, str):
            raise PlanError(
                f'Each evidence entry is {{"item": <number>, "evidence": "..."}}; got {entry!r}.',
                "plan_evidence_invalid",
            )
        if not items:
            raise PlanError(
                "The plan has no acceptance checklist, so there is no item "
                f"{number} to give evidence for.",
                "plan_evidence_item_unknown",
            )
        if not 1 <= number <= len(items):
            raise PlanError(
                f"The acceptance checklist has items 1 to {len(items)}; there is no item {number}.",
                "plan_evidence_item_unknown",
            )
        if said.strip():
            given[items[number - 1]] = said.strip()
    return given


def record_evidence(
    app: Any, session_id: str, session: Any, items: list[str], given: dict[str, str]
) -> None:
    """Keep the evidence for the current checklist's items (others are dropped)."""
    kept = {item: text for item, text in evidence_of(session).items() if item in items}
    kept.update(given)
    app.state.sessions.update(session_id, metadata_patch={EVIDENCE_KEY: kept})


def clear_evidence(app: Any, session_id: str) -> None:
    """A new plan starts without evidence."""
    app.state.sessions.update(session_id, metadata_patch={EVIDENCE_KEY: {}})


def rows_with(
    items: list[str],
    evidence: dict[str, str],
    bound: dict[int, dict[str, str]] | None = None,
) -> list[dict[str, Any]]:
    """``[{item, text, evidence}]`` for the checklist (evidence ``""`` when not given).

    An item in ``bound`` is a check of the study (:mod:`clio_agent.gact.plan_checks`): its
    row names the check and its evidence is read from the check, never from words.
    """
    rows: list[dict[str, Any]] = []
    for number, text in enumerate(items, start=1):
        check = (bound or {}).get(number)
        if check is None:
            rows.append({"item": number, "text": text, "evidence": evidence.get(text, "")})
        else:
            rows.append(
                {
                    "item": number,
                    "text": text,
                    "evidence": check["evidence"],
                    "check": check["check"],
                }
            )
    return rows


def refuse_bound_evidence(
    items: list[str], given: dict[str, str], bound: dict[int, dict[str, str]]
) -> None:
    """Evidence in words for an item that is a check is refused: the check's runs are it."""
    from clio_agent.gact.session_plan import PlanError  # noqa: PLC0415

    named = [number for number in sorted(bound) if items[number - 1] in given]
    if named:
        listed = ", ".join(f"{number} (check {bound[number]['check']})" for number in named)
        raise PlanError(
            f"Acceptance checklist item{'s' if len(named) != 1 else ''} {listed} "
            f"{'are checks' if len(named) != 1 else 'is a check'} of the study: the evidence "
            "is read from the check's recorded runs, so none is given in words. Leave "
            f"{'them' if len(named) != 1 else 'it'} out of evidence.",
            "plan_evidence_bound",
        )


def unanswered_items(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The checklist rows still without evidence."""
    return [row for row in rows if not row["evidence"]]


def _missing_line(row: dict[str, Any]) -> str:
    line = f"{row['item']}. {row['text']}"
    if row.get("check"):
        line += f"\n   (this item is check {row['check']}: its evidence is the check's runs)"
    return line


def missing_lines(rows: list[dict[str, Any]]) -> str:
    """The checklist rows without evidence, one to a line, as a refusal or reminder lists them."""
    return "\n".join(_missing_line(row) for row in unanswered_items(rows))


def unanswered_message(rows: list[dict[str, Any]], status: str, *, kept: bool) -> str:
    """The refusal the agent reads when it closes a plan with items left without evidence."""
    missing = unanswered_items(rows)
    listed = "\n".join(_missing_line(row) for row in missing)
    held = " The evidence given so far is kept." if kept else " Nothing in this call was written."
    return (
        f"The plan stays {status or 'open'}: {len(missing)} of {len(rows)} acceptance checklist "
        f"item{'s have' if len(missing) != 1 else ' has'} no evidence yet:\n{listed}\n"
        "Check each one and give what showed it when you set status done, as "
        'evidence=[{"item": <number>, "evidence": "..."}].'
        f"{held} Until every item has evidence the plan stays open: keep working on the open "
        "items, ask the person with ask_user about a real blocker, or link running work it "
        "waits on with waiting_on. Status abandoned is only for when the work changed course "
        "from the plan, with reason."
    )
