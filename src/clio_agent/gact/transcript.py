"""TurnTranscript — the single-writer part ledger for one assistant turn (#767, PR1+PR2).

Implements ``docs/design/turn-transcript.md``: the live SSE stream and the
persisted assistant message become two projections of ONE append-only ledger.
Every part is appended exactly once, by its producer, at the moment it
happens; the append itself publishes the wire event; ``finalize()`` closes
open parts, stamps sequence, and returns the ledger verbatim — no rewriting,
no dedup, no re-publish.

PR1 scope (design §6): this module + the tool-observer/delegation shims in
:mod:`clio_agent.gact.tool_observer`.

PR2 scope (design §6): the turn loop owns the registry lifecycle — it opens
the ledger at turn start, the stream tap (``turn.py``'s ``_emit_chunk``, now a
thin adapter) appends through :meth:`TurnTranscript.append_text_delta`, and
the loop settles the ledger on EVERY exit path (success, the #756 finalize
error envelope, and the ask_user early return).

PR3 scope (design §6): finalize is a pure READER. The turn loop appends its
finalize-time parts (routing banner, wrap-up thinking, the canonical answer
via :meth:`turn_answer_stream` + :meth:`FieldStream.finish`, file diffs)
through the same producer API and persists :meth:`finalize` VERBATIM — no
rewriting, no dedup, no re-publish loop. :class:`FieldStream` handles seed
their exactly-once identity from the turn's ledger state, so "did this
channel already produce the text?" is an op-identity check, never a string
comparison (replaces ``answer_already_present`` / ``answered_agents`` /
``expert_terminal_answers`` / the ``reuse_streamed_part_id`` text swap).

THREADING CONTRACT (PR2)
- The stream tap always enters the ledger ON THE TURN'S EVENT LOOP THREAD:
  LM taps running in executor threads bridge through
  ``clio_agent.runtime.lm_activity``'s ``asyncio.run_coroutine_threadsafe``
  into the turn's async ``_emit_chunk`` adapter — the bridge is explicit,
  never a direct cross-thread ledger call.
- The tool observer and the delegation settle paths append from EXECUTOR
  THREADS (MCPToolBridge worker threads / ``run_in_executor``).
- One re-entrant lock serializes all of it; events publish while the lock is
  held, so ledger order == bus order. This requires ``bus.publish`` to be
  non-blocking (it is: ``queue.put_nowait`` behind ``call_soon_threadsafe``;
  asserted by test). Lock ordering: transcript -> bus, never the reverse.

Accretion rule: all new transcript logic lives HERE; ``turn.py`` only shrinks.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Mapping
from typing import Any, Callable, Optional, Protocol

from clio_agent.gact.events import Event, EventBus
from clio_agent.gact.field_stream import FieldStream  # noqa: F401 - re-export
from clio_agent.gact.reasoning_extract import thinking_part_metadata
from clio_agent.gact.reasoning_timing import ReasoningClock
from clio_agent.gact.restated_answer import (
    normalized,
    report_restated_answer_dropped,
    still_restating,
)
from clio_agent.gact.runtime.globals import (
    _iso_from_epoch,
    _new_message_id,
    _new_part_id,
)
from clio_agent.gact.tap_step_verdicts import resolve_tap_step_verdict
from clio_agent.gact.transcript_call_index import ToolCallIndex
from clio_agent.gact.transcript_drops import report_dropped_empty_part
from clio_agent.gact.types import Message, Part
from clio_agent.lm import call_timing
from clio_agent.runtime.stream_audit import stream_audit

#: The seal sink (#1337): ``(message_id, part_dump, part_index, source)`` for a part that
#: just became final. Called under the transcript lock; MUST NOT block (it queues).
PartSink = Callable[[str, dict[str, Any], int, str], None]

logger = logging.getLogger(__name__)

_PROVIDER_THINKING_PREFIX = "provider_thinking:"

# Part types whose open->delta->close lifecycle the transcript owns. Everything
# else (tool_call/tool_result/expert_handoff/routing_decision/file_diff) is an
# atomic append.
_STREAMED_TEXT_TYPES = {"text", "thinking"}


def _transcript_text_field(field_name: str) -> str:
    """Map DSPy contract fields to public transcript text fields."""

    return "answer" if field_name == "answer" else "thought"


class TranscriptFrozenError(RuntimeError):
    """A producer asked a FROZEN, never-minted ledger to mint the message id.

    Minting after :meth:`TurnTranscript.finalize` / :meth:`TurnTranscript.abandon`
    would attach a fresh assistant identity to a settled turn; returning an
    empty-string id instead would be a silent fallback. The caller gets a
    structured error and the op is audited (``transcript.late_op``).
    """


class TranscriptPublisher(Protocol):
    """Injected event sink for ledger transitions.

    The default implementation wraps the app :class:`EventBus` and emits the
    ``message.part.*`` transcript vocabulary from each ledger transition. The
    normalized ``turn.text.delta`` / ``turn.trace.delta`` twins this sink used
    to mirror were retired in #767 PR5 (they had zero consumers); ``message.part.*``
    (plus ``message.created`` / ``message.completed``) is now the sole transcript
    wire vocabulary.
    """

    def publish(self, event_type: str, payload: Mapping[str, Any]) -> None:
        """Publish one wire event."""
        ...


class EventBusTranscriptPublisher:
    """Default :class:`TranscriptPublisher`: one ledger transition -> EventBus.

    Requires ``bus.publish`` to be non-blocking (it is: ``queue.put_nowait``
    behind ``call_soon_threadsafe``; asserted by test) because the transcript
    publishes while holding its ledger lock. Lock ordering: transcript -> bus,
    never the reverse.
    """

    def __init__(self, bus: EventBus, session_id: str) -> None:
        self._bus = bus
        self._session_id = session_id

    def publish(self, event_type: str, payload: Mapping[str, Any]) -> None:
        """Publish one wire event onto the session's EventBus stream."""

        self._bus.publish(
            Event(type=event_type, session_id=self._session_id, payload=dict(payload))
        )


class TurnTranscript:
    """Single-writer part ledger for one assistant turn.

    OWNERSHIP (design §3.1)

    - Sole minter of the assistant message id and every part id for the turn.
    - Sole publisher of ``message.created`` / ``message.part.added`` / ``.delta``
      / ``.completed`` for parts it owns. (``tool.call.*``, semantic events, and
      delegation lifecycle telemetry stay with their producers — telemetry is
      not transcript.)
    - Append-only; arrival order IS persisted order; a 1-based sequence is
      stamped at :meth:`finalize` (stamping it on the ``part.added`` wire event
      would change today's byte-for-byte event shapes, which PR1 must preserve).
    - Text is stored VERBATIM (#881): a streamed part carries the model's text
      byte-for-byte to the close event AND the part; the server binds no
      visible-text prose cleaner. The only close-time transform is dropping a
      part that is whitespace-only after buffering (it carries no content).
      ``finalize()`` never rewrites text.
    - Thread-safe: one re-entrant lock guards the ledger; events publish while
      holding it, so ledger order == bus order.
    - Appends after :meth:`finalize` are rejected and audited
      (``stream_audit('transcript.late_op')``), never silently absorbed into
      the next turn.
    """

    def __init__(
        self,
        *,
        session_id: str,
        turn_id: str,
        publisher: TranscriptPublisher,
        sink: Optional[PartSink] = None,
    ) -> None:
        self.session_id = session_id
        self._reasoning_clock = ReasoningClock(session_id)
        self.turn_id = turn_id
        self.message_id: str = ""
        # The reply starts when its turn opens: the assistant message's created_at is
        # this instant (not its completion), so completed_at - created_at is the reply's
        # real duration even when the first output arrives late.
        self.started_at: float = time.time()
        self._publisher = publisher
        # #1337: the seal sink — called under the lock, NON-BLOCKING, with the dump of a
        # part that just became final (see ``_seal_locked``); ``None`` = no eager persist.
        self._sink = sink
        self._sealed: set[str] = set()
        self._seal_closed = False
        # Re-entrant: append_part -> ensure_message / close_open_text nest.
        self._lock = threading.RLock()
        # THE ledger. This exact list object is also exposed through
        # :meth:`live_parts_alias` as ``app.state.live_assistant_parts[sid]``
        # during the PR1/PR2 migration window, so it must only ever be mutated
        # in place (never rebound) and closed text parts must mutate
        # ``Part.text`` in place (design §9 alias-view aliasing).
        self._parts: list[Part] = []
        self._call_index = ToolCallIndex()  # a result's call, without a scan
        self._buffers: dict[str, list[str]] = {}
        self._open_part: Optional[Part] = None
        self._open_agent: str = ""
        self._open_field: str = ""
        # Whether the open part has been announced: on its first non-whitespace
        # chunk, so a whitespace-only part is never seen live (gact-tui#368).
        self._open_announced: bool = False
        self._once_keys: set[str] = set()
        # repeat key -> (its row, consecutive occurrences): see ``repeat_part``.
        self._repeats: dict[str, tuple[Part, int]] = {}
        # repeat key -> its row's past-tense form, while the row is open.
        self._repeat_settles: dict[str, Callable[[int, str], Optional[Part]]] = {}
        # (agent_id, field) -> closed non-empty final texts, for the identity
        # checks that replace finalize's content comparisons (design §3.1).
        self._closed_text: dict[tuple[str, str], list[str]] = {}
        # (agent_id, field) -> raw streamed chunks THIS turn (turn-scoped by
        # construction — subsumes app.state.live_streamed_field_text, #757).
        self._streamed: dict[tuple[str, str], list[str]] = {}
        # (agent_id, field) -> chunks recorded SYNCHRONOUSLY by the LM stream tap in
        # the executor thread, BEFORE the cross-thread ``append_text_delta`` is
        # scheduled (#732) — the SAME thread the thought-dedup gate reads on.
        self._tap_streamed: dict[tuple[str, str], list[str]] = {}
        # Per-(agent,field) high-water cursor INTO _tap_streamed, advanced once per
        # tool-fire by the observer gate — carves the append-only tap bucket into
        # per-ReAct-step slices so step N is not latched by step N-1's chunks (#883).
        self._tap_gate_cursor: dict[tuple[str, str], int] = {}
        # Per-step verdict memo -- see tap_step_survives_clean below.
        self._tap_step_verdicts: dict[tuple[str, str, str], tuple[bool, bool]] = {}
        # Every accepted streamed chunk in arrival order, across agents AND
        # fields (provider thinking included) — the whole-turn concat the
        # timeout/StreamingOutputError partials read; byte-identical to the
        # legacy ``streamed_assistant_buffer`` (design §9 error/cancel partials).
        self._raw_stream: list[str] = []
        # Mirrors the legacy ``streamed_assistant_part_id`` closure var: the id
        # of the last text/thinking part OPENED since the last atomic-part
        # runtime boundary. Set on open, cleared by :meth:`append_part`, NOT
        # cleared by close (legacy ``_close_streamed_part`` never reset it) —
        # finalize's live-vs-batch stream provenance depends on exactly that.
        self._current_stream_part_id: Optional[str] = None
        # Ids of streamed text/thinking parts already closed live THIS turn
        # (empty-after-clean drops included) — replaces the legacy
        # ``closed_streamed_part_ids`` closure set the finalize publish loop
        # consults. NOT seeded by :meth:`adopt_carried_state` (the legacy set
        # was per-invocation, so carried parts were never in it).
        self._closed_live_part_ids: set[str] = set()
        # A stop-hook re-drive's previous answer (normalized): a text part that
        # equals it is dropped, see ``gact.restated_answer``.
        self._restatement_of: str = ""
        self.restatement_dropped: bool = False
        self._frozen = False

    # -- identity ------------------------------------------------------------

    @property
    def created_at_iso(self) -> str:
        """The assistant message's ``created_at``: when this turn's reply started."""

        return _iso_from_epoch(self.started_at)

    def ensure_message(self) -> str:
        """Mint the assistant message id + publish ``message.created`` ONCE.

        Whichever producer arrives first triggers the mint; every later call
        returns the same id without re-publishing.

        Raises:
            TranscriptFrozenError: when the ledger is frozen and no message id
                was ever minted — minting now would attach a fresh identity to
                a settled turn, and returning ``""`` would be a silent
                fallback. The op is audited as ``transcript.late_op`` first.
        """

        with self._lock:
            if self.message_id:
                return self.message_id
            if self._frozen:
                self._audit_late_op("ensure_message")
                raise TranscriptFrozenError(
                    "ensure_message on a frozen, never-minted TurnTranscript "
                    f"(session={self.session_id!r} turn={self.turn_id!r})"
                )
            self.message_id = _new_message_id("asst")
            self._publisher.publish(
                "message.created",
                Message(
                    id=self.message_id,
                    turn_id=self.turn_id,
                    session_id=self.session_id,
                    role="assistant",
                    created_at=self.created_at_iso,
                    updated_at=_iso_from_epoch(time.time()),
                    parts=[],
                ).to_wire(),
            )
            return self.message_id

    def adopt_carried_state(
        self,
        message_id: str,
        *,
        parts: list[Part],
        once_keys: set[str],
    ) -> None:
        """Adopt an ask_user-paused turn's in-flight assistant state (PR2).

        Today an ask_user pause deliberately CARRIES the in-flight assistant
        message across the question: the resume turn adopts the same message
        id (no second ``message.created``) and its finalize persists the
        pre-question live parts into the same assistant message. This method
        encodes that carry explicitly for a FRESH ledger: set the already-
        published message id without re-publishing, seed the ledger with the
        carried parts without re-publishing their ``part.added`` events, and
        carry the once-key set so carried route banners stay once-per-message.

        This is a deliberate state transfer between two ledgers of the SAME
        session across a user question — distinct from the leaked-ledger
        poison class, which :meth:`TurnTranscriptRegistry.open_turn` still
        evicts loudly.

        Raises:
            RuntimeError: when called on a non-fresh ledger (already minted,
                already holding parts, or frozen) — adoption is only defined
                at turn open.
        """

        with self._lock:
            if self._frozen or self.message_id or self._parts or self._once_keys:
                raise RuntimeError(
                    "adopt_carried_state requires a fresh TurnTranscript "
                    f"(session={self.session_id!r} turn={self.turn_id!r})"
                )
            self.message_id = str(message_id or "")
            self._parts.extend(parts)
            self._once_keys.update(once_keys)
            logger.info(
                "turn_transcript adopted carried ask_user state session=%s turn=%s "
                "message=%s parts=%d once_keys=%d",
                self.session_id,
                self.turn_id,
                self.message_id,
                len(parts),
                len(once_keys),
            )

    # -- the ONE producer API --------------------------------------------------

    def append_part(self, part: Part, *, stream_source: str = "live") -> Optional[Part]:
        """Append an atomic non-text part and publish ``message.part.added``.

        Closes any open streamed text part first (the runtime boundary),
        assigns an id when the caller left it empty, and publishes the added
        event in one locked burst. Returns the appended part, or ``None`` when
        the ledger is already frozen (audited, never silent).
        """

        with self._lock:
            if self._frozen:
                self._audit_late_op("append_part", part_id=part.id, part_type=part.type)
                return None
            self._close_open_text_locked()
            self._reasoning_clock.mark()
            # The atomic append IS the runtime boundary (legacy: the
            # cross-module boundary hook reset ``streamed_assistant_part_id``).
            self._current_stream_part_id = None
            msg_id = self.ensure_message()
            if not part.id:
                part.id = _new_part_id()
            self._parts.append(part)
            # #1337: a tool_call is final at its result; the result only at finalize.
            if part.type == "tool_result" and part.call_id:
                for call_part in self._call_index.parts(self._parts, part.call_id):
                    self._seal_locked(call_part, "live")
            effective_source = str(part.metadata.get("stream_source") or stream_source)
            self._publisher.publish(
                "message.part.added",
                {
                    "turn_id": self.turn_id,
                    "message_id": msg_id,
                    "stream_source": effective_source,
                    "part": part.to_wire(),
                },
            )
            return part

    def append_parts(
        self, parts: list[Part], *, stream_source: str = "live"
    ) -> Optional[list[Part]]:
        """Append an ordered sequence of atomic non-text parts all-or-nothing.

        Checks the frozen flag once under ``self._lock`` so either every part
        in ``parts`` lands in order or none does (returning ``None`` when the
        ledger is already frozen).
        """

        if not parts:
            return []
        with self._lock:
            if self._frozen:
                first = parts[0]
                self._audit_late_op("append_parts", part_id=first.id, part_type=first.type)
                return None
            self._close_open_text_locked()
            self._reasoning_clock.mark()
            self._current_stream_part_id = None
            msg_id = self.ensure_message()
            appended: list[Part] = []
            for part in parts:
                if not part.id:
                    part.id = _new_part_id()
                self._parts.append(part)
                if part.type == "tool_result" and part.call_id:
                    for call_part in self._call_index.parts(self._parts, part.call_id):
                        self._seal_locked(call_part, "live")
                effective_source = str(part.metadata.get("stream_source") or stream_source)
                self._publisher.publish(
                    "message.part.added",
                    {
                        "turn_id": self.turn_id,
                        "message_id": msg_id,
                        "stream_source": effective_source,
                        "part": part.to_wire(),
                    },
                )
                appended.append(part)
            return appended

    def upsert_delegation_part(self, part: Part, *, stream_source: str = "live") -> Optional[Part]:
        """Upsert one lifecycle phase without erasing another phase.

        Start and return are distinct chronological events. Observations of
        the same phase update in place so retries remain idempotent.
        """

        handle_id = str(part.handle_id or "")
        if not handle_id:
            return self.append_part(part, stream_source=stream_source)
        return self._upsert_part(
            part,
            lambda row: (
                row.type == "expert_handoff"
                and str(row.handle_id or "") == handle_id
                and str(row.stage or "") == str(part.stage or "")
            ),
            stream_source,
        )

    def upsert_tool_part(self, part: Part) -> Optional[Part]:
        """Retain a peer call's position as it supplies arguments and result updates."""
        return self._upsert_part(
            part, lambda row: row.type == part.type and row.call_id == part.call_id, "live"
        )

    def _upsert_part(
        self, part: Part, matches: Callable[[Part], bool], stream_source: str
    ) -> Optional[Part]:
        with self._lock:
            if self._frozen:
                self._audit_late_op("upsert_part", part_id=part.id, part_type=part.type)
                return None
            existing = next((row for row in self._parts if matches(row)), None)
            if existing is None:
                pass  # fall through to a plain append below, outside the lock
            else:
                merged_metadata = {**existing.metadata, **part.metadata}
                part.id = existing.id
                part.sequence = existing.sequence
                part.metadata = merged_metadata
                index = self._parts.index(existing)
                self._parts[index] = part
                msg_id = self.ensure_message()
                self._publisher.publish(
                    "message.part.updated",
                    {
                        "turn_id": self.turn_id,
                        "message_id": msg_id,
                        "stream_source": str(part.metadata.get("stream_source") or stream_source),
                        "part": part.to_wire(),
                    },
                )
                return part
        return self.append_part(part, stream_source=stream_source)

    def append_part_once(self, key: str, part: Part, **kw: Any) -> Optional[Part]:
        """:meth:`append_part` gated on a turn-scoped idempotency key.

        Replaces ``app.state.live_assistant_part_keys`` (used for
        ``route:{agent}`` banners and handoff parts). Returns ``None`` without
        touching the ledger when ``key`` was already appended this turn.
        """

        with self._lock:
            if self._frozen:
                self._audit_late_op("append_part_once", key=key, part_type=part.type)
                return None
            if key in self._once_keys:
                return None
            self._once_keys.add(key)
            return self.append_part(part, **kw)

    def repeat_part(
        self,
        key: str,
        build: Callable[[int], Part],
        settle: Callable[[int, str], Optional[Part]] | None = None,
    ) -> Optional[Part]:
        """Show a repeated event as one row that counts its repeats.

        ``build(n)`` makes the row for the ``n``-th occurrence of ``key`` in one episode;
        a repeat replaces the row in place (``message.part.updated``, same id and
        position). A call retried after the same failure is then one row saying how
        many tries failed, not one row per try.

        Without ``settle``, the episode lasts while the row is the turn's latest: once
        anything else follows it, the next occurrence starts a new row at 1. With
        ``settle``, the episode has explicit ends, so a try that streams something
        (its thinking) before failing the same way still counts on the same row. The
        row says what is still happening ("trying again") until :meth:`settle_repeat`
        rewrites it in the past tense: ``settle(n, outcome)`` is the row after ``n``
        repeats once the episode is over. ``None`` keeps the row as it is: that row is
        already final (the call's tries are spent), so the next occurrence starts a
        new row. A row still open when the turn ends is settled ``"closed"``, so no
        finished reply keeps a present-tense row.
        """

        with self._lock:
            if self._frozen:
                self._audit_late_op("repeat_part", key=key)
                return None
            previous = self._repeats.get(key)
            if (
                previous is not None
                and previous[0].id not in self._sealed
                and any(p is previous[0] for p in self._parts)
                and (key in self._repeat_settles or self._parts[-1] is previous[0])
            ):
                existing, count = previous
                part = build(count + 1)
                self._replace_locked(existing, part)
                self._track_repeat_locked(key, part, count + 1, settle)
                return part
            if previous is not None:
                self._settle_repeat_locked(key, "closed")
            appended = self.append_part(build(1))
            if appended is not None:
                self._track_repeat_locked(key, appended, 1, settle)
            return appended

    def _track_repeat_locked(
        self,
        key: str,
        part: Part,
        count: int,
        settle: Callable[[int, str], Optional[Part]] | None,
    ) -> None:
        """Keep ``part`` as ``key``'s open row, unless its ``settle`` says it is final."""

        settle = settle if settle is not None else self._repeat_settles.get(key)
        if settle is not None and settle(count, "closed") is None:
            self._repeats.pop(key, None)
            self._repeat_settles.pop(key, None)
            return
        self._repeats[key] = (part, count)
        if settle is not None:
            self._repeat_settles[key] = settle

    def settle_repeat(self, key: str, outcome: str) -> Optional[Part]:
        """Rewrite ``key``'s open repeated row in the past tense, wherever it now is.

        ``outcome`` is what ended the episode (``"answered"``: a later try succeeded).
        The next occurrence of ``key`` starts a new row. Returns the rewritten row, or
        ``None`` when ``key`` has no open row to settle.
        """

        with self._lock:
            if self._frozen:
                self._audit_late_op("settle_repeat", key=key)
                return None
            return self._settle_repeat_locked(key, outcome)

    def settle_open_repeats(self) -> None:
        """Settle every repeated row still open as ``"closed"``: the turn is ending."""

        with self._lock:
            if self._frozen:
                return
            for key in list(self._repeat_settles):
                self._settle_repeat_locked(key, "closed")

    def _settle_repeat_locked(self, key: str, outcome: str) -> Optional[Part]:
        previous = self._repeats.pop(key, None)
        settle = self._repeat_settles.pop(key, None)
        if previous is None or settle is None:
            return None
        existing, count = previous
        if existing.id in self._sealed or not any(p is existing for p in self._parts):
            return None
        part = settle(count, outcome)
        if part is None:
            return None
        self._replace_locked(existing, part)
        return part

    def _replace_locked(self, existing: Part, part: Part) -> None:
        """Put ``part`` in ``existing``'s place (same id and position) and publish it."""

        part.id = existing.id
        part.sequence = existing.sequence
        index = next(i for i, p in enumerate(self._parts) if p is existing)
        self._parts[index] = part
        self._publisher.publish(
            "message.part.updated",
            {
                "turn_id": self.turn_id,
                "message_id": self.ensure_message(),
                "stream_source": str(part.metadata.get("stream_source") or "live"),
                "part": part.to_wire(),
            },
        )

    def has_part_key(self, key: str) -> bool:
        """True when :meth:`append_part_once` already consumed ``key`` this turn."""

        with self._lock:
            return key in self._once_keys

    def mark_part_key(self, key: str) -> bool:
        """Consume a turn-scoped once-key WITHOUT appending a part.

        For emissions that moved off the transcript (routing decisions became
        semantic events — clean-wire rule) but keep the same once-per-turn
        identity the part had. Returns ``False`` when already consumed.
        """

        with self._lock:
            if key in self._once_keys:
                return False
            self._once_keys.add(key)
            return True

    def append_text_delta(self, agent_id: str, field: str, chunk: str) -> None:
        """Append a streamed text/thinking delta.

        Opens a new part (type ``thinking`` for ``provider_thinking:*`` fields,
        else ``text``) when ``(agent_id, field)`` changes — closing the prior
        part — and publishes ``message.part.added`` on its first non-whitespace
        chunk (held whitespace leads that delta, so deltas still sum to the stored
        text) and ``message.part.delta`` per chunk (design §4 rows 2-3; gact-tui#368).
        """

        if not chunk:
            return
        agent_id = str(agent_id or "")
        field = str(field or "answer")
        with self._lock:
            if self._frozen:
                self._audit_late_op("append_text_delta", agent_id=agent_id, field=field)
                return
            is_thinking = field.startswith(_PROVIDER_THINKING_PREFIX)
            self.ensure_message()
            part = self._open_part
            if part is None or agent_id != self._open_agent or field != self._open_field:
                self._close_open_text_locked()
                part = Part(
                    id=_new_part_id(),
                    type="thinking" if is_thinking else "text",
                    agent_id=agent_id,
                    text="",
                    metadata={
                        "stream_source": "live",
                        "signature_field_name": field,
                        **(thinking_part_metadata(field) if is_thinking else {}),
                    },
                )
                self._reasoning_clock.start(part)
                self._buffers[part.id] = []
                self._open_part = part
                self._open_agent = agent_id
                self._open_field = field
                self._open_announced = False
                self._current_stream_part_id = part.id
            self._buffers[part.id].append(chunk)
            self._reasoning_clock.mark()
            self._streamed.setdefault((agent_id, field), []).append(chunk)
            self._raw_stream.append(chunk)
            if not self._open_announced:
                if not chunk.strip():
                    return
                if part.type == "text" and still_restating(
                    "".join(self._buffers[part.id]), self._restatement_of
                ):
                    return  # held: it may yet equal the previous answer
                # First real content: join the ledger (reload sees it), announce, send all held.
                self._announce_open_locked(part)
                chunk = "".join(self._buffers[part.id])
            self._publisher.publish(
                "message.part.delta",
                {
                    "turn_id": self.turn_id,
                    "message_id": self.message_id,
                    "part_id": part.id,
                    "stream_source": "live",
                    "signature_field_name": field,
                    "delta": {"text_append": chunk},
                },
            )

    def hold_restatement(self, previous_answer: str) -> None:
        """Drop a text part of this turn that equals ``previous_answer`` (normalized)."""

        with self._lock:
            self._restatement_of = str(previous_answer or "")

    def restates_previous_answer(self, text: str) -> bool:
        """Whether ``text`` equals the held previous answer of a re-drive turn."""

        return bool(self._restatement_of) and normalized(text) == self._restatement_of

    def _announce_open_locked(self, part: Part) -> None:
        self._parts.append(part)
        self._open_announced = True
        self._publisher.publish(
            "message.part.added",
            {
                "turn_id": self.turn_id,
                "message_id": self.message_id,
                "stream_source": "live",
                "part": part.to_wire(),
            },
        )

    def close_open_text(self) -> None:
        """Close the open streamed part.

        Cleans the full buffer exactly once (text parts only; provider
        thinking is verbatim), DROPS the part when empty after clean (emits
        nothing — and reload cannot disagree, because the persisted list is
        this same ledger), else mutates ``part.text`` in place and publishes
        ``message.part.completed`` with the cleaned ``final_text``. Idempotent.
        """

        with self._lock:
            self._close_open_text_locked()

    def annotate(self, part_id: str, **metadata: Any) -> None:
        """Merge post-hoc facts into a part's metadata — never its text.

        For tool_result previews, ``stream_fallback`` payloads, ``restates_part_id``
        tags. Persisted, and republished with the whole part so live == reload.
        """

        with self._lock:
            if self._frozen:
                self._audit_late_op("annotate", part_id=part_id)
                return
            part = next((p for p in self._parts if p.id == part_id), None)
            if part is None:
                logger.warning(
                    "turn_transcript annotate rejected reason=unknown_part "
                    "session=%s turn=%s part=%s",
                    self.session_id,
                    self.turn_id,
                    part_id,
                )
                stream_audit(
                    "transcript.annotate_unknown_part",
                    session_id=self.session_id,
                    turn_id=self.turn_id,
                    part_id=part_id,
                )
                return
            part.metadata.update(metadata)
            self._publisher.publish(
                "message.part.updated",
                {
                    "turn_id": self.turn_id,
                    "message_id": self.message_id,
                    "part_id": part_id,
                    "metadata_patch": dict(metadata),
                    "part": part.to_wire(),
                },
            )

    # -- state queries (identity checks replace content comparison) -----------

    def has_closed_text(self, agent_id: str, field: str = "answer") -> bool:
        """True when ``(agent_id, field)`` produced a non-empty closed part this turn."""

        with self._lock:
            return bool(self._closed_text.get((agent_id, field)))

    def streamed_text(self, agent_id: str, field: str) -> str:
        """Concatenated raw deltas for ``(agent_id, field)`` THIS turn."""

        with self._lock:
            return "".join(self._streamed.get((agent_id, field), []))

    def record_streamed_field_text(self, agent_id: str, field: str, chunk: str) -> None:
        """Record a streamed contract-field ``chunk`` SYNCHRONOUSLY from the LM tap.

        The LM stream tap runs in the expert's executor thread and schedules the
        visible delta onto the loop cross-thread. The thought-dedup gate runs in
        that SAME executor thread when a tool fires, so the tap records here first,
        in-thread, giving the gate a source with a real happens-before (#732).
        Turn-scoped by construction, so a prior turn never leaks in.
        """

        if not chunk:
            return
        key = (str(agent_id or ""), str(field or "answer"))
        with self._lock:
            self._tap_streamed.setdefault(key, []).append(chunk)

    def tap_step_survives_clean(
        self, agent_id: str, field: str, step_id: str = ""
    ) -> tuple[bool, bool]:
        """Per-step (consumed) tap classification for the #883 thought-dedup gate.

        Memoized per ``step_id`` so a parallel tool-call batch (one shared parent
        span) reads ONE verdict — see
        :func:`clio_agent.gact.tap_step_verdicts.resolve_tap_step_verdict` for the
        cursor/whitespace mechanism. CONSUMING READ — called EXACTLY ONCE per
        tool-fire (the observer gate).
        """

        return resolve_tap_step_verdict(
            lock=self._lock,
            tap_streamed=self._tap_streamed,
            tap_gate_cursor=self._tap_gate_cursor,
            tap_step_verdicts=self._tap_step_verdicts,
            agent_id=agent_id,
            field=field,
            step_id=step_id,
        )

    def raw_streamed_text(self) -> str:
        """Every accepted streamed chunk THIS turn, concatenated in arrival order.

        Whole-turn, across agents and fields, provider thinking included —
        byte-identical to the legacy ``streamed_assistant_buffer`` join that
        the timeout / streaming-failure partial-answer paths report. (The
        per-field :meth:`streamed_text` cannot reproduce this concat, so PR2
        exposes the aggregate explicitly; disclosed against design §6 PR2.)
        """

        with self._lock:
            return "".join(self._raw_stream)

    @property
    def current_stream_part_id(self) -> Optional[str]:
        """Id of the last text part opened since the last runtime boundary.

        Legacy-equivalent of the ``streamed_assistant_part_id`` closure var:
        set when a streamed text/thinking part opens, cleared by an atomic
        :meth:`append_part` (the runtime boundary), and deliberately NOT
        cleared by :meth:`close_open_text` — finalize's ``stream_source``
        live-vs-batch provenance reads exactly that legacy semantic.
        """

        with self._lock:
            return self._current_stream_part_id

    def was_closed_live(self, part_id: str) -> bool:
        """True when ``part_id`` is a streamed part already closed live THIS turn.

        Includes empty-after-clean drops. Since PR3 deleted the finalize
        re-publish loop this is a diagnostic query only (closing is a ledger
        state transition; finalize publishes nothing).
        """

        with self._lock:
            return part_id in self._closed_live_part_ids

    def open_text_part(self) -> Optional[Part]:
        """The currently open streamed part, or ``None``."""

        with self._lock:
            return self._open_part

    def snapshot(self) -> list[Part]:
        """Read-only arrival-order copy of the ledger."""

        with self._lock:
            return list(self._parts)

    def live_parts_alias(self) -> list[Part]:
        """The INTERNAL ledger list, for the PR1/PR2 migration alias.

        Exposed as ``app.state.live_assistant_parts[sid]`` so untouched
        ``turn.py`` finalize reads keep working. Callers must treat it as
        read-only; the transcript mutates it in place.
        """

        return self._parts

    @property
    def frozen(self) -> bool:
        """True once :meth:`finalize` ran; late appends are rejected + audited."""

        with self._lock:
            return self._frozen

    # -- the exactly-once text channel (design §3.2) ---------------------------

    def field_stream(self, agent_id: str, field: str = "answer") -> "FieldStream":
        """Take the exactly-once text handle for ``(agent_id, field)``.

        LM-call sites take this around the call and :meth:`FieldStream.finish`
        it after; whether the batch fallback text lands is decided by op
        identity (did this channel already produce a part this turn?), never
        by comparing strings. The handle seeds that identity from the turn's
        ledger state, so a handle taken after the call (the stream tap feeds
        :meth:`append_text_delta` directly) still sees its channel's streamed
        part.
        """

        return FieldStream(self, agent_id, field)

    def turn_answer_stream(self, responder_agent_id: str, *also_covering: str) -> "FieldStream":
        """The finalize-scoped exactly-once handle for the turn's canonical answer.

        The channel covers the AGENT LABELS the turn's top-level answer can
        stream under (#767 PR3, mechanism 5's replacement): the routed
        responder plus the stream tap's attribution fallbacks — the chat path
        labels chunks with the active/session agent while
        ``pred.selected_expert`` names the responder, and both are the SAME
        LM call's answer field. When a part already landed on any covered
        label, :meth:`FieldStream.finish` closes/keeps that part and the batch
        fallback is audited + ignored by identity; when none landed, ONE batch
        burst authored to ``responder_agent_id`` lands. Never both, never a
        text swap. A delegated child's own answer channel is NOT covered — its
        deliverable settles at its LM-call site and must never suppress the
        responder's distinct final answer.
        """

        covers = frozenset({responder_agent_id, *also_covering} - {""}) or frozenset(
            {responder_agent_id}
        )
        return FieldStream(self, responder_agent_id, "answer", covers=covers)

    # -- the reader (finalize; loop-only) --------------------------------------

    def finalize(self) -> list[Part]:
        """Close open text, stamp 1-based sequence, freeze, return parts VERBATIM.

        No text rewriting. No dedup. No re-publish, except a repeated row still open
        (:meth:`repeat_part`), which is settled in the past tense first. Idempotent: a
        second call returns the same frozen ledger.
        """

        with self._lock:
            if not self._frozen:
                # A repeated row still saying what is under way ("trying again") is
                # over now: put it in the past tense before the parts are persisted.
                for key in list(self._repeat_settles):
                    self._settle_repeat_locked(key, "closed")
                # #1337: the finalize close goes straight to the minter's remainder
                # (synchronous, on the finalize executor), not through the seal queue.
                self._seal_closed = True
                self._close_open_text_locked()
                for index, part in enumerate(self._parts, start=1):
                    part.sequence = index  # idempotent re-stamp for sealed parts
                self._frozen = True
            return list(self._parts)

    def _seal_locked(self, part: Part, source: str) -> None:
        """Hand a part that just became FINAL to the sink, once (#1337).

        Stamps the 1-based ``sequence`` the way :meth:`finalize` will (a sealed part's
        index never shifts: the open text part is always the tail and only unsealed
        parts are ever removed), records the id, and calls the sink OUTSIDE any store
        RPC (the sink only queues). A sink failure is logged, never breaks the ledger.
        """

        if self._sink is None or self._seal_closed or part.id in self._sealed:
            return
        index = next((i for i, c in enumerate(self._parts) if c is part), -1)
        if index < 0:
            return
        part.sequence = index + 1
        self._sealed.add(part.id)
        try:
            self._sink(self.message_id, part.model_dump(), index, source)
        except Exception:  # noqa: BLE001 - the sink is non-blocking; a failure is audited there
            logger.warning("transcript seal sink failed part=%s", part.id, exc_info=True)

    def abandon(self) -> None:
        """Freeze the ledger WITHOUT closing open text or publishing anything.

        The non-emitting settle: the ask_user early return carries the
        in-flight assistant state across the question (nothing may publish or
        close), and the #756 finalize error envelope must not emit transcript
        events for a turn it is settling as failed. Every turn exit path calls
        this before ``registry.close(sid)`` so late producer ops are rejected
        + audited instead of silently absorbed; on the success path it is a
        no-op because :meth:`finalize` already froze the ledger. Idempotent.
        """

        with self._lock:
            self._frozen = True

    # -- internals -------------------------------------------------------------

    def _close_open_text_locked(self) -> None:
        part = self._open_part
        if part is None:
            return
        announced = self._open_announced
        self._open_part = None
        self._open_agent = ""
        open_field = self._open_field
        self._open_field = ""
        self._reasoning_clock.finish(part)
        # Finalize must not republish closed live parts, including empty ones.
        self._closed_live_part_ids.add(part.id)
        buffered = "".join(self._buffers.pop(part.id, []))
        if not buffered.strip():
            # Whitespace-only: remove from the ledger, emit nothing. Identity-based
            # removal -- Part equality is by value and live ledgers can hold dupes.
            for index, candidate in enumerate(self._parts):
                if candidate is part:
                    del self._parts[index]
                    break
            report_dropped_empty_part(
                session_id=self.session_id, turn_id=self.turn_id, part=part, chars=len(buffered)
            )
            return
        if not announced and part.type == "text":
            if self.restates_previous_answer(buffered):
                # Held all along and equal to the previous answer: never seen, never kept.
                self.restatement_dropped = True
                report_restated_answer_dropped(
                    session_id=self.session_id,
                    turn_id=self.turn_id,
                    part=part,
                    chars=len(buffered),
                    path="live",
                )
                return
            # Held as a possible restatement but ended short of it: it lands whole.
            self._announce_open_locked(part)
            self._publisher.publish(
                "message.part.delta",
                {
                    "turn_id": self.turn_id,
                    "message_id": self.message_id,
                    "part_id": part.id,
                    "stream_source": "live",
                    "signature_field_name": open_field,
                    "delta": {"text_append": buffered},
                },
            )
        # Keep alias views of this part current; text is verbatim (#881).
        part.text = buffered
        self._closed_text.setdefault((part.agent_id, open_field), []).append(buffered)
        self._seal_locked(part, "live")  # #1337: final text -> one atom, before the publish
        self._publisher.publish(
            "message.part.completed",
            {
                "turn_id": self.turn_id,
                "message_id": self.message_id,
                "part_id": part.id,
                "stream_source": "live",
                "final_text": buffered,
                **({"part": part.to_wire()} if part.type == "thinking" else {}),
            },
        )

    def _append_batch_text_locked(
        self,
        agent_id: str,
        field: str,
        cleaned: str,
        *,
        extra_metadata: Optional[Mapping[str, Any]] = None,
    ) -> Part:
        """One added+completed burst for a batch (non-streamed) text field.

        The wire shape matches the retired finalize loop's batch parts:
        ``message.part.added`` then ``message.part.completed`` with
        ``stream_source: "batch"`` and NO delta events (design §4 row 7).
        ``extra_metadata`` carries post-hoc facts that ride the burst (e.g.
        the turn's ``stream_fallback`` payload); a ``stream_fallback`` key is
        mirrored onto the completed event to keep the legacy completed shape.
        """

        part = Part(
            id=_new_part_id(),
            type="text",
            agent_id=agent_id,
            text=cleaned,
            metadata={
                "stream_source": "batch",
                "signature_field_name": field,
                **dict(extra_metadata or {}),
            },
        )
        appended = self.append_part(part, stream_source="batch")
        assert appended is not None  # caller holds the lock and checked frozen
        self._closed_text.setdefault((agent_id, field), []).append(cleaned)
        completed_payload: dict[str, Any] = {
            "turn_id": self.turn_id,
            "message_id": self.message_id,
            "part_id": part.id,
            "stream_source": "batch",
            "final_text": cleaned,
        }
        if part.metadata.get("stream_fallback"):
            completed_payload["stream_fallback"] = part.metadata["stream_fallback"]
        self._publisher.publish("message.part.completed", completed_payload)
        return part

    def _audit_late_op(self, op: str, **fields: Any) -> None:
        """A producer touched the ledger after finalize: reject loudly."""

        logger.warning(
            "turn_transcript late_op rejected op=%s session=%s turn=%s fields=%s",
            op,
            self.session_id,
            self.turn_id,
            fields,
        )
        stream_audit(
            "transcript.late_op",
            session_id=self.session_id,
            turn_id=self.turn_id,
            op=op,
            **fields,
        )


class TurnTranscriptRegistry:
    """``app.state.turn_transcripts`` — one open :class:`TurnTranscript` per session.

    Lifecycle is owned by the turn loop: :meth:`open_turn` at turn start,
    :meth:`close` in the success path AND the finalize error envelope AND the
    ask_user early return — a leaked ledger must never poison the next turn
    (the failure class #757 fixed for the field-text buffer).
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._by_session: dict[str, TurnTranscript] = {}

    def open_turn(
        self,
        sid: str,
        turn_id: str,
        publisher: TranscriptPublisher,
        *,
        sink: Optional[PartSink] = None,
    ) -> TurnTranscript:
        """Open the ledger for ``sid``'s new turn, evicting any leaked one loudly."""

        with self._lock:
            stale = self._by_session.pop(sid, None)
            if stale is not None:
                logger.warning(
                    "turn_transcript leaked ledger evicted reason=unclosed_prior_turn "
                    "session=%s stale_turn=%s new_turn=%s",
                    sid,
                    stale.turn_id,
                    turn_id,
                )
                stream_audit(
                    "transcript.leaked_ledger_evicted",
                    session_id=sid,
                    stale_turn_id=stale.turn_id,
                    turn_id=turn_id,
                )
            transcript = TurnTranscript(
                session_id=sid,
                turn_id=turn_id,
                publisher=publisher,
                sink=sink,
            )
            self._by_session[sid] = transcript
            return transcript

    def get(self, sid: str) -> Optional[TurnTranscript]:
        """The open transcript for ``sid``, or ``None`` (producers resolve here)."""

        with self._lock:
            return self._by_session.get(sid)

    def close(self, sid: str) -> None:
        """Retire ``sid``'s transcript at turn end (success, error, or early return)."""

        with self._lock:
            self._by_session.pop(sid, None)
        call_timing.forget(sid)
