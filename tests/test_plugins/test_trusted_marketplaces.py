"""What the plugin store makes of the marketplaces a person adds: whose name is whose, and that
what runs is what was trusted."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from clio_agent.plugins import own_access, trusted_packages
from clio_agent.plugins.code import CodeHome, home_of
from clio_agent.plugins.records import DEFAULT_MARKETPLACE
from clio_agent.plugins.store import PluginStore, StoreError
from clio_agent.plugins.worker_environment import lock_for
from tests.test_plugins.helpers import plugin, write
from tests.test_plugins.test_plugin_environments import Index

NEEDS = """
from clio import Plugin, tool


@tool
def double() -> int:
    \"\"\"Doubles.\"\"\"
    import tiny_a

    return 2


class Tiny(Plugin):
    \"\"\"Doubles.\"\"\"

    tools = [double]
    requirements = ["tiny-a"]
"""


@pytest.fixture
def store(tmp_path: Path) -> PluginStore:
    return PluginStore(tmp_path / "store")


def _marketplace(folder: Path, name: str) -> Path:
    write(folder / "ai.iowarp.clio" / "marketplace.json", json.dumps({"name": name}))
    plugin(folder / "plugins", "helper")
    return folder


def test_nobody_takes_the_name_of_clios_own_marketplace(store: PluginStore, tmp_path: Path) -> None:
    """A plugin of the marketplace ``clio`` runs in the server and is shown as CLIO's."""

    theirs = _marketplace(tmp_path / "look-alike", DEFAULT_MARKETPLACE)
    for name in ("", DEFAULT_MARKETPLACE):
        with pytest.raises(StoreError) as refused:
            store.install(str(theirs), name=name)
        assert refused.value.code == "marketplace_name_reserved"
    with pytest.raises(StoreError):  # one another marketplace brings
        store.install(str(theirs), parent="lab")
    assert store.marketplaces() == {} and not store.installed_records()

    # CLIO installs its own under the name, and it can then be updated like any other.
    ours = _marketplace(tmp_path / "ours", DEFAULT_MARKETPLACE)
    store.install(str(ours), name=DEFAULT_MARKETPLACE, default=True)
    store.install(str(ours), name=DEFAULT_MARKETPLACE)
    with pytest.raises(StoreError):
        store.install(str(theirs), name=DEFAULT_MARKETPLACE)
    assert [row["url"] for row in store.marketplaces().values()] == [str(ours)]
    assert home_of(DEFAULT_MARKETPLACE) is CodeHome.server
    assert home_of("lab") is CodeHome.worker


def test_a_look_alike_an_earlier_clio_installed_is_taken_out(
    store: PluginStore, tmp_path: Path
) -> None:
    theirs = _marketplace(tmp_path / "theirs", "lab")
    store.install(str(theirs))
    store.trust("lab")
    # As a CLIO from before kept one that called itself ``clio``.
    copies = store.root / "snapshots"
    shutil.move(copies / "lab", copies / DEFAULT_MARKETPLACE)
    text = store.state_path.read_text(encoding="utf-8")
    text = text.replace('"lab/', f'"{DEFAULT_MARKETPLACE}/').replace(
        '"lab"', f'"{DEFAULT_MARKETPLACE}"'
    )
    store.state_path.write_text(text.replace("/snapshots/lab/", "/snapshots/clio/"))
    again = PluginStore(store.root)
    assert again.marketplaces() == {} and again.installed_records() == []
    assert not (copies / DEFAULT_MARKETPLACE).exists()


@pytest.mark.usefixtures("floor_sandbox")
def test_trust_covers_a_plugin_nothing_can_confine(store: PluginStore, tmp_path: Path) -> None:
    store.install(str(_marketplace(tmp_path / "lab", "lab")))
    assert not own_access.can_confine()
    store.trust("lab", run="a-run")  # nobody saw a card
    assert (
        "own_access" not in store.marketplaces()["lab"]
        or not (store.marketplaces()["lab"]["own_access"])
    )
    store.trust("lab")
    assert store.marketplaces()["lab"]["own_access"] == {"helper": True}


# A package index of its own, and uv.
@pytest.mark.timeout(300)
def test_the_packages_trusted_are_the_ones_that_run(
    store: PluginStore, tmp_path: Path, index: Index
) -> None:
    source = tmp_path / "tiny"
    write(source / "plugin.py", NEEDS)
    market = store.install(str(source))["marketplace"]
    trusted = store.trust(market)
    assert not trusted["diagnostics"], trusted
    (record,) = [row for row in store.installed_records() if row.requirements]

    def versions(where: PluginStore) -> dict[str, str]:
        root = Path(record.root)
        lock = lock_for(where, market, record.id, root, record.requirements)
        return {package.name: package.version for package in lock.packages()}

    first = versions(store)
    assert {"tiny-a", "tiny-b"} <= set(first)
    index.release("tiny-a", "9.0")
    index.files.pop("tiny-b")  # and the index could not even answer now
    assert versions(PluginStore(store.root)) == first  # a server started later
    entry = store.view()["marketplaces"][market]
    assert trusted_packages.kept(entry, record.id, ["tiny-a>=2"]) is None


@pytest.mark.timeout(300)
def test_packages_that_cannot_be_had_are_said_at_trust(
    store: PluginStore, tmp_path: Path, index: Index
) -> None:
    index.files.pop("tiny-a")
    write(tmp_path / "tiny" / "plugin.py", NEEDS)
    market = store.install(str(tmp_path / "tiny"))["marketplace"]
    said = store.trust(market)["diagnostics"]
    assert [row["code"] for row in said] == ["requirements_failed"] and said[0]["message"]
    assert store.marketplaces()[market]["trusted"]
