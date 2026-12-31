"""Show a plugin's page in CLIO's own browser, from a tool of the agent, and say what is on it.

Two tools do: ``try_plugin_page`` before the person is asked about a plugin
(:mod:`clio_agent.gact.builder.try_page`), and ``look_at_view`` for a view that is not on the
person's screen (:mod:`.background_look`). Both show it as :mod:`.trial` does, for as long as it
takes, and end the browser when the turn is stopped.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any, Literal

from clio_agent.gact.views.trial import Step, Trial, TrialHost, try_page

if TYPE_CHECKING:
    from clio_agent.gact.views.openings import OpenView

__all__ = ["HEIGHT", "WIDTH", "NotShown", "show_page", "told_lines"]

#: The size of a page in the app's workbench, in CSS pixels.
WIDTH, HEIGHT = 800, 600
#: One page, in every look and with every step, may take this long.
_LIMIT_S = 120.0

type Opened = Callable[[], Awaitable[tuple["OpenView", bool]]]


class NotShown(Exception):
    """Why a page is not shown; ``reason`` is the typed cause."""

    def __init__(self, reason: str, message: str, **details: Any) -> None:
        super().__init__(message)
        self.reason = reason
        self.details = details


def show_page(
    app: Any,
    opened: Opened,
    *,
    answers: Mapping[str, Any],
    steps: Sequence[Step] = (),
    themes: Sequence[Literal["light", "dark"]],
    size: tuple[int, int] = (WIDTH, HEIGHT),
    looking: bool = False,
) -> tuple[OpenView, list[Trial]]:
    """Show a page in each look, take the steps, and give what is there then.

    Args:
        app: The app.
        opened: Gives the view, and whether its version was accepted, so that it may run.
        answers: What its data functions and tools give, by name.
        steps: What to do on it before the picture.
        themes: The looks.
        size: In CSS pixels.
        looking: It is only looked at, with nothing the caller could give.

    Raises:
        NotShown: With the typed cause.
    """

    from clio_agent.gact.browser.settings import errors  # noqa: PLC0415
    from clio_agent.gact.documents.html_render import HtmlRenderError  # noqa: PLC0415
    from clio_agent.runtime import managed_runtimes  # noqa: PLC0415
    from clio_agent.runtime.fresh_loop import run_in_new_loop  # noqa: PLC0415

    async def shown() -> tuple[OpenView, list[Trial]]:
        from clio_agent.gact.documents.browser_pdf import offline_browser  # noqa: PLC0415

        view, accepted = await opened()
        trials = []
        async with offline_browser() as browser:
            for theme in themes:
                host = TrialHost(app, view, theme, answers, runs=accepted, looking=looking)
                trials.append(await try_page(browser, host, view, steps, size))
        return view, trials

    # The browser may still be on its way: this waits for it, as browser_open does.
    if (missing := managed_runtimes.wait("chromium")) is not None:
        raise NotShown(str(missing["reason"]), str(missing["message"]))
    try:
        return run_in_new_loop(_watched(shown()))
    except HtmlRenderError as exc:
        raise NotShown(exc.code, str(exc)) from exc
    except errors(TimeoutError) as exc:
        why = (str(exc) or "it did not answer").splitlines()[0].rstrip(".")
        raise NotShown(
            "page_not_shown",
            f"The browser could not show the page: {why}. Does a script never end?",
        ) from exc


async def _watched[T](work: Awaitable[T]) -> T:
    """Await ``work``, and end it when the turn is stopped or the time is over."""

    from clio_agent.runtime.cancellation import cancellation_requested  # noqa: PLC0415

    task = asyncio.ensure_future(work)
    ends = asyncio.get_running_loop().time() + _LIMIT_S
    try:
        while not task.done():
            await asyncio.wait({task}, timeout=0.25)
            if cancellation_requested():
                raise NotShown("cancelled", "The turn was stopped.")
            if not task.done() and asyncio.get_running_loop().time() > ends:
                raise NotShown(
                    "timed_out", f"The page was not shown within {_LIMIT_S:.0f} seconds."
                )
        return task.result()
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


def told_lines(facts: Mapping[str, Any]) -> list[str]:
    """What a page said and what went wrong in it, as the model reads it beside the picture."""

    lines = []
    if not facts["ready"]:
        lines.append("It never said it had drawn: after its first drawing it calls view.ready().")
    for label, key in (
        ("Errors", "errors"),
        ("Asked for and did not get", "failed_requests"),
        ("view.state, which the agent reads", "state"),
        ("Asked of CLIO, and only written down here", "asked"),
    ):
        if rows := facts[key]:
            lines += [f"{label}:", *(f"- {row}" for row in rows)]
    if not facts["errors"] and not facts["failed_requests"]:
        lines.append("Its scripts gave no error and every file it asked for was there.")
    if facts["text"]:
        lines.append(f"Its words: {facts['text']}")
    return lines
