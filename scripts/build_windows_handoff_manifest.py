"""Verify the built Windows candidate runtime/Web/NSIS bundle and emit artifact-manifest.json.

Proof-only helper used by the temporary hosted Windows handoff workflow so one
single build produces a verified, self-describing common artifact reused by
upgrade/teardown, Activity, mixed-task, and peer drivers without rebuilding.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import tomllib
import zipfile
from pathlib import Path
from typing import Any

_SHA40_RE = re.compile(r"^[0-9a-f]{40}$")


def _validate_sha40(value: str, label: str) -> str:
    cleaned = value.strip().lower()
    if not _SHA40_RE.fullmatch(cleaned):
        raise RuntimeError(f"{label} must be a full 40-hex commit SHA, got {value!r}")
    return cleaned


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _git_head(repo: Path) -> str:
    return _validate_sha40(
        subprocess.check_output(
            ["git", "-C", str(repo), "rev-parse", "HEAD"],
            text=True,
            encoding="utf-8",
        ),
        f"git HEAD of {repo}",
    )


def _git_submodule_gitlink(repo: Path, rel_path: str) -> str:
    out = subprocess.check_output(
        ["git", "-C", str(repo), "ls-tree", "HEAD", rel_path],
        text=True,
        encoding="utf-8",
    ).strip()
    parts = out.split()
    if len(parts) < 4 or parts[0] != "160000" or parts[1] != "commit":
        raise RuntimeError(f"Expected gitlink at {rel_path!r} in {repo}, got {out!r}")
    return _validate_sha40(parts[2], f"gitlink {rel_path}")


def _verify_product_checkout(repo: Path, expected_product_sha: str) -> tuple[str, str, str]:
    agent_sha = _git_head(repo)
    if agent_sha != expected_product_sha:
        raise RuntimeError(
            f"Product checkout HEAD mismatch: got {agent_sha}, expected {expected_product_sha}"
        )
    dirty_tracked = subprocess.check_output(
        ["git", "-C", str(repo), "diff", "--name-only", "--", ".", ":(exclude)external/gact-tui"],
        text=True,
        encoding="utf-8",
    ).strip()
    if dirty_tracked:
        raise RuntimeError(
            f"Product checkout has modified tracked files outside external/gact-tui: {dirty_tracked}"
        )
    ui_expected = _git_submodule_gitlink(repo, "external/gact-tui")
    ui_sha = _git_head(repo / "external" / "gact-tui")
    if ui_sha != ui_expected:
        raise RuntimeError(
            f"external/gact-tui HEAD mismatch: got {ui_sha}, product gitlink expects {ui_expected}"
        )
    mp_expected = _git_submodule_gitlink(repo, "external/clio-agent-marketplace")
    marketplace_sha = _git_head(repo / "external" / "clio-agent-marketplace")
    if marketplace_sha != mp_expected:
        raise RuntimeError(
            "external/clio-agent-marketplace HEAD mismatch: "
            f"got {marketplace_sha}, product gitlink expects {mp_expected}"
        )
    return agent_sha, ui_sha, marketplace_sha


def _locked_package(lock_data: dict[str, Any], name: str) -> dict[str, Any]:
    for pkg in lock_data.get("package", []):
        if pkg.get("name") == name:
            src = pkg.get("source") or {}
            git_url = str(src.get("git") or "")
            commit = git_url.rsplit("#", 1)[1] if "#" in git_url else None
            return {
                "name": name,
                "version": pkg.get("version"),
                "source": src,
                "git_commit": commit,
            }
    raise RuntimeError(f"Package {name!r} not found in uv.lock")


def _probe_runtime(runtime_dir: Path) -> dict[str, Any]:
    py = runtime_dir / "python" / "python.exe"
    if not py.is_file():
        raise RuntimeError(f"Missing bundled python.exe at {py}")
    coder_exe = runtime_dir / "python" / "Scripts" / "clio-coder.exe"
    if not coder_exe.is_file():
        raise RuntimeError(f"Missing bundled clio-coder.exe at {coder_exe}")

    coder_help = subprocess.run(
        [str(coder_exe), "acp", "--help"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=False,
    )
    if coder_help.returncode != 0:
        raise RuntimeError(
            f"clio-coder.exe acp --help failed (rc={coder_help.returncode}): "
            f"{coder_help.stderr or coder_help.stdout}"
        )

    probe_code = r"""
import hashlib, importlib.metadata, json
from pathlib import Path
import clio_agent
from clio_agent.plugins.service import (
    DEFAULT_MARKETPLACE,
    DEFAULT_MARKETPLACE_COMMIT,
    DEFAULT_MARKETPLACE_URL,
)
from clio_coder import fx_packaging, launcher, provider_auth
import clio_kit
from clio_kit import component_source, component_store

site = Path(clio_kit.__file__).resolve().parent.parent
kit_dists = sorted(site.glob("clio_kit-*.dist-info"))
direct_url_path = kit_dists[0] / "direct_url.json" if kit_dists else None
direct_url = (
    json.loads(direct_url_path.read_text(encoding="utf-8"))
    if direct_url_path and direct_url_path.is_file()
    else None
)
src = component_source.installed_source()
components_file = Path(component_store.INDEX_FILE).resolve()
components_sha = hashlib.sha256(components_file.read_bytes()).hexdigest()
provider_auth_file = Path(provider_auth.__file__).resolve()
entry_point = launcher.installed_entry_point()

print(json.dumps({
    "clio_agent_version": clio_agent.__version__,
    "default_marketplace_name": DEFAULT_MARKETPLACE,
    "default_marketplace_url": DEFAULT_MARKETPLACE_URL,
    "default_marketplace_commit": DEFAULT_MARKETPLACE_COMMIT,
    "clio_kit_version": importlib.metadata.version("clio-kit"),
    "clio_kit_direct_url": direct_url,
    "clio_kit_installed_source": {
        "kind": src.kind,
        "location": src.location,
        "commit": src.commit,
        "archive_url": component_source.archive_url(src),
    } if src is not None else None,
    "clio_kit_components_path": str(components_file),
    "clio_kit_components_sha256": components_sha,
    "clio_schemas_version": importlib.metadata.version("clio-schemas"),
    "clio_coder_entry_point": str(entry_point),
    "clio_coder_entry_point_exists": entry_point.is_file(),
    "clio_coder_provider_auth_file": str(provider_auth_file),
    "clio_coder_provider_auth_on_disk": provider_auth_file.is_file(),
    "clio_coder_fx_release_version": fx_packaging.FX_RELEASE_VERSION,
}))
"""
    out = subprocess.check_output(
        [str(py), "-I", "-B", "-c", probe_code],
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    info = json.loads(out)
    info["clio_coder_exe_sha256"] = _sha256(coder_exe)
    info["clio_coder_acp_help_ok"] = True
    return info


def _inspect_prebuilt_marketplace(
    runtime_dir: Path, marketplace_name: str = "clio"
) -> dict[str, Any]:
    bundle_zip = runtime_dir / "marketplace" / "bundle.zip"
    if not bundle_zip.is_file():
        raise RuntimeError(f"Missing prebuilt marketplace archive at {bundle_zip}")
    with zipfile.ZipFile(bundle_zip, "r") as zf:
        state = json.loads(zf.read("state.json").decode("utf-8"))
        names = zf.namelist()
    marketplaces = state.get("marketplaces") or {}
    default_entry = marketplaces.get(marketplace_name)
    if not isinstance(default_entry, dict) or not default_entry:
        raise RuntimeError(
            f"Prebuilt marketplace/bundle.zip missing row {marketplace_name!r}; "
            f"available marketplaces={sorted(marketplaces)}"
        )
    plugins = sorted((state.get("plugins") or {}).keys())
    return {
        "bundle_zip": "marketplace/bundle.zip",
        "bundle_zip_sha256": _sha256(bundle_zip),
        "bundle_zip_entries": len(names),
        "state_version": state.get("version"),
        "marketplace": default_entry,
        "plugin_count": len(plugins),
        "plugins": plugins,
    }


def _pack_web_dist(web_dist: Path, dest_zip: Path) -> dict[str, Any]:
    if not (web_dist / "index.html").is_file():
        raise RuntimeError(f"Missing built Web dist index.html under {web_dist}")
    dest_zip.parent.mkdir(parents=True, exist_ok=True)
    file_count = 0
    with zipfile.ZipFile(dest_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for item in sorted(web_dist.rglob("*")):
            if item.is_file():
                arcname = Path("web-dist") / item.relative_to(web_dist)
                zf.write(item, arcname.as_posix())
                file_count += 1
    return {
        "file": dest_zip.name,
        "sha256": _sha256(dest_zip),
        "size_bytes": dest_zip.stat().st_size,
        "file_count": file_count,
        "extract_root": "web-dist",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--expected-product-sha", required=True)
    parser.add_argument("--proof-sha", required=True)
    parser.add_argument("--proof-ref", default=None)
    parser.add_argument("--workflow-run-id", default=None)
    parser.add_argument("--repository", default=None)
    parser.add_argument("--runtime-dir", type=Path, required=True)
    parser.add_argument("--runtime-archive", type=Path, required=True)
    parser.add_argument("--pack-manifest", type=Path, required=True)
    parser.add_argument("--web-dist", type=Path, required=True)
    parser.add_argument("--nsis-installer", type=Path, required=True)
    parser.add_argument("--desktop-version", required=True)
    parser.add_argument("--lock-check-passed", action="store_true")
    parser.add_argument("--artifact-dir", type=Path, required=True)
    args = parser.parse_args()

    expected_product_sha = _validate_sha40(args.expected_product_sha, "--expected-product-sha")
    proof_sha = _validate_sha40(args.proof_sha, "--proof-sha")
    if proof_sha == expected_product_sha:
        raise RuntimeError(
            "Proof SHA must be distinct from the verified product SHA "
            f"(both were {expected_product_sha})"
        )

    repo = args.repo.resolve(strict=True)
    runtime_dir = args.runtime_dir.resolve(strict=True)
    runtime_archive = args.runtime_archive.resolve(strict=True)
    pack_manifest_path = args.pack_manifest.resolve(strict=True)
    web_dist = args.web_dist.resolve(strict=True)
    nsis_installer = args.nsis_installer.resolve(strict=True)
    artifact_dir = args.artifact_dir.resolve()
    artifact_dir.mkdir(parents=True, exist_ok=True)

    agent_sha, ui_sha, marketplace_sha = _verify_product_checkout(repo, expected_product_sha)
    sha8 = agent_sha[:8]

    # Verify desktop version and filenames are tied to the verified product SHA
    if f"-dev.g{sha8}" not in args.desktop_version:
        raise RuntimeError(
            f"desktop_version {args.desktop_version!r} does not carry verified product SHA8 {sha8!r}"
        )
    expected_runtime_name = f"gact-runtime-candidate-{sha8}-windows-x64.tar.zst"
    if runtime_archive.name != expected_runtime_name:
        raise RuntimeError(
            f"Runtime archive filename {runtime_archive.name!r} != expected {expected_runtime_name!r}"
        )
    if sha8 not in nsis_installer.name:
        raise RuntimeError(
            f"NSIS installer filename {nsis_installer.name!r} does not carry product SHA8 {sha8!r}"
        )

    pyproject = tomllib.loads((repo / "pyproject.toml").read_text(encoding="utf-8"))
    lock_data = tomllib.loads((repo / "uv.lock").read_text(encoding="utf-8"))
    locked_kit = _locked_package(lock_data, "clio-kit")
    locked_schemas = _locked_package(lock_data, "clio-schemas")

    runtime_probe = _probe_runtime(runtime_dir)
    prebuilt_marketplace = _inspect_prebuilt_marketplace(
        runtime_dir,
        marketplace_name=str(runtime_probe["default_marketplace_name"]),
    )

    # Strict cross-checks between uv.lock, submodule heads, and built runtime
    if runtime_probe["default_marketplace_commit"] != marketplace_sha:
        raise RuntimeError(
            "Marketplace pin mismatch: "
            f"DEFAULT_MARKETPLACE_COMMIT={runtime_probe['default_marketplace_commit']} "
            f"vs submodule={marketplace_sha}"
        )
    prebuilt_commit = (prebuilt_marketplace.get("marketplace") or {}).get("commit")
    if prebuilt_commit != marketplace_sha:
        raise RuntimeError(
            f"Prebuilt marketplace/bundle.zip commit mismatch: {prebuilt_commit} vs {marketplace_sha}"
        )
    if locked_kit["git_commit"]:
        direct_commit = (
            ((runtime_probe.get("clio_kit_direct_url") or {}).get("vcs_info") or {}).get("commit_id")
        )
        if direct_commit != locked_kit["git_commit"]:
            raise RuntimeError(
                f"Installed clio-kit direct_url.json commit mismatch: {direct_commit} vs {locked_kit['git_commit']}"
            )
        inst_src = runtime_probe.get("clio_kit_installed_source") or {}
        if inst_src.get("commit") != locked_kit["git_commit"] or not inst_src.get("archive_url"):
            raise RuntimeError(f"Installed clio-kit fallback source invalid: {inst_src!r}")
    if not runtime_probe.get("clio_coder_provider_auth_on_disk"):
        raise RuntimeError("clio_coder.provider_auth.__file__ is not unpacked on disk")

    web_zip = artifact_dir / f"web-dist-{ui_sha[:8]}.zip"
    web_info = _pack_web_dist(web_dist, web_zip)

    # Copy reusable deliverables into artifact_dir and verify exact byte/hash integrity
    out_nsis = artifact_dir / nsis_installer.name
    out_runtime = artifact_dir / runtime_archive.name
    out_pack = artifact_dir / pack_manifest_path.name
    for src, dst in (
        (nsis_installer, out_nsis),
        (runtime_archive, out_runtime),
        (pack_manifest_path, out_pack),
    ):
        if src.resolve() != dst.resolve():
            dst.write_bytes(src.read_bytes())

    nsis_sha256 = _sha256(out_nsis)
    nsis_size = out_nsis.stat().st_size
    if nsis_sha256 != _sha256(nsis_installer) or nsis_size <= 0:
        raise RuntimeError("Copied NSIS installer failed integrity verification")

    runtime_sha256 = _sha256(out_runtime)
    runtime_size = out_runtime.stat().st_size
    if runtime_sha256 != _sha256(runtime_archive) or runtime_size <= 0:
        raise RuntimeError("Copied runtime archive failed integrity verification")

    pack_sha256 = _sha256(out_pack)
    if pack_sha256 != _sha256(pack_manifest_path):
        raise RuntimeError("Copied pack manifest failed integrity verification")
    pack_content = json.loads(out_pack.read_text(encoding="utf-8"))

    # Verify gact-runtime.pack.json metadata matches the exact uploaded archive
    if pack_content.get("schema") != 1:
        raise RuntimeError(f"Unexpected pack manifest schema: {pack_content.get('schema')!r}")
    if pack_content.get("sha256") != runtime_sha256:
        raise RuntimeError(
            "Pack manifest sha256 mismatch against runtime archive: "
            f"pack={pack_content.get('sha256')!r} vs archive={runtime_sha256!r}"
        )
    if pack_content.get("archive_bytes") != runtime_size:
        raise RuntimeError(
            "Pack manifest archive_bytes mismatch against runtime archive: "
            f"pack={pack_content.get('archive_bytes')!r} vs archive={runtime_size!r}"
        )
    if pack_content.get("asset") != out_runtime.name:
        raise RuntimeError(
            "Pack manifest asset mismatch against runtime archive filename: "
            f"pack={pack_content.get('asset')!r} vs archive={out_runtime.name!r}"
        )
    if pack_content.get("url"):
        raise RuntimeError(
            f"Nonpublishing candidate pack manifest must not carry a release URL: {pack_content.get('url')!r}"
        )
    if int(pack_content.get("runtime_files") or 0) <= 0 or int(pack_content.get("runtime_bytes") or 0) <= 0:
        raise RuntimeError(f"Pack manifest has invalid runtime counts: {pack_content!r}")

    manifest = {
        "schema": 1,
        "platform": "windows-x64",
        "unsigned_candidate_build": True,
        "desktop_version": args.desktop_version,
        "lock_check_passed": bool(args.lock_check_passed),
        "proof": {
            "commit": proof_sha,
            "ref": args.proof_ref,
            "workflow_run_id": args.workflow_run_id,
            "repository": args.repository,
        },
        "pins": {
            "clio_agent": {
                "commit": agent_sha,
                "pyproject_version": pyproject["project"]["version"],
                "installed_version": runtime_probe["clio_agent_version"],
            },
            "gact_tui": {"commit": ui_sha},
            "clio_agent_marketplace": {
                "submodule_commit": marketplace_sha,
                "default_marketplace_commit": runtime_probe["default_marketplace_commit"],
                "default_marketplace_url": runtime_probe["default_marketplace_url"],
                "prebuilt_store": prebuilt_marketplace,
            },
            "clio_kit": {
                "locked_version": locked_kit["version"],
                "locked_commit": locked_kit["git_commit"],
                "installed_version": runtime_probe["clio_kit_version"],
                "direct_url": runtime_probe["clio_kit_direct_url"],
                "installed_source": runtime_probe["clio_kit_installed_source"],
                "components_sha256": runtime_probe["clio_kit_components_sha256"],
            },
            "clio_schemas": {
                "locked_version": locked_schemas["version"],
                "locked_commit": locked_schemas["git_commit"],
                "installed_version": runtime_probe["clio_schemas_version"],
            },
            "clio_coder": {
                "exe_relative_path": "gact-runtime/python/Scripts/clio-coder.exe",
                "exe_sha256": runtime_probe["clio_coder_exe_sha256"],
                "acp_help_ok": runtime_probe["clio_coder_acp_help_ok"],
                "provider_auth_on_disk": runtime_probe["clio_coder_provider_auth_on_disk"],
                "fx_release_version": runtime_probe["clio_coder_fx_release_version"],
            },
        },
        "artifacts": {
            "nsis_installer": {
                "file": out_nsis.name,
                "sha256": nsis_sha256,
                "size_bytes": nsis_size,
            },
            "runtime_archive": {
                "file": out_runtime.name,
                "sha256": runtime_sha256,
                "size_bytes": runtime_size,
                "python_relative_path": "gact-runtime/python/python.exe",
                "clio_coder_relative_path": "gact-runtime/python/Scripts/clio-coder.exe",
                "marketplace_prebuilt_relative_path": "gact-runtime/marketplace/bundle.zip",
            },
            "pack_manifest": {
                "file": out_pack.name,
                "sha256": pack_sha256,
                "content": pack_content,
            },
            "web_dist": web_info,
        },
        "reuse_instructions": {
            "same_repo_download": (
                "Download artifact 'clio-windows-candidate-bundle' from this workflow run "
                "(proof.workflow_run_id) via actions/download-artifact@v4 or gh run download."
            ),
            "desktop_offline_install": (
                "Put nsis_installer and runtime_archive in one folder, set "
                "CLIO_INSTALL_DOWNLOADS=<folder>, and run the NSIS installer."
            ),
            "runtime_python": (
                "Extract runtime_archive (.tar.zst) and invoke gact-runtime/python/python.exe -I -B."
            ),
            "web_dist": (
                "Extract web_dist (.zip) to get web-dist/index.html + assets matching the NSIS app."
            ),
        },
    }
    manifest_path = artifact_dir / "artifact-manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(manifest, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
