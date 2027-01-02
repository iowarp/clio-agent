"""A plugin's own Python packages, installed by the real ``uv`` from a package index.

The boundary is ``uv`` and the index's HTTP protocol. The index is served here, on this
computer: two tiny wheels, pydantic packed again from the installation that runs the tests,
and a few packages CLIO must refuse.
"""

from __future__ import annotations

import hashlib
import http.server
import importlib.metadata
import importlib.util
import io
import json
import subprocess
import sys
import tarfile
import threading
import time
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import psutil
import pytest
from packaging.tags import sys_tags

from clio_agent.plugins.bundled_packages import FOLDER, MANIFEST, lock_for
from clio_agent.plugins.environment_authoring import pydantic_versions
from clio_agent.plugins.environment_errors import PackageProblem, PluginPackagesError
from clio_agent.plugins.environment_gc import collect_unused_environments
from clio_agent.plugins.environment_lock import LOCK_FILE, Lock, LockPlatform, this_platform
from clio_agent.plugins.environments import Environment, PluginEnvironments

pytestmark = pytest.mark.timeout(300)  # installs with uv, in processes of their own

PLUGIN = "crystals@lab"

#: A server that installs a plugin's packages, for a test to run several of, or to kill.
SERVER = """
import pathlib, sys
from clio_agent.plugins.environments import PluginEnvironments
from clio_agent.plugins.environment_lock import Lock
root, lock = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2]).read_text(encoding="utf-8")
print(PluginEnvironments(root).install("crystals@lab", "v1", Lock.parse(lock)).root)
"""

#: A plugin's code: its own packages, ``clio``, and nothing of CLIO.
PLUGIN_CODE = """
import importlib.util, sys
import tiny_a
from clio import Plugin, tool

@tool(read_only=True)
def double() -> int:
    "Double it."
    return tiny_a.VALUE * 2

class Crystals(Plugin):
    "Crystals."
    tools = [double]

print(double(), sys.argv[1:], importlib.util.find_spec("clio_agent"))
"""


def _archive(files: dict[str, bytes]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return out.getvalue()


def _wheel(
    name: str, needs: tuple[str, ...] = (), tag: str = "py3-none-any", version: str = "1.0"
) -> dict[str, bytes]:
    info = f"{name}-{version}.dist-info"
    requires = "".join(f"Requires-Dist: {need}\n" for need in needs)
    files = {
        f"{name}.py": b"VALUE = 21\n",
        f"{info}/METADATA": (
            f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n{requires}".encode()
        ),
        f"{info}/WHEEL": f"Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: {tag}\n".encode(),
    }
    files[f"{info}/RECORD"] = "".join(f"{f},,\n" for f in [*files, f"{info}/RECORD"]).encode()
    return {f"{name}-{version}-{tag}.whl": _archive(files)}


def _source(name: str) -> dict[str, bytes]:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as archive:
        for file, text in {
            "PKG-INFO": f"Metadata-Version: 2.1\nName: {name}\nVersion: 1.0\n",
            "setup.py": "raise SystemExit('the code of a source package ran')\n",
        }.items():
            entry = tarfile.TarInfo(f"{name}-1.0/{file}")
            entry.size = len(text)
            archive.addfile(entry, io.BytesIO(text.encode()))
    return {f"{name}-1.0.tar.gz": out.getvalue()}


def _packed_again(name: str) -> dict[str, bytes]:
    """The wheel of an installed distribution."""

    package = importlib.metadata.distribution(name)
    kept = [
        f for f in package.files or [] if ".." not in f.parts and f.suffix != ".pyc" and f.parts
    ]
    files = {
        f.as_posix(): Path(str(f.locate())).read_bytes()
        for f in kept
        if f.name in ("METADATA", "WHEEL") or ".dist-info" not in f.parts[0]
    }
    info = next(f.parts[0] for f in kept if f.name == "METADATA")
    files[f"{info}/RECORD"] = "".join(f"{f},,\n" for f in [*files, f"{info}/RECORD"]).encode()
    tags = [
        line.removeprefix("Tag: ").strip().split("-")
        for line in files[f"{info}/WHEEL"].decode().splitlines()
        if line.startswith("Tag: ")
    ]
    tag = "-".join(".".join(sorted({row[i] for row in tags})) for i in range(3))
    stem = info.removesuffix(".dist-info")
    return {f"{stem}-{tag}.whl": _archive(files)}


class Index:
    """A package index on this computer, and what it was asked for."""

    def __init__(self) -> None:
        here = next(tag for tag in sys_tags() if tag.platform != "any")
        self.files: dict[str, dict[str, bytes]] = {
            "tiny-a": _wheel("tiny_a", ("tiny-b>=1",)),
            "tiny-b": _wheel("tiny_b"),
            "only-source": _source("only_source"),
            "only-here": _wheel("only_here", tag=str(here)),
            "only-elsewhere": _wheel("only_elsewhere", tag="cp310-cp310-win32"),
            **{name.replace("_", "-"): _packed_again(name) for name in pydantic_versions()},
        }
        self.asked: list[str] = []
        self.signed_in = False
        self.open = threading.Event()
        self.open.set()
        index = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def do_GET(self) -> None:  # noqa: N802 - the name the server calls
                index.signed_in |= "Authorization" in self.headers
                index.answer(self)

            do_HEAD = do_GET  # noqa: N815

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = f"http://reader:sekret@127.0.0.1:{self.server.server_port}/simple"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def release(self, name: str, version: str) -> None:
        """Publish a newer version of one of the tiny packages."""

        self.files[name] |= _wheel(name.replace("-", "_"), version=version)

    def answer(self, request: http.server.BaseHTTPRequestHandler) -> None:
        kind, name, *file = request.path.strip("/").split("/")
        if name not in self.files:
            request.send_error(404)
            return
        files = self.files[name]
        if kind == "simple":
            body, media = self._listing(name), "application/vnd.pypi.simple.v1+json"
        else:
            body, media = files[file[0]], "application/octet-stream"
            if request.command == "GET":
                self.asked.append(file[0])
                self.open.wait(60)
        try:
            request.send_response(200)
            request.send_header("Content-Type", media)
            request.send_header("Content-Length", str(len(body)))
            request.end_headers()
            if request.command == "GET":
                request.wfile.write(body)
        except OSError:
            pass  # who asked was killed

    def _listing(self, name: str) -> bytes:
        rows = [
            {
                "filename": file,
                "url": f"/files/{name}/{file}",
                "hashes": {"sha256": hashlib.sha256(data).hexdigest()},
                "size": len(data),
            }
            for file, data in self.files[name].items()
        ]
        return json.dumps({"meta": {"api-version": "1.1"}, "name": name, "files": rows}).encode()


@pytest.fixture
def environments(tmp_path: Path) -> PluginEnvironments:
    return PluginEnvironments(tmp_path / "pe")


def _run(environment: Environment, code: str, folder: Path) -> str:
    script = folder / "plugin.py"
    script.write_text(code, encoding="utf-8")
    ran = subprocess.run(  # noqa: S603 - the environment's interpreter
        environment.command(script, "one", "two"), capture_output=True, text=True, timeout=120
    )
    assert ran.returncode == 0, ran.stderr
    return ran.stdout.strip()


def _left(environments: PluginEnvironments) -> list[str]:
    """The folders of the plugins' environments, whole or not."""

    plugins = [p for p in environments.root.iterdir() if not p.name.startswith((".", "clio-"))]
    return sorted(home.name for plugin in plugins for home in plugin.iterdir())


def test_a_plugin_runs_with_the_packages_accepted_and_none_of_clios(
    index: Index, environments: PluginEnvironments, tmp_path: Path
) -> None:
    lock = environments.lock(["tiny-a>=1"])
    names = [package.name for package in lock.packages()]
    assert {"tiny-a", "tiny-b", "pydantic"} <= set(names)
    assert set(lock.platforms) >= {this_platform()}
    assert lock.covers(["tiny-a >= 1"]) and not lock.covers(["tiny-a"])
    assert environments.size(lock) == sum(
        len(data) for name in names for data in index.files[name].values()
    )
    assert index.signed_in and "sekret" not in lock.text
    assert Lock.parse(lock.text) == lock

    # The background worker installs it; the caller waits.
    environment = environments.prepare(PLUGIN, "v1", Lock.parse(lock.text))
    assert _run(environment, PLUGIN_CODE, tmp_path) == "42 ['one', 'two'] None"
    assert importlib.util.find_spec("tiny_a") is None


def test_an_installed_lock_is_used_again_and_shared_with_no_other_plugin(
    index: Index, environments: PluginEnvironments
) -> None:
    lock = environments.lock(["tiny-a"])
    first = environments.install(PLUGIN, "v1", lock)
    index.asked.clear()
    assert environments.install(PLUGIN, "v2", lock) == first
    assert environments.prepare(PLUGIN, "v3", lock) == first

    # The app was moved: the environment gets the present Python and keeps its packages.
    config = first.root / "pyvenv.cfg"
    lines = config.read_text(encoding="utf-8").splitlines()
    moved = [f"home = {first.root / 'gone'}" if x.startswith("home") else x for x in lines]
    config.write_text("\n".join(moved), encoding="utf-8")
    assert environments.find(PLUGIN, lock) is None
    assert environments.install(PLUGIN, "v3", lock) == first
    assert environments.find(PLUGIN, lock) == first
    assert index.asked == []

    other = environments.install("other@lab", "v1", lock)
    (mine,), (theirs,) = (list(e.root.rglob("tiny_a.py")) for e in (first, other))
    assert mine != theirs and not mine.samefile(theirs)


def _server(environments: PluginEnvironments, lock: Path) -> subprocess.Popen[str]:
    return subprocess.Popen(  # noqa: S603 - this interpreter
        [sys.executable, "-c", SERVER, str(environments.root), str(lock)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def _until(done: Callable[[], object], what: str, timeout: float = 90) -> None:
    deadline = time.monotonic() + timeout
    while not done():
        assert time.monotonic() < deadline, f"timed out waiting for {what}"
        time.sleep(0.05)


def test_a_second_server_waits_for_the_first_and_downloads_nothing(
    index: Index, environments: PluginEnvironments, tmp_path: Path
) -> None:
    lock = environments.lock(["tiny-a"])
    file = tmp_path / "lock.toml"
    file.write_text(lock.text, encoding="utf-8")
    index.asked.clear()
    index.open.clear()
    servers = [_server(environments, file) for _ in range(2)]
    _until(lambda: "tiny_a-1.0-py3-none-any.whl" in index.asked, "the first download")
    time.sleep(2)
    assert [server.poll() for server in servers] == [None, None]
    index.open.set()
    said = [server.communicate(timeout=120) for server in servers]
    assert [server.returncode for server in servers] == [0, 0], said
    assert said[0][0] == said[1][0]
    assert index.asked.count("tiny_a-1.0-py3-none-any.whl") == 1


def test_an_installation_that_was_killed_leaves_nothing_half_made(
    index: Index, environments: PluginEnvironments, tmp_path: Path
) -> None:
    lock = environments.lock(["tiny-a"])
    file = tmp_path / "lock.toml"
    file.write_text(lock.text, encoding="utf-8")
    index.asked.clear()
    index.open.clear()
    server = _server(environments, file)
    _until(lambda: index.asked, "the download")
    installers = psutil.Process(server.pid).children(recursive=True)
    for process in (*installers, server):
        process.kill()
    server.communicate(timeout=60)
    psutil.wait_procs(installers, timeout=30)
    (half,) = _left(environments)
    assert half.startswith(".staging-") and environments.find(PLUGIN, lock) is None

    index.open.set()
    made = environments.install(PLUGIN, "v1", lock)
    assert _left(environments) == [made.root.name]


@pytest.mark.parametrize(
    ("requirement", "reason", "named"),
    [
        ("tiny-a @ https://example.org/tiny_a-1.0-py3-none-any.whl", "not_from_index", "tiny-a"),
        ("tiny-a @ file:///tmp/tiny_a-1.0.tar.gz", "not_from_index", "tiny-a"),
        ("./tiny-a", "requirement_invalid", "./tiny-a"),
        ("only-source", "package_source_only", "only-source"),
        ("only-elsewhere", "package_no_wheel", "only-elsewhere"),
        ("tiny-a>5", "packages_not_found", "tiny-a"),
        ("no-such-package", "packages_not_found", "no-such-package"),
    ],
)
def test_what_is_no_wheel_of_the_index_is_refused_with_a_finding(
    index: Index, environments: PluginEnvironments, requirement: str, reason: str, named: str
) -> None:
    with pytest.raises(PluginPackagesError) as refused:
        environments.lock([requirement])
    assert refused.value.reason.value.endswith(reason)
    finding = refused.value.finding
    assert finding.code == "requirements_failed" and named in finding.message and finding.fix


def test_a_download_that_changed_is_refused_and_the_reason_reaches_who_waits(
    index: Index, environments: PluginEnvironments
) -> None:
    lock = environments.lock(["tiny-a"])
    index.files["tiny-a"] = _wheel("tiny_a", ("tiny-b>=2",))  # same name and size
    with pytest.raises(PluginPackagesError) as refused:
        environments.install(PLUGIN, "v1", lock)
    assert refused.value.reason is PackageProblem.package_hash_mismatch
    assert _left(environments) == []
    with pytest.raises(PluginPackagesError) as told:  # through the worker's record
        environments.prepare(PLUGIN, "v1", lock)
    assert told.value.finding == refused.value.finding


def test_without_the_index_only_what_the_installation_carries_can_be_installed(
    index: Index,
    environments: PluginEnvironments,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lock = environments.lock(["tiny-a"])
    index.server.shutdown()
    index.server.server_close()
    for ask in (
        lambda: environments.lock(["tiny-a"]),
        lambda: environments.install(PLUGIN, "v1", lock),
    ):
        with pytest.raises(PluginPackagesError) as refused:
            ask()
        assert refused.value.reason is PackageProblem.packages_no_network
        assert "sekret" not in refused.value.message

    # A desktop bundle, as install/build_plugin_wheels.py lays it out. One wheel is a macOS
    # release's: signing changed its bytes, and its manifest says which download it was.
    wheels = tmp_path / "runtime" / FOLDER
    wheels.mkdir(parents=True)
    (wheels.parent / "runtime.json").write_text("{}", encoding="utf-8")
    (wheels / f"tiny.{LOCK_FILE}").write_text(lock.text, encoding="utf-8")
    entries = []
    for package in lock.packages():
        data = index.files[package.name][package.wheel]
        entry = {"name": package.name, "version": package.version, "filename": package.wheel}
        if package.name == "tiny-b":
            data = _wheel("tiny_b", ("signed ; extra == 'x'",))[package.wheel]
            entry["codesigned_from"] = package.sha256
        (wheels / package.wheel).write_bytes(data)
        entries.append(entry | {"sha256": hashlib.sha256(data).hexdigest()})
    manifest = {"schema": 1, "packages": entries}
    (wheels / MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")
    monkeypatch.setenv("GACT_BUNDLED_RUNTIME_DIR", str(wheels.parent))
    assert lock_for(["tiny-a"]) == lock and lock_for(["tiny-a>=1"]) is None
    environment = environments.install(PLUGIN, "v1", lock)
    assert _run(environment, PLUGIN_CODE, tmp_path) == "42 ['one', 'two'] None"


def test_a_package_for_this_computer_alone_is_accepted_for_it_alone(
    index: Index, environments: PluginEnvironments
) -> None:
    lock = environments.lock(["only-here"])
    assert lock.platforms == (this_platform(),)
    elsewhere = next(p for p in LockPlatform if p is not this_platform())
    with pytest.raises(PluginPackagesError) as refused:
        lock.packages(elsewhere)
    assert refused.value.reason is PackageProblem.package_no_wheel


def test_a_lock_that_names_a_file_or_leaves_out_a_hash_is_refused(
    index: Index, environments: PluginEnvironments
) -> None:
    text = environments.lock(["tiny-a"]).text
    host = f"http://127.0.0.1:{index.server.server_port}"
    for changed in (
        text.replace(f"{host}/files", "file:///tmp"),
        text.replace("sha256 =", "md5 ="),
        text.partition("[tool.clio]")[0],
    ):
        assert changed != text
        with pytest.raises(PluginPackagesError) as refused:
            Lock.parse(changed)
        assert refused.value.reason is PackageProblem.package_lock_invalid


def test_a_plugin_without_requirements_needs_no_index(
    monkeypatch: pytest.MonkeyPatch, environments: PluginEnvironments, tmp_path: Path
) -> None:
    monkeypatch.setenv("UV_DEFAULT_INDEX", "http://127.0.0.1:9/simple")
    lock = environments.lock([])
    assert environments.size(lock) == 0
    environment = environments.install(PLUGIN, "v1", lock)
    code = PLUGIN_CODE.replace("import tiny_a\n", "import pydantic\n").replace("tiny_a.VALUE", "1")
    assert _run(environment, code, tmp_path) == "2 ['one', 'two'] None"


def test_what_no_accepted_version_uses_is_removed(
    index: Index, environments: PluginEnvironments, monkeypatch: pytest.MonkeyPatch
) -> None:
    with_a, with_b = environments.lock(["tiny-a"]), environments.lock(["tiny-b"])
    old = environments.install(PLUGIN, "v1", with_a)
    new = environments.install(PLUGIN, "v2", with_b)
    assert environments.collect({"v2"}) == []  # just made: its version may follow
    monkeypatch.setattr("clio_agent.plugins.installations._GRACE_S", 0.0)
    assert [row["path"] for row in environments.collect({"v2"}, dry_run=True)] == [str(old.root)]
    assert old.root.is_dir()
    environments.collect({"v2"})
    assert _left(environments) == [new.root.name]
    environments.remove(PLUGIN)
    assert environments.find(PLUGIN, with_b) is None and _left(environments) == []


def test_removing_a_plugin_ends_the_installation_that_runs_for_it(
    index: Index, environments: PluginEnvironments, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CLIO_SKIP_BACKGROUND_PACKAGE_PREP", raising=False)
    lock = environments.lock(["tiny-a"])
    index.asked.clear()
    index.open.clear()
    environments.start(PLUGIN, "v1", lock)
    _until(lambda: index.asked, "the download")
    environments.remove(PLUGIN)
    assert _left(environments) == []
    index.open.set()
    assert environments.prepare(PLUGIN, "v1", lock).python.exists()


def test_an_environment_stays_while_the_plugin_store_names_its_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("clio_agent.plugins.installations._GRACE_S", 0.0)
    monkeypatch.setattr("clio_agent.plugins.installations.paths.user_data_dir", lambda: tmp_path)
    environments = PluginEnvironments()
    lock = environments.lock([])
    by = {
        version: environments.install(f"{version}@lab", version, lock).root
        for version in ("trusted", "pinned", "folder", "forgotten")
    }
    store = tmp_path / "plugins"
    (store / "resolved").mkdir(parents=True)
    root = str(store / "snapshots" / "lab" / "folder" / "package")
    state = {"plugins": [{"executable_digest": "trusted"}, {"root": root}]}
    (store / "state.json").write_text(json.dumps(state), encoding="utf-8")
    pinned = store / "resolved" / "one.json"
    pinned.write_text("{", encoding="utf-8")
    with pytest.raises(ValueError):  # it may name any of them
        collect_unused_environments(store)
    assert all(home.is_dir() for home in by.values())
    pinned.write_text('{"plugins": [{"executable_digest": "pinned"}]}', encoding="utf-8")
    assert [row["path"] for row in collect_unused_environments(store)] == [str(by["forgotten"])]
