"""TransformRecords — ``b = transform(a)`` made real (owner decision #966.6 / S5).

One coarse :class:`TransformRecord` per producing tool call, keyed by the tool
observer's ``call_id`` (NO second id namespace — the activity id IS the call id).
It carries: the session/turn/workspace, the time span, the status (``success``
AND ``failed`` — a failed run that wrote outputs is real provenance), the agent
(executing vs annotating), the instrument (tool + args, or ``{cmd, script_hash}``
— a generated script is itself a ``script``-kind artifact and its own hashed dep,
DVC's move), the tiered environment (:mod:`environment`), and the ``used[]`` /
``generated[]`` edges, each carrying its own evidence
(``schema-arg | hash-pair | lease-window | authority | assertion``).

Used-edge detection is **precision over recall** (owner decision #966.10): at
observer completion we walk the call args for strings that (1) resolve to an
existing file, (2) sit inside the workspace root, (3) match a registered artifact
by path — then re-hash under the threshold (hash equal → ``schema-arg`` +
``hash-pair``; hash differs → mint a GAP version FIRST and point the edge at the
gap, never silently pin stale; over threshold → ``stat-pinned`` labeled).
Existing-file args NOT in the registry become ``external:path`` objects; anything
else yields NO edge. NDP tool results carrying catalog resource urls/ids register
those inputs ``authority-asserted`` (item 4 — NDP results carry no checksum/ETag/
DOI, so the catalog URL/UUID IS the authority).

The record is emitted as ``artifact.transform.recorded`` — TRACE-ONLY (NOT on the
SSE UI wire, per the S2 split) — via ``_emit_semantic_event`` and folded into the
registry projection (idempotent by ``event_id`` + ``call_id``).
"""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional

from clio_schemas import TransformRecord

from clio_agent import conf
from clio_agent.gact.artifacts.declared_used_edges import (
    create_artifact_used_refs,
    detect_declared_used_edges,
)
from clio_agent.gact.artifacts.environment import (
    EnvironmentRecord,
    EnvironmentTier,
    environment_from_payload,
    tier_at_least,
)
from clio_agent.gact.artifacts.records import ArtifactVersion
from clio_agent.gact.artifacts.shell_command_paths import shell_scan_args
from clio_agent.gact.artifacts.transform_edges import (
    EdgeScan,
    contributing_workspace_ids,
    detect_authority_edges,
    detect_used_edges,
)
from clio_agent.gact.artifacts.transform_generated import generated_edges as _generated_edges
from clio_agent.gact.artifacts.transform_types import (
    AgentRole,
    EdgeEvidence,
    EdgeRole,
    Instrument,
    ProvEdge,
    ReplayContract,
    TransformKind,
    TransformStatus,
    bound_instrument_args,
)

if TYPE_CHECKING:
    from fastapi import FastAPI

logger = logging.getLogger(__name__)

ARTIFACT_TRANSFORM_RECORDED_EVENT = "artifact.transform.recorded"
#: Trace-only event a wiring failure emits so the swallow is DETECTABLE (finding [11]).
ARTIFACT_TRANSFORM_FAILED_EVENT = "artifact.transform.failed"
ARTIFACT_PROVENANCE_INCOMPLETE_EVENT = "artifact.provenance.incomplete"

#: Re-exported so ``tests`` + callers can reach the detector via ``transforms``.
_detect_used_edges = detect_used_edges

#: Per-arg bound on the instrument args stored in the process-lifetime registry +
#: the durable trace event (finding [7]). An arg over this is elided to its content
#: digest (identity kept, bytes dropped). Config-first (#985 conventions).
_DEFAULT_INSTRUMENT_ARG_MAX_BYTES = 2 * 1024
#: Whole-instrument ceiling: over this the args collapse to one digest (finding [7]).
_DEFAULT_INSTRUMENT_TOTAL_MAX_BYTES = 16 * 1024


def instrument_arg_max_bytes() -> int:
    """Resolve the per-arg instrument bound (bytes) from config (finding [7])."""
    return conf.resolve(
        "artifacts.instrument_arg_max_bytes",
        env="CLIO_ARTIFACTS_INSTRUMENT_ARG_MAX_BYTES",
        default=_DEFAULT_INSTRUMENT_ARG_MAX_BYTES,
        cast=conf.as_int,
    )


def instrument_total_max_bytes() -> int:
    """Resolve the whole-instrument args bound (bytes) from config (finding [7])."""
    return conf.resolve(
        "artifacts.instrument_total_max_bytes",
        env="CLIO_ARTIFACTS_INSTRUMENT_TOTAL_MAX_BYTES",
        default=_DEFAULT_INSTRUMENT_TOTAL_MAX_BYTES,
        cast=conf.as_int,
    )


def transform_from_payload(payload: dict[str, Any]) -> Optional[TransformRecord]:
    """Rebuild a :class:`TransformRecord` from a folded payload, or ``None`` if malformed.

    A payload with no ``call_id`` cannot be keyed — dropped from the fold with a
    typed reason by the caller, never a crash.
    """
    call_id = str(payload.get("call_id") or "")
    if not call_id:
        return None

    def _edges(raw: Any) -> list[ProvEdge]:
        out: list[ProvEdge] = []
        for item in raw if isinstance(raw, list) else ():
            if not isinstance(item, dict):
                continue
            try:
                out.append(ProvEdge.model_validate(item))
            except Exception:  # noqa: BLE001 — a malformed edge is dropped, never a crash
                continue
        return out

    try:
        status = TransformStatus(str(payload.get("status") or TransformStatus.SUCCESS.value))
    except ValueError:
        status = TransformStatus.SUCCESS
    try:
        kind = TransformKind(str(payload.get("kind") or TransformKind.ORDINARY.value))
    except ValueError:
        kind = TransformKind.ORDINARY
    try:
        agent_role = AgentRole(str(payload.get("agent_role") or AgentRole.EXECUTING.value))
    except ValueError:
        agent_role = AgentRole.EXECUTING
    try:
        replay = ReplayContract(str(payload.get("replay") or ReplayContract.RE_RUNNABLE.value))
    except ValueError:
        replay = ReplayContract.RE_RUNNABLE
    raw_instrument = payload.get("instrument")
    instrument = (
        Instrument.model_validate(raw_instrument)
        if isinstance(raw_instrument, dict)
        else Instrument()
    )
    used = _edges(payload.get("used"))
    notes = [dict(n) for n in (payload.get("notes") or []) if isinstance(n, dict)]
    if instrument.tool.rsplit(".", 1)[-1] == "create_artifact":
        # Older scanners mistook registration's output paths for consumed inputs.
        # Explicit used refs and authority/egress edges retain their own channels.
        output_refs = [edge for edge in used if edge.path and edge.arg and edge.arg != "used"]
        if output_refs:
            used = [edge for edge in used if edge not in output_refs]
            notes.append(
                {
                    "reason": "registration_output_refs_not_inputs",
                    "artifact_ids": [edge.artifact_id for edge in output_refs],
                }
            )
    return TransformRecord(
        call_id=call_id,
        event_id=str(payload.get("event_id") or ""),
        session_id=str(payload.get("session_id") or ""),
        turn_id=str(payload.get("turn_id") or ""),
        workspace_id=str(payload.get("workspace_id") or ""),
        status=status,
        kind=kind,
        agent_role=agent_role,
        agent_id=str(payload.get("agent_id") or ""),
        instrument=instrument,
        environment=environment_from_payload(payload.get("environment")),
        replay=replay,
        replay_reason=str(payload.get("replay_reason") or ""),
        used=used,
        generated=_edges(payload.get("generated")),
        started_at=str(payload.get("started_at") or ""),
        ended_at=str(payload.get("ended_at") or ""),
        annotation=str(payload.get("annotation") or ""),
        candidates=[str(c) for c in (payload.get("candidates") or []) if c],
        notes=notes,
    )


# --------------------------------------------------------------------------- #
# Replay contract (owner decision #966.6) — permanent, honest, never upgraded.
# --------------------------------------------------------------------------- #


def _edge_pin_class(edge: ProvEdge) -> str:
    """Classify a used edge for the replay contract (finding [5] — honest, never false).

    * ``pinned`` — a content sha proves the exact BITS: a ``hash-pair`` edge, OR an
      ``authority`` edge that ALSO carries a real sha (a staged download hashed
      in-workspace). A bit-identical replay is guaranteed for this input.
    * ``authority`` — an ``authority`` edge WITHOUT a sha: a mutable catalog URL /
      registry id / DOI pins the input's IDENTITY but not its bytes (NDP carries no
      checksum/ETag/DOI). Re-runnable, never reproducible — the remote resource can
      be re-published at the same locator.
    * ``unpinned`` — a ``stat-pinned`` / bare ``schema-arg`` / external edge with no
      sha and no authority. Neither bits nor identity are pinned.
    """
    if edge.evidence is EdgeEvidence.HASH_PAIR and edge.sha256:
        return "pinned"
    if edge.evidence is EdgeEvidence.AUTHORITY and edge.authority:
        return "pinned" if edge.sha256 else "authority"
    return "unpinned"


def compute_replay_contract(
    environment: EnvironmentRecord, used: list[ProvEdge]
) -> tuple[ReplayContract, str]:
    """Derive the permanent replay contract (owner decision #966.6, finding [5]).

    ``reproducible`` iff the environment tier is at least ``lockfile-hash`` AND
    every used input carries hash-pair (or authority-with-hash) evidence — i.e. the
    exact bits are pinned. Otherwise ``re-runnable`` with a typed reason, never a
    false bit-identical guarantee:

    * ``env_below_lockfile_hash`` — the environment tier is too weak;
    * ``inputs_unpinned:<n>`` — ``n`` inputs pin neither bits nor identity;
    * ``inputs_authority_asserted:<n>`` — ``n`` inputs are authority-asserted
      (identity pinned by a mutable catalog locator, NOT the bytes).

    No silent upgrade — an empty used set with a pinned environment IS reproducible.
    Unpinned dominates authority-asserted in the reason (the weaker basis wins).
    """
    if not tier_at_least(environment.tier, EnvironmentTier.LOCKFILE_HASH):
        return ReplayContract.RE_RUNNABLE, "env_below_lockfile_hash"
    classes = [_edge_pin_class(e) for e in used]
    unpinned = sum(1 for c in classes if c == "unpinned")
    if unpinned:
        return ReplayContract.RE_RUNNABLE, f"inputs_unpinned:{unpinned}"
    authority = sum(1 for c in classes if c == "authority")
    if authority:
        return ReplayContract.RE_RUNNABLE, f"inputs_authority_asserted:{authority}"
    return ReplayContract.REPRODUCIBLE, ""


# --------------------------------------------------------------------------- #
# Contended candidate set (owner decision #966.10).
# --------------------------------------------------------------------------- #


def _contended_candidates(app: "FastAPI", workspace_id: str, session_id: str) -> list[str]:
    """Return other active session ids that could be writing the same workspace.

    Reuses the honest single-writer proof (:func:`workspace_lease_clean`'s peer
    scan): when the lease is clean the set is empty (``ordinary`` record); when it
    is dirty the candidate sessions are surfaced (``contended`` record) rather than
    a false single-writer certainty. Best-effort; an unreadable registry yields no
    candidates (the lease already went dirty separately).
    """
    from clio_agent.gact.artifacts.versions import _session_workspace  # noqa: PLC0415

    out: list[str] = []
    in_flight = getattr(app.state, "in_flight_turns", None)
    if in_flight:
        # A ``RuntimeError`` means the in-flight map mutated mid-enumeration — a transient race,
        # NOT "no peers". Swallowing it into an empty result would mis-classify a possibly-
        # contended record as clean/``ordinary``. Retry the snapshot (races settle in a tick);
        # a persistent race is backstopped by the separate lease-dirty guard (docstring).
        others: list[str] = []
        for _attempt in range(3):
            try:
                others = [s for s in list(in_flight.keys()) if s and s != session_id]
                break
            except RuntimeError:
                continue
        for other in others:
            if _session_workspace(app, other) == workspace_id:
                out.append(other)
    return out


# --------------------------------------------------------------------------- #
# Recording orchestration (the observer seam).
# --------------------------------------------------------------------------- #


def _now_iso() -> str:
    from clio_agent.gact.runtime.globals import _iso_from_epoch  # noqa: PLC0415

    return _iso_from_epoch(time.time())


def _declared_generated_versions(
    app: "FastAPI", *, tool_name: str, args: dict[str, Any], result: Any
) -> list[ArtifactVersion]:
    """The version(s) a ``create_artifact`` call minted THIS call, for #1191.

    Resolved from the tool's OWN result wire (``result["artifacts"][*].artifact_id``)
    via a registry lookup — never a re-mint. Gated on the SAME non-blank ``used``
    check :mod:`declared_used_edges` uses (never on the tool name alone): a call
    without declared inputs mints nothing here either, so its lineage graph stays
    a single node exactly as before (#1191's regression pin — declaring inputs is
    what earns the mint a producing-activity node; the two sides land together,
    or neither does).
    """
    short = tool_name.rsplit(".", 1)[-1] if "." in tool_name else tool_name
    if short != "create_artifact":
        return []
    if not create_artifact_used_refs(args):
        return []
    items = result.get("artifacts") if isinstance(result, dict) else None
    if not isinstance(items, list):
        return []
    from clio_agent.gact.artifacts.registry import get_registry  # noqa: PLC0415

    registry = get_registry(app)
    out: list[ArtifactVersion] = []
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, dict) or not item.get("accepted"):
            continue
        artifact_id = str(item.get("artifact_id") or "")
        if not artifact_id or artifact_id in seen:
            continue
        seen.add(artifact_id)
        found = registry.get_by_artifact_id(artifact_id)
        if found is not None:
            out.append(found[1])
    return out


def _script_instrument(tool_name: str, args: dict[str, Any], used: list[ProvEdge]) -> Instrument:
    """Build the instrument, promoting a used script to ``{cmd, script_hash}`` (DVC).

    When a used edge is a ``script`` artifact (a generated ``.py``/``.sh`` the tool
    executed), its hash becomes the instrument's own ``script_hash`` +
    ``script_artifact_id`` so the script is pinned as its own dependency.
    """
    script_hash = ""
    script_artifact_id = ""
    cmd = ""
    for edge in used:
        suffix = Path(edge.path or edge.name or "").suffix.lower()
        if suffix in {".py", ".sh"} and edge.sha256:
            script_hash = edge.sha256
            script_artifact_id = edge.artifact_id
            cmd = f"{tool_name} {edge.path or edge.name}".strip()
            break
    return Instrument(
        tool=tool_name,
        args=bound_instrument_args(
            dict(args),
            arg_max_bytes=instrument_arg_max_bytes(),
            total_max_bytes=instrument_total_max_bytes(),
        ),
        cmd=cmd,
        script_hash=script_hash,
        script_artifact_id=script_artifact_id,
    )


def record_transform(
    app: "FastAPI",
    sid: str,
    *,
    tool_name: str,
    args: dict[str, Any],
    call_id: str,
    ok: bool,
    result: Any,
    minted: list[ArtifactVersion],
    workspace_id: str,
    turn_id: str = "",
    trace_id: str = "",
    started_at: Optional[float] = None,
    agent_id: str = "",
    serving_child_id: str = "",
    used_edges: list[ProvEdge] | None = None,
    change_notes: list[dict[str, Any]] | None = None,
) -> Optional[TransformRecord]:
    """Build, emit (trace-only), and fold one :class:`TransformRecord` (owner #966.6).

    ``minted`` are the generated versions the mint seam produced this call (for
    ``generated`` edges). Used edges are detected from ``args`` unless the caller
    supplies authoritative ``used_edges``; ``change_notes`` are the file changes the
    call showed (:mod:`~clio_agent.gact.artifacts.change_tracking`); authority edges
    from ``result``. The record is emitted as ``artifact.transform.recorded``
    (TRACE-ONLY — NOT on the SSE wire, per the S2 split) and folded into the
    registry projection. Returns the record, or ``None`` when it cannot be keyed.
    """
    if not call_id:
        logger.info(
            "transform record skipped reason=missing_call_id session=%s tool=%s", sid, tool_name
        )
        return None
    from clio_agent.gact.artifacts.environment import capture_environment  # noqa: PLC0415
    from clio_agent.gact.artifacts.registry import get_registry  # noqa: PLC0415
    from clio_agent.gact.semantic_events import _event_id  # noqa: PLC0415

    # P3.1 (#1038): the CROSS-JOB contributing set — every workspace sharing this
    # job's root_path — built here (the caller HAS ``app``) and threaded into the
    # detector so it keeps its acyclic position. ``None`` → same-workspace-only. It
    # resolves every workspace root, so the detector builds it only once a file is
    # used (P7, 2026-11-02: on every call it was a third of transform recording).
    def allowed_workspace_ids() -> set[str] | None:
        return contributing_workspace_ids(app, workspace_id)

    used_scan = (
        EdgeScan(used_edges, [])
        if used_edges is not None
        else _detect_used_edges(
            app,
            sid,
            args=shell_scan_args(app, sid, tool_name, args, workspace_id),
            workspace_id=workspace_id,
            turn_id=turn_id,
            trace_id=trace_id,
            call_started_at=started_at,
            allowed_workspace_ids=allowed_workspace_ids,
            call_id=call_id,
            tool_name=tool_name,
            allow_external_inputs=ok,
        )
    )
    authority_scan = detect_authority_edges(
        app, tool_name=tool_name, result=result, workspace_id=workspace_id
    )
    # #1191: create_artifact's own used=[...] refs (a no-op for every other tool).
    declared_scan = detect_declared_used_edges(
        app, tool_name=tool_name, args=args, workspace_id=workspace_id
    )
    used = [*used_scan.edges, *authority_scan.edges, *declared_scan.edges]
    changed_paths = {note.get("path") for note in change_notes or ()}
    # A written file the scan met is no longer an unexplained one once its change is known.
    scanned = [
        note
        for note in used_scan.notes
        if note.get("reason") != "unminted_output_candidate"
        or note.get("path") not in changed_paths
    ]
    notes = [*scanned, *authority_scan.notes, *declared_scan.notes, *(change_notes or ())]
    # B4 (#978): join in-window ``net.egress`` records onto the used edges as
    # ``used web:<domain>@<time>`` — enriching a staged-download/catalog URL edge whose host
    # the chokepoint observed (step 1, one edge two evidence bases), or minting one fresh web
    # edge ONLY when the producing call's SERVING confined child is known and its egress is a
    # single unambiguous domain (step 2, child-keyed). Precision over recall (#966.10): an
    # unattributable egress (unknown serving child / multi-domain / unbounded window) stays a
    # bare ``net.egress`` record — a sibling child's egress is never minted onto this
    # transform. Guarded — a provenance join must never break a turn.
    try:
        from clio_agent.gact.artifacts.ingest_edges import attach_ingest_edges  # noqa: PLC0415

        used = attach_ingest_edges(
            app,
            used,
            workspace_id=workspace_id,
            tool_name=tool_name,
            started_at=started_at,
            serving_child_id=serving_child_id,
        )
    except Exception:  # noqa: BLE001 — the ingest join is best-effort, never fatal
        logger.debug("ingest edge join skipped reason=ingest_join_failed", exc_info=True)
    environment = capture_environment(app)
    replay, replay_reason = compute_replay_contract(environment, used)
    candidates = _contended_candidates(app, workspace_id, sid)
    kind = TransformKind.CONTENDED if candidates else TransformKind.ORDINARY
    # B6 (#980): the per-edge lease-window → fence_proven upgrade on the generated (written)
    # side — proven only when an active fence made this call's output territory exclusive by
    # construction (ordinary record + set-math). Never on the floor, never when contended.
    from clio_agent.gact.artifacts.transform_exclusivity import (  # noqa: PLC0415
        generated_fence_proven,
    )

    # #1191: fold a used=[...]-declaring create_artifact call's OWN mint into
    # `generated` too (see _declared_generated_versions).
    generated = _generated_edges(
        [
            *minted,
            *_declared_generated_versions(app, tool_name=tool_name, args=args, result=result),
        ],
        call_id=call_id,
        fence_proven=generated_fence_proven(app, workspace_id, sid, kind=kind),
    )
    started_iso = _iso_from_epoch_opt(started_at)
    record = TransformRecord(
        call_id=call_id,
        event_id=_event_id(),
        session_id=sid,
        turn_id=turn_id,
        workspace_id=workspace_id,
        status=TransformStatus.SUCCESS if ok else TransformStatus.FAILED,
        kind=kind,
        agent_role=AgentRole.EXECUTING,
        agent_id=agent_id,
        instrument=_script_instrument(tool_name, args, used),
        environment=environment,
        replay=replay,
        replay_reason=replay_reason,
        used=used,
        generated=generated,
        started_at=started_iso,
        ended_at=_now_iso(),
        candidates=candidates,
        notes=notes,
    )
    # Index record first (pending), then the event that confirms it (crash-safe order):
    # both on the session's ordered highway writer when it is on.
    from clio_agent.gact.highway_writer import operation_queue  # noqa: PLC0415

    get_registry(app).record_transform(record, fresh=True, write_behind=operation_queue(app, sid))
    _emit_transform_recorded(app, sid, record, turn_id=turn_id, trace_id=trace_id)
    return record


def _iso_from_epoch_opt(started_at: Optional[float]) -> str:
    if started_at is None:
        return ""
    from clio_agent.gact.runtime.globals import _iso_from_epoch  # noqa: PLC0415

    return _iso_from_epoch(started_at)


def _emit_transform_recorded(
    app: "FastAPI",
    sid: str,
    record: TransformRecord,
    *,
    turn_id: str = "",
    trace_id: str = "",
) -> None:
    """Emit ``artifact.transform.recorded`` — TRACE-ONLY (never on the SSE wire).

    Guarded — a provenance emit must never break a turn. The event type is
    deliberately absent from ``SSE_UI_EVENT_TYPES`` (the S2 split): it is captured
    FULL on the durable trace + ARC and folded at boot, but never served to the UI.
    """
    try:
        from clio_agent.gact.runtime.globals import _emit_semantic_event  # noqa: PLC0415

        _emit_semantic_event(
            app,
            sid,
            ARTIFACT_TRANSFORM_RECORDED_EVENT,
            turn_id=turn_id,
            trace_id=trace_id,
            status="completed" if record.status is TransformStatus.SUCCESS else "failed",
            summary=(
                f"Transform {record.instrument.tool} recorded "
                f"({len(record.used)} used, {len(record.generated)} generated)."
            ),
            actor={"tool": record.instrument.tool, "mechanism": "harness"},
            subject={"call_id": record.call_id, "workspace_id": record.workspace_id},
            payload=record.to_payload(),
        )
    except Exception:  # noqa: BLE001 — a provenance emit must never break a turn
        logger.warning(
            "transform record emit skipped reason=transform_emit_failed session=%s call_id=%s",
            sid,
            record.call_id,
        )


def observe_tool_transform(
    app: "FastAPI",
    sid: str,
    tool_name: str,
    effective_args: dict[str, Any],
    call_id: str,
    ok: bool,
    result: Any = None,
    call_started_at: Optional[float] = None,
) -> Optional[TransformRecord]:
    """Observer seam entry: mint generated outputs + record the transform (S5).

    Fully self-contained + guarded so the gact tool observer calls it in one line.
    Mints tool-declared generated outputs (for BOTH success and failure — a failed
    run that wrote outputs is real provenance), then records one TransformRecord
    keyed by ``call_id`` carrying the used/generated edges, environment tier, and
    replay contract. A live provenance record must never break a turn.
    """
    try:
        from clio_agent.gact import context as _ctx  # noqa: PLC0415
        from clio_agent.gact.artifacts.call_changes import observe_changes  # noqa: PLC0415
        from clio_agent.gact.artifacts.minting import (  # noqa: PLC0415
            _observer_call_started_at,
            _session_workspace_id,
            mint_tool_declared_outputs,
        )

        workspace_id = _session_workspace_id(app, sid)
        turn_id = _ctx.active_turn_id()
        trace_id = _ctx.active_trace_id()
        # Before the declared outputs are registered: a file's earlier version comes first.
        changed = observe_changes(
            app,
            sid,
            tool_name,
            effective_args,
            call_id,
            result,
            contended=bool(_contended_candidates(app, workspace_id, sid)),
            turn_id=turn_id,
            trace_id=trace_id,
        )
        started = call_started_at if call_started_at is not None else _observer_call_started_at()
        minted = mint_tool_declared_outputs(
            app,
            sid,
            tool_name=tool_name,
            effective_args=effective_args,
            call_id=call_id,
            workspace_id=workspace_id,
            turn_id=turn_id,
            trace_id=trace_id,
            call_started_at=started,
            result=result,
        )
        from clio_agent.gact.artifacts.observer_bridge import take_call_outputs  # noqa: PLC0415

        minted = [*minted, *take_call_outputs(call_id)]  # minted by the tool itself
        # The MODEL lane's half of designation: publish this call's registry-resolved
        # artifact ids so the execution boundary can merge them into the result the
        # model reads back (the wire lane already carries them as artifact.created +
        # a resource_link part). Guarded internally — never raises into the record.
        from clio_agent.gact.artifacts.model_identity import (  # noqa: PLC0415
            record_call_artifacts,
        )

        record_call_artifacts(
            app,
            call_id=call_id,
            workspace_id=workspace_id,
            effective_args=effective_args,
            result=result,
            minted=minted,
        )
        # B4 (#978): resolve the confined child that SERVED this call so the ingest join can
        # attribute egress deterministically (``egress → child → call-window → transform``).
        # ``""`` when no child link is recorded (the floor / unattributed) — the step-2 mint
        # then abstains rather than guess.
        from clio_agent.gact.artifacts.ingest_edges import (  # noqa: PLC0415
            resolve_serving_child_id,
        )

        record = record_transform(
            app,
            sid,
            tool_name=tool_name,
            args=effective_args,
            call_id=call_id,
            ok=ok,
            result=result,
            minted=[*minted, *changed.minted],
            change_notes=changed.notes(app, sid, minted),
            workspace_id=workspace_id,
            turn_id=turn_id,
            trace_id=trace_id,
            started_at=started,
            agent_id=_ctx.active_react_scope() or "",
            serving_child_id=resolve_serving_child_id(app, call_id),
        )
        changed.follow(app, sid, record)
        # B2 (#976): on a FENCED platform, a denied (or fence-escaping) out-of-root write is a
        # typed ``policy_violation`` — the enforced-tier variant of #966's ``gap`` node. No-op
        # on the floor (the write succeeds → honest gap). Guarded above with the record.
        from clio_agent.gact.artifacts.violations import (  # noqa: PLC0415
            observe_policy_violations,
        )

        observe_policy_violations(
            app,
            sid,
            tool_name=tool_name,
            args=effective_args,
            call_id=call_id,
            result=result,
            workspace_id=workspace_id,
            turn_id=turn_id,
            trace_id=trace_id,
            started_at=started,
        )
        # A confirmed sandbox block asks the person with the folder-access card (#1905).
        from clio_agent.gact.sandbox_folder_offer import offer_blocked_folders  # noqa: PLC0415

        offer_blocked_folders(
            app,
            sid,
            tool_name=tool_name,
            args=effective_args,
            call_id=call_id,
            result=result,
            workspace_id=workspace_id,
        )
        return record
    except Exception as exc:  # noqa: BLE001 — a live provenance record must never break a turn
        # Finding [11]: the wiring's ONLY production path must not SWALLOW its own
        # failure silently — record a TYPED failure (queryable ledger + trace event)
        # so "all provenance silently empty" is detectable, the turn unharmed.
        _record_transform_failure(
            app,
            sid,
            tool_name=tool_name,
            call_id=call_id,
            reason=type(exc).__name__,
            detail=str(exc),
            tool_ok=ok,
        )
        return None


def _record_transform_failure(
    app: "FastAPI",
    sid: str,
    *,
    tool_name: str,
    call_id: str,
    reason: str,
    detail: str,
    tool_ok: bool = False,
) -> None:
    """Record a TYPED ``transform_record_failed`` (finding [11]) — never a bare swallow.

    Appends to a bounded per-app ledger (``app.state.artifact_transform_failures``)
    so a regression that empties all provenance is DETECTABLE after the fact, emits
    a trace-only ``artifact.transform.failed`` event, and logs. Every step is itself
    guarded so the failure recorder can never re-raise into the turn.
    """
    logger.warning(
        "transform record failed reason=transform_record_failed session=%s tool=%s "
        "call_id=%s cause=%s detail=%s",
        sid,
        tool_name,
        call_id,
        reason,
        detail,
    )
    entry = {
        "reason": "transform_record_failed",
        "session_id": sid,
        "tool": tool_name,
        "call_id": call_id,
        "cause": reason,
        "detail": detail[:512],
    }
    try:
        ledger = getattr(app.state, "artifact_transform_failures", None)
        if not isinstance(ledger, list):
            ledger = []
            app.state.artifact_transform_failures = ledger
        ledger.append(entry)
        del ledger[:-256]  # bounded — a pathological session cannot grow it unboundedly
    except Exception:  # noqa: BLE001 — the failure recorder must never re-raise
        logger.debug(
            "transform failure ledger append skipped reason=ledger_unwritable", exc_info=True
        )
    try:
        from clio_agent.gact import context as _ctx  # noqa: PLC0415
        from clio_agent.gact.runtime.globals import _emit_semantic_event  # noqa: PLC0415

        _emit_semantic_event(
            app,
            sid,
            ARTIFACT_TRANSFORM_FAILED_EVENT,
            turn_id=_ctx.active_turn_id(),
            trace_id=_ctx.active_trace_id(),
            status="failed",
            summary=f"Transform record for {tool_name} failed ({reason}).",
            actor={"tool": tool_name, "mechanism": "harness"},
            subject={"call_id": call_id},
            payload=entry,
        )
        if tool_ok:
            _emit_semantic_event(
                app,
                sid,
                ARTIFACT_PROVENANCE_INCOMPLETE_EVENT,
                turn_id=_ctx.active_turn_id(),
                trace_id=_ctx.active_trace_id(),
                status="completed",
                summary=f"Provenance for successful tool call {tool_name} is incomplete.",
                actor={"tool": tool_name, "mechanism": "harness"},
                subject={"call_id": call_id},
                payload={**entry, "tool_success_retained": True, "provenance_complete": False},
            )
    except Exception:  # noqa: BLE001 — a failure emit must never break the turn either
        logger.debug("transform failure event emit skipped reason=emit_unavailable", exc_info=True)


def transform_record_failures(app: "FastAPI") -> list[dict[str, Any]]:
    """Return the bounded typed-failure ledger (finding [11]), empty when unset."""
    ledger = getattr(app.state, "artifact_transform_failures", None)
    return list(ledger) if isinstance(ledger, list) else []


__all__ = [
    "ARTIFACT_PROVENANCE_INCOMPLETE_EVENT",
    "ARTIFACT_TRANSFORM_FAILED_EVENT",
    "ARTIFACT_TRANSFORM_RECORDED_EVENT",
    "AgentRole",
    "EdgeEvidence",
    "EdgeRole",
    "Instrument",
    "ProvEdge",
    "ReplayContract",
    "TransformKind",
    "TransformRecord",
    "TransformStatus",
    "compute_replay_contract",
    "observe_tool_transform",
    "record_transform",
    "transform_from_payload",
    "transform_record_failures",
]
