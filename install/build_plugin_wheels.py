"""Put the Python packages of some plugins in a bundled runtime, as wheels with their hashes.

A plugin's ``requirements`` are installed at its first use, which needs the network. A plugin
that has a lock in ``install/plugin-packages/`` works without it in a desktop bundle: this
downloads the lock's wheels for the computer that builds the bundle, and CLIO installs them
from there (:mod:`clio_agent.plugins.bundled_packages`). Those are the plugins of the pinned
default marketplace that opened files before they were plugins; a large package that is new
(CadQuery) stays a download.

``build`` runs in ``install/build-gact-runtime.sh`` and ``.ps1`` with the runtime's own
interpreter, after its marketplace is installed. The locks are committed and cover every system
CLIO is released for. ``check`` runs in CI; ``refresh`` makes them again, with the pinned
marketplace checked out, when a plugin's requirements change::

    uv run python install/build_plugin_wheels.py refresh
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import sysconfig
import zipfile
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_document_wheels import download_locked  # noqa: E402

from clio_agent.plugins.bundled_packages import FOLDER, MANIFEST  # noqa: E402
from clio_agent.plugins.environment_lock import (  # noqa: E402
    LOCK_FILE,
    SHIPPED,
    Lock,
    LockedPackage,
    resolve,
)
from clio_agent.plugins.prebuilt import PREBUILT_ARCHIVE, PREBUILT_DIR  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
LOCKS = ROOT / "install" / "plugin-packages"
CHECKOUT = ROOT / "external" / "clio-agent-marketplace" / "plugins"
REFRESH = "run `uv run python install/build_plugin_wheels.py refresh` and commit the result"


def locks() -> Iterator[tuple[str, Path]]:
    """The plugins whose packages a bundle carries, with the lock of each."""

    for path in sorted(LOCKS.glob(f"*.{LOCK_FILE}")):
        yield path.name.removesuffix(f".{LOCK_FILE}"), path


def stated(plugin: str, runtime: Path | None = None) -> list[str]:
    """What ``plugin`` requires: in the marketplace of ``runtime``, or in the checkout."""

    if runtime is None:
        manifest = json.loads((CHECKOUT / plugin / "plugin.json").read_text(encoding="utf-8"))
        return list(manifest["extensions"]["ai.iowarp.clio"].get("requirements") or ())
    with zipfile.ZipFile(runtime / PREBUILT_DIR / PREBUILT_ARCHIVE) as archive:
        plugins = json.loads(archive.read("state.json"))["plugins"]
    record = next((row for ref, row in plugins.items() if ref.split("/", 1)[1] == plugin), None)
    if record is None:
        raise SystemExit(f"the bundled marketplace has no plugin {plugin}; remove its lock")
    return list(record.get("requirements") or ())


def read(plugin: str, path: Path, runtime: Path | None = None) -> Lock:
    """The lock of ``plugin``, refused when it is not for what it requires now."""

    lock = Lock.parse(path.read_text(encoding="utf-8"))
    needs = stated(plugin, runtime)
    if not lock.covers(needs):
        raise SystemExit(f"{path.name} is for {lock.requirements}, not {needs}: {REFRESH}")
    if why := lock.outdated():
        raise SystemExit(f"{path.name}: {why} Please {REFRESH}")
    if missing := [name.value for name in SHIPPED if name not in lock.platforms]:
        raise SystemExit(f"{path.name} has no wheels for {', '.join(missing)}: {REFRESH}")
    return lock


def build(runtime: Path) -> None:
    """Write ``plugin-wheels`` into ``runtime``, for this computer's kind."""

    folder = runtime / FOLDER
    folder.mkdir()
    wheels: dict[str, LockedPackage] = {}
    for plugin, path in locks():
        lock = read(plugin, path, runtime)
        shutil.copyfile(path, folder / path.name)
        for package in lock.packages():
            other = wheels.setdefault(package.name, package)
            if other.version != package.version:
                raise SystemExit(f"two locks have different versions of {package.name}: {REFRESH}")

    def download(package: LockedPackage) -> None:
        source = {"url": package.url, "hash": f"sha256:{package.sha256}"}
        download_locked(source, folder / package.wheel)

    with ThreadPoolExecutor(max_workers=4) as executor:
        list(executor.map(download, wheels.values()))
    entries = [
        {"name": p.name, "version": p.version, "filename": p.wheel, "sha256": p.sha256}
        for p in sorted(wheels.values(), key=lambda package: package.name)
    ]
    manifest = {"schema": 1, "platform": sysconfig.get_platform(), "packages": entries}
    (folder / MANIFEST).write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    size = sum(file.stat().st_size for file in folder.iterdir())
    print(f"[plugin-wheels] {len(entries)} wheels, {size / 1_000_000:.1f} MB", flush=True)


def refresh() -> None:
    """Look up the packages of every plugin that has a lock again."""

    for plugin, path in locks():
        lock = resolve(stated(plugin))
        path.write_text(lock.text, encoding="utf-8", newline="\n")
        read(plugin, path)
        print(f"{path.relative_to(ROOT)}: {len(lock.packages())} packages")


def sizes() -> None:
    """Print what the wheels of each system take."""

    for plugin, path in locks():
        lock = read(plugin, path)
        for platform in SHIPPED:
            size = sum(package.size or 0 for package in lock.packages(platform))
            print(f"{plugin} {platform.value}: {size / 1_000_000:.1f} MB")


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("action", choices=["build", "check", "refresh"])
    parser.add_argument("--runtime", type=Path, help="The runtime that is built.")
    args = parser.parse_args()
    if args.action == "build":
        if args.runtime is None:
            parser.error("build needs --runtime")
        build(args.runtime.resolve())
    elif args.action == "refresh":
        refresh()
    else:
        sizes()


if __name__ == "__main__":
    main()
