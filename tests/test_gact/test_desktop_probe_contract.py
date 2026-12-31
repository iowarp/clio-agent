"""The desktop fact: what the probe's lines say for each system, and what a connector
that needs a desktop does with it. Samples are lines as the probe fragments print them;
the Windows interactive one was recorded on a Windows 11 machine."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from clio_agent.connectors import desktop_availability as availability
from clio_agent.connectors import desktop_session
from clio_agent.connectors.entries import Catalog, Entry, load_folder
from clio_agent.gact.infrastructure.desktop_probe import (
    LocalDesktop,
    parse_desktop_lines,
    read_local,
)
from clio_agent.gact.infrastructure.models import DesktopFact, TargetFacts

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "connectors"
SESSION_2 = (
    "clio-desktop|session|2|Type={type} Class=user State=active Remote=no Display={display} "
)

SAMPLES: dict[str, tuple[str, DesktopFact | None]] = {
    "linux x11": (
        "clio-desktop|linux|ok\n"
        + SESSION_2.format(type="x11", display=":0")
        + "\nclio-desktop|x11|0|1\nclio-desktop|own|:0|\n",
        DesktopFact(kind="x11", reachable=True),
    ),
    "linux x11 over ssh (own display unset)": (
        "clio-desktop|linux|ok\n"
        + SESSION_2.format(type="x11", display=":1")
        + "\nclio-desktop|x11|1|1\nclio-desktop|own||\n",
        DesktopFact(kind="x11", reachable=True),
    ),
    "linux wayland": (
        "clio-desktop|linux|ok\n"
        + SESSION_2.format(type="wayland", display="")
        + "\nclio-desktop|x11|0|1\nclio-desktop|wayland|wayland-0\nclio-desktop|own||\n",
        DesktopFact(kind="wayland", reachable=True),
    ),
    "linux session without a live socket": (
        "clio-desktop|linux|ok\n" + SESSION_2.format(type="x11", display=":0") + "\n"
        "clio-desktop|own||\n",
        DesktopFact(kind="x11", reachable=False),
    ),
    "linux no session": (
        "clio-desktop|linux|missing\nclio-desktop|own||\n",
        DesktopFact(kind="none", reachable=False),
    ),
    "linux xvfb with no logind session": (
        "clio-desktop|linux|ok\nclio-desktop|x11|99|1\nclio-desktop|own|:99|\n",
        DesktopFact(kind="x11", reachable=True),
    ),
    "linux another user's X socket is not ours": (
        "clio-desktop|linux|ok\nclio-desktop|x11|0|0\nclio-desktop|own||\n",
        DesktopFact(kind="none", reachable=False),
    ),
    "linux loginctl failed and nothing else found": (
        "clio-desktop|linux|failed\nclio-desktop|own||\n",
        None,
    ),
    "windows interactive (recorded)": (
        "clio-desktop|windows|1|1|1\n",
        DesktopFact(kind="windows", reachable=True),
    ),
    "windows over ssh (session 0)": (
        "clio-desktop|windows|0|0|1\n",
        DesktopFact(kind="windows", reachable=False),
    ),
    "windows nobody signed in": (
        "clio-desktop|windows|0|0|0\n",
        DesktopFact(kind="none", reachable=False),
    ),
    "windows unreadable": ("clio-desktop|unread|windows_session_unreadable\n", None),
    "macos gui session": (
        "clio-desktop|macos|Aqua|jaime\n",
        DesktopFact(kind="macos", reachable=True),
    ),
    "macos over ssh": (
        "clio-desktop|macos|Background|jaime\n",
        DesktopFact(kind="macos", reachable=False),
    ),
    "macos nobody signed in": (
        "clio-desktop|macos|System|root\n",
        DesktopFact(kind="none", reachable=False),
    ),
    "a probe that printed nothing": ("Linux|x86_64|none|0|0|1\n", None),
}


@pytest.mark.parametrize("name", list(SAMPLES))
def test_the_probe_lines_read_as_a_desktop_fact(name: str) -> None:
    lines, expected = SAMPLES[name]
    assert parse_desktop_lines(lines) == expected


def test_the_fact_reaches_the_target_facts_wire() -> None:
    facts = TargetFacts(
        target_id="t",
        label="t",
        os="linux",
        arch="x86_64",
        desktop=parse_desktop_lines(SAMPLES["linux wayland"][0]),
    )
    assert facts.model_dump()["desktop"] == {"kind": "wayland", "reachable": True}
    assert (
        TargetFacts(target_id="t", label="t", os="unknown", arch="unknown").model_dump()["desktop"]
        is None
    )


def test_this_computer_reads_a_desktop_fact() -> None:
    fact = read_local().fact
    if sys.platform == "win32":
        assert fact is not None
        assert fact.kind in {"windows", "none"}


def _fixture(entry_id: str) -> Entry:
    catalog = Catalog()
    load_folder(FIXTURES, catalog)
    return catalog.entries[entry_id]


AVAILABILITY = [
    # (sample, fixture-desktop-any, fixture-desktop-wayland)
    ("linux x11", None, "desktop_kind_not_supported"),
    ("linux wayland", None, None),
    ("linux session without a live socket", "desktop_not_reachable", "desktop_kind_not_supported"),
    ("linux no session", "no_desktop_session", "no_desktop_session"),
    ("linux loginctl failed and nothing else found", "desktop_unreadable", "desktop_unreadable"),
    ("windows interactive (recorded)", None, "desktop_kind_not_supported"),
    ("windows over ssh (session 0)", "desktop_not_reachable", "desktop_kind_not_supported"),
    ("macos gui session", None, "desktop_kind_not_supported"),
    ("macos over ssh", "desktop_not_reachable", "desktop_kind_not_supported"),
]


@pytest.mark.parametrize(("name", "any_kind", "wayland_only"), AVAILABILITY)
def test_a_connector_is_available_where_the_desktop_fits(
    name: str, any_kind: str | None, wayland_only: str | None
) -> None:
    fact = parse_desktop_lines(SAMPLES[name][0])
    for entry_id, reason in (
        ("fixture-desktop-any", any_kind),
        ("fixture-desktop-wayland", wayland_only),
    ):
        why = availability.decide(_fixture(entry_id), fact)
        assert (why.reason if why else None) == reason
        if why:
            assert why.reason in availability.REASONS
            assert why.message
            refusal = availability.offer_refusal(_fixture(entry_id), why)
            assert refusal["refusal"] == "connector_not_available_on_this_computer"
            assert refusal["reason"] == why.reason
            assert refusal["supports"] == list(_fixture(entry_id).desktop)
            assert refusal["desktop"] == (
                {"kind": fact.kind, "reachable": fact.reachable} if fact else None
            )


def test_the_words_name_the_kinds() -> None:
    why = availability.decide(
        _fixture("fixture-desktop-wayland"), DesktopFact(kind="x11", reachable=True)
    )
    assert why is not None
    assert why.message == "This computer runs an X11 session, and this connector works on Wayland."
    both = availability.decide(
        _fixture("fixture-desktop-wayland"), DesktopFact(kind="none", reachable=False)
    )
    assert both is not None
    assert both.message == "This computer has no desktop session."


def test_a_connector_without_desktop_is_always_available() -> None:
    plain = _fixture("fixture-plain")
    assert availability.decide(plain, DesktopFact(kind="none", reachable=False)) is None
    assert availability.decide(plain, None) is None


class _Session:
    def variables(self) -> dict[str, str]:
        return {
            "DISPLAY": ":1",
            "XAUTHORITY": "/home/a/.Xauthority",
            "XDG_RUNTIME_DIR": "/run/user/1000",
        }


def test_a_desktop_server_gets_only_the_variables_it_lacks(monkeypatch: pytest.MonkeyPatch) -> None:
    catalog = Catalog()
    load_folder(FIXTURES, catalog)
    monkeypatch.setattr(desktop_session.state, "all_entries", lambda: dict(catalog.entries))
    monkeypatch.setattr(desktop_session, "local_desktop", lambda: _Session())
    # The server's own session comes first: this test is about what the probe adds.
    for key in desktop_session.SESSION_VARIABLES:
        monkeypatch.delenv(key, raising=False)
    env = {"DISPLAY": ":7"}
    desktop_session.with_desktop_session("fixture-desktop-any", env)
    assert env == {
        "DISPLAY": ":7",
        "XAUTHORITY": "/home/a/.Xauthority",
        "XDG_RUNTIME_DIR": "/run/user/1000",
    }
    other: dict[str, str] = {}
    desktop_session.with_desktop_session("fixture-plain", other)
    desktop_session.with_desktop_session("", other)
    assert other == {}


def test_a_local_desktop_outside_the_session_adds_nothing() -> None:
    assert LocalDesktop(DesktopFact(kind="windows", reachable=True)).variables() == {}
    assert LocalDesktop(None).variables() == {}
