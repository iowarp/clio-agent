"""General automatic-repair folding for flow calls and workflow views.

Automatic repairs — whether recorded via ``ctx.call(..., repairs=...)``,
``<base>:repair`` / ``<base>:retry`` invocation keys, or a workflow's
``stand_ins[failed] = repair`` — fold into the single logical step they fix.
The folded step carries ``attempts[]`` (chronological, 1-indexed) and sets
``repaired: True`` when the repair succeeded, so a repaired step that succeeded
reports ``status: "completed"`` rather than tainting the run with a failed sibling.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

_REPAIR_SITE_RE = re.compile(r"^(key=.+?):(?:repair|retry)(?::(\d+))?$")
_SUCCESS_STATUSES = frozenset({"completed"})


def invocation_site(invocation: str) -> str:
    """Extract the call-site segment from a durable flow invocation id."""

    parts = str(invocation or "").split(":", 2)
    if len(parts) < 3:
        return ""
    return parts[2].rsplit(":", 2)[0]


def _rejection_reasons(events: list[dict[str, Any]]) -> dict[str, str]:
    """Map task handles whose output was rejected to a human-readable reason."""

    reasons: dict[str, str] = {}
    for event in events:
        if not isinstance(event, Mapping):
            continue
        name = str(event.get("event") or "")
        handle = str(
            event.get("critic")
            or event.get("repaired_handle")
            or (event.get("handle") if name.endswith(("_repair", "_rejected")) else "")
            or ""
        )
        if not handle:
            continue
        problems = event.get("problems")
        if isinstance(problems, list) and problems:
            reasons[handle] = "\n".join(str(item) for item in problems if str(item).strip())
        elif event.get("reason") or event.get("message"):
            reasons[handle] = str(event.get("reason") or event.get("message") or "").strip()
        elif name == "critic_audit_repair":
            reasons[handle] = "Output failed verification and was sent for repair."
    return reasons


def _workflow_repair_sites(events: list[dict[str, Any]]) -> dict[str, str]:
    """Map ``key=step:<repair>`` -> ``key=step:<failed>`` from ``step_added`` events."""

    mapping: dict[str, str] = {}
    for event in events:
        if not isinstance(event, Mapping) or event.get("event") != "step_added":
            continue
        origin = str(event.get("by") or "")
        repair_step = str(event.get("step") or "")
        if origin.startswith("repair:") and repair_step:
            failed_step = origin.removeprefix("repair:")
            if failed_step and failed_step != repair_step:
                mapping[f"key=step:{repair_step}"] = f"key=step:{failed_step}"
    return mapping


def _step_failure_reasons(view: Mapping[str, Any], events: list[dict[str, Any]]) -> dict[str, str]:
    """Collect failure reasons per workflow step id from view metadata and events."""

    reasons: dict[str, str] = {}
    step_errors = view.get("step_errors")
    if isinstance(step_errors, Mapping):
        for step_id, text in step_errors.items():
            cleaned = str(text or "").strip()
            if cleaned:
                reasons[str(step_id)] = cleaned
    for event in events:
        if not isinstance(event, Mapping) or event.get("event") != "step_failed":
            continue
        step_id = str(event.get("step") or "")
        if not step_id or step_id in reasons:
            continue
        detail = str(event.get("message") or event.get("error") or event.get("stall") or "").strip()
        if detail:
            reasons[step_id] = detail
    return reasons


def _resolve_root(index: int, parent_of: dict[int, int]) -> int:
    seen: set[int] = set()
    current = index
    while current in parent_of and current not in seen:
        seen.add(current)
        current = parent_of[current]
    return current


def fold_call_repairs(
    calls: list[dict[str, Any]], events: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Fold automatic repair calls into the original call they fix.

    Preserves chronological order of logical steps. When a call has ≥2 attempts,
    the folded entry keeps the original call's batch placement (``together``,
    ``gather_limit``) and exposes ``attempts[]`` plus ``repaired: True`` when
    the final attempt succeeded.
    """

    rejections = _rejection_reasons(events)
    workflow_sites = _workflow_repair_sites(events)

    by_invocation: dict[str, int] = {}
    by_handle: dict[str, int] = {}
    by_site: dict[str, list[int]] = {}
    parent_of: dict[int, int] = {}

    for idx, call in enumerate(calls):
        invocation = str(call.get("invocation") or "")
        handle = str(call.get("handle") or "")
        site = invocation_site(invocation)
        target = str(call.get("target") or "")

        parent: int | None = None
        repairs_ref = str(call.get("repairs") or "").strip()
        if repairs_ref:
            if repairs_ref in by_invocation:
                parent = by_invocation[repairs_ref]
            elif repairs_ref in by_handle:
                parent = by_handle[repairs_ref]
        if parent is None and site:
            base_site = ""
            match = _REPAIR_SITE_RE.fullmatch(site)
            if match:
                base_site = match.group(1)
            elif site in workflow_sites:
                base_site = workflow_sites[site]
            if base_site and base_site in by_site:
                candidates = by_site[base_site]
                same_target = [i for i in candidates if str(calls[i].get("target") or "") == target]
                parent = same_target[-1] if same_target else candidates[-1]
        if parent is not None and parent != idx:
            parent_of[idx] = parent

        if invocation:
            by_invocation[invocation] = idx
        if handle:
            by_handle[handle] = idx
        if site:
            by_site.setdefault(site, []).append(idx)

    chains: dict[int, list[int]] = {}
    for idx in range(len(calls)):
        root = _resolve_root(idx, parent_of)
        chains.setdefault(root, []).append(idx)

    folded: list[dict[str, Any]] = []
    for root_idx, member_indices in chains.items():
        if len(member_indices) == 1:
            row = dict(calls[root_idx])
            row.pop("repairs", None)
            handle = str(row.get("handle") or "")
            if handle and handle in rejections:
                row["_rejection_reason"] = rejections[handle]
            folded.append(row)
            continue

        first = calls[member_indices[0]]
        last = calls[member_indices[-1]]
        attempts: list[dict[str, Any]] = []
        for pos, member_idx in enumerate(member_indices, 1):
            member = calls[member_idx]
            member_handle = str(member.get("handle") or "")
            member_status = str(member.get("status") or "unknown")
            reason = str(member.get("reason") or "").strip()
            rejected_reason = rejections.get(member_handle, "")
            if rejected_reason:
                if member_status in _SUCCESS_STATUSES:
                    member_status = "output_rejected"
                if not reason:
                    reason = rejected_reason
            elif pos < len(member_indices) and member_status in _SUCCESS_STATUSES:
                # An earlier attempt that returned but was followed by a repair did not pass.
                member_status = "output_rejected"
            attempt: dict[str, Any] = {
                "attempt": pos,
                "handle": member_handle,
                "invocation": str(member.get("invocation") or ""),
                "target": str(member.get("target") or ""),
                "status": member_status,
            }
            if member.get("label"):
                attempt["label"] = str(member["label"])
            if reason:
                attempt["reason"] = reason
            if member.get("outcome"):
                attempt["outcome"] = str(member["outcome"])
            attempts.append(attempt)

        final_attempt = attempts[-1]
        succeeded = final_attempt["status"] in _SUCCESS_STATUSES
        winning_handle = final_attempt["handle"] or next(
            (a["handle"] for a in reversed(attempts) if a["handle"]), ""
        )
        winning_invocation = final_attempt["invocation"] or str(first.get("invocation") or "")
        label = str(first.get("label") or last.get("label") or "")
        title = str(first.get("title") or last.get("title") or "")

        merged: dict[str, Any] = {
            "invocation": winning_invocation,
            "kind": str(last.get("kind") or first.get("kind") or ""),
            "target": str(last.get("target") or first.get("target") or ""),
            **({"label": label} if label else {}),
            **({"title": title} if title else {}),
            "handle": winning_handle,
            "status": "completed" if succeeded else final_attempt["status"],
            **({"outcome": final_attempt["outcome"]} if final_attempt.get("outcome") else {}),
            **(
                {"recovered": True}
                if any(calls[i].get("recovered") for i in member_indices)
                else {}
            ),
            **(
                {"returned_after_stop": True}
                if any(calls[i].get("returned_after_stop") for i in member_indices)
                else {}
            ),
            # Preserve the original step's gather batch placement in the execution graph.
            **({"together": first["together"]} if first.get("together") else {}),
            **({"gather_limit": first["gather_limit"]} if first.get("gather_limit") else {}),
            **({"repaired": True} if succeeded else {}),
            "attempts": attempts,
            "_origin_invocation": str(first.get("invocation") or winning_invocation),
        }
        folded.append(merged)
    return folded


def repair_detail(call: Mapping[str, Any]) -> str:
    """Human-readable detail summary for a folded multi-attempt call."""

    attempts = call.get("attempts")
    if not isinstance(attempts, list) or len(attempts) < 2:
        return ""
    prior_reasons = [
        str(attempt.get("reason") or "").strip()
        for attempt in attempts[:-1]
        if str(attempt.get("reason") or "").strip()
    ]
    if call.get("repaired"):
        head = f"Repaired automatically on attempt {len(attempts)}."
        if prior_reasons:
            return f"{head}\nAttempt 1 issue:\n{prior_reasons[0]}"
        return head
    last_reason = str(attempts[-1].get("reason") or "").strip()
    if last_reason:
        return f"Attempt {len(attempts)} failed:\n{last_reason}"
    if prior_reasons:
        return f"Attempt 1 issue:\n{prior_reasons[0]}"
    return ""


def fold_workflow_repairs(
    view: dict[str, Any],
    calls: Mapping[str, dict[str, Any]],
    events: list[dict[str, Any]],
) -> dict[str, Any]:
    """Fold ``stand_ins[failed] = repair`` chains in a workflow view into single steps."""

    raw_steps = view.get("steps")
    if not isinstance(raw_steps, list) or not raw_steps:
        return view

    stand_ins: dict[str, str] = {}
    published_stand_ins = view.get("stand_ins")
    if isinstance(published_stand_ins, Mapping):
        for failed_id, repair_id in published_stand_ins.items():
            if failed_id and repair_id:
                stand_ins[str(failed_id)] = str(repair_id)
    for event in events:
        if not isinstance(event, Mapping) or event.get("event") != "step_added":
            continue
        origin = str(event.get("by") or "")
        repair_step = str(event.get("step") or "")
        if origin.startswith("repair:") and repair_step:
            failed_step = origin.removeprefix("repair:")
            if failed_step and failed_step != repair_step and failed_step not in stand_ins:
                stand_ins[failed_step] = repair_step

    if not stand_ins:
        return view

    by_id: dict[str, dict[str, Any]] = {
        str(row.get("id") or ""): row
        for row in raw_steps
        if isinstance(row, dict) and row.get("id")
    }
    # Only fold stand-ins whose failed target is a step in this view (not e.g. a fork label).
    active_stand_ins = {
        failed: repair
        for failed, repair in stand_ins.items()
        if failed in by_id and repair in by_id and failed != repair
    }
    if not active_stand_ins:
        return view

    repaired_from = {repair: failed for failed, repair in active_stand_ins.items()}

    def chain_root(step_id: str) -> str:
        seen: set[str] = set()
        current = step_id
        while current in repaired_from and current not in seen:
            seen.add(current)
            current = repaired_from[current]
        return current

    def build_chain(root_id: str) -> list[str]:
        chain = [root_id]
        seen = {root_id}
        current = root_id
        while current in active_stand_ins:
            nxt = active_stand_ins[current]
            if nxt in seen:
                break
            seen.add(nxt)
            chain.append(nxt)
            current = nxt
        return chain

    failure_reasons = _step_failure_reasons(view, events)
    folded_members: set[str] = set()
    rewrite: dict[str, str] = {}
    for failed_id in active_stand_ins:
        root_id = chain_root(failed_id)
        for member_id in build_chain(root_id):
            rewrite[member_id] = root_id
            if member_id != root_id:
                folded_members.add(member_id)

    new_steps: list[dict[str, Any]] = []
    for row in raw_steps:
        if not isinstance(row, dict):
            continue
        step_id = str(row.get("id") or "")
        if step_id in folded_members:
            continue

        if step_id in active_stand_ins:
            chain_ids = build_chain(step_id)
            chain_rows = [by_id[mid] for mid in chain_ids]
            attempts: list[dict[str, Any]] = []
            for pos, member in enumerate(chain_rows, 1):
                mid = str(member.get("id") or "")
                inv = str(member.get("invocation") or "")
                call_row = calls.get(inv) or {}
                m_status = str(member.get("status") or "unknown")
                if pos < len(chain_rows) and m_status == "repaired":
                    m_status = "failed"
                reason = failure_reasons.get(mid, "")
                if not reason and pos > 1:
                    reason = str(member.get("description") or "").strip()
                attempt: dict[str, Any] = {
                    "attempt": pos,
                    "step_id": mid,
                    "handle": str(member.get("handle") or ""),
                    "invocation": inv,
                    "target": str(member.get("target") or ""),
                    "status": m_status,
                }
                if reason:
                    attempt["reason"] = reason
                if call_row.get("outcome"):
                    attempt["outcome"] = str(call_row["outcome"])
                attempts.append(attempt)

            final_row = chain_rows[-1]
            final_status = str(final_row.get("status") or "unknown")
            succeeded = final_status in _SUCCESS_STATUSES
            winning_handle = str(final_row.get("handle") or "") or next(
                (a["handle"] for a in reversed(attempts) if a["handle"]), ""
            )
            winning_invocation = str(final_row.get("invocation") or "") or str(
                row.get("invocation") or ""
            )
            after = _rewrite_after(row.get("after"), rewrite, exclude=step_id)
            merged = {
                **row,
                "target": str(final_row.get("target") or row.get("target") or ""),
                "after": after,
                "status": "completed" if succeeded else final_status,
                "handle": winning_handle,
                "invocation": winning_invocation,
                "task_status": str(final_row.get("task_status") or row.get("task_status") or ""),
                **({"repaired": True} if succeeded else {}),
                "attempts": attempts,
            }
            if final_row.get("input") is not None:
                merged["input"] = final_row["input"]
            new_steps.append(merged)
        else:
            after = _rewrite_after(row.get("after"), rewrite, exclude=step_id)
            new_steps.append({**row, "after": after})

    return {**view, "steps": new_steps}


def _rewrite_after(after: Any, rewrite: Mapping[str, str], *, exclude: str) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for dep in after or ():
        mapped = rewrite.get(str(dep), str(dep))
        if not mapped or mapped == exclude or mapped in seen:
            continue
        seen.add(mapped)
        result.append(mapped)
    return result


__all__ = ["fold_call_repairs", "fold_workflow_repairs", "invocation_site", "repair_detail"]
