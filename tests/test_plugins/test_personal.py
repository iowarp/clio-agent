"""A person's plugin files on a real store: noticed, asked about, run, changed and undone.

Every file is written as a person saves it, and every answer is read from the store as the
server reads it. Nothing of a plugin runs here.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from clio_agent.plugins import personal, run_holds, seen_cards
from clio_agent.plugins.applies_to import AppliesTo
from clio_agent.plugins.environment_gc import collect_unused_environments
from clio_agent.plugins.environments import PluginEnvironments
from clio_agent.plugins.personal import ChangeKind, PersonalPlugins, Place, Waiting
from clio_agent.plugins.personal_versions import lock_of, version_id
from clio_agent.plugins.plugin_secrets import plugin_secret, set_plugin_secret
from clio_agent.plugins.resolve import Delta
from clio_agent.plugins.service import DOES_NOT_FIT, PluginService
from clio_agent.plugins.store import PluginStore, StoreError
from clio_agent.runtime import sandbox_outside
from tests.test_plugins.helpers import fragment, plugin, write
from tests.test_plugins.test_plugin_environments import Index

NOTES = """
    from clio import Plugin, tool


    @tool(read_only=True)
    def count_notes(text: str) -> int:
        "Counts the notes in a text."
        return text.count("{mark}")


    class Notes(Plugin):
        "Counts notes."

        tools = [count_notes]
        network = {network}
"""
OWN = "private-local/notes"
AGENT = """
    from clio import Agent


    class Lab(Agent):
        "A lab."

        id = "lab"
        version = "1.0.0"
        role = "a chemist"
        plugins = ["bench"]
"""


def notes(folder: Path, *, mark: str = "note", network: tuple[str, ...] = ()) -> Path:
    return write(folder / "notes.py", NOTES.format(mark=mark, network=list(network)))


def project_folder(project: Path) -> Path:
    return project / ".clio-agent" / "shared" / "plugins"


@pytest.fixture
def store(tmp_path: Path) -> PluginStore:
    return PluginStore(tmp_path / "store")


@pytest.fixture
def mine(store: PluginStore) -> PersonalPlugins:
    return PersonalPlugins(store)


@pytest.fixture
def confined(monkeypatch: pytest.MonkeyPatch) -> None:
    """A computer that confines a plugin's process."""

    monkeypatch.setattr(personal, "can_confine", lambda _market: True)


def kinds(files: PersonalPlugins) -> list[tuple[str, str]]:
    return [(change.kind.value, change.ref) for change in files.refresh()]


def only(files: PersonalPlugins) -> Waiting:
    (row,) = files.waiting()
    return row


def running(store: PluginStore, project: Path | None = None) -> dict[str, str]:
    """The version of each plugin that may run, by its reference."""

    return {
        f"{row.marketplace}/{row.id}": version_id(row.root)
        for row in store.installed_records(project)
        if store.trusted(row)
    }


def test_a_file_runs_once_the_person_accepts_it(store: PluginStore, mine: PersonalPlugins) -> None:
    assert mine.refresh() == () and mine.listed() == []
    notes(store.my_plugins)
    assert kinds(mine) == [("waiting", OWN)] and mine.refresh() == ()
    assert (running(store), mine.applied()) == ({}, ())

    waiting = only(mine)
    assert waiting.card is not None and waiting.difference is None
    assert "adds" in {line.kind.value for line in waiting.card.lines}
    # A conversation that accepts everything was first. The person's yes is no error then: it
    # says that somebody has seen the card.
    mine.accept(OWN, waiting.version, seen=False)
    assert not seen_cards.was_seen(store.view(), "private-local", "notes")
    mine.accept(OWN, waiting.version)
    assert seen_cards.was_seen(store.view(), "private-local", "notes")
    mine.accept(OWN, waiting.version, seen=False)
    assert seen_cards.was_seen(store.view(), "private-local", "notes")
    with pytest.raises(StoreError) as other:
        mine.accept(OWN, "another")
    assert other.value.code == "trust_content_changed"
    assert (running(store), mine.applied()) == ({OWN: waiting.version}, (OWN,))
    (row,) = mine.listed()
    assert (row.path, row.waiting, row.diagnostics) == (store.my_plugins / "notes.py", None, ())
    assert row.running is not None and Path(row.running.root).is_relative_to(store.root)

    # Another process sees the same, and saving it as it is asks nothing.
    os.utime(store.my_plugins / "notes.py")
    again = PersonalPlugins(PluginStore(store.root))
    assert again.refresh() == () and again.applied() == (OWN,)

    (store.my_plugins / "notes.py").unlink()
    assert kinds(mine) == [("removed", OWN)] and running(store) == {}
    # The same file again is the one that was accepted.
    notes(store.my_plugins)
    assert kinds(mine) == [("applied", OWN)] and running(store) == {OWN: waiting.version}


def test_a_secret_goes_with_the_plugin_it_was_given_to(
    store: PluginStore, mine: PersonalPlugins
) -> None:
    path = notes(store.my_plugins)
    mine.refresh()
    for plugin_id in ("notes", "notes-2"):
        set_plugin_secret("private-local", plugin_id, "KEY", "a-key")
    path.unlink()
    assert kinds(mine) == [("removed", OWN)]
    assert plugin_secret("private-local", "notes", "KEY") == ""
    assert plugin_secret("private-local", "notes-2", "KEY") == "a-key"


def test_a_change_waits_with_what_it_changes_and_can_be_undone(
    store: PluginStore, mine: PersonalPlugins
) -> None:
    file = notes(store.my_plugins)
    file.write_text(f"{file.read_text(encoding='utf-8')}# one", encoding="utf-8")
    mine.refresh()
    first = only(mine)
    mine.accept(OWN, first.version)

    notes(store.my_plugins, mark="NOTE")
    file.write_text(f"{file.read_text(encoding='utf-8')}# two", encoding="utf-8")
    assert kinds(mine) == [("waiting", OWN)] and running(store) == {OWN: first.version}
    code = only(mine)
    assert code.code_changed and code.difference is not None and code.difference.empty
    changes = mine.changes(OWN)
    assert (
        changes["changed"] == ["plugin.py"]
        and '+    return text.count("NOTE")' in (changes["unified"])
    )
    # Neither version ends with a line break, and each line is a line of its own all the same.
    assert "-# one\n+# two\n" in changes["unified"]

    notes(store.my_plugins, mark="NOTE", network=("api.example.org",))
    mine.refresh()
    with pytest.raises(StoreError) as stale:
        mine.accept(OWN, code.version)
    assert stale.value.code == "trust_content_changed"
    told = only(mine)
    assert told.difference is not None
    assert [(line.kind.value, line.host) for line in told.difference.added] == [
        ("online", "api.example.org")
    ]
    mine.accept(OWN, told.version)
    assert running(store) == {OWN: told.version}

    text = file.read_text(encoding="utf-8")
    mine.undo(OWN)
    assert running(store) == {OWN: first.version} and file.read_text(encoding="utf-8") == text
    # What was undone is in the file still: it is listed, and nobody is asked about it again.
    (row,) = mine.listed()
    assert row.waiting is not None and row.waiting.version == told.version and not row.can_undo
    assert mine.waiting() == [] and mine.refresh() == ()
    with pytest.raises(StoreError) as nothing:
        mine.undo(OWN)
    assert nothing.value.code == "nothing_to_undo"
    mine.accept(OWN, told.version)
    assert running(store) == {OWN: told.version}


def test_a_no_holds_for_that_version(store: PluginStore, mine: PersonalPlugins) -> None:
    notes(store.my_plugins)
    mine.refresh()
    mine.decline(OWN, only(mine).version)
    assert mine.waiting() == [] and mine.refresh() == () and running(store) == {}
    notes(store.my_plugins, mark="NOTE")
    assert kinds(mine) == [("waiting", OWN)] and only(mine).ref == OWN

    # Also when a conversation that accepts everything was first, with one before it or without.
    second = only(mine).version
    mine.accept(OWN, second, seen=False)
    mine.decline(OWN, second)
    assert mine.waiting() == [] and mine.refresh() == () and running(store) == {}
    with pytest.raises(StoreError):
        mine.accept(OWN, second, seen=False)
    mine.accept(OWN, second)
    notes(store.my_plugins, mark="Note")
    mine.refresh()
    third = only(mine).version
    mine.accept(OWN, third, seen=False)
    mine.decline(OWN, third)
    assert mine.waiting() == [] and running(store) == {OWN: second}
    # What a person accepted on its card is taken back with Undo.
    with pytest.raises(StoreError):
        mine.decline(OWN, second)


def test_a_mistake_leaves_the_version_from_before(
    store: PluginStore, mine: PersonalPlugins
) -> None:
    file = notes(store.my_plugins)
    mine.refresh()
    version = only(mine).version
    wrong = file.read_text().replace("tools = ", "tolls = ")
    file.write_text(wrong, encoding="utf-8")
    # Nobody can accept what is not in the file any more.
    assert kinds(mine) == [("mistake", OWN)] and mine.waiting() == []
    notes(store.my_plugins)
    mine.refresh()
    mine.accept(OWN, version)
    file.write_text(wrong, encoding="utf-8")
    assert kinds(mine) == [("mistake", OWN)]
    assert (running(store), mine.applied()) == ({OWN: version}, (OWN,))
    (row,) = mine.listed()
    codes = {(d.code, d.file, d.line > 0) for d in row.diagnostics}
    assert ("plugin_attribute_unknown", "notes.py", True) in codes


def _skill(text: str) -> dict[str, str]:
    return {"skills/weigh/SKILL.md": f"---\nname: weigh\ndescription: Weighs.\n---\n{text}\n"}


def test_text_of_the_persons_own_applies_and_that_of_a_project_waits(
    store: PluginStore, tmp_path: Path
) -> None:
    project = tmp_path / "work"
    files = PersonalPlugins(store, project)
    plugin(store.my_plugins, "bench", files=_skill("Weigh."))
    plugin(project_folder(project), "field", files=_skill("Weigh."))
    first = {ref.split("/")[1]: kind for kind, ref in kinds(files)}
    assert first == {"bench": "applied", "field": "waiting"}
    assert [row.ref.split("/")[1] for row in files.waiting()] == ["field"]
    files.accept(only(files).ref, only(files).version)

    plugin(store.my_plugins, "bench", files=_skill("Weigh twice."))
    plugin(project_folder(project), "field", files=_skill("Weigh twice."))
    assert [kind for kind, _ref in kinds(files)] == ["applied", "waiting"]
    text = {
        row.id: Path(row.skills[0].path).read_text(encoding="utf-8")
        for row in store.installed_records(project)
    }
    assert "twice" in text["bench"] and "twice" not in text["field"]
    assert not only(files).code_changed

    # What the manifest says of its reach is on the card, so it is no mere text.
    plugin(store.my_plugins, "bench", ext={"network": ["a.example"]}, files=_skill("Weigh twice."))
    assert [kind for kind, _ref in kinds(files)] == ["waiting"]
    bench = next(row for row in files.waiting() if row.ref.endswith("/bench"))
    assert not bench.code_changed and bench.difference is not None and not bench.difference.empty
    assert not store.trusted(next(r for r in store.pending() if r.id == "bench"))


@pytest.mark.usefixtures("confined")
def test_keep_applying_my_changes_covers_what_the_card_does_not_show(
    store: PluginStore, mine: PersonalPlugins
) -> None:
    notes(store.my_plugins)
    mine.refresh()
    waiting = only(mine)
    assert waiting.can_keep_applying
    mine.accept(OWN, waiting.version, seen=False)  # a conversation was first
    mine.accept(OWN, waiting.version, keep_applying=True)

    notes(store.my_plugins, mark="NOTE")
    assert kinds(mine) == [("applied", OWN)]
    # Something ran outside the sandbox since the last look: this change may not be the person's.
    sandbox_outside.spawn("true", [], "test").release()
    notes(store.my_plugins, mark="Note")
    assert kinds(mine) == [("waiting", OWN)]
    mine.accept(OWN, only(mine).version)
    notes(store.my_plugins, mark="Note", network=("api.example.org",))
    assert kinds(mine) == [("waiting", OWN)]


@pytest.mark.usefixtures("floor_sandbox")
def test_keep_applying_is_not_offered_where_the_code_is_not_confined(
    store: PluginStore, mine: PersonalPlugins
) -> None:
    notes(store.my_plugins)
    mine.refresh()
    assert not only(mine).can_keep_applying
    with pytest.raises(StoreError) as refused:
        mine.accept(OWN, only(mine).version, keep_applying=True)
    assert refused.value.code == "keep_applying_not_offered" and running(store) == {}


def test_a_projects_plugin_is_only_in_its_workspace_and_a_clone_asks_once(
    store: PluginStore, tmp_path: Path
) -> None:
    work, clone = tmp_path / "work", tmp_path / "clone"
    notes(project_folder(work))
    shutil.copytree(work, clone)
    here, there = PersonalPlugins(store, work), PersonalPlugins(store, clone)
    here.refresh()
    ref = only(here).ref
    assert only(here).card is not None
    assert "project" in {line.kind.value for line in only(here).card.lines}  # type: ignore[union-attr]
    here.accept(ref, only(here).version)
    assert here.applied() == (ref,) and list(running(store, work)) == [ref]
    assert running(store) == {} and running(store, clone) == {}

    assert [kind for kind, _ref in kinds(there)] == ["waiting"]
    there.accept(only(there).ref, only(there).version)
    assert there.refresh() == here.refresh() == ()

    # Another branch of the repository, and back: these files were accepted here.
    notes(project_folder(work), mark="NOTE")
    assert kinds(here) == [("waiting", ref)]
    notes(project_folder(work))
    here.refresh()
    assert here.waiting() == [] and here.applied() == (ref,)


def test_two_plugins_with_one_id_say_so(store: PluginStore, tmp_path: Path) -> None:
    project = tmp_path / "work"
    files = PersonalPlugins(store, project)
    file = notes(store.my_plugins)
    files.refresh()
    first = only(files).version
    copy = write(store.my_plugins / "copy" / "plugin.py", file.read_text(encoding="utf-8"))
    files.refresh()
    assert files.waiting() == []
    shutil.rmtree(copy.parent)
    assert kinds(files) == [("waiting", OWN)] and only(files).version == first
    files.accept(OWN, first)
    twin = write(store.my_plugins / "old_notes.py", file.read_text(encoding="utf-8"))
    twin.write_text(twin.read_text().replace('"Counts notes."', 'id = "notes"'), encoding="utf-8")
    assert kinds(files) == [("mistake", OWN)] and files.applied() == ()
    taken = {row.path.name: row.taken_by for row in files.listed()}
    assert taken == {"notes.py": (str(twin),), "old_notes.py": (str(file),)}
    twin.unlink()
    files.refresh()
    assert files.applied() == (OWN,)

    # A project's plugin does not stand in for an installed one, and does not take it out
    # either: it is to be renamed.
    notes(project_folder(project))
    files.refresh()
    assert files.applied() == (OWN,) and files.waiting() == []
    other = files.listed()[1]
    assert (other.place, other.taken_by) == (Place.project, ("My plugins",))
    (row,) = [d for d in other.diagnostics if d.code == "plugin_id_taken"]
    assert "another id" in row.fix
    version = version_id(store.pending(project)[0].root)
    with pytest.raises(StoreError) as refused:
        files.accept(other.ref, version)
    assert refused.value.code == "plugin_id_taken"


def test_a_link_out_of_the_place_is_read_nowhere(store: PluginStore, tmp_path: Path) -> None:
    outside = notes(tmp_path / "elsewhere")
    store.my_plugins.mkdir(parents=True)
    try:
        (store.my_plugins / "notes.py").symlink_to(outside)
    except OSError:
        pytest.skip("this account may not make links")
    files = PersonalPlugins(store)
    (change,) = files.refresh()
    assert change.kind is ChangeKind.mistake
    assert [row.code for row in change.diagnostics] == ["plugin_path_outside"]


def test_a_policy_turns_a_place_off_or_lists_what_it_allows(
    store: PluginStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = tmp_path / "work"
    notes(store.my_plugins)
    plugin(project_folder(project), "field", files=_skill("Weigh."))
    files = PersonalPlugins(store, project)
    files.refresh()
    for waiting in files.waiting():
        files.accept(waiting.ref, waiting.version)
    assert [ref.split("/")[1] for ref in files.applied()] == ["notes", "field"]
    monkeypatch.setenv("CLIO_PROJECT_PLUGINS", "false")
    assert files.applied() == (OWN,) and [r.id for r in store.installed_records(project)] == [
        "notes"
    ]
    monkeypatch.setenv("CLIO_PROJECT_PLUGINS", "true")
    monkeypatch.setenv("CLIO_ALLOWED_PLUGIN_FILES", "field")
    assert [ref.split("/")[1] for ref in files.applied()] == ["field"]
    assert "plugin_not_allowed" in {d.code for d in files.listed()[0].diagnostics}


# ------------------------------------------------------------------- what an agent has


@pytest.fixture
def service(store: PluginStore, tmp_path: Path) -> PluginService:
    """A server's plugins, with the agent ``lab/lab`` and its plugin ``bench``."""

    bench = fragment("bench", "weigh", "domain", "Weigh first.")
    plugin(tmp_path / "lab" / "plugins", "bench", files={"ai.iowarp.clio/prompt/w.md": bench})
    write(tmp_path / "lab" / "agents" / "lab.py", AGENT)
    store.install(str(tmp_path / "lab"), name="lab")
    store.trust("lab")
    return PluginService(store, default_marketplace=False)


def test_an_accepted_file_is_in_every_conversation_that_does_not_leave_it_out(
    service: PluginService, tmp_path: Path
) -> None:
    store, project = service.store, tmp_path / "work"
    notes(store.my_plugins)
    plugin(project_folder(project), "field", files=_skill("Weigh."))
    files = PersonalPlugins(store, project)
    files.refresh()
    assert "notes" not in service.resolve("lab/lab").plugin_ids
    for waiting in files.waiting():
        files.accept(waiting.ref, waiting.version)

    assert "count_notes" in service.resolve("lab/lab").tool_names
    assert "field" not in service.resolve("lab/lab").plugin_ids
    assert {"notes", "field"} <= set(service.resolve("lab/lab", project=project).plugin_ids)
    assert "notes" not in service.resolve("lab/lab", delta=Delta(remove=("notes",))).plugin_ids
    assert "notes" not in service.resolve("lab/lab", mine=False).plugin_ids
    files.set_applies_to(OWN, AppliesTo.here)
    assert "notes" not in service.resolve("lab/lab").plugin_ids
    assert "notes" in service.resolve("lab/lab", delta=Delta((OWN,))).plugin_ids


def test_a_file_that_does_not_fit_an_agent_is_left_out_of_it(service: PluginService) -> None:
    store = service.store
    notes(store.my_plugins)
    twin = write(store.my_plugins / "twin.py", NOTES.format(mark="x", network=[]))
    twin.write_text(twin.read_text().replace("Notes(Plugin)", "Twin(Plugin)"), encoding="utf-8")
    files = PersonalPlugins(store)
    files.refresh()
    for waiting in files.waiting():
        files.accept(waiting.ref, waiting.version)
    resolution = service.resolve("lab/lab")
    assert "notes" in resolution.plugin_ids and "twin" not in resolution.plugin_ids
    assert (row := resolution.removed[-1])["reason"] == DOES_NOT_FIT and row["id"] == "twin"
    (told,) = [row for row in resolution.diagnostics if row["code"] == DOES_NOT_FIT]
    assert "count_notes" in told["message"]


def test_a_runs_trust_ends_with_it_and_a_persons_does_not(
    store: PluginStore, mine: PersonalPlugins
) -> None:
    notes(store.my_plugins)
    mine.refresh()
    first = only(mine).version
    held = frozenset({"notes"})
    store.trust("private-local", reason="unattended_run", plugins=held, run="one")
    # A run needs it in its own conversation, which is no reason to have it in every other.
    assert running(store) == {OWN: first} and mine.applied() == ()
    assert run_holds.release(store, "one") == [OWN]
    assert running(store) == {} and only(mine).version == first

    mine.accept(OWN, first)
    notes(store.my_plugins, mark="NOTE")
    mine.refresh()
    second = only(mine).version
    store.trust("private-local", reason="unattended_run", plugins=held, run="two")
    assert running(store) == {OWN: second}
    assert run_holds.release(store, "two") == [OWN]
    assert running(store) == {OWN: first} and only(mine).version == second


def test_a_single_file_installs_as_a_marketplace_of_one(store: PluginStore, tmp_path: Path) -> None:
    file = notes(tmp_path / "elsewhere")
    market = store.install(str(file))["marketplace"]
    store.trust(market)
    (record,) = store.installed_records()
    assert (market, record.id, store.trusted(record)) == ("notes", "notes", True)
    notes(tmp_path / "elsewhere", mark="NOTE")
    assert store.update(market)["pending_trust"] == ["notes"]


def test_the_hosts_a_person_approved_last_until_the_plugin_leaves(
    store: PluginStore, tmp_path: Path
) -> None:
    lab = tmp_path / "lab" / "plugins"
    plugin(lab, "bench", files=_skill("Weigh."))
    plugin(lab, "scale", files=_skill("Weigh."))
    store.install(str(lab.parent), name="lab")
    for name in ("bench", "scale"):
        store.approve_host("lab", name, "a.example")
    store.approve_host("lab", "bench", "b.example")
    store.set_only_when_picked("lab", "bench", True)
    assert store.withdraw_host("lab", "bench", "a.example")
    assert not store.withdraw_host("lab", "bench", "a.example")

    shutil.rmtree(lab / "scale")
    store.update("lab")
    assert store.approved_hosts("lab", "bench") == ("b.example",)
    assert store.approved_hosts("lab", "scale") == ()
    assert store.only_when_picked("lab", "bench")
    with pytest.raises(StoreError):
        store.approve_host("nobody", "bench", "a.example")


PACKAGED = """
    from clio import Plugin, tool


    @tool(read_only=True)
    def grams() -> int:
        "{says}"
        import tiny_a

        return tiny_a.VALUE


    class Notes(Plugin):
        "Weighs."

        tools = [grams]
        requirements = {requirements}
"""


@pytest.mark.timeout(300)  # installs with uv, in processes of their own
def test_the_packages_accepted_with_a_version_are_the_ones_it_has(
    index: Index, store: PluginStore, mine: PersonalPlugins, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLIO_SKIP_BACKGROUND_PACKAGE_PREP", "0")

    def save(says: str, *requirements: str) -> Waiting:
        text = PACKAGED.format(says=says, requirements=list(requirements))
        write(store.my_plugins / "notes.py", text)
        mine.refresh()
        return only(mine)

    waiting = save("Weighs.", "nowhere-to-be-found")
    with pytest.raises(StoreError) as refused:
        mine.accept(OWN, waiting.version)
    assert (refused.value.code, refused.value.details["reason"]) == (
        "requirements_failed",
        "packages_not_found",
    )
    assert running(store) == {} and only(mine).version == waiting.version

    waiting = save("Weighs.", "tiny-a")
    assert waiting.packages == () and waiting.card is not None
    assert "installs" in {line.kind.value for line in waiting.card.lines}
    accepted = mine.accept(OWN, waiting.version)
    lock = lock_of(Path(accepted.root))
    assert lock is not None and lock.covers(["tiny-a"])
    # What was accepted is installed at once, and kept while the store names the version.
    environment = PluginEnvironments().prepare(OWN, version_id(accepted.root), lock)
    assert collect_unused_environments(store.root) == [] and environment.root.is_dir()

    # Another change has the same packages; asking for newer ones is asked about.
    changed = save("Weighs again.", "tiny-a")
    assert changed.packages and not changed.packages_changed
    again = mine.accept(OWN, changed.version)
    assert (kept := lock_of(Path(again.root))) is not None and kept.digest == lock.digest
    assert not mine.update_packages(OWN) and mine.waiting() == []
    index.release("tiny-b", "1.1")
    assert mine.update_packages(OWN)
    newer = only(mine)
    assert newer.packages_changed and not newer.code_changed and ("tiny-b", "1.1") in newer.packages
    assert running(store) == {OWN: version_id(again.root)}
    mine.accept(OWN, newer.version)
    assert running(store) == {OWN: newer.version}
    mine.undo(OWN)
    assert running(store) == {OWN: version_id(again.root)}

    (store.my_plugins / "notes.py").unlink()
    mine.refresh()
    assert not environment.root.exists()
