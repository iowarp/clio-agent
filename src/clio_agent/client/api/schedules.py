"""``client.schedules``: messages a conversation gets later, once or again and again.

A schedule belongs to a conversation: when its time comes, the conversation gets the
prompt as a message and runs a turn. It fires only while its server runs, so it belongs on
a server that stays up, not on one that stops with the script.
"""

from __future__ import annotations

import builtins
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Literal
from zoneinfo import ZoneInfo

from clio_agent.client.api._base import Namespace, Row, given, segment

if TYPE_CHECKING:
    from clio_agent.client.run_api import RunSession


class Schedule(Row):
    """One schedule."""

    id: str
    session_id: str = ""
    #: The message the conversation gets.
    question: str = ""
    cron: str = ""
    #: When a one-time schedule fires.
    run_at: str = ""
    #: The time zone ``cron`` is read in.
    timezone: str = ""
    enabled: bool = True
    recurring: bool = True
    next_fire_at: str = ""
    last_fired_at: str = ""
    fire_count: int = 0
    last_error: str = ""
    #: Why CLIO turned it off, else empty.
    disabled_reason: str = ""

    @property
    def prompt(self) -> str:
        """The message the conversation gets."""

        return self.question


class ScheduleRun(Row):
    """One time a schedule fired."""

    id: str
    schedule_id: str = ""
    session_id: str = ""
    turn_id: str = ""
    fired_at: str = ""
    completed_at: str = ""
    #: ``queued``, ``running``, ``completed``, ``failed`` or ``stopped``.
    outcome: str = ""
    #: Whether someone asked for it, instead of the clock.
    manual: bool = False
    #: The start of the answer.
    summary: str = ""
    error: str = ""


class Schedules(Namespace):
    """The schedules of the server."""

    def add(
        self,
        session_id: str,
        prompt: str,
        *,
        cron: str | None = None,
        at: datetime | str | None = None,
        after: timedelta | float | None = None,
        timezone: str | None = None,
        max_runs: int | None = None,
        until: datetime | str | None = None,
        overlap: Literal["queue", "skip"] | None = None,
    ) -> Schedule:
        """Send ``prompt`` to a conversation later. Give one of ``cron``, ``at``, ``after``.

        Args:
            session_id: The conversation.
            prompt: The message.
            cron: Again and again, as five cron fields: ``"0 7 * * 1-5"``.
            at: Once, at this time.
            after: Once, after this long, in seconds or as a ``timedelta``.
            timezone: The zone of ``cron``, and of an ``at`` that has none, such as
                ``"America/Chicago"``. Without it, the server's own.
            max_runs: Stop after this many.
            until: Stop at this time, in ``timezone`` when it has no zone, else UTC.
                Without it, the server ends a repeated schedule after its own limit.
            overlap: What to do when the conversation is still busy with the last one.

        Raises:
            TypeError: Not exactly one of ``cron``, ``at`` and ``after``.
            InvalidRequestError: The server refuses it; ``.error`` says why, such as
                ``min_interval_below_floor`` for one that fires too often.
        """

        if sum(value is not None for value in (cron, at, after)) != 1:
            raise TypeError("a schedule needs one of cron=, at= and after=")
        body = given(
            question=prompt,
            cron=cron,
            run_at=_stamp(at),
            timezone=timezone,
            max_fires=max_runs,
            until=_stamp(_zoned(until, timezone)),
            overlap_policy=overlap,
        )
        if after is not None:
            seconds = after.total_seconds() if isinstance(after, timedelta) else float(after)
            if seconds < 1:
                raise ValueError("after= must be at least one second")
            body["delay_s"] = round(seconds)
        path = f"/v1/sessions/{segment(session_id)}/schedules"
        return Schedule.model_validate(self._send("POST", path, body))

    def list(self, session_id: str | None = None) -> list[Schedule]:
        """The schedules of a conversation, or every one."""

        body = self._get("/v1/schedules", session_id=session_id)
        return [Schedule.model_validate(row) for row in body.get("schedules") or []]

    def runs(self, schedule: str | Schedule) -> builtins.list[ScheduleRun]:
        """The times it fired, the latest first."""

        body = self._get(f"/v1/schedules/{segment(_id(schedule))}/runs")
        return [ScheduleRun.model_validate(row) for row in body.get("runs") or []]

    def run_now(self, schedule: str | Schedule) -> Schedule:
        """Send its message now, beside the times it has."""

        body = self._send("POST", f"/v1/schedules/{segment(_id(schedule))}/run")
        return Schedule.model_validate(body["schedule"])

    def enable(self, schedule: str | Schedule) -> Schedule:
        """Let it fire again."""

        return self._set_enabled(schedule, True)

    def disable(self, schedule: str | Schedule) -> Schedule:
        """Keep it, without letting it fire."""

        return self._set_enabled(schedule, False)

    def delete(self, schedule: str | Schedule) -> None:
        """Remove it. A turn it started goes on."""

        self._send("DELETE", f"/v1/schedules/{segment(_id(schedule))}")

    def _set_enabled(self, schedule: str | Schedule, enabled: bool) -> Schedule:
        identity = _id(schedule)
        if isinstance(schedule, Schedule) and schedule.session_id:
            owner = schedule.session_id
        else:
            # The route is under the conversation; /runs says which one, or that it is gone.
            owner = str(self._get(f"/v1/schedules/{segment(identity)}/runs")["session_id"])
        path = f"/v1/sessions/{segment(owner)}/schedules/{segment(identity)}"
        return Schedule.model_validate(self._send("PATCH", path, {"enabled": enabled}))


def schedule(
    session: RunSession,
    prompt: str,
    *,
    cron: str | None = None,
    at: datetime | str | None = None,
    after: timedelta | float | None = None,
    timezone: str | None = None,
) -> Schedule:
    """Send ``prompt`` to a run's conversation later (``session.schedule(...)``).

    The arguments are those of :meth:`Schedules.add`.
    """

    return Schedules(session.client).add(
        session.id, prompt, cron=cron, at=at, after=after, timezone=timezone
    )


def _id(schedule: str | Schedule) -> str:
    return schedule if isinstance(schedule, str) else schedule.id


def _zoned(when: datetime | str | None, timezone: str | None) -> datetime | str | None:
    """``when`` in the schedule's zone: the server reads an end time without one as UTC."""

    if when is None or not timezone:
        return when
    parsed = datetime.fromisoformat(when) if isinstance(when, str) else when
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=ZoneInfo(timezone))


def _stamp(when: datetime | str | None) -> str | None:
    return when.isoformat() if isinstance(when, datetime) else when


__all__ = ["Schedule", "ScheduleRun", "Schedules", "schedule"]
