"""Release-install policy tests for CLIO's pinned dependency boundary.

Locked source installs resolve CLIO's exact dependencies, while uv's registry-backed
resolver needs each intentional prerelease declared as an explicit root. The tested
LiteLLM wheel stays exact.
"""

from __future__ import annotations

import ast
import json
import os
import re
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest
import yaml

# A cold node start under a fully loaded xdist worker has taken over 10 s on CI runners.
NODE_TIMEOUT_S = 60
ROOT = Path(__file__).resolve().parents[2]
EXPECTED_VERSION = "0.9.7.8"
#: The release the install docs name: the latest stable one. A beta changes the
#: package version only; users opt into it explicitly.
DOCUMENTED_VERSION = "0.9.7.8"
#: This tree's exact SDK roots (pyproject.toml), which the release workflow smokes
#: against the wheel it builds from this tree.
EXPECTED_DSPY = "dspy==3.4.0"
EXPECTED_FASTMCP = "fastmcp==4.2.4"
EXPECTED_FASTMCP_SLIM = "fastmcp-slim==4.2.4"
EXPECTED_FASTMCP_TASKS = "fastmcp-tasks==4.2.4"
EXPECTED_LITELLM = "litellm==1.110.2"
#: The SDK roots of the published DOCUMENTED_VERSION. The install commands in the
#: docs and the launcher's ``update`` (which installs the latest PyPI release) must
#: name that release's own pins: a newer tree's roots cannot resolve against it. The
#: release that publishes this tree moves these to the EXPECTED_* roots.
DOCUMENTED_DSPY = "dspy==3.4.0"
DOCUMENTED_FASTMCP = "fastmcp==4.2.4"
DOCUMENTED_FASTMCP_SLIM = "fastmcp-slim==4.2.4"
DOCUMENTED_FASTMCP_TASKS = "fastmcp-tasks==4.2.4"
DOCUMENTED_MCP = "mcp==2.3.0"


def _text(relative_path: str) -> str:
    """Return one repository file as UTF-8 text."""

    return (ROOT / relative_path).read_text(encoding="utf-8")


def test_pages_feature_dispatch_builds_without_publishing() -> None:
    """Qualification can dispatch a feature build without replacing the public site."""
    jobs = yaml.safe_load(_text(".github/workflows/pages.yml"))["jobs"]
    main_only = "github.ref == 'refs/heads/main' && github.event_name != 'pull_request'"
    assert jobs["deploy"]["if"] == main_only
    upload = next(
        step
        for step in jobs["build"]["steps"]
        if step.get("uses", "").startswith("actions/upload-pages-artifact@")
    )
    assert upload["if"] == main_only


def test_release_installers_explicitly_root_intentional_prereleases() -> None:
    """Every official uv path admits exact betas without a global prerelease policy."""

    expected_commands = {
        # A release is constrained by its own tag's uv.lock, whose exact pins root
        # the betas; source installs sync that lock.
        "install/install.sh": (
            '--constraint "$lockdir/constraints.txt"',
            "uv export --quiet --frozen --no-hashes --no-emit-project",
            'sync_args=(sync --locked --python "$py" --extra argonne --extra copilot --extra flowcept)',
        ),
        "install/install.ps1": (
            "--constraint $Constraints",
            "'export', '--quiet', '--frozen', '--no-hashes', '--no-emit-project'",
            "$syncArgs = @('sync', '--locked', '--python', $py, '--extra', 'argonne', '--extra', 'copilot', '--extra', 'flowcept')",
        ),
    }
    # The bundled-runtime builders root nothing themselves: they install
    # clio-agent[BUNDLE_EXTRAS] against the lock export, whose exact prerelease
    # pins root the betas (test_check_bundle_matches_lock.py covers them).

    for relative_path, commands in expected_commands.items():
        contents = _text(relative_path)
        assert "--prerelease" not in contents, relative_path
        for command in commands:
            assert command in contents, f"{relative_path} lacks narrow DSPy install: {command}"


@pytest.mark.skipif(os.name == "nt", reason="POSIX launcher")
def test_update_runs_the_brand_release_installer(tmp_path: Path) -> None:
    """The standalone launcher must use the same trusted installer as Desktop."""
    curl = tmp_path / "curl"
    curl.write_text(
        """#!/bin/bash
url="${@: -1}"
[[ "$url" != */v1/health ]] || exit 1
echo "$url" > "$CLIO_PREFIX/url"
echo 'touch "$CLIO_PREFIX/ran"'
"""
    )
    curl.chmod(0o755)
    subprocess.run(
        ["bash", ROOT / "install/clio", "update"],
        env={
            "HOME": str(tmp_path),
            "PATH": os.environ["PATH"],
            "CLIO_PREFIX": str(tmp_path),
            "CLIO_BIN_DIR": str(tmp_path),
            "CLIO_RELEASE_INSTALLER_URL": "https://example.invalid/install.sh",
        },
        check=True,
        timeout=10,
    )
    install = json.loads(_text("branding/clio/brand.json"))["backend"]["install"]
    assert (tmp_path / "url").read_text().strip() == install["unixUrl"]
    assert (tmp_path / "ran").exists()


def test_launchers_never_scope_the_host_global_clio_core_daemon() -> None:
    """One clio-core daemon per machine (owner ruling 2026-09-24): no launcher scopes it.

    The per-install state dir / CTE dir / port block made a spawned daemon compose a
    config the in-process client never read (ares, 2026-09-25: daemon on the install
    port, client waiting on 9413). Agent data still follows the install.
    """

    remote_driver = _text("src/clio_agent/gact/infrastructure/drivers.py") + _text(
        "src/clio_agent/gact/infrastructure/clio_agent_deploy.py"
    )
    for relative_path in ("install/clio", "install/clio.ps1"):
        contents = _text(relative_path)
        for scoped in ("CLIO_RUNTIME_STATE_DIR", "CLIO_ARC_CTE_DIR", "CLIO_CORE_PORT"):
            assert scoped not in contents, f"{relative_path} scopes the daemon via {scoped}"
            assert scoped not in remote_driver, f"remote driver scopes the daemon via {scoped}"
    assert "clio-core.port" not in _text("install/clio")

    shell = _text("install/clio")
    assert "export CLIO_DATA_DIR=" not in shell
    assert "user_state_dir" in shell
    assert "unset CLIO_PORT" in shell
    powershell = _text("install/clio.ps1")
    assert "$env:CLIO_DATA_DIR =" not in powershell
    assert "Remove-Item Env:CLIO_PORT" in powershell


def test_posix_launcher_allows_active_turns_to_drain_before_force_kill() -> None:
    """The fallback SIGKILL must not preempt runtime release during a busy stop."""

    shell = _text("install/clio")
    stop = shell[shell.index("stop_server() {") : shell.index("status_server() {")]
    assert "for i in $(seq 1 120)" in stop
    assert stop.index("kill -TERM") < stop.index("for i in $(seq 1 120)")
    assert stop.index("for i in $(seq 1 120)") < stop.index("kill -9")


def test_project_pins_intentional_prereleases_and_stable_litellm() -> None:
    """The package pins its intentional prereleases and tested provider wheel."""

    pyproject = tomllib.loads(_text("pyproject.toml"))
    dependencies = pyproject["project"]["dependencies"]
    assert EXPECTED_DSPY in dependencies
    assert EXPECTED_FASTMCP in dependencies
    assert EXPECTED_FASTMCP_SLIM not in dependencies
    assert EXPECTED_FASTMCP_TASKS in dependencies
    assert EXPECTED_LITELLM in dependencies


def test_desktop_update_sdk_roots_match_the_core_package_contract() -> None:
    """The selected CLIO release owns SDK pins; Desktop cannot impose competing roots."""
    from packaging.requirements import Requirement

    project = tomllib.loads(_text("pyproject.toml"))["project"]
    dependencies = {
        requirement.name: requirement
        for value in project["dependencies"]
        if (requirement := Requirement(value)).name in {"dspy", "fastmcp", "fastmcp-tasks"}
    }
    desktop = _text("external/gact-tui/desktop/src-tauri/src/supervisor_installer.rs")
    command = desktop.split("fn bundled_update_args(", 1)[1].split("\n}", 1)[0]
    assert 'format!("clio-agent[argonne,flowcept]=={version}")' in command
    assert '"--python".to_string()' in command
    assert '"--reinstall-package".to_string()' in command
    for package in {*dependencies, "fastmcp-slim"}:
        assert f'"{package}==' not in command, package


def test_release_workflow_smokes_the_built_wheel_before_publish() -> None:
    """The tag workflow installs the wheel with registry deps before publishing it."""

    workflow = _text(".github/workflows/release.yml")
    build = workflow.index("uv build")
    smoke_step = workflow.index("- name: Smoke built wheel with registry-resolved dependencies")
    smoke = workflow.index("uv tool install --python 3.14 --no-cache", smoke_step)
    version_check = workflow.index('"$UV_TOOL_BIN_DIR/clio-agent" --version')
    publish = workflow.index("run: uv publish", version_check)

    assert build < smoke < version_check < publish
    assert 'export UV_TOOL_DIR="$smoke_root/tools"' in workflow
    assert 'export UV_TOOL_BIN_DIR="$smoke_root/bin"' in workflow
    assert "-name 'clio_agent-*.whl'" in workflow
    assert "PyPI already has the identical" in workflow
    assert "local_members != remote_members" in workflow
    assert "zipfile.ZipFile" in workflow
    assert "if: steps.pypi-artifact.outputs.exists != 'true'" in workflow


def test_release_builds_follow_the_current_gact_workspace_layout() -> None:
    """Bundle and container builders consume the released root pnpm workspace."""

    bundles = _text(".github/workflows/clio-bundles.yml")
    web_image = _text("docker/Dockerfile.clio-web")
    tui_image = _text("docker/Dockerfile.clio-tui")
    docker_workflow = _text(".github/workflows/docker.yml")
    tui_builder = _text("scripts/build_clio_tui.sh")
    launcher = _text("install/clio")

    for contents in (bundles, web_image, launcher):
        assert "external/gact-tui/apps" not in contents
        assert "@clio/web" not in contents
        assert "@clio/workspace" in contents
    assert 'for cand in "$CLIO_PREFIX/clio-agent/external/gact-tui" "$HOME/gact-tui"' in launcher
    assert "GOWORK=off go build" in tui_builder
    assert '"$GACT_ROOT/package.json"' in tui_builder
    assert 'gact_release="v${gact_package_version}"' in tui_builder
    assert ".Release=${gact_release}" in tui_builder
    assert ".BuildRevision=${gact_revision}" in tui_builder
    assert 'gact_revision="${GACT_TUI_REVISION:-}"' in tui_builder
    assert 'gact_build_time="${GACT_TUI_BUILD_TIME:-}"' in tui_builder
    assert "ARG GACT_TUI_REVISION" in tui_image
    assert "ARG GACT_TUI_BUILD_TIME" in tui_image
    assert "Resolve GACT source identity" not in docker_workflow
    assert "docker/Dockerfile.clio-tui" not in docker_workflow
    assert "  tui:" not in bundles
    assert 'go version -m "$OUT"' in tui_builder
    assert '"$target_goos" == "$(go env GOHOSTOS)"' in tui_builder
    assert '"$target_goarch" == "$(go env GOHOSTARCH)"' in tui_builder
    assert '"$OUT" version' in tui_builder
    assert '"$OUT" version >/dev/null 2>&1 || true' not in tui_builder
    assert 'release_version="${RELEASE_TAG#v}"' in bundles
    assert "config.version = tauriVersion" in bundles
    assert "`${maintenance[1]}+${maintenance[2]}`" in bundles
    assert "`${beta[1]}-${beta[2]}`" in bundles
    assert 'tauri_version="${BASH_REMATCH[1]}-${BASH_REMATCH[2]}"' in bundles
    assert "+patch.${maintenance[2]}" not in bundles
    assert "config.bundle.windows.wix.version = releaseVersion" in bundles
    assert 'base="${base//$tauri_version/$release_version}"' in bundles
    assert "invalid CLIO release version" in bundles


def test_bundled_runtime_is_precompiled_before_relocation_proof() -> None:
    """Official bundles pay Python compilation cost before installation."""

    precompiler = _text("install/precompile_runtime.py")
    assert "build_app()" in precompiler
    # Checked, never unchecked: the desktop upgrades the runtime in place and
    # unchecked bytecode kept running the previous release's dependencies.
    assert "invalidation_mode=py_compile.PycInvalidationMode.CHECKED_HASH" in precompiler
    assert "invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH" not in precompiler

    for relative_path in (
        "install/build-gact-runtime.sh",
        "install/build-gact-runtime.ps1",
    ):
        script = _text(relative_path)
        # RECORD lets `uv pip install` uninstall the previous version in place.
        assert "RECORD' -delete" not in script, relative_path
        assert "Remove-Item -LiteralPath $rec" not in script, relative_path
        compile_step = script.index("compiling portable startup bytecode")
        relocation_proof = script.index("portability proof on the real object")
        assert compile_step < relocation_proof, relative_path
        assert "precompile_runtime.py" in script, relative_path
        # The runtime's children must not write bytecode into the install (#1979).
        assert "PYTHONDONTWRITEBYTECODE" in script[script.index("runtime manifest") :], (
            relative_path
        )
        # The lazily imported stdlib and the real launch's third-party imports (#1979);
        # the launch-path boot needs runtime.json, so it runs after the manifest.
        assert "--stdlib" in script[compile_step:relocation_proof], relative_path
        assert "--launch-path" in script[compile_step:relocation_proof], relative_path
        assert script.index("runtime manifest") < compile_step, relative_path
        assert "'--no-agent'" in script or '"--no-agent"' in script, relative_path
        # A bounded relocated-boot gate: fixed on POSIX, CLIO_RUNTIME_BOOT_GATE_SECONDS
        # on loaded Windows builders.
        assert re.search(r"within (30|\$bootBudget) seconds", script), relative_path
        assert "from clio_kit import cli; cli()" in script, relative_path
        assert "uvx" in script, relative_path

    windows_builder = _text("install/build-gact-runtime.ps1")
    assert "CLIO_RUNTIME_BOOT_GATE_SECONDS" in windows_builder
    assert "codex_cli_bin\\bin\\codex.exe" in windows_builder
    assert "packaged Codex provider executable is missing" in windows_builder
    assert "iowarp_core\\bin" in windows_builder
    assert "packaged clio-core launcher is missing" in windows_builder
    assert "initialize clio-core store" in windows_builder
    assert "install/arc_smoke.py" in windows_builder

    arc_smoke = _text("install/arc_smoke.py")
    assert "except ArcStoreUnavailableError" in arc_smoke  # typed: clio-core or exit 1


def test_release_workflow_smokes_the_built_wheel_with_pinned_prereleases() -> None:
    """The pre-publish wheel install uses the official installer's narrow beta roots."""
    workflow = _text(".github/workflows/release.yml")
    start = workflow.index("- name: Smoke built wheel with registry-resolved dependencies")
    end = workflow.index("- name: Check for an identical existing PyPI artifact", start)
    smoke = workflow[start:end]
    assert '"$wheel"' in smoke
    for requirement in (
        EXPECTED_DSPY,
        EXPECTED_FASTMCP,
        EXPECTED_FASTMCP_SLIM,
        EXPECTED_FASTMCP_TASKS,
    ):
        assert f"--with {requirement}" in smoke
    assert "--prerelease" not in smoke


def test_release_workflow_smokes_the_published_registry_tool() -> None:
    """After publish, CI enables the pinned betas for the registry install."""

    workflow = _text(".github/workflows/release.yml")
    publish = workflow.index("run: uv publish")
    registry_job = workflow.index("registry-smoke:")
    registry_install = workflow.index("uv tool install --python 3.14 --no-cache", registry_job)

    assert publish < registry_job < registry_install
    assert "needs: pypi" in workflow[registry_job:registry_install]
    assert f"--with {EXPECTED_FASTMCP}" in workflow[registry_install:]
    assert f"--with {EXPECTED_FASTMCP_SLIM}" in workflow[registry_install:]
    assert f"--with {EXPECTED_FASTMCP_TASKS}" in workflow[registry_install:]
    dspy_version = EXPECTED_DSPY.removeprefix("dspy==")
    assert f"assert dspy.__version__ == '{dspy_version}'" in workflow
    assert "assert hasattr(dspy, 'lm15')" in workflow


def test_documented_persistent_uv_tool_install_has_the_same_policy() -> None:
    """Stable installation examples use the current release's exact SDK roots."""

    command = (
        f"uv tool install --python 3.14 --with {DOCUMENTED_DSPY} --with {DOCUMENTED_FASTMCP} "
        f"--with {DOCUMENTED_FASTMCP_TASKS} --with {DOCUMENTED_MCP} "
        f"clio-agent=={DOCUMENTED_VERSION}"
    )
    for relative_path in ("docs/INSTALL.md", "install/README.md"):
        contents = _text(relative_path)
        assert command in contents
        assert "uvx" in contents or "uv tool run" in contents

    assert command in _text("README.md")


def test_package_init_and_lock_share_the_release_version() -> None:
    """The package metadata, import surface, and lock share the release version."""

    pyproject = tomllib.loads(_text("pyproject.toml"))
    assert pyproject["project"]["version"] == EXPECTED_VERSION

    init_tree = ast.parse(_text("src/clio_agent/__init__.py"))
    init_versions = [
        node.value.value
        for node in init_tree.body
        if isinstance(node, ast.Assign)
        and any(
            isinstance(target, ast.Name) and target.id == "__version__" for target in node.targets
        )
        and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, str)
    ]
    assert init_versions == [EXPECTED_VERSION]

    lock = _text("uv.lock")
    package_record = f'[[package]]\nname = "clio-agent"\nversion = "{EXPECTED_VERSION}"'
    assert package_record in lock


def test_source_and_ci_sync_commands_keep_uv_stable_only() -> None:
    """Contributor and CI source installs preserve the same dependency policy."""

    for relative_path in (
        "AGENTS.md",
        "docs/CONTRIBUTOR_QUICKSTART.md",
        ".github/workflows/ci.yml",
    ):
        contents = _text(relative_path)
        assert "--prerelease" not in contents, relative_path
        for line in contents.splitlines():
            if "uv sync" in line:
                assert "--prerelease" not in line, relative_path


def test_release_workflow_signs_and_publishes_the_update_manifest() -> None:
    """Signed desktop auto-update plumbing (v0.9.4.1, #A7) is wired into clio-bundles.yml."""

    bundles = _text(".github/workflows/clio-bundles.yml")

    # (f) workflow_dispatch frozen-at-tag escape hatch, decoupled from the
    # heavy build jobs (which stay push-only).
    assert "workflow_dispatch:" in bundles
    assert "tag:" in bundles
    assert "if: github.event_name == 'push'" in bundles
    assert "TAG: ${{ inputs.tag || github.ref_name }}" in bundles

    # (a) the merge script no longer forces createUpdaterArtifacts off or
    # strips the pubkey; every installed desktop reads the bundled feed.
    assert "config.bundle.createUpdaterArtifacts = false" not in bundles
    assert "delete config.plugins.updater.pubkey" not in bundles
    assert "https://github.com/iowarp/clio-agent/releases/latest/download/latest.json" in bundles
    assert (
        '"https://github.com/iowarp/clio-agent/releases/latest/download/latest-lite.json"'
        not in bundles
    )

    # (b) the Tauri build step signs with the repo secrets.
    build_idx = bundles.index("name: Tauri release build")
    stage_idx = bundles.index("name: Stage artifacts")
    build_step = bundles[build_idx:stage_idx]
    assert "TAURI_SIGNING_PRIVATE_KEY: ${{ secrets.TAURI_SIGNING_PRIVATE_KEY }}" in build_step
    assert (
        "TAURI_SIGNING_PRIVATE_KEY_PASSWORD: ${{ secrets.TAURI_SIGNING_PRIVATE_KEY_PASSWORD }}"
        in build_step
    )

    # (d) the macOS decorations assert is guarded, never fatal when the
    # branded runner isn't pinned yet.
    assert "Assert macOS traffic lights survive the brand overlay" in bundles
    assert "run-tauri-branded.mjs not present in this gact-tui pin yet" in bundles

    # (c) staging also produces + renames .sig / .app.tar.gz, and excludes
    # .sig from the bundled payload floor.
    stage_end_idx = bundles.index("name: Upload to draft release", stage_idx)
    stage_step = bundles[stage_idx:stage_end_idx]
    assert "-iname '*.sig'" in stage_step
    assert "-name '*.app.tar.gz'" in stage_step
    assert "-name '*.app.aar'" in stage_step
    assert 'base="${base%.app.aar}-bundled.app.aar"' in stage_step
    assert "scripts/release_install_plan.py" in stage_step
    assert "install-plan.${{ matrix.target }}.bundled.txt" in stage_step
    plan_idx = stage_step.index("release_install_plan.py")
    assert plan_idx < stage_step.index("SHA256SUMS.${{ matrix.target }}")  # sums cover the plan
    # The archive is made from the stapled app and verified like the updater payload.
    archive_idx = bundles.index("name: Archive the stapled macOS app")
    assert bundles.index("name: Notarize and staple the macOS DMG") < archive_idx
    assert archive_idx < bundles.index("name: Verify macOS release signatures") < stage_idx
    assert "-maxdepth 2 -type f" in stage_step  # never sweep deb work files or runtime internals
    assert "pattern='*-bundled.*'" in stage_step
    assert 'find "$stage" -type f -name "$pattern" ! -name \'*.sig\' -print0' in stage_step
    assert 'base="${base//$tauri_version/$release_version}"' in stage_step

    # (e) release-check generates + uploads the manifest before the
    # completeness check, which now reads $TAG (not $GITHUB_REF_NAME).
    check_idx = bundles.index("name: release completeness")
    manifest_idx = bundles.index("name: Generate signed Tauri update manifest", check_idx)
    completeness_idx = bundles.index("name: Assert release asset completeness", manifest_idx)
    assert check_idx < manifest_idx < completeness_idx
    manifest_step = bundles[manifest_idx:completeness_idx]
    # Both feed names serve the bundled installer (CLIO publishes only the
    # bundled desktop); a lite manifest left bundled runtimes behind.
    assert "--variant lite" not in manifest_step
    assert 'gen_tauri_update_manifest.py --tag "$TAG" --variant bundled --out latest.json' in (
        manifest_step
    )
    assert (
        'gen_tauri_update_manifest.py --tag "$TAG" --variant bundled --out latest-lite.json'
        in manifest_step
    )
    assert 'gh release upload "$TAG" latest.json latest-lite.json --clobber' in manifest_step
    assert 'gh release view "$TAG" --json assets' in bundles
    assert 'gh release view "$GITHUB_REF_NAME"' not in bundles


def test_release_is_a_draft_until_release_check_publishes_it() -> None:
    """Draft-first lifecycle: a release is never "latest" before it is complete.

    v0.9.4.19's release was created by the first asset upload, became latest
    at once, and ``releases/latest/download/latest-lite.json`` 404'd for over
    an hour while the desktop legs built. Now ONE job creates the draft, every
    uploader waits for it, and only release-check publishes -- after the
    manifest + completeness steps.
    """

    import yaml

    bundles = _text(".github/workflows/clio-bundles.yml")
    workflow = yaml.safe_load(bundles)
    jobs = workflow["jobs"]

    # No uploader may create the release as a side effect any more.
    assert "softprops/action-gh-release" not in bundles
    assert "gh release create" not in bundles

    # One creator, and it creates a draft via github_release.py ensure.
    creators = [
        name
        for name, job in jobs.items()
        if any("github_release.py ensure" in str(step.get("run", "")) for step in job["steps"])
    ]
    assert creators == ["release"]
    assert jobs["release"]["if"] == (
        "github.event_name == 'push' || inputs.rebuild_bundled || inputs.signed_macos_artifact"
    )

    # A signed macOS artifact build never creates, uploads to or publishes a release.
    ensure = next(
        step
        for step in jobs["release"]["steps"]
        if "github_release.py ensure" in str(step.get("run", ""))
    )
    assert ensure["if"] == "${{ !inputs.signed_macos_artifact }}"
    for name in ("web", "installers"):
        assert "signed_macos_artifact" not in str(jobs[name].get("if", "")), name
    desktop_upload = next(
        step
        for step in jobs["desktop"]["steps"]
        if "upload_release_assets.sh" in str(step.get("run", ""))
    )
    assert desktop_upload["if"] == "${{ !inputs.signed_macos_artifact }}"
    assert jobs["release-check"]["if"] == "always() && !inputs.signed_macos_artifact"

    # Every job that uploads waits for the creator (no concurrent create race).
    uploaders = [
        name
        for name, job in jobs.items()
        if any("upload_release_assets.sh" in str(step.get("run", "")) for step in job["steps"])
    ]
    assert sorted(uploaders) == ["desktop", "installers", "web"]
    for name in uploaders:
        assert jobs[name]["needs"] == "release", name

    # Runs for one tag are serialized, never cancelled mid-upload.
    assert workflow["concurrency"] == {
        "group": (
            "clio-bundles-${{ inputs.tag || github.ref_name }}"
            "${{ inputs.allow_pending_macos && '-beta-macos-exception' || '' }}"
            "${{ inputs.signed_macos_artifact && "
            "format('-signed-artifact-{0}', github.ref_name) || '' }}"
        ),
        "cancel-in-progress": False,
    }

    # release-check: manifest -> completeness -> notes backstop -> publish -> verify feed.
    check = jobs["release-check"]
    assert "release" in check["needs"]
    names = [step.get("name", "") for step in check["steps"]]
    order = [
        "Generate signed Tauri update manifest",
        "Assert release asset completeness",
        "Backstop release notes from CHANGELOG",
        "Publish release (draft -> public, latest)",
        "Verify the public updater feed resolves to this release",
    ]
    assert [names.index(n) for n in order] == sorted(names.index(n) for n in order)
    publish_step = check["steps"][names.index(order[3])]
    assert publish_step["run"].strip() == 'python3 scripts/github_release.py publish --tag "$TAG"'
    assert "failure" in publish_step["if"] and "cancelled" in publish_step["if"]
    verify_step = check["steps"][names.index(order[4])]
    assert verify_step["if"] == "steps.publish.outputs.made_latest == 'true'"
    assert "for feed in latest.json latest-lite.json; do" in verify_step["run"]
    assert "releases/latest/download/$feed" in verify_step["run"]
    # Publishing happens nowhere else.
    publishers = [
        (job_name, step.get("name"))
        for job_name, job in jobs.items()
        for step in job["steps"]
        if "github_release.py publish" in str(step.get("run", ""))
        or "--draft=false" in str(step.get("run", ""))
    ]
    assert publishers == [("release-check", order[3])]


@pytest.mark.parametrize(
    ("is_draft", "assets", "allowed"),
    [
        (True, [], True),
        (True, ["CLIO.Desktop_0.9.5-beta.8_amd64.deb"], True),
        (True, ["CLIO.Desktop_0.9.5-beta.8_amd64-bundled.deb"], False),
        (False, [], False),
    ],
)
def test_bundle_repair_refuses_published_or_existing_bundled_assets(
    is_draft: bool, assets: list[str], allowed: bool
) -> None:
    """Execute the actual repair guard so publication and asset immutability stay enforced."""
    workflow = yaml.safe_load(_text(".github/workflows/clio-bundles.yml"))
    run = next(
        step["run"]
        for step in workflow["jobs"]["release"]["steps"]
        if step.get("name") == "Ensure exactly one draft release for the tag"
    )
    match = re.search(r"jq -e '(.*?)' release.json", run)
    assert match is not None
    jq = shutil.which("jq")
    assert jq is not None, "The release-policy tests require jq, as hosted release runners do"
    result = subprocess.run(
        [jq, "-e", match[1]],
        input=json.dumps({"isDraft": is_draft, "assets": [{"name": name} for name in assets]}),
        text=True,
        capture_output=True,
        check=False,
        timeout=10,
    )
    assert (result.returncode == 0) == allowed, result.stderr


def test_bundle_repair_keeps_product_source_frozen_and_selects_only_missing_platforms() -> None:
    """Run the matrix projection and inspect checkout/upload boundaries for immutable repair."""
    workflow = yaml.safe_load(_text(".github/workflows/clio-bundles.yml"))
    release = workflow["jobs"]["release"]
    select = next(step["run"] for step in release["steps"] if step.get("id") == "matrix")
    match = re.search(r"value=\$\(jq -c '(.*?)' \\", select, flags=re.DOTALL)
    assert match is not None
    jq = shutil.which("jq")
    assert jq is not None
    result = subprocess.run(
        [jq, "-c", match[1], str(ROOT / ".github/desktop-bundle-matrix.json")],
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    matrix = json.loads(result.stdout)
    expected = {"x86_64-pc-windows-msvc", "x86_64-unknown-linux-gnu", "aarch64-unknown-linux-gnu"}
    assert matrix["variant"] == ["bundled"]
    assert set(matrix["target"]) == expected
    assert {entry["target"] for entry in matrix["include"]} == expected
    desktop = workflow["jobs"]["desktop"]
    # Only the artifact-only signing build uses the dispatch commit; a repair builds the tag.
    assert desktop["steps"][0]["with"]["ref"] == (
        "${{ inputs.signed_macos_artifact && github.sha || env.RELEASE_TAG }}"
    )
    tooling = desktop["steps"][1]
    assert tooling["with"]["ref"] == "${{ github.sha }}"
    assert tooling["with"]["path"] == ".release-operations"
    assert "--project" in next(
        step["run"]
        for step in desktop["steps"]
        if step.get("name") == "Verify bundled runtime matches uv.lock"
    )
    upload = next(
        step["run"] for step in desktop["steps"] if step.get("name") == "Upload to draft release"
    )
    assert 'gh release upload "$RELEASE_TAG" ./* --repo "$GITHUB_REPOSITORY"' in upload
    assert "--clobber" not in upload


def test_release_macos_gate_can_read_and_recheck_draft_assets() -> None:
    """Draft verification has visibility and can reuse the exact built release assets."""
    workflow = yaml.safe_load(_text(".github/workflows/clio-bundles.yml"))
    jobs = workflow["jobs"]
    startup = jobs["macos-startup"]
    assert startup.get("permissions", {}).get("contents") == "write"
    assert "!cancelled()" in startup["if"]
    assert "inputs.verify_macos" in startup["if"]
    assert "failure" in startup["if"]
    assert startup["env"]["RELEASE_TAG"] == "${{ inputs.tag || github.ref_name }}"
    checkout = startup["steps"][0]
    # A dispatched re-check runs the current smoke tooling against the tag's assets.
    assert checkout["with"]["ref"] == (
        "${{ github.event_name == 'workflow_dispatch' && github.sha || env.RELEASE_TAG }}"
    )
    boot = next(step for step in startup["steps"] if "run" in step)
    assert boot["run"].count('gh release download "$RELEASE_TAG"') == 2
    assert "shasum -a 256 --check" in boot["run"]
    assert "smoke_macos_bundle.py" in boot["run"]
    # #1979: the release DMG must survive --prepare-runtime, web search and Office.
    assert "--exercise" in boot["run"]

    # PyYAML's YAML 1.1 loader interprets the unquoted Actions key `on` as True.
    triggers = workflow.get("on", workflow.get(True))
    assert triggers["workflow_dispatch"]["inputs"]["verify_macos"]["type"] == "boolean"
    publish_step = next(
        step for step in jobs["release-check"]["steps"] if step.get("id") == "publish"
    )
    # A failed requested startup check must block dispatch publication too.
    assert publish_step["if"].strip() == (
        "!contains(needs.*.result, 'failure') && !contains(needs.*.result, 'cancelled')"
    )


def test_beta_macos_exception_is_explicit_guarded_and_disclosed() -> None:
    """Only approved beta dispatch uses partial Mac manifests; other builds stay frozen."""
    workflow = yaml.safe_load(_text(".github/workflows/clio-bundles.yml"))
    triggers = workflow.get("on", workflow.get(True))
    flag = triggers["workflow_dispatch"]["inputs"]["allow_pending_macos"]
    assert flag["type"] == "boolean" and flag["default"] is False
    check = workflow["jobs"]["release-check"]
    assert "github.event_name == 'workflow_dispatch'" in check["env"]["ALLOW_PENDING_MACOS"]
    assert check["steps"][0]["with"]["ref"] == (
        "${{ inputs.allow_pending_macos && github.ref || env.TAG }}"
    )
    steps = {step.get("name"): step for step in check["steps"]}
    generate = steps["Generate signed Tauri update manifest"]["run"]
    assert generate.index("expected_assets(") < generate.index("gh release upload")
    assert "manifest_args=(--allow-missing darwin-aarch64,darwin-x86_64)" in generate
    completeness = steps["Assert release asset completeness"]["run"]
    assert 'completeness_args=(--tag "$TAG" --allow-missing-macos)' in completeness
    disclose = steps["Disclose deferred macOS Desktop qualification"]
    assert disclose["if"] == "env.ALLOW_PENDING_MACOS == 'true'"
    assert "macOS Desktop qualification is deferred for this beta" in disclose["run"]


def test_release_completeness_expects_signed_updater_assets() -> None:
    """check_release_completeness.py's EXPECTED_ASSETS covers the new signed-update assets."""

    from scripts.check_release_completeness import EXPECTED_ASSETS

    labels = {label for label, _ in EXPECTED_ASSETS}
    for expected_label in (
        "bundled nsis sig (x86_64 Windows)",
        "bundled macOS updater bundle (aarch64)",
        "bundled macOS updater sig (aarch64)",
        "Tauri update manifest (bundled)",
        "Tauri update manifest (legacy name)",
    ):
        assert expected_label in labels
    # CLIO publishes only the bundled desktop.
    assert not any(label.startswith("lite ") for label in labels)


def test_clio_brand_overlay_declares_the_updater() -> None:
    """The CLIO Tauri brand overlay ships its own updater endpoint + pubkey."""

    import json

    overlay = json.loads(_text("branding/clio/tauri.clio.conf.json"))
    assert overlay["bundle"]["createUpdaterArtifacts"] is True
    updater = overlay["plugins"]["updater"]
    assert updater["endpoints"] == [
        "https://github.com/iowarp/clio-agent/releases/latest/download/latest.json"
    ]
    assert updater["pubkey"]
    assert updater["windows"]["installMode"] == "passive"


def _verify_tag_step() -> str:
    """Return the release workflow's tag-vs-version check script."""

    workflow = yaml.safe_load(_text(".github/workflows/release.yml"))
    for job in workflow["jobs"].values():
        for step in job.get("steps", []):
            if step.get("name") == "Verify tag matches package version":
                return str(step["run"])
    raise AssertionError("release.yml lost its tag-vs-version check")


def _run_tag_check(tmp_path: Path, tag: str, package_version: str) -> int:
    """Run the real check script with ``uv version --short`` answering ``package_version``."""

    bash = "C:/Program Files/Git/bin/bash.exe" if os.name == "nt" else shutil.which("bash")
    assert bash is not None, "the release check is a bash script"

    def shell_path(path: Path) -> str:
        value = path.as_posix()
        return f"/{value[0].lower()}{value[2:]}" if os.name == "nt" else value

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    uv = bin_dir / "uv"
    uv.write_text(f"#!/usr/bin/env bash\necho {package_version}\n", encoding="utf-8", newline="\n")
    uv.chmod(0o755)
    script = tmp_path / "check.sh"
    script.write_text(_verify_tag_step(), encoding="utf-8", newline="\n")
    for name in ("github_env", "github_output"):
        (tmp_path / name).write_text("", encoding="utf-8")
    env = {
        **os.environ,
        "TEST_PATH": f"{shell_path(bin_dir)}:/usr/bin:/bin",
        "GITHUB_REF_NAME": tag,
        "GITHUB_ENV": shell_path(tmp_path / "github_env"),
        "GITHUB_OUTPUT": shell_path(tmp_path / "github_output"),
    }
    return subprocess.run(
        [
            bash,
            "-c",
            'export PATH="$TEST_PATH"; exec bash "$1"',
            "release-test",
            shell_path(script),
        ],
        env=env,
        check=False,
        timeout=10,
    ).returncode


def test_release_tag_check_accepts_a_beta_tag_for_its_pep440_version(tmp_path: Path) -> None:
    """vX.Y.Z-beta.N publishes the package version X.Y.ZbN; mismatches still fail."""

    assert _run_tag_check(tmp_path, "v0.9.5-beta.1", "0.9.5b1") == 0
    # Every later step (wheel smoke, PyPI lookup, registry smoke) names the
    # package by this exported version, never by the tag.
    assert (tmp_path / "github_env").read_text(encoding="utf-8") == "PKG_VERSION=0.9.5b1\n"
    assert (tmp_path / "github_output").read_text(encoding="utf-8") == "version=0.9.5b1\n"
    assert _run_tag_check(tmp_path, "v0.9.4.24", "0.9.4.24") == 0
    assert _run_tag_check(tmp_path, "v0.9.5-beta.2", "0.9.5b1") != 0
    assert _run_tag_check(tmp_path, "v0.9.5-beta.1", "0.9.5") != 0


@pytest.mark.parametrize(
    ("public", "package"),
    [("v0.9.5-beta.5.1", "0.9.5b5.post1"), ("v0.9.5-beta.5.2", "0.9.5b5.post2")],
)
def test_beta_hotfix_tag_matches_its_pep440_post_release(
    tmp_path: Path,
    public: str,
    package: str,
) -> None:
    """Each hotfix publishes its distinct, ordered Python version."""
    assert _run_tag_check(tmp_path, public, package) == 0
    assert (tmp_path / "github_output").read_text() == f"version={package}\n"
    assert _run_tag_check(tmp_path, public, "0.9.5b5") != 0


def test_actual_desktop_config_preserves_beta_hotfix_and_msi_order(tmp_path: Path) -> None:
    """Execute the real Node merge script for hotfix, next beta and stable tags."""
    import json
    import re

    workflow = yaml.safe_load(_text(".github/workflows/clio-bundles.yml"))
    steps = workflow["jobs"]["desktop"]["steps"]
    build = next(step["run"] for step in steps if step.get("name") == "Tauri release build")
    match = re.search(r"<<'NODE'\n(.*?)\nNODE", build, flags=re.DOTALL)
    assert match is not None
    for public, app, msi in (
        ("0.9.5-beta.5.1", "0.9.5-5+1", "0.9.5.5001"),
        ("0.9.5-beta.5.2", "0.9.5-5+2", "0.9.5.5002"),
        ("0.9.5-beta.6", "0.9.5-6", "0.9.5.6000"),
        ("0.9.4.24", "0.9.4+24", "0.9.4.24"),
    ):
        output = tmp_path / "config.json"
        result = subprocess.run(
            [
                "node",
                "-",
                "lite",
                str(ROOT / "branding/clio/tauri.clio.conf.json"),
                str(output),
                public,
            ],
            input=match.group(1),
            text=True,
            capture_output=True,
            check=False,
            timeout=NODE_TIMEOUT_S,
        )
        assert result.returncode == 0, result.stderr
        config = json.loads(output.read_text())
        assert config["version"] == app
        assert config["bundle"]["windows"]["wix"]["version"] == msi


@pytest.mark.parametrize(
    ("variant", "platform"),
    [("bundled", "Windows"), ("lite", "Windows"), ("bundled", "Linux"), ("lite", "Linux")],
)
def test_actual_desktop_config_inherits_only_its_platform_pack_optimizations(
    tmp_path: Path, variant: str, platform: str
) -> None:
    """Run the shipping merge against a pinned UI overlay, retaining brand/signing policy."""
    import json
    import re

    steps = yaml.safe_load(_text(".github/workflows/clio-bundles.yml"))["jobs"]["desktop"]["steps"]
    build = next(step["run"] for step in steps if step.get("name") == "Tauri release build")
    match = re.search(r"<<'NODE'\n(.*?)\nNODE", build, flags=re.DOTALL)
    assert match is not None
    ui = tmp_path / "desktop/src-tauri"
    ui.mkdir(parents=True)
    (ui / "tauri.bundled.conf.json").write_text(
        json.dumps({"bundle": {"resources": ["gact-runtime/**/*"]}})
    )
    (ui / "tauri.bundled.windows-pack.conf.json").write_text(
        json.dumps(
            {
                "bundle": {
                    "resources": ["gact-runtime.tar.zst", "gact-runtime.pack.json"],
                    "windows": {"nsis": {"compression": "zlib"}},
                }
            }
        )
    )
    output = tmp_path / "config.json"
    result = subprocess.run(
        [
            "node",
            "-",
            variant,
            str(ROOT / "branding/clio/tauri.clio.conf.json"),
            str(output),
            "0.9.5-beta.5.2",
        ],
        input=match.group(1),
        text=True,
        capture_output=True,
        check=False,
        timeout=NODE_TIMEOUT_S,
        cwd=tmp_path,
        env={**os.environ, "RUNNER_OS": platform, "GITHUB_WORKSPACE": str(ROOT)},
    )
    assert result.returncode == 0, result.stderr
    config = json.loads(output.read_text())
    brand = json.loads(_text("branding/clio/tauri.clio.conf.json"))
    assert config["plugins"]["updater"]["pubkey"] == brand["plugins"]["updater"]["pubkey"]
    assert config["bundle"]["createUpdaterArtifacts"] == brand["bundle"]["createUpdaterArtifacts"]
    assert config["bundle"]["externalBin"] == brand["bundle"]["externalBin"]
    assert config["bundle"]["windows"]["wix"]["version"] == "0.9.5.5002"
    nsis = config["bundle"]["windows"]["nsis"]
    assert nsis["headerImage"] == brand["bundle"]["windows"]["nsis"]["headerImage"]
    assert nsis["sidebarImage"] == brand["bundle"]["windows"]["nsis"]["sidebarImage"]
    if variant == "bundled" and platform == "Windows":
        assert nsis["compression"] == "zlib"
        assert config["bundle"]["resources"] == ["gact-runtime.tar.zst", "gact-runtime.pack.json"]
    else:
        assert nsis.get("compression") == brand["bundle"]["windows"]["nsis"].get("compression")
    linux = config["bundle"].get("linux", {})
    if platform == "Linux":
        scripts = ROOT / "install/linux-package"
        for package in (linux["deb"], linux["rpm"]):
            assert package["postInstallScript"] == str(scripts / "postinst")
            assert package["preRemoveScript"] == str(scripts / "prerm")
            assert package["postRemoveScript"] == str(scripts / "postrm")
            assert ("zstd" in package.get("depends", [])) == (variant == "bundled")
        if variant == "bundled":
            assert config["bundle"]["resources"] == [
                "gact-runtime.tar.zst",
                "gact-runtime.pack.json",
                "gact-runtime.unpack.sh",
            ]
    else:
        assert "postInstallScript" not in linux.get("deb", {})


def test_release_steps_after_the_check_use_the_package_version() -> None:
    """Only the tag check reads the tag; the rest use the package version it exports."""

    workflow = _text(".github/workflows/release.yml")
    assert workflow.count('"${GITHUB_REF_NAME#v}"') == 1
    assert workflow.count('version="$PKG_VERSION"') == 3
    assert "PKG_VERSION: ${{ needs.pypi.outputs.version }}" in workflow


def test_a_beta_tag_never_moves_the_latest_container_image() -> None:
    """ghcr `latest` follows stable tags only."""

    docker = _text(".github/workflows/docker.yml")
    workflow = yaml.safe_load(docker)
    metadata = next(step for step in workflow["jobs"]["build"]["steps"] if step.get("id") == "meta")
    # type=match adds latest independently of the explicit type=raw rule.
    assert metadata["with"]["flavor"] == "latest=false"
    assert (
        "type=raw,value=latest,enable=${{ startsWith(github.ref, 'refs/tags/v') "
        "&& !contains(github.ref_name, '-') }}"
    ) in docker


def test_container_channel_recovery_cannot_rebuild_versioned_images() -> None:
    """Explicit recovery writes the mutable channel without running the builder."""

    workflow = yaml.safe_load(_text(".github/workflows/docker.yml"))
    jobs = workflow["jobs"]
    assert jobs["build"]["if"] == "inputs.restore_stable_latest == ''"
    recovery = jobs["restore-stable-latest"]
    assert recovery["if"] == (
        "github.event_name == 'workflow_dispatch' && inputs.restore_stable_latest != ''"
    )
    assert recovery["permissions"] == {"contents": "read", "packages": "write"}
    assert not any("build-push-action" in step.get("uses", "") for step in recovery["steps"])
    for step in recovery["steps"]:
        if step.get("uses", "").startswith("docker/metadata-action@"):
            assert step["with"]["flavor"] == "latest=false"
    runner = recovery["steps"][-1]
    assert '--version "$STABLE_VERSION" --expected-latest "$EXPECTED_LATEST"' in runner["run"]


def test_signed_macos_artifact_builds_only_the_bundled_apple_silicon_leg() -> None:
    """The artifact-only Developer ID build selects one leg and checks out the dispatch ref."""
    workflow = yaml.safe_load(_text(".github/workflows/clio-bundles.yml"))
    select = next(
        step["run"] for step in workflow["jobs"]["release"]["steps"] if step.get("id") == "matrix"
    )
    branch = select.split('elif [ "$SIGNED_MACOS_ARTIFACT" = true ]; then', 1)[1]
    match = re.search(r"value=\$\(jq -c '(.*?)' \\", branch, flags=re.DOTALL)
    assert match is not None
    jq = shutil.which("jq")
    assert jq is not None
    result = subprocess.run(
        [jq, "-c", match[1], str(ROOT / ".github/desktop-bundle-matrix.json")],
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    matrix = json.loads(result.stdout)
    assert matrix["variant"] == ["bundled"]
    assert matrix["target"] == ["aarch64-apple-darwin"]
    assert [entry["target"] for entry in matrix["include"]] == ["aarch64-apple-darwin"]
    assert matrix["include"][0]["os"].startswith("macos-")
    desktop = workflow["jobs"]["desktop"]
    assert desktop["environment"] == (
        "${{ startsWith(matrix.os, 'macos') && 'release-mac-signing' || '' }}"
    )
    assert desktop["steps"][0]["with"]["ref"] == (
        "${{ inputs.signed_macos_artifact && github.sha || env.RELEASE_TAG }}"
    )


def test_tauri_build_keeps_the_runtime_signed_by_macos_sign_runtime() -> None:
    """gact-tui's runner must not re-sign the runtime with its own entitlements."""
    steps = yaml.safe_load(_text(".github/workflows/clio-bundles.yml"))["jobs"]["desktop"]["steps"]
    builds = [step for step in steps if "tauri build" in step.get("run", "")]
    assert builds
    for step in builds:
        assert step["env"]["CLIO_MACOS_SIGN_RUNTIME"] == "0"
