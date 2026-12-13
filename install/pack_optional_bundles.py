"""Pack optional runtime trees into single uncompressed ``.tar`` bundles.

Runs at the end of ``install/build-gact-runtime.ps1`` and
``install/build-gact-runtime.sh`` so ``documents/`` and ``git/`` ship as
single files under ``<runtime>/optional/*.tar`` instead of thousands of loose
files copied during installation. ``copilot-runtime/`` stays unpacked in the
foreground so the bundled default provider is ready for the first chat without
on-demand extraction.

The outer runtime archive is zstd-compressed, so storing these inner bundles
uncompressed preserves overall wire compression while letting CLIO extract them
locally at SSD speed after the window opens (zero network downloads).

Usage:
    python -I -B install/pack_optional_bundles.py --runtime <runtime-dir>
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import tarfile
from pathlib import Path

BUNDLES: tuple[str, ...] = ("git", "documents")
OPTIONAL_DIR = "optional"


def pack_bundle(runtime: Path, name: str) -> dict[str, object] | None:
    """Pack ``<runtime>/<name>`` into ``<runtime>/optional/<name>.tar`` and remove the tree."""
    source = runtime / name
    if not source.is_dir():
        return None
    file_count = sum(1 for item in source.rglob("*") if item.is_file())
    opt_dir = runtime / OPTIONAL_DIR
    opt_dir.mkdir(parents=True, exist_ok=True)
    archive = opt_dir / f"{name}.tar"
    temporary = opt_dir / f".{name}.tar.partial"
    if temporary.exists():
        temporary.unlink()
    with tarfile.open(temporary, "w") as tf:
        tf.add(source, arcname=name)
    temporary.replace(archive)
    shutil.rmtree(source)
    size_bytes = archive.stat().st_size
    print(
        f"[pack-optional] {name}: {file_count} files -> {archive.relative_to(runtime)} "
        f"({size_bytes / (1024 * 1024):.1f} MB)",
        flush=True,
    )
    return {
        "name": name,
        "archive": f"{OPTIONAL_DIR}/{name}.tar",
        "file_count": file_count,
        "size_bytes": size_bytes,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", type=Path, required=True)
    parser.add_argument(
        "--bundles",
        nargs="*",
        default=list(BUNDLES),
        help="Optional top-level directories to pack under optional/*.tar",
    )
    args = parser.parse_args()
    runtime = args.runtime.resolve()
    entries: list[dict[str, object]] = []
    for name in args.bundles:
        entry = pack_bundle(runtime, name)
        if entry is not None:
            entries.append(entry)
    if entries:
        manifest = runtime / OPTIONAL_DIR / "manifest.json"
        existing: list[dict[str, object]] = []
        if manifest.is_file():
            try:
                data = json.loads(manifest.read_text(encoding="utf-8"))
                if isinstance(data, dict) and isinstance(data.get("bundles"), list):
                    names = {e["name"] for e in entries}
                    existing = [
                        b
                        for b in data["bundles"]
                        if isinstance(b, dict) and b.get("name") not in names
                    ]
            except Exception:
                existing = []
        manifest.write_text(
            json.dumps({"bundles": existing + entries}, indent=2) + "\n", encoding="utf-8"
        )
        total_files = sum(int(e["file_count"]) for e in entries)  # type: ignore[arg-type]
        print(
            f"[pack-optional] packed {len(entries)} bundles ({total_files} loose files -> "
            f"{len(entries)} tar files)",
            flush=True,
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
