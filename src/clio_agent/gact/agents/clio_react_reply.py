"""How a reply reaches the person while a hook may still change it.

With no such hook, a reply is shown as it comes. A hook that may change it holds it back until
it has run, and the turn says that the reply is being checked. A hook that asked for
``Shows.live`` lets it be shown as it comes; when it then changes the reply, the changed one
takes its place and the first stays one click away.

Held back is all of the reply, what the model thought included. Where a reply is not shown in
the turn's own lane (a try of a draft in its own tab), it is held whatever the hook asked for:
what was shown there could not be replaced. So is the reply of a model that writes over its own
text as it goes (:mod:`~clio_agent.gact.agents.clio_react_canvas`).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from typing import Any

from dspy.lm15 import Response

from clio_agent.gact import context
from clio_agent.gact.agents import clio_react_stream as stream
from clio_agent.gact.reasoning_extract import ANSWER, PROVIDER_FIELD, THINKING, Piece
from clio_agent.lm.model_points import Asking, reply_hold
from clio_agent.runtime import lm_activity

#: The source of the row that says a reply is being checked.
CHECK = "reply_check"


class ShownReply:
    """One reply on its way to the person."""

    def __init__(self, lm: Any, *, rewrites: bool = False) -> None:
        hold = reply_hold(lm)
        emitter = lm_activity._LIVE_CHUNK_EMITTER.get()
        own_lane = emitter is not None and emitter[3] is not None
        self.names = ", ".join(hold.names)
        #: Nothing of it is shown before the hooks have run.
        self.held = hold.held or bool(hold.names and (rewrites or not own_lane))
        self._replaceable = bool(hold.names) and not self.held
        self._told = False
        self._before: set[str] = set()
        if self._replaceable:
            lm_activity.after_live_chunks(self._remember)

    def pieces(self, pieces: list[Piece], *, unclosed: bool = False) -> bool:
        """Show ``pieces``, or keep them back. ``True``: the person is to be told that."""

        if not self.held:
            stream.route_pieces(pieces, unclosed=unclosed)
            return False
        lm_activity.note_lm_activity()
        first = not self._told and any(p.kind == ANSWER and p.text for p in pieces)
        self._told = self._told or first
        return first

    def tell(self) -> None:
        """Say that the reply is being checked. Blocks: not for the loop of the models."""

        from clio_agent.gact.model_notices import post_repeated_model_notice  # noqa: PLC0415

        post_repeated_model_notice(
            CHECK,
            self.names,
            lambda _tries: f"Checking the reply with {self.names}.",
            settled_text=lambda _tries, outcome: (
                f"Checked the reply with {self.names}."
                if outcome == "answered"
                else f"The reply ended before {self.names} could check it."
            ),
        )

    def settle(self, response: Response | None, asking: Asking | None) -> None:
        """The hooks have run: show what was kept back, or put the changed reply in its place.

        ``response`` is ``None`` when a hook wants another reply. Blocks, as :meth:`tell`.
        """

        if self._told:
            from clio_agent.gact.model_notices import settle_model_notices  # noqa: PLC0415

            settle_model_notices(CHECK, lambda key: key == self.names)
        changed_by = asking.changed_by if asking is not None else ()
        unseen = self.held or (asking is not None and asking.stood_in)
        if self._replaceable and (changed_by or response is None):
            by = ", ".join(changed_by) or self.names
            lm_activity.after_live_chunks(lambda: self._supersede(by, again=response is None))
            unseen = True
        if response is None or not unseen:
            return
        if self.held and changed_by:
            _show_replaced(asking.changers if asking is not None else ())
        thinking, text, (source, _complete) = stream.reply_thinking_and_text(response)
        shown = [Piece(THINKING, part.text, source or PROVIDER_FIELD) for part in thinking]
        if self._replaceable:
            shown = []  # it was shown as it came, and hooks leave it as it is
        if text:
            shown.append(Piece(ANSWER, text))
        stream.route_pieces([piece for piece in shown if piece.text])

    # -- in the transcript, behind the text that was streamed ---------------- #

    def _remember(self) -> None:
        transcript = _transcript()
        if transcript is not None:
            self._before = {part.id for part in transcript.snapshot()}

    def _supersede(self, by: str, *, again: bool) -> None:
        """Mark what was shown of this reply as replaced, with a row that says by whom."""

        from clio_agent.gact.parts import Part  # noqa: PLC0415
        from clio_agent.hooks.answer import ANSWER_HOOK_SOURCE  # noqa: PLC0415

        transcript = _transcript()
        if transcript is None:
            return
        transcript.close_open_text()
        agent = context.active_react_scope() or ""
        for part in transcript.snapshot():
            if part.id in self._before or part.type != "text" or part.agent_id != agent:
                continue
            reason = "it asked for another reply" if again else "it changed the model's reply"
            transcript.append_part(
                Part(
                    id=f"part_reply_{uuid.uuid4().hex[:10]}",
                    type="notice",
                    source=ANSWER_HOOK_SOURCE,
                    code="revised",
                    agent_id=agent,
                    text=reason,
                    metadata={"hook": by, "revises": part.id},
                )
            )
            transcript.annotate(part.id, superseded_by_hook=by)


@contextmanager
def nothing_shown() -> Iterator[None]:
    """What the code inside would show of a reply is not shown."""

    token = lm_activity._LIVE_CHUNK_EMITTER.set(None)
    try:
        yield
    finally:
        lm_activity._LIVE_CHUNK_EMITTER.reset(token)


def _show_replaced(by: Iterable[Mapping[str, str]]) -> None:
    from clio_agent.gact.injection_parts import emit_injection  # noqa: PLC0415
    from clio_agent.injections.marks import said_by  # noqa: PLC0415
    from clio_agent.tools.harness_notes import hook_note  # noqa: PLC0415

    emit_injection("hook", said_by(hook_note("reply_replaced"), by))


def _transcript() -> Any:
    from clio_agent.gact.tool_observer import _session_turn_transcript  # noqa: PLC0415

    app, sid = context.active_app(), context.active_session_id()
    return _session_turn_transcript(app, sid) if app is not None and sid else None


__all__ = ["CHECK", "ShownReply", "nothing_shown"]
