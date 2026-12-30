"""Write a desktop release's install plan: what the first launch would download.

``install.sh --desktop`` and ``install.ps1 -Desktop`` fetch these files while the app
downloads and hand them to ``clio-desktop --prepare-runtime`` (``CLIO_INSTALL_DOWNLOADS``), which uses each one
only when its bytes match the app's own pin. One line per file, readable by bash 3.2:

    kind sha256 bytes name url

A first ``capability WORD`` line says the app waits for a download still in progress
(``installer_downloads.INSTALLER_PLAN_CAPABILITY``), so the installer may prepare before its downloads
finish; readers that predate it skip lines without five fields.

``helper`` is the documents helper, ``npm`` pnpm's packages, ``browser`` the archives of
the browser and ``runtime`` the agent's own runtime, which holds the helper and the Node packages: a plan
that names it names neither, and an installer that puts a runtime in place fetches neither.

The pins are read from the source (``document_helper_install.py``, ``document_runtime.py``)
without importing it, so this runs on any CI Python. With ``--browser-manifest``, ``browser``
lines name the archives the built runtime pins (``clio-node.json``). Sizes come from the pins
or the servers and only feed the installer's progress; 0 means unknown. The release lists the
plan in its SHA256SUMS, which is what authenticates it to the installer.

    python scripts/release_install_plan.py --target aarch64-apple-darwin --output PLAN

``--deps-pack PACK`` writes another plan, ``deps-plan.TRIPLE.txt``: the ``deps`` line naming
``scripts/build_source_deps.py``'s archive of a Windows source install's locked dependencies.
No other plan names it.
"""

from __future__ import annotations

import argparse
import ast
import http.client
import json
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOCUMENT_HELPER = ROOT / "src/clio_agent/runtime/document_helper_install.py"
INSTALLER_DOWNLOADS = ROOT / "src/clio_agent/runtime/installer_downloads.py"
DOCUMENT_RUNTIME = ROOT / "src/clio_agent/runtime/document_runtime.py"
MANAGED_PACKAGES_BG = ROOT / "src/clio_agent/runtime/managed_packages_bg.py"
#: The releases that hold the helper, one per version (``document_helper_install.URL``).
HELPER_RELEASES = "https://github.com/iowarp/clio-agent/releases/download/document-helper"
#: Each target and the name of its pnpm package.
TARGETS = {
    "aarch64-apple-darwin": "darwin-arm64",
    "x86_64-apple-darwin": "darwin-x64",
    "x86_64-unknown-linux-gnu": "linux-x64",
    "aarch64-unknown-linux-gnu": "linux-arm64",
    # The bundled Windows setup is x64 only (it runs under emulation on ARM).
    "x86_64-pc-windows-msvc": "win32-x64",
}


def constants(path: Path, *names: str) -> dict[str, object]:
    """The literal values ``path`` assigns to ``names`` at its top level."""
    found: dict[str, object] = {}
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
            if isinstance(target, ast.Name) and target.id in names:
                found[target.id] = ast.literal_eval(node.value)
    missing = set(names) - set(found)
    if missing:
        raise SystemExit(f"{path.name} no longer defines {sorted(missing)}")
    return found


def capability() -> str:
    """What this release's app does with the installer's downloads (one word)."""
    plan = constants(INSTALLER_DOWNLOADS, "INSTALLER_PLAN_CAPABILITY")
    return str(plan["INSTALLER_PLAN_CAPABILITY"])


def capabilities() -> list[str]:
    """Plan capability words declared by this release."""
    defer = str(
        constants(MANAGED_PACKAGES_BG, "INSTALLER_PLAN_CAPABILITY")["INSTALLER_PLAN_CAPABILITY"]
    )
    return [capability(), defer]


def _named_asset(manifest: dict[str, object], what: str) -> tuple[str, str, str]:
    if not all(isinstance(manifest.get(field), str) for field in ("asset", "url", "sha256")):
        raise SystemExit(f"the {what} manifest names no release asset")
    return str(manifest["sha256"]), str(manifest["asset"]), str(manifest["url"])


def entries(
    target: str, pack: dict[str, object] | None = None
) -> list[tuple[str, str, str, str, int]]:
    """``(kind, sha256, name, url, bytes)`` for each file the target's install fetches.

    ``pack`` is a ``gact-runtime.pack.json`` that names the runtime archive as its own
    release asset. The Windows setup unpacks it while it downloads, and ``install.sh``
    installs the agent from it instead of from PyPI. ``bytes`` is 0 where only the server
    knows it.
    """
    if target not in TARGETS:
        raise SystemExit(f"no install plan for {target}")
    if pack is not None:
        return [("runtime", *_named_asset(pack, "runtime pack"), int(str(pack["archive_bytes"])))]
    helper = constants(DOCUMENT_HELPER, "VERSION", "ASSET", "SHA256", "BYTES")
    url = f"{HELPER_RELEASES}-{helper['VERSION']}/{helper['ASSET']}"
    plan = [("helper", str(helper["SHA256"]), str(helper["ASSET"]), url, int(str(helper["BYTES"])))]
    pnpm = constants(DOCUMENT_RUNTIME, "PNPM_VERSION", "PNPM_PACKAGES")
    packages: dict[str, str] = pnpm["PNPM_PACKAGES"]  # type: ignore[assignment]
    for package in ("pnpm", f"@pnpm/exe.{TARGETS[target]}"):
        if package in packages:
            tarball = f"{package.rsplit('/', 1)[-1]}-{pnpm['PNPM_VERSION']}.tgz"
            url = f"https://registry.npmjs.org/{package}/-/{tarball}"
            plan.append(("npm", packages[package], tarball, url, 0))
    return plan


def browser_entries(manifest: dict[str, object]) -> list[tuple[str, str, str, str, int]]:
    """``(kind, sha256, name, url, bytes)`` for the browser archives a runtime fetches.

    ``manifest`` is the built runtime's ``playwright/driver/clio-node.json``
    (``install/stage_playwright_node.py``). Playwright's driver reuses the runtime's
    bundled Node.js (``nodejs-wheel-binaries``), so only the pinned Chromium archive
    needs prefetching during install.
    """
    found = []
    record = manifest.get("chromium")
    if isinstance(record, dict):
        url, sha, size = record.get("url"), record.get("sha256"), record.get("size")
        if not (isinstance(url, str) and url.startswith("https://") and isinstance(sha, str)):
            raise SystemExit("the browser manifest names an archive without its URL or SHA-256")
        found.append(("browser", sha, url.rsplit("/", 1)[-1], url, int(size or 0)))
    return found


def remote_size(url: str) -> int:
    request = urllib.request.Request(url, method="HEAD")
    try:
        with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310 - https pins
            size = int(response.headers.get("Content-Length") or 0)
        if size:
            return size
        # The npm registry answers HEAD without a length; a one-byte range reports the total.
        request = urllib.request.Request(url, headers={"Range": "bytes=0-0"})
        with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310 - https pins
            return int((response.headers.get("Content-Range") or "/0").rsplit("/", 1)[1])
    except (OSError, ValueError, http.client.HTTPException):
        return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--target", required=True, choices=sorted(TARGETS))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--no-sizes", action="store_true", help="write 0 instead of asking")
    parser.add_argument(
        "--runtime-pack", type=Path, help="the setup's gact-runtime.pack.json, if it names an asset"
    )
    parser.add_argument(
        "--deps-pack",
        type=Path,
        help="build_source_deps.py's source-deps.pack.json: write its plan and nothing else",
    )
    parser.add_argument(
        "--browser-manifest",
        type=Path,
        help="the built runtime's playwright/driver/clio-node.json (browser archives)",
    )
    args = parser.parse_args(argv)
    if args.deps_pack is not None:
        deps = json.loads(args.deps_pack.read_text(encoding="utf-8"))
        sha, name, url = _named_asset(deps, "source dependencies")
        line = f"deps {sha} {int(deps['archive_bytes'])} {name} {url}"
        args.output.write_text(f"capability {capability()}\n{line}\n", encoding="utf-8")
        print(line)
        return 0
    pack = None
    if args.runtime_pack is not None:
        pack = json.loads(args.runtime_pack.read_text(encoding="utf-8"))
    plan = entries(args.target, pack)
    if args.browser_manifest is not None:
        plan += browser_entries(json.loads(args.browser_manifest.read_text(encoding="utf-8")))
    lines = [f"capability {word}" for word in capabilities()]
    for kind, sha, name, url, size in plan:
        known = size or (0 if args.no_sizes else remote_size(url))
        lines.append(f"{kind} {sha} {known} {name} {url}")
    args.output.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
