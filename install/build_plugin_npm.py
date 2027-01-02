"""Put the npm packages of the default marketplace's plugins in a bundled runtime.

A plugin package says itself which npm packages it brings (``npm-lock.json``). CLIO fetches them
when the person accepts the plugin; a desktop bundle has them at hand, so the plugins it ships work
without a network. Each file is in ``plugin-npm/``, named by its SHA-512, which is all CLIO needs to
find it and to trust it (:func:`clio_agent.plugins.npm_packages.carried_file`).

It runs in ``install/build-gact-runtime.sh`` and ``.ps1`` with the runtime's own interpreter, for
the kind of computer that builds the bundle. A marketplace whose plugins need none leaves no folder.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from clio_agent.plugins.npm_lock import NPM_LOCK_FILE, LockedNpmPackage, NpmLock
from clio_agent.plugins.npm_packages import CARRIED_FOLDER
from clio_agent.plugins.npm_registry import registry

CHECKOUT = Path(__file__).resolve().parents[1] / "external" / "clio-agent-marketplace" / "plugins"


def build(runtime: Path, plugins: Path) -> None:
    """Write ``plugin-npm`` into ``runtime`` for the packages in ``plugins``."""

    wanted: dict[str, LockedNpmPackage] = {}
    for path in sorted(plugins.glob(f"*/{NPM_LOCK_FILE}")):
        for package in NpmLock.parse(path.read_text(encoding="utf-8")).packages():
            wanted[package.sha512] = package
    if not wanted:
        print("[plugin-npm] no plugin needs npm packages", flush=True)
        return
    folder, source = runtime / CARRIED_FOLDER, registry()
    folder.mkdir()

    def download(package: LockedNpmPackage) -> None:
        source.download(package.url, package.sha512, folder / f"{package.sha512[:40]}.tgz")

    with ThreadPoolExecutor(max_workers=4) as executor:
        list(executor.map(download, wanted.values()))
    size = sum(file.stat().st_size for file in folder.iterdir())
    print(f"[plugin-npm] {len(wanted)} packages, {size / 1_000_000:.1f} MB", flush=True)


def main() -> None:
    """Read the command line."""

    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--runtime", type=Path, required=True, help="The runtime that is built.")
    parser.add_argument("--plugins", type=Path, default=CHECKOUT, help="The plugin packages.")
    args = parser.parse_args()
    build(args.runtime.resolve(), args.plugins)


if __name__ == "__main__":
    main()
