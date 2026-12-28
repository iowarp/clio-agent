"""Active-export projection for post-``/clear`` ``lm.call`` semantic events.

``/clear`` intentionally clears the visible transcript while preserving live
in-memory conversation context for the model. Later ``lm.call`` audit records
therefore carry earlier pre-clear turns in ``payload.messages`` (either inline
or via ``messages_prefix`` deltas extending a pre-clear chain) and optionally
in ``payload.attention_messages``.

This module enforces the ``/clear`` boundary strictly in the shared
active-export projection without altering model inputs, live context, or
append-only audit logs:

* stored event dicts, payloads, and lists are never mutated in place;
* boundaries are resolved structurally against pre-clear chain prefixes,
  discarded tool call IDs, and the active post-clear user turn sequence — never
  by marker-string matching;
* genuine post-clear ``lm.call`` events, tool steps, and multi-turn deltas are
  retained with valid rebased ``messages_prefix`` chains;
* nested histories whose boundary cannot be partitioned unambiguously (for
  example adapter/summarizer prompts, non-list prompts, or gapped delta chains)
  are omitted explicitly with structured omission metadata and a
  ``recording.issues`` entry.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from clio_agent.lm.call_messages_delta import rebuild as rebuild_lm_messages

AMBIGUOUS_POST_CLEAR_REASON = "ambiguous_post_clear_lm_history"
_OMITTED_FIELD_REASON = "ambiguous_post_clear_history"


@dataclass(frozen=True)
class _UserSig:
    """Structural signature of one human user message (normalized text + media count)."""

    text: str
    media_count: int


def _sig_matches(lm_sig: _UserSig, ledger_sig: _UserSig) -> bool:
    """Return True only on exact structural equality (no prefix/suffix heuristics)."""
    return lm_sig.text == ledger_sig.text and lm_sig.media_count == ledger_sig.media_count


@dataclass(frozen=True)
class _PartitionResult:
    """Result of structurally partitioning one ``lm.call`` message list at ``/clear``."""

    clean: bool
    kept: list[Any]
    omitted_before_clear: int
    sys_end: int


def _msg_digest(message: Any) -> str:
    return hashlib.sha256(
        json.dumps(message, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()


def _prefix_digest(digests: Iterable[str]) -> str:
    return hashlib.sha256("".join(digests).encode("ascii")).hexdigest()


def _norm_text(value: str) -> str:
    return value.replace("\r\n", "\n").strip()


def _field(obj: Any, key: str) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(key)
    return getattr(obj, key, None)


def _ledger_user_sig(message: Any) -> _UserSig:
    """Extract ``(normalized_text, media_count)`` from an active user row."""
    raw_content = _field(message, "content")
    text_chunks: list[str] = []
    media_count = 0
    parts = _field(message, "parts")
    if isinstance(parts, Sequence) and not isinstance(parts, (str, bytes)):
        for part in parts:
            ptype = str(_field(part, "type") or "")
            if ptype == "text":
                ptext = _field(part, "text")
                if isinstance(ptext, str):
                    text_chunks.append(ptext)
            elif ptype in {"image", "document", "file", "audio", "video"}:
                media_count += 1
    if isinstance(raw_content, str) and raw_content:
        text = raw_content
    else:
        text = "".join(text_chunks)
    return _UserSig(
        text=_norm_text(text),
        media_count=media_count,
    )


def _lm_message_role(message: Mapping[str, Any]) -> str:
    role = message.get("role")
    return role if isinstance(role, str) and role else ""


def _lm_user_sig(message: Mapping[str, Any]) -> _UserSig:
    """Extract ``(normalized_text, media_count)`` from an ``lm.call`` user message.

    Supports both CLIO typed ``parts`` records and provider wire ``content`` shapes.
    """
    text_chunks: list[str] = []
    media_count = 0
    parts = message.get("parts")
    if isinstance(parts, list):
        for part in parts:
            if not isinstance(part, Mapping):
                continue
            ptype = str(part.get("type") or "")
            if ptype == "text":
                ptext = part.get("text")
                if isinstance(ptext, str):
                    text_chunks.append(ptext)
            elif ptype in {"image", "document", "file", "audio", "video"}:
                media_count += 1
        return _UserSig(text=_norm_text("".join(text_chunks)), media_count=media_count)

    content = message.get("content")
    if isinstance(content, str):
        return _UserSig(text=_norm_text(content), media_count=0)
    if isinstance(content, list):
        for block in content:
            if not isinstance(block, Mapping):
                continue
            btype = str(block.get("type") or "")
            if btype in {"text", "input_text"}:
                btext = block.get("text")
                if isinstance(btext, str):
                    text_chunks.append(btext)
            elif btype in {"image", "image_url", "input_image", "document", "file"}:
                media_count += 1
    return _UserSig(text=_norm_text("".join(text_chunks)), media_count=media_count)


def _lm_message_call_ids(message: Mapping[str, Any]) -> set[str]:
    """Collect tool call / result IDs referenced inside one ``lm.call`` message."""
    found: set[str] = set()
    tcid = message.get("tool_call_id")
    if isinstance(tcid, str) and tcid:
        found.add(tcid)
    parts = message.get("parts")
    if isinstance(parts, list):
        for part in parts:
            if not isinstance(part, Mapping):
                continue
            if part.get("type") in {"tool_call", "tool_result"}:
                pid = part.get("id")
                if isinstance(pid, str) and pid:
                    found.add(pid)
    tool_calls = message.get("tool_calls")
    if isinstance(tool_calls, list):
        for tc in tool_calls:
            if isinstance(tc, Mapping):
                tid = tc.get("id")
                if isinstance(tid, str) and tid:
                    found.add(tid)
    content = message.get("content")
    if isinstance(content, list):
        for block in content:
            if not isinstance(block, Mapping):
                continue
            btype = str(block.get("type") or "")
            if btype == "tool_use":
                bid = block.get("id")
                if isinstance(bid, str) and bid:
                    found.add(bid)
            elif btype == "tool_result":
                bid = block.get("tool_use_id") or block.get("id")
                if isinstance(bid, str) and bid:
                    found.add(bid)
    return found


def _collect_active_user_turns(
    retained_messages: Sequence[Any],
) -> tuple[list[tuple[str, list[_UserSig]]], dict[str, int], list[_UserSig]]:
    """Index genuine active post-clear user messages grouped in chronological turn order."""
    turns: list[tuple[str, list[_UserSig]]] = []
    turn_index: dict[str, int] = {}
    all_sigs: list[_UserSig] = []
    for msg in retained_messages:
        if str(_field(msg, "role") or "") != "user":
            continue
        meta = _field(msg, "metadata")
        if isinstance(meta, Mapping) and (meta.get("synthetic") or meta.get("command")):
            continue
        tid = str(_field(msg, "turn_id") or _field(msg, "id") or "")
        sig = _ledger_user_sig(msg)
        all_sigs.append(sig)
        if tid and tid in turn_index:
            turns[turn_index[tid]][1].append(sig)
        else:
            if tid:
                turn_index[tid] = len(turns)
            turns.append((tid, [sig]))
    return turns, turn_index, all_sigs


def _expected_user_variants(
    ev_tid: str,
    *,
    is_delta_only: bool,
    active_turns: Sequence[tuple[str, list[_UserSig]]],
    turn_index: Mapping[str, int],
    all_active_sigs: Sequence[_UserSig],
) -> list[list[_UserSig]]:
    """Return valid chronological active-user signature sequences for ``ev_tid``."""
    if not active_turns:
        return []
    if ev_tid and ev_tid in turn_index:
        pos = turn_index[ev_tid]
        prior = [sig for _, sigs in active_turns[:pos] for sig in sigs]
        if is_delta_only and prior:
            return []
        curr = active_turns[pos][1]
        return [prior + curr[:count] for count in range(len(curr), 0, -1)]
    if is_delta_only:
        return []
    return [list(all_active_sigs)] if all_active_sigs else []


def _leading_system_digests(seq: Sequence[Any]) -> tuple[str, ...]:
    """Return digests of contiguous leading ``role == 'system'`` entries."""
    out: list[str] = []
    for item in seq:
        if isinstance(item, Mapping) and _lm_message_role(item) == "system":
            out.append(_msg_digest(item))
        else:
            break
    return tuple(out)


def _leading_system_texts(seq: Sequence[Any]) -> tuple[str, ...]:
    """Return normalized text of contiguous leading ``role == 'system'`` entries."""
    out: list[str] = []
    for item in seq:
        if not (isinstance(item, Mapping) and _lm_message_role(item) == "system"):
            break
        parts = item.get("parts")
        if isinstance(parts, list):
            chunks = [
                str(p.get("text"))
                for p in parts
                if isinstance(p, Mapping)
                and p.get("type") == "text"
                and isinstance(p.get("text"), str)
            ]
            out.append(_norm_text("".join(chunks)))
        elif isinstance(item.get("content"), str):
            out.append(_norm_text(item["content"]))
        else:
            out.append(_msg_digest(item))
    return tuple(out)


def _partition_message_sequence(
    seq: Sequence[Any],
    *,
    ev_tid: str,
    is_delta_only: bool,
    pre_clear_digests: Sequence[str] | None,
    trusted_system_digests: tuple[str, ...] | None,
    trusted_system_texts: tuple[str, ...] | None,
    has_any_compaction: bool,
    active_turns: Sequence[tuple[str, list[_UserSig]]],
    turn_index: Mapping[str, int],
    all_active_sigs: Sequence[_UserSig],
    discarded_call_ids: frozenset[str],
) -> _PartitionResult:
    """Partition one ``lm.call`` message list at the ``/clear`` boundary structurally."""
    if not seq:
        return _PartitionResult(clean=True, kept=[], omitted_before_clear=0, sys_end=0)
    if not all(isinstance(item, Mapping) and _lm_message_role(item) for item in seq):
        return _PartitionResult(clean=False, kept=[], omitted_before_clear=0, sys_end=0)

    sys_end = 0
    if not is_delta_only:
        while sys_end < len(seq) and _lm_message_role(seq[sys_end]) == "system":
            sys_end += 1
    leading_system = list(seq[:sys_end])

    # System-only inputs have no active post-clear user turn anchor; fail closed.
    if sys_end == len(seq):
        return _PartitionResult(clean=False, kept=[], omitted_before_clear=0, sys_end=sys_end)

    # Leading system entries are kept only when authoritatively identical to the
    # initial pre-clear system prompt (recorded before any pre-clear turn reply).
    if sys_end > 0:
        cur_sys_digests = tuple(_msg_digest(item) for item in leading_system)
        digest_ok = trusted_system_digests is not None and cur_sys_digests == trusted_system_digests
        text_ok = (
            not digest_ok
            and trusted_system_texts is not None
            and _leading_system_texts(leading_system) == trusted_system_texts
        )
        if not (digest_ok or text_ok):
            return _PartitionResult(clean=False, kept=[], omitted_before_clear=0, sys_end=sys_end)

    min_cut = sys_end
    if not is_delta_only and pre_clear_digests:
        seq_digests = [_msg_digest(item) for item in seq]
        lcp = 0
        limit = min(len(seq_digests), len(pre_clear_digests))
        while lcp < limit and seq_digests[lcp] == pre_clear_digests[lcp]:
            lcp += 1
        if lcp == len(pre_clear_digests):
            min_cut = max(min_cut, lcp)

    if discarded_call_ids:
        for idx, item in enumerate(seq):
            if _lm_message_call_ids(item) & discarded_call_ids:
                min_cut = max(min_cut, idx + 1)

    variants = _expected_user_variants(
        ev_tid,
        is_delta_only=is_delta_only,
        active_turns=active_turns,
        turn_index=turn_index,
        all_active_sigs=all_active_sigs,
    )
    if not variants:
        return _PartitionResult(clean=False, kept=[], omitted_before_clear=0, sys_end=sys_end)

    candidate_users = [
        (idx, _lm_user_sig(seq[idx]))
        for idx in range(min_cut, len(seq))
        if _lm_message_role(seq[idx]) == "user"
    ]
    cut: int | None = None
    for expected in variants:
        needed = len(expected)
        if needed == 0 or len(candidate_users) < needed:
            continue
        trailing = candidate_users[-needed:]
        if all(
            _sig_matches(lm_sig, exp_sig)
            for (_, lm_sig), exp_sig in zip(trailing, expected, strict=True)
        ):
            cut = trailing[0][0]
            break

    if cut is None:
        return _PartitionResult(clean=False, kept=[], omitted_before_clear=0, sys_end=sys_end)

    tail = list(seq[cut:])
    if any(_lm_message_role(item) == "system" for item in tail):
        return _PartitionResult(clean=False, kept=[], omitted_before_clear=0, sys_end=sys_end)
    if has_any_compaction and any(_lm_message_role(item) == "developer" for item in tail):
        return _PartitionResult(clean=False, kept=[], omitted_before_clear=0, sys_end=sys_end)
    if discarded_call_ids and any(_lm_message_call_ids(item) & discarded_call_ids for item in tail):
        return _PartitionResult(clean=False, kept=[], omitted_before_clear=0, sys_end=sys_end)

    return _PartitionResult(
        clean=True,
        kept=[*leading_system, *tail],
        omitted_before_clear=cut - sys_end,
        sys_end=sys_end,
    )


def _filter_attention_declaration(
    declaration: Any,
    *,
    sys_end: int,
    omitted_before_clear: int,
) -> Any:
    """Drop pre-clear ranges and rebase ``message_index`` on a copied attention declaration."""
    if omitted_before_clear <= 0 or not isinstance(declaration, Mapping):
        return declaration
    ranges = declaration.get("ranges")
    if not isinstance(ranges, list):
        return dict(declaration)
    omit_end = sys_end + omitted_before_clear
    kept_ranges: list[Any] = []
    for entry in ranges:
        if not isinstance(entry, Mapping):
            kept_ranges.append(entry)
            continue
        midx = entry.get("message_index")
        if isinstance(midx, int) and not isinstance(midx, bool):
            if sys_end <= midx < omit_end:
                continue
            if midx >= omit_end:
                kept_ranges.append({**entry, "message_index": midx - omitted_before_clear})
                continue
        kept_ranges.append(dict(entry))
    return {**declaration, "ranges": kept_ranges}


def _ambiguous_issue(event: Mapping[str, Any], *, field: str) -> dict[str, Any]:
    return {
        "reason": AMBIGUOUS_POST_CLEAR_REASON,
        "event_id": str(event.get("event_id") or ""),
        "event_type": "lm.call",
        "turn_id": str(event.get("turn_id") or ""),
        "field": field,
        "detail": (
            f"Omitted '{field}' from post-/clear lm.call in active export because "
            "pre-clear and post-clear request history could not be separated unambiguously."
        ),
    }


def project_post_clear_lm_events(
    *,
    raw_events: Sequence[Mapping[str, Any]],
    kept_events: Sequence[dict[str, Any]],
    cleared_indices: Collection[int],
    retained_messages: Sequence[Any],
    discarded_call_ids: Collection[str],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Project post-``/clear`` ``lm.call`` events so pre-clear messages never reappear.

    Never mutates ``raw_events``, ``kept_events``, or any nested payload/list.
    """
    if not any(ev.get("event_type") == "lm.call" for ev in kept_events):
        return list(kept_events), []

    cleared_set = set(cleared_indices)
    discarded_cids = frozenset(str(cid) for cid in discarded_call_ids if cid)
    active_turns, turn_index, all_active_sigs = _collect_active_user_turns(retained_messages)

    has_any_compaction = any(
        str(ev.get("event_type") or "").startswith("compaction.") for ev in raw_events
    )

    raw_lm_items: list[tuple[int, Mapping[str, Any]]] = [
        (idx, ev) for idx, ev in enumerate(raw_events) if ev.get("event_type") == "lm.call"
    ]
    rebuilt_list = rebuild_lm_messages(
        [
            dict(ev["payload"]) if isinstance(ev.get("payload"), Mapping) else {}
            for _, ev in raw_lm_items
        ]
    )
    rebuilt_by_obj_id: dict[int, list[Any] | None] = {}
    pre_clear_chain_digests: dict[str, list[str]] = {}
    # Earliest pre-clear leading system prompt (recorded before any pre-clear turn reply).
    trusted_system_digests: tuple[str, ...] | None = None
    trusted_system_texts: tuple[str, ...] | None = None
    trusted_attn_system_digests: tuple[str, ...] | None = None
    for (raw_idx, ev), full in zip(raw_lm_items, rebuilt_list, strict=True):
        rebuilt_by_obj_id[id(ev)] = full
        if raw_idx in cleared_set and isinstance(full, list) and full:
            if trusted_system_digests is None:
                trusted_system_digests = _leading_system_digests(full)
                trusted_system_texts = _leading_system_texts(full)
            digests = [_msg_digest(item) for item in full]
            chain = digests[0]
            prev = pre_clear_chain_digests.get(chain)
            if prev is None or len(digests) >= len(prev):
                pre_clear_chain_digests[chain] = digests
        if raw_idx in cleared_set and trusted_attn_system_digests is None:
            raw_pl = ev.get("payload")
            if isinstance(raw_pl, Mapping) and isinstance(raw_pl.get("attention_messages"), list):
                trusted_attn_system_digests = _leading_system_digests(raw_pl["attention_messages"])

    # Export-local delta chain state so multi-turn post-clear exports preserve
    # valid messages_prefix links without touching process-global _CHAINS.
    projected_chains: dict[str, list[str]] = {}
    # For missing-prefix chains recovered at the first post-clear turn:
    # raw_chain -> (projected_chain_id, verified_raw_end_count, omitted_before_clear).
    verified_raw_chains: dict[str, tuple[str, int, int]] = {}

    projected_events: list[dict[str, Any]] = []
    issues: list[dict[str, Any]] = []
    post_clear_compaction_open = False
    post_clear_compaction_completed = False

    for ev in kept_events:
        etype = str(ev.get("event_type") or "")
        if etype == "compaction.started":
            post_clear_compaction_open = True
            projected_events.append(ev)
            continue
        if etype == "compaction.completed":
            post_clear_compaction_open = False
            post_clear_compaction_completed = True
            projected_events.append(ev)
            continue
        if etype == "compaction.failed":
            post_clear_compaction_open = False
            projected_events.append(ev)
            continue
        if etype != "lm.call":
            projected_events.append(ev)
            continue
        raw_payload = ev.get("payload")
        if not isinstance(raw_payload, Mapping):
            projected_events.append(dict(ev))
            continue

        ev_tid = str(ev.get("turn_id") or "")
        new_payload: dict[str, Any] = dict(raw_payload)
        subj = ev.get("subject")
        is_compaction_call = post_clear_compaction_open or (
            isinstance(subj, Mapping) and bool(subj.get("compaction_id"))
        )

        # Post-/clear compaction summarizes live context (which still holds pre-clear
        # history). Omit ambiguous nested history explicitly rather than guessing.
        if is_compaction_call or post_clear_compaction_completed:
            if "messages" in new_payload and new_payload["messages"] is not None:
                new_payload.pop("messages", None)
                new_payload.pop("messages_prefix", None)
                new_payload["messages_omitted_reason"] = _OMITTED_FIELD_REASON
                issues.append(_ambiguous_issue(ev, field="messages"))
            if (
                "attention_messages" in new_payload
                and new_payload["attention_messages"] is not None
            ):
                new_payload.pop("attention_messages", None)
                new_payload.pop("attention", None)
                new_payload["attention_messages_omitted_reason"] = _OMITTED_FIELD_REASON
                issues.append(_ambiguous_issue(ev, field="attention_messages"))
            if is_compaction_call:
                for out_key in ("content", "text", "response", "thinking", "reasoning"):
                    if out_key in new_payload and new_payload[out_key] is not None:
                        new_payload.pop(out_key, None)
                new_payload["content_omitted_reason"] = _OMITTED_FIELD_REASON
                issues.append(_ambiguous_issue(ev, field="content"))
            projected_events.append({**ev, "payload": new_payload})
            continue

        # 1. Project payload["messages"] (+ messages_prefix).
        if "messages" in new_payload and new_payload["messages"] is not None:
            full_msgs = rebuilt_by_obj_id.get(id(ev))
            raw_messages = raw_payload.get("messages")
            raw_prefix = raw_payload.get("messages_prefix")
            if isinstance(full_msgs, list):
                chain_id = _msg_digest(full_msgs[0]) if full_msgs else ""
                result = _partition_message_sequence(
                    full_msgs,
                    ev_tid=ev_tid,
                    is_delta_only=False,
                    pre_clear_digests=pre_clear_chain_digests.get(chain_id),
                    trusted_system_digests=trusted_system_digests,
                    trusted_system_texts=None,
                    has_any_compaction=has_any_compaction,
                    active_turns=active_turns,
                    turn_index=turn_index,
                    all_active_sigs=all_active_sigs,
                    discarded_call_ids=discarded_cids,
                )
                if result.clean:
                    kept = result.kept
                    digests = [_msg_digest(item) for item in kept]
                    proj_chain = digests[0] if digests else ""
                    prev_digests = projected_chains.get(proj_chain) if proj_chain else None
                    if (
                        prev_digests
                        and len(prev_digests) <= len(digests)
                        and digests[: len(prev_digests)] == prev_digests
                    ):
                        new_payload["messages"] = kept[len(prev_digests) :]
                        new_payload["messages_prefix"] = {
                            "chain": proj_chain,
                            "count": len(prev_digests),
                            "digest": _prefix_digest(prev_digests),
                        }
                    else:
                        new_payload["messages"] = kept
                        new_payload.pop("messages_prefix", None)
                    if proj_chain:
                        projected_chains[proj_chain] = digests
                    if result.omitted_before_clear > 0:
                        new_payload["messages_omitted_before_clear"] = result.omitted_before_clear
                else:
                    new_payload.pop("messages", None)
                    new_payload.pop("messages_prefix", None)
                    new_payload["messages_omitted_reason"] = _OMITTED_FIELD_REASON
                    issues.append(_ambiguous_issue(ev, field="messages"))
            elif (
                isinstance(raw_messages, list)
                and isinstance(raw_prefix, Mapping)
                and raw_prefix
                and isinstance(raw_prefix.get("count"), int)
                and not isinstance(raw_prefix.get("count"), bool)
                and raw_prefix["count"] >= 0
            ):
                raw_chain = str(raw_prefix.get("chain") or "")
                raw_count = int(raw_prefix["count"])
                verified = verified_raw_chains.get(raw_chain) if raw_chain else None
                if (
                    verified is not None
                    and verified[1] == raw_count
                    and all(
                        isinstance(item, Mapping)
                        and _lm_message_role(item)
                        and _lm_message_role(item) != "system"
                        and not (has_any_compaction and _lm_message_role(item) == "developer")
                        and not (_lm_message_call_ids(item) & discarded_cids)
                        for item in raw_messages
                    )
                ):
                    proj_chain, _, prev_omitted = verified
                    prev_digests = projected_chains.get(proj_chain) or []
                    delta_copy = list(raw_messages)
                    new_payload["messages"] = delta_copy
                    if prev_digests:
                        new_payload["messages_prefix"] = {
                            "chain": proj_chain,
                            "count": len(prev_digests),
                            "digest": _prefix_digest(prev_digests),
                        }
                        projected_chains[proj_chain] = [
                            *prev_digests,
                            *(_msg_digest(item) for item in delta_copy),
                        ]
                    else:
                        new_payload.pop("messages_prefix", None)
                    verified_raw_chains[raw_chain] = (
                        proj_chain,
                        raw_count + len(delta_copy),
                        prev_omitted,
                    )
                    if prev_omitted > 0:
                        new_payload["messages_omitted_before_clear"] = prev_omitted
                else:
                    result = _partition_message_sequence(
                        raw_messages,
                        ev_tid=ev_tid,
                        is_delta_only=True,
                        pre_clear_digests=None,
                        trusted_system_digests=None,
                        trusted_system_texts=None,
                        has_any_compaction=has_any_compaction,
                        active_turns=active_turns,
                        turn_index=turn_index,
                        all_active_sigs=all_active_sigs,
                        discarded_call_ids=discarded_cids,
                    )
                    if result.clean:
                        kept = result.kept
                        total_omitted = raw_count + result.omitted_before_clear
                        digests = [_msg_digest(item) for item in kept]
                        proj_chain = digests[0] if digests else ""
                        new_payload["messages"] = kept
                        new_payload.pop("messages_prefix", None)
                        if total_omitted > 0:
                            new_payload["messages_omitted_before_clear"] = total_omitted
                        if proj_chain:
                            projected_chains[proj_chain] = digests
                            if raw_chain:
                                verified_raw_chains[raw_chain] = (
                                    proj_chain,
                                    raw_count + len(raw_messages),
                                    total_omitted,
                                )
                    else:
                        new_payload.pop("messages", None)
                        new_payload.pop("messages_prefix", None)
                        new_payload["messages_omitted_reason"] = _OMITTED_FIELD_REASON
                        issues.append(_ambiguous_issue(ev, field="messages"))
            else:
                new_payload.pop("messages", None)
                new_payload.pop("messages_prefix", None)
                new_payload["messages_omitted_reason"] = _OMITTED_FIELD_REASON
                issues.append(_ambiguous_issue(ev, field="messages"))

        # 2. Project payload["attention_messages"] (+ companion attention ranges).
        if "attention_messages" in new_payload and new_payload["attention_messages"] is not None:
            raw_attn = raw_payload.get("attention_messages")
            if isinstance(raw_attn, list):
                attn_result = _partition_message_sequence(
                    raw_attn,
                    ev_tid=ev_tid,
                    is_delta_only=False,
                    pre_clear_digests=None,
                    trusted_system_digests=trusted_attn_system_digests,
                    trusted_system_texts=trusted_system_texts,
                    has_any_compaction=has_any_compaction,
                    active_turns=active_turns,
                    turn_index=turn_index,
                    all_active_sigs=all_active_sigs,
                    discarded_call_ids=discarded_cids,
                )
                if attn_result.clean:
                    new_payload["attention_messages"] = attn_result.kept
                    if attn_result.omitted_before_clear > 0:
                        new_payload["attention_messages_omitted_before_clear"] = (
                            attn_result.omitted_before_clear
                        )
                        if "attention" in new_payload:
                            new_payload["attention"] = _filter_attention_declaration(
                                new_payload["attention"],
                                sys_end=attn_result.sys_end,
                                omitted_before_clear=attn_result.omitted_before_clear,
                            )
                else:
                    new_payload.pop("attention_messages", None)
                    new_payload.pop("attention", None)
                    new_payload["attention_messages_omitted_reason"] = _OMITTED_FIELD_REASON
                    issues.append(_ambiguous_issue(ev, field="attention_messages"))
            else:
                new_payload.pop("attention_messages", None)
                new_payload.pop("attention", None)
                new_payload["attention_messages_omitted_reason"] = _OMITTED_FIELD_REASON
                issues.append(_ambiguous_issue(ev, field="attention_messages"))

        projected_events.append({**ev, "payload": new_payload})

    return projected_events, issues
