"""The ``browser.*`` configuration keys and the browser's typed errors."""

from __future__ import annotations

from typing import Any

from clio_agent import conf

__all__ = [
    "page_errors",
    "BACKENDS",
    "BrowserError",
    "action_timeout_s",
    "allow_unsandboxed",
    "backend",
    "cdp_url",
    "channel",
    "frame_quality",
    "frame_width",
    "granted_hosts",
    "idle_minutes",
    "max_pages",
    "person_window_s",
    "prepare_at_start",
    "profile",
    "runtime_wait_s",
]

BACKENDS = ("managed", "cdp")


class BrowserError(RuntimeError):
    """A browser call could not do what it was asked; ``reason`` is typed.

    The message starts with the reason, so a script's ``ToolError`` carries it too.
    """

    def __init__(self, reason: str, message: str, **detail: Any) -> None:
        super().__init__(f"{reason}: {message}")
        self.reason = reason
        self.message = message
        self.detail = detail


def backend() -> str:
    """``managed`` (CLIO launches Chromium) or ``cdp`` (a Chrome the person runs)."""
    value = conf.resolve("browser.backend", env="CLIO_BROWSER_BACKEND", default="managed")
    value = str(value or "managed").strip().lower()
    if value not in BACKENDS:
        raise ValueError(f"browser.backend must be one of {', '.join(BACKENDS)}, not {value!r}")
    return value


def profile() -> str:
    """The profile name; one profile is one Chromium shared by every session."""
    value = str(conf.resolve("browser.profile", env="CLIO_BROWSER_PROFILE", default="default"))
    name = value.strip() or "default"
    if not name.replace("-", "").replace("_", "").isalnum():
        raise ValueError(f"browser.profile must be letters, digits, - or _, not {name!r}")
    return name


def cdp_url() -> str:
    """The DevTools endpoint of the person's Chrome for the ``cdp`` backend."""
    return str(conf.resolve("browser.cdp_url", env="CLIO_BROWSER_CDP_URL", default="") or "")


#: The browsers the managed backend can run: CLIO's own Chromium, or the person's installed
#: Chrome or Edge (on a profile CLIO owns; the default profile cannot be automated).
CHANNELS = ("chromium", "chrome", "msedge")


def channel() -> str:
    """Which browser the managed backend launches."""
    value = (
        str(conf.resolve("browser.channel", env="CLIO_BROWSER_CHANNEL", default="chromium") or "")
        .strip()
        .lower()
        or "chromium"
    )
    if value not in CHANNELS:
        raise ValueError(f"browser.channel is one of {', '.join(CHANNELS)}, not {value!r}")
    return value


#: Seconds a browser's start waits for a download that began after the action saw the
#: browser ready (:func:`clio_agent.runtime.managed_runtimes.wait` did the waiting).
RUNTIME_WAIT_S = 15.0


def action_timeout_s() -> float | None:
    """An operator's limit on one browser action, or ``None`` (the default): no limit.

    An action runs until it finishes or the turn is stopped. Time spent waiting for the
    person's answer to a site question never counts against a configured limit.
    """
    value = conf.resolve(
        "browser.action_timeout_s",
        env="CLIO_BROWSER_ACTION_TIMEOUT_S",
        default=0.0,
        cast=conf.as_float,
    )
    if value < 0:
        raise ValueError(f"browser.action_timeout_s must be 0 (no limit) or more, not {value}")
    return value or None


def runtime_wait_s() -> float:
    """Seconds the start of a browser waits for a download (see :data:`RUNTIME_WAIT_S`)."""
    limit = action_timeout_s()
    return RUNTIME_WAIT_S if limit is None else limit / 2


def prepare_at_start() -> bool:
    """Whether CLIO's Chromium is downloaded when an agent with the browser is loaded (default
    on), not when a page is first opened."""
    return conf.resolve(
        "browser.prepare_at_start",
        env="CLIO_BROWSER_PREPARE_AT_START",
        default=True,
        cast=conf.as_bool,
    )


def max_pages() -> int:
    """Pages open at once across the server."""
    value = conf.resolve(
        "browser.max_pages", env="CLIO_BROWSER_MAX_PAGES", default=12, cast=conf.as_int
    )
    if value < 1:
        raise ValueError(f"browser.max_pages must be at least 1, not {value}")
    return value


def idle_minutes() -> float:
    """Minutes a profile's browser stays open with no pages before it closes."""
    return conf.resolve(
        "browser.idle_minutes", env="CLIO_BROWSER_IDLE_MINUTES", default=30.0, cast=conf.as_float
    )


def allow_unsandboxed() -> bool:
    """Whether Chromium may run with its sandbox off when the sandbox cannot start."""
    return conf.resolve(
        "browser.allow_unsandboxed",
        env="CLIO_BROWSER_ALLOW_UNSANDBOXED",
        default=False,
        cast=conf.as_bool,
    )


def granted_hosts() -> frozenset[str]:
    """Host patterns the deployment grants to every session (``*.example.org`` works)."""
    empty: list[str] = []
    raw = conf.resolve(
        "browser.granted_hosts", env="CLIO_BROWSER_GRANTED_HOSTS", default=empty, cast=conf.as_csv
    )
    return frozenset(h.strip().lower() for h in raw if h.strip())


def person_window_s() -> float:
    """Seconds after the person's input in which a navigation counts as theirs."""
    return conf.resolve(
        "browser.person_window_s",
        env="CLIO_BROWSER_PERSON_WINDOW_S",
        default=2.0,
        cast=conf.as_float,
    )


def frame_quality() -> int:
    """JPEG quality (1-100) of the live view's frames."""
    value = conf.resolve(
        "browser.frame_quality", env="CLIO_BROWSER_FRAME_QUALITY", default=85, cast=conf.as_int
    )
    if not 1 <= value <= 100:
        raise ValueError(f"browser.frame_quality must be 1 to 100, not {value}")
    return value


def frame_width() -> int:
    """Width in pixels of the live view's frames; the height keeps the page's aspect."""
    value = conf.resolve(
        "browser.frame_width", env="CLIO_BROWSER_FRAME_WIDTH", default=2560, cast=conf.as_int
    )
    if value < 320:
        raise ValueError(f"browser.frame_width must be at least 320, not {value}")
    return value


def device_scale_factor() -> float:
    """Default device pixel ratio (1.0-3.0) for headless browser pages before a viewer reports its scale."""
    value = conf.resolve(
        "browser.device_scale_factor",
        env="CLIO_BROWSER_DEVICE_SCALE_FACTOR",
        default=2.0,
        cast=conf.as_float,
    )
    if not 1.0 <= value <= 3.0:
        raise ValueError(f"browser.device_scale_factor must be 1.0 to 3.0, not {value}")
    return value


def errors(*more: type[BaseException]) -> tuple[type[BaseException], ...]:
    """``more`` and Playwright's error class, as one ``except`` tuple."""
    return (*more, *page_errors())


def page_errors() -> tuple[type[BaseException], ...]:
    """Playwright's error class, which a closed page or browser raises (``TargetClosedError``
    among them). Resolved when a handler needs it, so importing CLIO never loads Playwright."""
    try:
        from playwright.async_api import Error  # noqa: PLC0415
    except ImportError:
        return ()
    return (Error,)
