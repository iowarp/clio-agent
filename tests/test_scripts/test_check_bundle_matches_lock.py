"""Tests for scripts/check_bundle_matches_lock.py and the bundle install-set contract.

The bundled CLIO Desktop runtime must install exactly the ``uv.lock`` set:
one extras list (``BUNDLE_EXTRAS``) shared by the lock export and the install
in both build scripts, no package pinned outside the lock, and a check that
fails on version drift AND on packages the lock export does not cover.
"""

from __future__ import annotations

import importlib.util
import json
import platform
import re
import subprocess
import sys
import tomllib
from pathlib import Path
from types import ModuleType
from urllib.parse import unquote, urlparse

import pytest
from packaging.markers import default_environment
from packaging.tags import cpython_tags, mac_platforms
from packaging.utils import parse_wheel_filename

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "check_bundle_matches_lock.py"
PS1 = REPO_ROOT / "install" / "build-gact-runtime.ps1"
SH = REPO_ROOT / "install" / "build-gact-runtime.sh"


def _load_module() -> ModuleType:
    """Import the script as a module (scripts/ is not a package)."""
    spec = importlib.util.spec_from_file_location("check_bundle_matches_lock", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


cbl = _load_module()


def test_bundle_trim_keeps_only_pinned_public_kit_provenance(tmp_path: Path) -> None:
    """The installed launcher needs its commit for missing assets, not build paths or credentials."""
    site = tmp_path / "python" / "Lib" / "site-packages"
    url = "https://github.com/iowarp/clio-kit.git"
    vcs = {"vcs": "git", "commit_id": "a" * 40}
    origins = {
        "clio_kit-1": {"url": url, "vcs_info": {**vcs, "requested_revision": "private-branch"}},
        "clio_kit-2": {"url": "file:///build/local", "dir_info": {}},
        "clio_kit-3": {"url": url.replace("https://", "https://user@"), "vcs_info": vcs},
        "clio_kit-4": {"url": url, "vcs_info": {**vcs, "commit_id": "main"}},
        "clio_kit-5": {"url": url + "?token=example", "vcs_info": vcs},
        "other-1": {"url": url, "vcs_info": vcs},
    }
    for name, origin in origins.items():
        info = site / f"{name}.dist-info"
        info.mkdir(parents=True)
        (info / "direct_url.json").write_text(json.dumps(origin), encoding="utf-8")
    command = [sys.executable, "-I", str(REPO_ROOT / "install" / "trim_runtime.py")]
    command.extend(["--site-packages", str(site)])
    subprocess.run([*command, "--dry-run"], check=True, timeout=10)
    assert {
        path.parent.name.removesuffix(".dist-info"): json.loads(path.read_text(encoding="utf-8"))
        for path in site.glob("*.dist-info/direct_url.json")
    } == origins
    subprocess.run(command, check=True, timeout=10)
    (remaining,) = site.glob("*.dist-info/direct_url.json")
    assert remaining.parent.name == "clio_kit-1.dist-info"
    assert json.loads(remaining.read_text(encoding="utf-8")) == {"url": url, "vcs_info": vcs}


def test_standalone_resolution_entry_point_needs_no_site_packages() -> None:
    """The bare-interpreter CI resolution command must import without runtime dependencies."""
    result = subprocess.run(
        [sys.executable, "-I", "-S", str(SCRIPT), "--help"],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "--resolve" in result.stdout


@pytest.mark.parametrize("python_version", ["3.12.12", "3.13.9", "3.14.8", "3.15.0"])
@pytest.mark.parametrize("platform", ["linux", "win32", "darwin"])
def test_lock_selects_the_runtime_python_fork(
    tmp_path: Path, python_version: str, platform: str
) -> None:
    """Python 3.14 must not be compared with a Python 3.15 fork of the same package.

    The lock is synthetic: whether the real lock forks a package by interpreter
    changes with every dependency upgrade, and the selection rule must hold either way.
    """
    lock = tmp_path / "uv.lock"
    lock.write_text(
        '[[package]]\nname = "beartype"\nversion = "0.22.5"\n'
        "resolution-markers = [\"python_full_version < '3.15'\"]\n"
        '[[package]]\nname = "beartype"\nversion = "0.23.1"\n'
        "resolution-markers = [\"python_full_version >= '3.15'\"]\n",
        encoding="utf-8",
    )
    environment = dict(default_environment())
    environment.update(python_full_version=python_version, sys_platform=platform)
    locked = cbl.load_lock_versions(lock, environment)
    expected = "0.23.1" if python_version.startswith("3.15.") else "0.22.5"
    assert locked["beartype"] == expected
    wrong = "0.22.5" if expected == "0.23.1" else "0.23.1"
    assert cbl.find_drift(locked, {"beartype": expected}, {"beartype"}) == []
    assert cbl.find_drift(locked, {"beartype": wrong}, {"beartype"}) == [
        ("beartype", expected, wrong)
    ]


def test_lock_rejects_ambiguous_active_versions(tmp_path: Path) -> None:
    """A malformed lock must fail rather than silently retaining its last entry."""
    lock = tmp_path / "uv.lock"
    lock.write_text(
        '[[package]]\nname="example"\nversion="1.0"\n[[package]]\nname="example"\nversion="2.0"\n',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="selects both 1.0 and 2.0"):
        cbl.load_lock_versions(lock)


def test_runtime_markers_come_from_the_requested_interpreter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The real isolated interpreter supplies its own PEP 508 marker environment."""
    monkeypatch.setattr(platform, "machine", lambda: "build-host-only")
    observed = cbl.load_runtime_markers(Path(sys.executable))
    assert observed["python_full_version"] == platform.python_version()
    assert observed["sys_platform"] == sys.platform
    assert observed["platform_machine"] != "build-host-only"


def test_runtime_marker_probe_does_not_fall_back_to_the_host(tmp_path: Path) -> None:
    """An unavailable target must fail instead of validating against host markers."""
    with pytest.raises(RuntimeError, match="Bundled marker probe failed"):
        cbl.load_runtime_markers(tmp_path / "missing-python")


@pytest.mark.parametrize("package_name", ["iowarp-core", "msgspec"])
@pytest.mark.parametrize("python_version", [(3, 12), (3, 13), (3, 14)])
@pytest.mark.parametrize(
    "platform",
    ["win_amd64", "macosx_15_0_arm64", "manylinux_2_28_x86_64", "manylinux_2_28_aarch64"],
)
def test_locked_storage_dependencies_have_native_wheels(
    package_name: str, python_version: tuple[int, int], platform: str
) -> None:
    """Storage dependencies must ship wheels for supported interpreters and hosts."""
    lock = tomllib.loads((REPO_ROOT / "uv.lock").read_text(encoding="utf-8"))
    package = next(package for package in lock["package"] if package["name"] == package_name)
    platforms = (
        mac_platforms(version=(15, 0), arch="arm64")
        if platform == "macosx_15_0_arm64"
        else [platform]
    )
    supported = set(cpython_tags(python_version, platforms=platforms))
    for wheel in package["wheels"]:
        filename = unquote(urlparse(wheel["url"]).path.rsplit("/", 1)[-1])
        _, _, _, tags = parse_wheel_filename(filename)
        if supported.intersection(tags):
            return
    pytest.fail(
        f"{package_name} {package['version']} has no Python {python_version}/{platform} wheel"
    )


def test_locked_rasterio_has_a_bundled_macos_15_wheel() -> None:
    """The macOS 15 bundle must not compile against a runner-local GDAL install."""
    lock = tomllib.loads((REPO_ROOT / "uv.lock").read_text(encoding="utf-8"))
    rasterio = next(package for package in lock["package"] if package["name"] == "rasterio")
    supported = set(cpython_tags((3, 14), platforms=mac_platforms(version=(15, 0), arch="arm64")))
    compatible = []
    for wheel in rasterio["wheels"]:
        filename = unquote(urlparse(wheel["url"]).path.rsplit("/", 1)[-1])
        _, _, _, tags = parse_wheel_filename(filename)
        if supported.intersection(tags):
            compatible.append(filename)
    assert compatible, f"Rasterio {rasterio['version']} has no Python 3.14/macOS 15 ARM wheel"


def _code_lines(path: Path) -> list[str]:
    """Return a script's non-comment lines."""
    return [
        line
        for line in path.read_text(encoding="utf-8").splitlines()
        if not line.lstrip().startswith("#")
    ]


def test_build_scripts_share_the_checks_bundle_extras() -> None:
    """Both builders define BUNDLE_EXTRAS once, identical to the check's constant."""
    ps1 = PS1.read_text(encoding="utf-8")
    sh = SH.read_text(encoding="utf-8")
    ps1_defs = re.findall(r"^\$BundleExtras = @\((.*)\)$", ps1, flags=re.MULTILINE)
    sh_defs = re.findall(r'^BUNDLE_EXTRAS="(.*)"$', sh, flags=re.MULTILINE)
    assert len(ps1_defs) == 1 and len(sh_defs) == 1
    ps1_extras = tuple(item.strip().strip("'") for item in ps1_defs[0].split(","))
    sh_extras = tuple(sh_defs[0].split())
    assert ps1_extras == cbl.BUNDLE_EXTRAS
    assert sh_extras == cbl.BUNDLE_EXTRAS


def test_build_scripts_export_and_install_from_the_same_list() -> None:
    """The export and the install both read the list; no argonne-only export remains."""
    ps1 = PS1.read_text(encoding="utf-8")
    sh = SH.read_text(encoding="utf-8")
    assert "foreach ($extra in $BundleExtras) { $exportArgs += @('--extra', $extra) }" in ps1
    assert "$bundleSpec = \"$spec[$($BundleExtras -join ',')]\"" in ps1
    assert "for extra in $BUNDLE_EXTRAS; do EXPORT_EXTRA_ARGS=" in sh
    assert "BUNDLE_SPEC=\"${SPEC}[$(echo \"$BUNDLE_EXTRAS\" | tr ' ' ',')]\"" in sh
    for script in (ps1, sh):
        assert "'--extra', 'argonne'" not in script
        assert "--extra argonne" not in script


@pytest.mark.parametrize("path", [PS1, SH], ids=["ps1", "sh"])
def test_build_scripts_pin_nothing_outside_the_lock(path: Path) -> None:
    """No requirement pin (``name==version``) or global prerelease flag in code lines."""
    pin = re.compile(r"""['"][A-Za-z0-9_.\-\[\]]+(==|>=|~=)[0-9]""")
    offenders = [line for line in _code_lines(path) if pin.search(line)]
    assert offenders == []
    assert not any("--prerelease" in line for line in _code_lines(path))


def test_bundle_extras_exist_and_base_carries_clio_kit() -> None:
    """Every extra is declared; all services carry the pinned NDP catalog client."""
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    extras = pyproject["project"]["optional-dependencies"]
    for extra in cbl.BUNDLE_EXTRAS:
        assert extra in extras, extra
    base = pyproject["project"]["dependencies"]
    clio_kit = [req for req in base if req.startswith("clio-kit")]
    assert len(clio_kit) == 1
    locked = cbl.load_lock_versions(REPO_ROOT / "uv.lock")
    assert clio_kit[0] == f"clio-kit=={locked['clio-kit']}"


def test_real_lock_export_covers_the_bundle_packages() -> None:
    """The real export for BUNDLE_EXTRAS includes what the bundle ships.

    clio-kit is a base dependency; the Web Search adapter's deps come from the desktop extra;
    pytz is pulled in by those deps (the package that drifted unlocked).
    """
    scope = cbl.load_bundle_scope(REPO_ROOT, cbl.BUNDLE_EXTRAS)
    for name in ("clio-kit", "click", "iowarp-core", "globus-sdk", "trafilatura", "pytz"):
        assert name in scope, name
    assert "clio-agent" not in scope  # --no-emit-project


def test_parse_export_names_handles_pins_urls_markers_and_annotations() -> None:
    """Registry pins, direct URLs, markers, extras and comments parse to bare names."""
    text = (
        "# This file was autogenerated by uv\n"
        "-e .\n"
        "Click==8.3.3\n"
        "    # via clio-kit\n"
        "colorama==0.4.6 ; sys_platform == 'win32'\n"
        "clio-schemas @ git+https://github.com/iowarp/clio-schemas.git@d68c72c\n"
        "fastmcp-slim[client,server]==4.0.0b5\n"
        "Iowarp_Core==2.2.1\n"
        "\n"
    )
    assert cbl.parse_export_names(text) == {
        "click",
        "colorama",
        "clio-schemas",
        "fastmcp-slim",
        "iowarp-core",
    }


def test_find_drift_flags_mismatch_and_unlocked_but_skips_local_projects() -> None:
    """A mismatch and an out-of-export package fail; local/interpreter-seeded ones do not."""
    locked = {"click": "8.3.3", "pytz": "2026.3.post1", "iowarp-core": "2.2.1"}
    scope = {"click", "iowarp-core"}  # pytz is in the lock but NOT in this export
    installed = {
        "click": "8.3.3",
        "iowarp-core": "2.1.0",
        "pytz": "2026.4",
        "surprise": "1.0",
        "clio-agent": "0.9.4.17",
        "pip": "26.1.2",
    }
    assert cbl.find_drift(locked, installed, scope) == [
        ("iowarp-core", "2.2.1", "2.1.0"),
        ("pytz", None, "2026.4"),
        ("surprise", None, "1.0"),
    ]


def test_find_drift_is_empty_for_an_exact_install() -> None:
    """An install equal to the locked export reports no drift."""
    locked = {"click": "8.3.3", "clio-kit": "2.10.6"}
    assert cbl.find_drift(locked, dict(locked), set(locked)) == []


def test_verify_runtime_reports_named_packages_and_fails_on_drift(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """The verifier prints the named packages and a drift table, exiting 1."""
    monkeypatch.setattr(cbl, "verify_product_release", lambda _python, _project: None)
    monkeypatch.setattr(cbl, "load_runtime_markers", lambda _python: default_environment())
    monkeypatch.setattr(cbl, "load_lock_versions", lambda _lock, _environment: {"click": "8.3.3"})
    monkeypatch.setattr(cbl, "load_bundle_scope", lambda _p, _e: {"click"})
    monkeypatch.setattr(
        cbl, "load_installed_versions", lambda _py: {"click": "8.5.0", "pytz": "2026.4"}
    )
    code = cbl.verify_runtime(tmp_path / "python", tmp_path / "uv.lock", tmp_path)
    out = capsys.readouterr()
    assert code == 1
    assert "click: locked='8.3.3' installed='8.5.0'" in out.out
    assert "click: locked=8.3.3 installed=8.5.0" in out.err
    assert "pytz: NOT in the lock export, installed=2026.4" in out.err


def test_verify_runtime_passes_on_exact_install(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """Zero drift exits 0 with an OK line."""
    monkeypatch.setattr(cbl, "verify_product_release", lambda _python, _project: None)
    versions = {"click": "8.3.3", "clio-kit": "2.10.6", "iowarp-core": "2.2.1"}
    monkeypatch.setattr(cbl, "load_runtime_markers", lambda _python: default_environment())
    monkeypatch.setattr(cbl, "load_lock_versions", lambda _lock, _environment: versions)
    monkeypatch.setattr(cbl, "load_bundle_scope", lambda _p, _e: set(versions))
    monkeypatch.setattr(cbl, "load_installed_versions", lambda _py: dict(versions))
    assert cbl.verify_runtime(tmp_path / "python", tmp_path / "uv.lock", tmp_path) == 0
    assert "OK: all 3 lock-resolved packages" in capsys.readouterr().out


def test_run_uv_raises_with_stderr_on_failure() -> None:
    """A failing uv call surfaces as RuntimeError carrying uv's own message."""
    with pytest.raises(RuntimeError, match="failed"):
        cbl._run_uv(["pip", "compile", "--definitely-not-a-flag"])


def test_main_rejects_a_missing_lock(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A missing lock file is a loud exit 1, not a vacuous pass."""
    monkeypatch.setattr(
        sys, "argv", ["check", "--resolve", "--lock", str(tmp_path / "missing.lock")]
    )
    assert cbl.main() == 1
    assert "lock not found" in capsys.readouterr().err


def test_ci_resolves_the_bundle_install_set_on_every_pr() -> None:
    """The regular CI workflow (PR + push) runs the resolve check."""
    ci = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "pull_request:" in ci
    assert "python scripts/check_bundle_matches_lock.py --resolve" in ci


def test_user_updatable_components_match_the_runtime_registry() -> None:
    """The validator's exception list IS the runtime's updatable set."""
    from clio_agent.providers.components.registry import USER_UPDATABLE_COMPONENTS

    assert cbl.USER_UPDATABLE_COMPONENTS == USER_UPDATABLE_COMPONENTS


def test_user_updatable_components_are_exact_floors_in_pyproject() -> None:
    """Every exempt component is declared with a floor and NO upper bound, so an
    in-place update past the lock stays consistent with clio-agent's metadata."""
    from packaging.requirements import Requirement

    project = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    declared = [
        *project["dependencies"],
        *project["optional-dependencies"]["claude-code"],
        *project["optional-dependencies"]["copilot"],
    ]
    specs = {Requirement(item).name: Requirement(item).specifier for item in declared}
    for name in cbl.USER_UPDATABLE_COMPONENTS:
        operators = {spec.operator for spec in specs[name]}
        assert operators == {">="}, (name, str(specs[name]))


def test_a_user_updated_component_above_the_lock_is_not_drift() -> None:
    """SABOTAGE: drop the exception -> the updated SDKs show up as drift rows."""
    locked = {"openai-codex-cli-bin": "0.157.1", "claude-agent-sdk": "0.2.156"}
    scope = {"openai-codex-cli-bin"}  # claude-agent-sdk is installed on demand
    installed = {"openai-codex-cli-bin": "0.158.0", "claude-agent-sdk": "0.2.159"}
    assert cbl.find_drift(locked, installed, scope) == []


def test_the_exception_is_exact_not_a_weakened_check() -> None:
    """Below the lock, unparsable, unknown to the lock, or not an updatable name: all still drift."""
    locked = {"openai-codex-cli-bin": "0.157.1", "click": "8.3.3"}
    scope = {"openai-codex-cli-bin", "click"}
    assert cbl.find_drift(locked, {"openai-codex-cli-bin": "0.147.0"}, scope) == [
        ("openai-codex-cli-bin", "0.157.1", "0.147.0")
    ]
    assert cbl.find_drift(locked, {"openai-codex-cli-bin": "0.158.0rc1"}, scope) == [
        ("openai-codex-cli-bin", "0.157.1", "0.158.0rc1")
    ]
    assert cbl.find_drift(locked, {"claude-agent-sdk": "0.2.159"}, scope) == [
        ("claude-agent-sdk", None, "0.2.159")
    ]
    assert cbl.find_drift(locked, {"click": "8.4.0"}, scope) == [("click", "8.3.3", "8.4.0")]


def test_verify_runtime_names_user_updated_components_and_passes(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """A runtime whose SDK was updated in place still verifies, and says so by name."""
    monkeypatch.setattr(cbl, "verify_product_release", lambda _python, _project: None)
    locked = {"click": "8.3.3", "openai-codex-cli-bin": "0.157.1"}
    monkeypatch.setattr(cbl, "load_runtime_markers", lambda _python: default_environment())
    monkeypatch.setattr(cbl, "load_lock_versions", lambda _lock, _environment: locked)
    monkeypatch.setattr(cbl, "load_bundle_scope", lambda _p, _e: set(locked))
    monkeypatch.setattr(
        cbl,
        "load_installed_versions",
        lambda _py: {"click": "8.3.3", "openai-codex-cli-bin": "0.158.0"},
    )
    assert cbl.verify_runtime(tmp_path / "python", tmp_path / "uv.lock", tmp_path) == 0
    assert (
        "user-updatable component: openai-codex-cli-bin locked='0.157.1' installed='0.158.0'"
        in (capsys.readouterr().out)
    )


@pytest.mark.parametrize(
    ("imported", "installed", "matches"),
    [
        ("0.9.5b7.post2", ["0.9.5b7.post2"], True),
        ("0.9.5b7.post1", ["0.9.5b7.post2"], False),
        ("0.9.5b7.post2", ["0.9.5b7.post1"], False),
        ("0.9.5b7.post2", ["0.9.5b7.post2", "0.9.5b7.post1"], False),
        ("0.9.5b7.post2", [], False),
    ],
)
def test_product_release_rejects_partial_or_duplicate_runtime_updates(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    imported: str,
    installed: list[str],
    matches: bool,
) -> None:
    """A dependency-clean runtime still fails if its own release is wrong."""
    (tmp_path / "pyproject.toml").write_text('[project]\nversion="0.9.5b7.post2"\n')

    def probe(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        assert args[:3] == [str(tmp_path / "python"), "-I", "-c"]
        assert kwargs["timeout"] == 60
        return subprocess.CompletedProcess(
            args, 0, json.dumps({"imported": imported, "installed": installed}), ""
        )

    monkeypatch.setattr(cbl.subprocess, "run", probe)
    if matches:
        cbl.verify_product_release(tmp_path / "python", tmp_path)
    else:
        with pytest.raises(RuntimeError, match="release mismatch"):
            cbl.verify_product_release(tmp_path / "python", tmp_path)


def test_product_release_reports_real_import_failures(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """An interpreter that cannot import the runtime cannot qualify a release."""
    (tmp_path / "pyproject.toml").write_text('[project]\nversion="0.9.5b7.post2"\n')
    monkeypatch.setattr(
        cbl.subprocess,
        "run",
        lambda *_a, **_kw: subprocess.CompletedProcess([], 1, "", "missing native dependency"),
    )
    with pytest.raises(RuntimeError, match="missing native dependency"):
        cbl.verify_product_release(tmp_path / "python", tmp_path)


@pytest.mark.parametrize(
    ("tag", "version"),
    [
        ("v0.9.5", "0.9.5"),
        ("v0.9.5.1", "0.9.5.1"),
        ("v0.9.6-beta.0", "0.9.6b0"),
        ("v0.9.5-beta.7.2", "0.9.5b7.post2"),
    ],
)
def test_release_tags_map_to_their_package_version(tag: str, version: str) -> None:
    assert cbl.package_version_for_tag(tag) == version


@pytest.mark.parametrize("tag", ["v0.9.6-rc.1", "v0.9", "main", "v0.9.5.1-beta.0"])
def test_release_tag_mapping_refuses_other_tags(tag: str) -> None:
    with pytest.raises(ValueError, match="not a CLIO release tag"):
        cbl.package_version_for_tag(tag)


def test_a_tag_naming_another_release_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Build 42780090698: app labelled v0.9.6-beta.0, runtime 0.9.5.1, "update ready"."""
    (tmp_path / "pyproject.toml").write_text('[project]\nversion="0.9.5.1"\n')
    with pytest.raises(RuntimeError, match="needs pyproject.toml version '0.9.6b0'"):
        cbl.verify_release_tag(tmp_path, "v0.9.6-beta.0")
    cbl.verify_release_tag(tmp_path, "v0.9.5.1")

    monkeypatch.setattr(
        sys, "argv", ["check", "--project", str(tmp_path), "--release-tag", "v0.9.6-beta.0"]
    )
    assert cbl.main() == 1
    assert "0.9.5.1" in capsys.readouterr().err
    monkeypatch.setattr(
        sys, "argv", ["check", "--project", str(tmp_path), "--release-tag", "v0.9.5.1"]
    )
    assert cbl.main() == 0


def test_every_release_build_checks_its_tag_against_the_package() -> None:
    workflow = (REPO_ROOT / ".github/workflows/clio-bundles.yml").read_text(encoding="utf-8")
    assert '--release-tag "$RELEASE_TAG"' in workflow
    assert '--release-tag "$env:RELEASE_TAG"' in workflow
    assert workflow.count("--release-tag") == 3
