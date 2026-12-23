"""The connector catalog boundary: every shipped and fixture entry validates, and the
``desktop`` field is part of the entry's schema and data."""

from __future__ import annotations

from pathlib import Path

import pytest

from clio_agent.connectors import entries
from clio_agent.connectors.entries import Catalog, entry_from_raw, load_folder, validate_entry

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "connectors"


def _entry(**changes: object) -> dict[str, object]:
    raw: dict[str, object] = {
        "id": "sample",
        "name": "Sample",
        "description": "A sample",
        "server": {"command": "sample"},
    }
    raw.update(changes)
    return raw


@pytest.mark.parametrize("folder", [entries.shipped_dir(), FIXTURES], ids=["shipped", "fixtures"])
def test_every_entry_of_a_catalog_folder_validates(folder: Path) -> None:
    catalog = Catalog()
    load_folder(folder, catalog)
    assert [item.to_dict() for item in catalog.diagnostics] == []
    assert catalog.entries


def test_every_shipped_clio_kit_connector_names_a_server_the_locked_clio_kit_ships() -> None:
    """A connector launched as ``clio-kit mcp-server <name>`` can only start when the
    clio-kit CLIO installs carries that server (else "clio-kit does not know this
    server" the moment a person enables it)."""
    import clio_kit  # noqa: PLC0415

    catalog = Catalog()
    load_folder(entries.shipped_dir(), catalog)
    named = {
        cid: found.server["args"][1]
        for cid, found in catalog.entries.items()
        if found.server.get("command") == "clio-kit"
        and list(found.server.get("args", []))[:1] == ["mcp-server"]
    }
    assert named
    shipped = set(clio_kit.list_available_servers())
    assert {cid: name for cid, name in named.items() if name not in shipped} == {}


def test_desktop_round_trips_through_the_entry() -> None:
    catalog = Catalog()
    load_folder(entries.shipped_dir(), catalog)
    load_folder(FIXTURES, catalog)
    declaring = {cid: found for cid, found in catalog.entries.items() if found.desktop}
    assert declaring["fixture-desktop-any"].desktop == ("x11", "wayland", "windows", "macos")
    assert declaring["fixture-desktop-wayland"].desktop == ("wayland",)
    shipped = [cid for cid in declaring if not cid.startswith("fixture-")]
    assert shipped, "no shipped entry declares the desktop sessions it works on"
    for found in declaring.values():
        again = entry_from_raw(found.to_dict(), folder=found.folder)
        assert again.desktop == found.desktop
        assert found.to_dict()["desktop"] == list(found.desktop)
    assert "desktop" not in catalog.entries["fixture-plain"].to_dict()


@pytest.mark.parametrize(
    "bad",
    [["gnome"], [], ["x11", "x11"], "x11"],
    ids=["unknown kind", "empty", "repeated", "not a list"],
)
def test_a_bad_desktop_is_a_schema_error(bad: object) -> None:
    errors = validate_entry(_entry(desktop=bad), folder=None)
    assert errors
    assert all("desktop" in error for error in errors)


def test_a_valid_desktop_has_no_error() -> None:
    assert validate_entry(_entry(desktop=["x11", "macos"]), folder=None) == []
