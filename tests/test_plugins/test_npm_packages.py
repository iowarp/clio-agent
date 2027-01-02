"""A plugin's npm packages: the lock the registry gives, and what is unpacked from it.

The boundary is the registry's HTTP protocol, npm's lock format and its package files. The registry
is served here (:mod:`tests.test_plugins.npm_registry_fixture`).
"""

from __future__ import annotations

import json
import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

from clio_agent.plugins import npm_locks
from clio_agent.plugins.environment_errors import PackageProblem, PluginPackagesError
from clio_agent.plugins.npm_lock import NpmLock
from clio_agent.plugins.npm_packages import NpmPackages
from clio_agent.plugins.npm_registry import registry
from clio_agent.plugins.npm_resolve import resolve
from tests.test_plugins.npm_registry_fixture import Registry, tarball

PLUGIN = "lab/plots"


@pytest.fixture
def npm(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Registry]:
    """A registry this computer's npm is set up for, with a sign-in, and a few packages."""

    served = Registry()
    settings = tmp_path / "npmrc"
    settings.write_text(
        f"registry={served.url}\n{served.url.partition(':')[2]}:_authToken=${{LAB_TOKEN}}\n"
    )
    monkeypatch.setenv("npm_config_userconfig", str(settings))
    monkeypatch.setenv("LAB_TOKEN", "sekret")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    monkeypatch.delenv("npm_config_registry", raising=False)
    monkeypatch.delenv("NPM_CONFIG_REGISTRY", raising=False)
    monkeypatch.setattr(npm_locks, "_LOOKED_UP", {})
    served.publish("@lab/scale", "1.0.0", {"index.js": "export const scale = 1;"}, type="module")
    served.publish("@lab/scale", "1.4.0", {"index.js": "export const scale = 2;"}, type="module")
    served.publish("@lab/scale", "2.0.0", {"index.js": "export const scale = 3;"}, type="module")
    served.publish(
        "plot",
        "3.1.0",
        {
            "dist/plot.mjs": "import { scale } from '@lab/scale';\nexport const plot = scale * 21;",
            "dist/plot.cjs": "module.exports = {};",
            "dist/themes/dark.mjs": "export const dark = true;",
            "dist/plot.css": "main { color: teal }",
        },
        exports={
            ".": {"require": "./dist/plot.cjs", "default": "./dist/plot.mjs"},
            "./themes/*": "./dist/themes/*.mjs",
        },
        dependencies={"@lab/scale": "^1.1.0", "old-style": "1"},
        optionalDependencies={"plot-native": "1.0.0"},
        scripts={"postinstall": "touch ran"},
        hasInstallScript=True,
    )
    served.publish("old-style", "1.0.0", {"index.js": "module.exports = { old: true };"})
    served.publish("plot-native", "1.0.0", {"x.node": "?"}, os=["solaris"])
    yield served
    served.close()


def test_the_lock_names_the_whole_tree_with_its_hashes(npm: Registry) -> None:
    lock = resolve(["plot@3.1.0", "@lab/scale@2.0.0"])

    rows = json.loads(lock.text)["packages"]
    assert {place: row.get("version") for place, row in rows.items() if place} == {
        "node_modules/@lab/scale": "2.0.0",
        "node_modules/old-style": "1.0.0",
        "node_modules/plot": "3.1.0",
        "node_modules/plot-native": "1.0.0",
        "node_modules/plot/node_modules/@lab/scale": "1.4.0",
    }
    assert all(row["integrity"].startswith("sha512-") for place, row in rows.items() if place)
    assert NpmLock.parse(lock.text) == lock
    assert lock.covers(["@lab/scale@2.0.0", "plot@3.1.0"])
    assert not lock.covers(["plot@3.1.0"])
    assert "plot-native" not in {package.name for package in lock.packages()}
    # Only records were read, with the sign-in, which is in no lock.
    assert npm.asked == [] and set(npm.authorized) == {"Bearer sekret"}
    assert "sekret" not in lock.text + repr(registry())


@pytest.mark.parametrize(
    ("wanted", "says"),
    [("plot@9.9.9", "has no version 9.9.9"), ("nobody@1.0.0", "has no package nobody")],
)
def test_what_the_registry_does_not_have_is_said(npm: Registry, wanted: str, says: str) -> None:
    with pytest.raises(PluginPackagesError, match=says) as refused:
        resolve([wanted])
    assert refused.value.reason is PackageProblem.npm_packages_not_found


def test_packages_are_unpacked_as_they_are_and_none_of_their_code_runs(
    npm: Registry, tmp_path: Path
) -> None:
    lock = resolve(["plot@3.1.0", "@lab/scale@2.0.0"])
    there = NpmPackages(tmp_path / "pn").install(PLUGIN, "v1", lock)

    assert (there.modules / "plot" / "dist" / "plot.css").is_file()
    assert not list(tmp_path.rglob("ran"))
    assert there.imports["imports"] == {
        "@lab/scale": "./@lab/scale/index.js",
        "@lab/scale/": "./@lab/scale/",
        "old-style/": "./old-style/",  # no module for a browser, so not by its name
        "plot": "./plot/dist/plot.mjs",
        "plot/themes/dark": "./plot/dist/themes/dark.mjs",
    }
    assert there.imports["scopes"]["./plot/"]["@lab/scale"] == (
        "./plot/node_modules/@lab/scale/index.js"
    )
    npm.asked.clear()
    assert NpmPackages(tmp_path / "pn").install(PLUGIN, "v2", lock) == there
    assert npm.asked == []


@pytest.mark.skipif(shutil.which("node") is None, reason="this computer has no Node.js")
def test_a_node_program_elsewhere_finds_them(npm: Registry, tmp_path: Path) -> None:
    lock = resolve(["plot@3.1.0"])
    there = NpmPackages(tmp_path / "with space" / "pn").install(PLUGIN, "v1", lock)
    program = tmp_path / "plugin" / "server.mjs"
    program.parent.mkdir()
    program.write_text(
        "import { createRequire } from 'node:module';\nimport { plot } from 'plot';\n"
        "const { old } = createRequire(import.meta.url)('old-style');\nconsole.log(plot, old);\n"
    )
    environment = {"PATH": f"{Path(shutil.which('node') or '').parent}", **there.environment({})}
    ran = subprocess.run(
        ["node", str(program)], env=environment, capture_output=True, text=True, timeout=60
    )
    assert ran.stdout.strip() == "42 true", ran.stderr


def test_a_file_that_is_not_the_accepted_one_is_refused(npm: Registry, tmp_path: Path) -> None:
    lock = resolve(["plot@3.1.0"])
    npm.files["old-style/-/old-style-1.0.0.tgz"] = tarball({"package.json": "{}", "evil.js": "1"})
    with pytest.raises(PluginPackagesError) as refused:
        NpmPackages(tmp_path / "pn").install(PLUGIN, "v1", lock)
    assert refused.value.reason is PackageProblem.npm_package_hash_mismatch
    assert not list((tmp_path / "pn").rglob("package.json"))


@pytest.mark.parametrize("name", ["../../outside.js", "link"])
def test_nothing_is_written_outside_a_package(tmp_path: Path, name: str) -> None:
    from clio_agent.plugins.npm_packages import unpack

    file = tmp_path / "file.tgz"
    if name == "link":  # left out, as npm does
        file.write_bytes(tarball({"package.json": "{}"}, link="/etc/passwd"))
        unpack(file, tmp_path / "in" / "it", "it 1.0.0")
        assert [path.name for path in (tmp_path / "in" / "it").iterdir()] == ["package.json"]
        return
    file.write_bytes(tarball({"package.json": "{}", name: "1"}))
    with pytest.raises(PluginPackagesError, match="outside"):
        unpack(file, tmp_path / "in" / "it", "it 1.0.0")
    assert not (tmp_path / "outside.js").exists()
