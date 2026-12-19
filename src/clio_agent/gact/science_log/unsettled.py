"""What a study still shows as undecided when a conclusion is written.

A conclusion says the study reached an answer, yet the question it answers, the
hypotheses it weighed and the experiments it ran keep the status they were given when
they were written (``open``, ``planned``, ``running``) until ``set_status`` records
their outcome. A reader of the Science log then sees a concluded study whose question
is still open. The log does not decide those outcomes; it reports, with the accepted
conclusion, which entries still wait for one.
"""

from __future__ import annotations

from typing import Any

#: Statuses that mean "nobody has recorded how this ended", per entry type.
#: Note: ``conflict`` (``open`` = unresolved disagreement kept as a standing caveat) and
#: ``check`` (``open`` = active standing check whose verdict is derived from Observations and
#: gated at conclusion write time by :func:`clio_agent.gact.science_log.checks.gate_conclusion`)
#: are intentionally excluded so an honest unresolved conflict or active check is never forced
#: through ``set_status``.
UNSETTLED: dict[str, frozenset[str]] = {
    "question": frozenset({"open"}),
    "hypothesis": frozenset({"open"}),
    "experiment": frozenset({"planned", "running"}),
}
LABEL_CHARS = 60


def _label(entry: dict[str, Any]) -> str:
    fields = entry.get("fields") or {}
    for key in ("statement", "claim", "method", "description"):
        value = fields.get(key)
        if isinstance(value, str) and value.strip():
            text = " ".join(value.split())
            return text if len(text) <= LABEL_CHARS else text[: LABEL_CHARS - 1].rstrip() + "…"
    return ""


def unsettled(entries: list[dict[str, Any]], *, branch: str = "") -> list[dict[str, str]]:
    """Entries of a study (as :meth:`ScienceLog.effective` gives them) not yet decided.

    ``branch`` narrows it to one branch's entries; empty reads the whole study.
    """
    out: list[dict[str, str]] = []
    for entry in entries:
        kind, status = str(entry.get("type") or ""), str(entry.get("status") or "")
        if status not in UNSETTLED.get(kind, ()):
            continue
        if branch and entry.get("branch") != branch:
            continue
        out.append({"id": str(entry["id"]), "type": kind, "status": status, "label": _label(entry)})
    return out


def said(rows: list[dict[str, str]]) -> str:
    """One sentence for the person and the agent; empty when everything is decided."""
    if not rows:
        return ""
    listed = "; ".join(
        f"{row['type']} {row['id']} ({row['status']})"
        + (f": {row['label']}" if row["label"] else "")
        for row in rows
    )
    return (
        f"Still shown as undecided in this study: {listed}. set_status records how each "
        "ended (a question answered, a hypothesis supported or refuted, an experiment done "
        "or abandoned), with the reason."
    )


__all__ = ["UNSETTLED", "said", "unsettled"]
