"""A person updates CLIO, and the plugins it kept in its store are in My plugins.

``tests/fixtures/plugin_store_0978`` is the plugin store CLIO 0.9.7.8 wrote for a home that has
since been moved: a skill made in the app, an uploaded plugin the person trusted, one they did
not, and one CLIO wrote, trusted in its first version while a second waits.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from clio_agent.plugins import authored
from clio_agent.plugins.applies_to import AppliesTo
from clio_agent.plugins.personal import PersonalPlugins
from clio_agent.plugins.service import PluginService
from clio_agent.plugins.store import PluginStore, StoreError
from tests.test_plugins.helpers import NATIVE

OLD = Path(__file__).resolve().parents[1] / "fixtures" / "plugin_store_0978"


@pytest.fixture
def old(tmp_path: Path) -> Path:
    return Path(shutil.copytree(OLD, tmp_path / "store"))


def test_every_plugin_moves_with_what_the_person_decided(old: Path) -> None:
    before = json.loads((old / "state.json").read_text(encoding="utf-8"))["plugins"]
    store = PluginStore(old)
    service = PluginService(store, native_tools=NATIVE, default_marketplace=False)
    service.ready()  # a newer CLIO reads the versions again, as at a start
    files = PersonalPlugins(store)

    assert not (old / "local").exists()
    assert sorted(p.name for p in store.my_plugins.iterdir()) == [
        "counter",
        "reader",
        "unread",
        "weigh",
    ]
    rows = {row.plugin: row for row in files.listed()}
    assert [name for name, row in rows.items() if row.running] == ["counter", "reader", "weigh"]
    assert [row.ref for row in files.waiting()] == ["private-local/reader", "private-local/unread"]
    # What runs is the very copy that ran, so an open conversation goes on with it.
    for name in ("counter", "reader", "weigh"):
        record = rows[name].running
        assert record is not None and store.trusted(record)
        assert record.root.endswith(
            before[f"private-local/{name}"]["root"].split("/plugins/", 1)[1]
        )
    # They were in the conversations they were picked for, and stay so until the person says.
    assert files.applied() == () and {row.applies_to for row in rows.values()} == {AppliesTo.here}
    # Nothing is read as changed.
    assert files.refresh() == ()

    changed = rows["reader"].waiting
    assert changed is not None and changed.code_changed
    assert files.changes("private-local/reader")["changed"] == ["ai.iowarp.clio/tools/parts.py"]
    written = authored.authorship(store.root, "reader")
    assert written is not None and (written["session_id"], written["versions"]) == ("sess_maker", 2)
    assert (old / "submissions.json").is_file()

    files.accept("private-local/reader", changed.version)
    files.undo("private-local/reader")
    files.set_applies_to("private-local/counter", AppliesTo.every_conversation)
    assert files.applied() == ("private-local/counter",)
    assert PluginStore(old).view() == store.view()


@pytest.mark.parametrize("copied", ["counter", "every"])
def test_an_interrupted_move_goes_on(old: Path, copied: str) -> None:
    plugins, mine = old / "local" / "private-local" / "plugins", old / "my-plugins"
    names = [copied] if copied != "every" else [path.name for path in plugins.iterdir()]
    for name in names:
        shutil.copytree(plugins / name, mine / name)
    files = PersonalPlugins(PluginStore(old))
    assert len(files.listed()) == 4 and files.refresh() == ()
    assert not plugins.exists()


def test_a_plugin_edited_since_it_was_installed_waits_as_it_is_now(old: Path) -> None:
    part = old / "local" / "private-local" / "plugins" / "counter" / "ai.iowarp.clio" / "tools"
    (part / "parts.py").write_text((part / "parts.py").read_text() + "\nMORE = 1\n")
    files = PersonalPlugins(PluginStore(old))
    assert [change.kind.value for change in files.refresh()] == ["waiting"]
    counter = next(row for row in files.listed() if row.plugin == "counter")
    assert counter.running is not None and counter.waiting is not None


def test_what_clio_wrote_before_there_was_a_private_marketplace(tmp_path: Path) -> None:
    """``authored/<name>``, each a marketplace of its own with its record beside it."""

    old = tmp_path / "store"
    folder = Path(
        shutil.copytree(OLD / "local/private-local/plugins/counter", old / "authored" / "counter")
    )
    record = {"session_id": "sess_old", "digest": authored.folder_digest(folder)}
    (old / "authored" / "counter.json").write_text(json.dumps(record), encoding="utf-8")
    state = json.loads((OLD / "state.json").read_text(encoding="utf-8"))
    row = state["plugins"]["private-local/counter"]
    copy = old / "snapshots" / "counter" / "0123456789abcdef"
    shutil.copytree(folder, copy)
    entry = {**state["marketplaces"]["private-local"], "id": "counter", "snapshot": str(copy)}
    state |= {
        "marketplaces": {"counter": entry},
        "plugins": {"counter/counter": {**row, "marketplace": "counter", "root": str(copy)}},
        "pending": {},
    }
    (old / "state.json").write_text(json.dumps(state), encoding="utf-8")

    store = PluginStore(old)
    (counter,) = PersonalPlugins(store).listed()
    assert counter.running is not None and store.trusted(counter.running)
    assert list(store.marketplaces()) == ["private-local"] and not (old / "authored").exists()
    written = authored.authorship(old, "counter")
    assert written is not None and written["session_id"] == "sess_old"


def test_my_plugins_is_no_marketplace_to_install_or_remove(old: Path, tmp_path: Path) -> None:
    store = PluginStore(old)
    with pytest.raises(StoreError) as reserved:
        store.install(str(tmp_path), name="private-local")
    assert reserved.value.code == "marketplace_name_reserved"
    with pytest.raises(StoreError) as kept:
        store.uninstall("private-local")
    assert kept.value.code == "marketplace_protected"
