"""A conversation is named after the first thing the person asked.

Clients create a conversation before its first message with a placeholder
title ("New conversation" in Desktop and Web). Nothing replaced it, so every
conversation in the list kept that name. When a person's message is accepted
while the title is still a placeholder, the server derives a short title from
that message immediately, persists it and publishes ``session.updated`` so
every client's list follows.

When the first message is long enough that a first-line cut makes a poor name
and ``sessions.fast_auto_title`` is on (the default), a parallel background
task asks the configured provider's cheapest or fast model for a short
descriptive name in the same language and replaces the immediate title when it
arrives. A title the person chose — including one set while generation was in
flight — is never replaced (compare-before-write).
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import TYPE_CHECKING, Any

from clio_agent import conf
from clio_agent.gact.events import Event
from clio_agent.gact.off_loop import join_off_loop, run_off_loop
from clio_agent.gact.types import Session

if TYPE_CHECKING:  # pragma: no cover
    from fastapi import FastAPI

    from clio_agent.gact.fleet.entries import FleetEntry

logger = logging.getLogger(__name__)

TITLE_MAX_CHARS = 60
FAST_TITLE_MIN_CHARS = 120
FAST_TITLE_HEAD_CHARS = 1200
FAST_TITLE_TAIL_CHARS = 600
FAST_TITLE_TIMEOUT_S = 15.0
FAST_TITLE_BRINGUP_YIELD_S = 2.5
FAST_TITLE_DISPATCH_GRACE_S = 0.25

_PLACEHOLDER_TITLES = frozenset({"", "new conversation", "untitled session", "untitled"})
_WHITESPACE = re.compile(r"\s+")
_LEADING_MARKUP = re.compile(r"^(?:[#>*\-+]+\s*|\d+[.)]\s+)+")
_LEADING_LABEL = re.compile(r"^(?:title|session\s+name|conversation\s+title)\s*:\s*", re.IGNORECASE)
_SURROUNDING_QUOTES = "\"'`«»“”‘’"
_TRAILING_PUNCT = " .!?:;,-—–…\"'`"
_FAST_MODEL_TOKENS = (
    "mini",
    "haiku",
    "flash",
    "nano",
    "lite",
    "small",
    "fast",
    "micro",
    "tiny",
)


_SESSION_TITLE_SIGNATURE: Any = None


def _session_title_signature() -> Any:
    """Build the DSPy signature lazily so importing this module does not load DSPy at boot."""
    global _SESSION_TITLE_SIGNATURE  # noqa: PLW0603
    if _SESSION_TITLE_SIGNATURE is None:
        import dspy  # noqa: PLC0415

        class _SessionTitleSignature(dspy.Signature):
            """Write a short, descriptive title for a new conversation from its first message.

            Use 3 to 6 words in the exact same language as the message. Output only the
            title: no quotes, no prefix, no markdown, and no trailing punctuation.
            """

            message_excerpt: str = dspy.InputField(
                desc="Bounded excerpt of the person's first message."
            )
            title: str = dspy.OutputField(
                desc="Short descriptive title (3-6 words) in the message's language, plain text."
            )

        _SESSION_TITLE_SIGNATURE = _SessionTitleSignature
    return _SESSION_TITLE_SIGNATURE


def fast_auto_title_enabled() -> bool:
    """Whether parallel fast-model naming is enabled for long first messages."""
    return bool(
        conf.resolve(
            "sessions.fast_auto_title",
            env="CLIO_SESSIONS_FAST_AUTO_TITLE",
            default=True,
            cast=conf.as_bool,
        )
    )


def is_placeholder_title(title: str, session_id: str) -> bool:
    """Whether ``title`` is a client or server default rather than a chosen name."""
    folded = _WHITESPACE.sub(" ", title).strip().casefold()
    return folded in _PLACEHOLDER_TITLES or folded == f"session {session_id[-6:]}".casefold()


def derive_title(text: str) -> str:
    """The first meaningful line of ``text``, collapsed and cut at a word boundary."""
    line = next(
        (
            cleaned
            for raw in text.splitlines()
            if (cleaned := _LEADING_MARKUP.sub("", _WHITESPACE.sub(" ", raw).strip()))
        ),
        "",
    )
    if len(line) <= TITLE_MAX_CHARS:
        return line
    cut = line[: TITLE_MAX_CHARS - 1]
    space = cut.rfind(" ")
    if space >= TITLE_MAX_CHARS // 2:
        cut = cut[:space]
    return cut.rstrip(" ,;:.-") + "…"


def excerpt_for_title(text: str) -> str:
    """Bound a long prompt to its head and tail so huge pastes stay cheap and fast."""
    stripped = text.strip()
    if len(stripped) <= FAST_TITLE_HEAD_CHARS + FAST_TITLE_TAIL_CHARS + 32:
        return stripped
    head = stripped[:FAST_TITLE_HEAD_CHARS].rstrip()
    tail = stripped[-FAST_TITLE_TAIL_CHARS:].lstrip()
    return f"{head}\n[...]\n{tail}"


def clean_generated_title(raw: str) -> str:
    """Normalize a model-generated title: one line, no quotes, no trailing punctuation."""
    line = next(
        (cleaned for part in raw.splitlines() if (cleaned := _WHITESPACE.sub(" ", part).strip())),
        "",
    )
    if not line:
        return ""
    line = _LEADING_MARKUP.sub("", line).strip()
    line = _LEADING_LABEL.sub("", line).strip()
    line = line.strip(_SURROUNDING_QUOTES).strip()
    line = line.rstrip(_TRAILING_PUNCT).strip(_SURROUNDING_QUOTES).strip()
    if not line:
        return ""
    if len(line) <= TITLE_MAX_CHARS:
        return line
    cut = line[:TITLE_MAX_CHARS]
    space = cut.rfind(" ")
    if space >= TITLE_MAX_CHARS // 2:
        cut = cut[:space]
    return cut.rstrip(_TRAILING_PUNCT)


def _entry_cost(entry: "FleetEntry") -> float | None:
    """Combined per-1M token price when the catalog reports numeric pricing, else ``None``."""
    price = entry.price if isinstance(entry.price, dict) else {}
    totals: list[float] = []
    for side in ("input", "output"):
        row = price.get(side)
        if not isinstance(row, dict):
            continue
        per_1m = row.get("per_1m")
        if isinstance(per_1m, (int, float)) and not isinstance(per_1m, bool) and per_1m >= 0:
            totals.append(float(per_1m))
    return sum(totals) if totals else None


def _matches_fast_token(model_id: str) -> bool:
    folded = model_id.casefold()
    return any(token in folded for token in _FAST_MODEL_TOKENS)


def pick_fast_title_model(entries: list["FleetEntry"], account: str) -> tuple[str, str] | None:
    """Choose the cheapest or fast available model on ``account``, or ``None``.

    Never hardcodes a vendor or model id: uses the provider's declared
    ``fast_model_family``, then catalog pricing, then generic fast-tier name
    tokens from that provider's own available model list.
    """
    available = [e for e in entries if e.account == account and e.available]
    if not available:
        return None

    from clio_agent.gact.fleet.entries import account_provider  # noqa: PLC0415

    provider = account_provider(account)
    family = str(getattr(provider, "fast_model_family", "") or "").casefold()
    if family:
        family_matches = [e for e in available if family in e.model.casefold()]
        if family_matches:
            priced = [
                (cost, i, e)
                for i, e in enumerate(family_matches)
                if (cost := _entry_cost(e)) is not None
            ]
            chosen = (
                min(priced, key=lambda item: (item[0], item[1]))[2] if priced else family_matches[0]
            )
            return chosen.account, chosen.model

    priced_all = [
        (cost, i, e) for i, e in enumerate(available) if (cost := _entry_cost(e)) is not None
    ]
    if len(priced_all) >= 2:
        chosen = min(priced_all, key=lambda item: (item[0], item[1]))[2]
        return chosen.account, chosen.model

    token_matches = [e for e in available if _matches_fast_token(e.model)]
    if token_matches:
        chosen = token_matches[0]
        return chosen.account, chosen.model

    return None


def _session_provider_id(app: "FastAPI", session_id: str) -> str:
    session = app.state.sessions.get(session_id)
    if session is not None and isinstance(session.model, dict):
        pid = str(session.model.get("provider_id") or "").strip()
        if pid:
            return pid
    from clio_agent.gact.providers.config import _active_lm_model_ref  # noqa: PLC0415

    return str(_active_lm_model_ref(app).get("provider_id") or "").strip()


def _resolve_cached_fast_title_model(
    app: "FastAPI", session_id: str
) -> tuple[str, tuple[str, str] | None, bool]:
    """Read fleet config and cached catalog entries off the event loop.

    Returns ``(account, choice, has_provider_entries)``.
    """
    from clio_agent.gact.fleet.child_model import fleet_entries  # noqa: PLC0415
    from clio_agent.gact.fleet.fast_model import configured_fast  # noqa: PLC0415

    explicit = configured_fast()
    if explicit and explicit.get("provider_id") and explicit.get("model_id"):
        return "", (str(explicit["provider_id"]), str(explicit["model_id"])), True

    account = _session_provider_id(app, session_id)
    if not account:
        return "", None, False

    entries = fleet_entries(app, needed=False)
    choice = pick_fast_title_model(entries, account)
    has_provider_entries = any(e.account == account and e.available for e in entries)
    return account, choice, has_provider_entries


async def resolve_fast_title_model(app: "FastAPI", session_id: str) -> tuple[str, str] | None:
    """Resolve ``(provider_id, model_id)`` for fast naming, or ``None`` if unavailable."""
    from clio_agent.gact.fleet.entries import project_fleet  # noqa: PLC0415

    account, choice, has_provider_entries = await run_off_loop(
        _resolve_cached_fast_title_model, app, session_id
    )
    if choice is not None:
        return choice
    if not account:
        logger.info(
            "session fast-title skipped reason=session_auto_title_no_provider session_id=%s",
            session_id,
        )
        return None

    if not has_provider_entries:
        from clio_agent.gact.provider_catalog_snapshot import read_catalog  # noqa: PLC0415

        try:
            catalog = await asyncio.wait_for(
                read_catalog(app, provider_id=account),
                timeout=FAST_TITLE_TIMEOUT_S,
            )
            entries = await run_off_loop(lambda: project_fleet(catalog)[1])
            choice = pick_fast_title_model(entries, account)
        except (TimeoutError, OSError, ValueError) as exc:
            logger.warning(
                "session fast-title skipped reason=session_auto_title_catalog_failed "
                "session_id=%s provider=%s error=%r",
                session_id,
                account,
                exc,
            )
            return None

    if choice is None:
        logger.info(
            "session fast-title skipped reason=session_auto_title_no_fast_model "
            "session_id=%s provider=%s",
            session_id,
            account,
        )
    return choice


def _generate_title_sync(provider_id: str, model_id: str, excerpt: str) -> str:
    """Run one isolated off-turn DSPy Predict call to name the conversation."""
    import dspy  # noqa: PLC0415

    from clio_agent.gact.fleet_settings import model_route  # noqa: PLC0415

    lm, adapter = model_route(provider_id, model_id)
    predict = dspy.Predict(_session_title_signature())
    ctx: dict[str, Any] = {"lm": lm}
    if adapter is not None:
        ctx["adapter"] = adapter
    with dspy.context(**ctx):
        result = predict(message_excerpt=excerpt)
    return str(getattr(result, "title", "") or "")


def _publish_session_updated(app: "FastAPI", session_id: str, updated: Any) -> None:
    app.state.bus.publish(
        Event(
            type="session.updated",
            session_id=session_id,
            payload=Session(**updated.to_wire()).model_dump(exclude_none=True),
        )
    )


def _apply_generated_title(
    app: "FastAPI", session_id: str, expected_title: str, generated_title: str
) -> bool:
    updated = app.state.sessions.update(
        session_id,
        title=generated_title,
        expected_title=expected_title,
    )
    if updated is None:
        return False
    _publish_session_updated(app, session_id, updated)
    return True


async def _yield_for_turn_bringup(app: "FastAPI", session_id: str) -> None:
    """Let the main turn finish local bring-up and dispatch its LM request first.

    Running fast-title's config/catalog resolution, DSPy call, and provider
    session open on top of the main turn's local bring-up contends for the
    Python GIL, worker threads, and provider subprocess startup. Yielding until
    ``finish_bringup`` (with a small bounded ceiling) lets the main turn put its
    prompt on the wire uncontested while fast-title still finishes in parallel
    during the remote model's time-to-first-token wait.
    """
    from clio_agent.gact.runtime import bringup_timing  # noqa: PLC0415

    deadline = time.monotonic() + FAST_TITLE_BRINGUP_YIELD_S
    # Yield briefly so the HTTP 202 response flushes and ``begin_turn`` opens the timer.
    await asyncio.sleep(0.05)
    while time.monotonic() < deadline:
        timer = bringup_timing.timer_for_session(app, session_id)
        finished = getattr(timer, "is_finished", None)
        if finished is None or (finished() if callable(finished) else bool(finished)):
            break
        await asyncio.sleep(0.05)
    remaining = deadline - time.monotonic()
    if remaining > 0:
        await asyncio.sleep(min(FAST_TITLE_DISPATCH_GRACE_S, remaining))


async def _run_fast_title(app: "FastAPI", session_id: str, text: str, immediate_title: str) -> None:
    from clio_agent.gact.fleet_settings import ModelRouteUnavailable  # noqa: PLC0415

    await _yield_for_turn_bringup(app, session_id)
    started = time.monotonic()
    choice = await resolve_fast_title_model(app, session_id)
    if choice is None:
        return
    provider_id, model_id = choice
    excerpt = excerpt_for_title(text)
    try:
        raw = await asyncio.wait_for(
            run_off_loop(_generate_title_sync, provider_id, model_id, excerpt),
            timeout=FAST_TITLE_TIMEOUT_S,
        )
    except TimeoutError:
        logger.warning(
            "session fast-title skipped reason=session_auto_title_timeout "
            "session_id=%s provider=%s model=%s timeout_s=%.1f",
            session_id,
            provider_id,
            model_id,
            FAST_TITLE_TIMEOUT_S,
        )
        return
    except ModelRouteUnavailable as exc:
        logger.warning(
            "session fast-title skipped reason=session_auto_title_route_unavailable "
            "session_id=%s provider=%s model=%s error=%r",
            session_id,
            provider_id,
            model_id,
            exc,
        )
        return
    except Exception as exc:  # noqa: BLE001 - title failure must never surface in conversation
        logger.warning(
            "session fast-title skipped reason=session_auto_title_failed "
            "session_id=%s provider=%s model=%s error=%r",
            session_id,
            provider_id,
            model_id,
            exc,
        )
        return

    generated = clean_generated_title(raw)
    if not generated:
        logger.info(
            "session fast-title skipped reason=session_auto_title_empty "
            "session_id=%s provider=%s model=%s",
            session_id,
            provider_id,
            model_id,
        )
        return
    if generated == immediate_title:
        logger.debug(
            "session fast-title unchanged reason=session_auto_title_unchanged "
            "session_id=%s provider=%s model=%s",
            session_id,
            provider_id,
            model_id,
        )
        return

    try:
        applied = await join_off_loop(
            _apply_generated_title, app, session_id, immediate_title, generated
        )
    except (OSError, ValueError) as exc:
        logger.warning(
            "session fast-title skipped reason=session_auto_title_write_failed "
            "session_id=%s error=%r",
            session_id,
            exc,
        )
        return

    elapsed_ms = int((time.monotonic() - started) * 1000)
    if not applied:
        logger.info(
            "session fast-title skipped reason=session_auto_title_superseded "
            "session_id=%s provider=%s model=%s elapsed_ms=%d",
            session_id,
            provider_id,
            model_id,
            elapsed_ms,
        )
        return
    logger.info(
        "session fast-title applied reason=session_auto_title_updated "
        "session_id=%s provider=%s model=%s elapsed_ms=%d title=%r",
        session_id,
        provider_id,
        model_id,
        elapsed_ms,
        generated,
    )


def schedule_fast_title(
    app: "FastAPI", session_id: str, text: str, immediate_title: str
) -> asyncio.Task[None] | None:
    """Fire-and-forget parallel fast-model naming when enabled and ``text`` is long enough."""
    if not fast_auto_title_enabled():
        logger.debug(
            "session fast-title skipped reason=session_auto_title_disabled session_id=%s",
            session_id,
        )
        return None
    if len(text.strip()) < FAST_TITLE_MIN_CHARS:
        logger.debug(
            "session fast-title skipped reason=session_auto_title_below_threshold "
            "session_id=%s chars=%d threshold=%d",
            session_id,
            len(text.strip()),
            FAST_TITLE_MIN_CHARS,
        )
        return None
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return None
    tasks: set[asyncio.Task[None]] | None = getattr(app.state, "_fast_title_tasks", None)
    if tasks is None:
        tasks = set()
        app.state._fast_title_tasks = tasks  # noqa: SLF001
    task = loop.create_task(
        _run_fast_title(app, session_id, text, immediate_title),
        name=f"fast-title:{session_id}",
    )
    tasks.add(task)
    task.add_done_callback(tasks.discard)
    return task


def title_from_first_message(app: "FastAPI", session_id: str, text: str) -> str | None:
    """Name a placeholder-titled conversation after an accepted human message.

    Returns the immediate title when written, or ``None`` when skipped. A storage
    or validation failure is logged rather than raised: naming is presentation,
    and the message is already accepted.
    """
    try:
        session = app.state.sessions.get(session_id)
        if session is None or session.parent_session_id:
            return None
        if not is_placeholder_title(str(session.title or ""), session_id):
            return None
        title = derive_title(text)
        if not title:
            return None
        updated = app.state.sessions.update(session_id, title=title)
        if updated is None:
            return None
        _publish_session_updated(app, session_id, updated)
        return title
    except (OSError, ValueError) as exc:
        logger.warning(
            "session auto-title skipped reason=session_auto_title_failed session_id=%s error=%r",
            session_id,
            exc,
        )
        return None


__all__ = [
    "FAST_TITLE_HEAD_CHARS",
    "FAST_TITLE_MIN_CHARS",
    "FAST_TITLE_TAIL_CHARS",
    "FAST_TITLE_TIMEOUT_S",
    "TITLE_MAX_CHARS",
    "clean_generated_title",
    "derive_title",
    "excerpt_for_title",
    "fast_auto_title_enabled",
    "is_placeholder_title",
    "pick_fast_title_model",
    "resolve_fast_title_model",
    "schedule_fast_title",
    "title_from_first_message",
]
