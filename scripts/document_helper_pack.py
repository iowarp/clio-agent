#!/usr/bin/env python3
"""Pack a build of the documents helper as the archive CLIO downloads.

    node tools/document-helper/build.mjs
    python scripts/document_helper_pack.py --output DIR [--check]

It writes ``document-helper-VERSION.tar.gz`` and prints the constants that pin it in
``src/clio_agent/runtime/document_helper_install.py``. The archive is published once for each
version, as the release ``document-helper-VERSION``. The files, their order and their times are
fixed, so one build packs to one archive on one version of zlib; ``--check`` fails when it is
not the one that is pinned.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FOLDER = "document-helper"


def pack(build: Path) -> tuple[str, bytes]:
    """The archive's name and bytes for one build of the helper."""
    described = json.loads((build / "document-helper.json").read_text(encoding="utf-8"))
    program = (build / described["asset"]).read_bytes()
    if hashlib.sha256(program).hexdigest() != described["sha256"]:
        raise SystemExit(f"{build} does not hold the program its description names")
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.PAX_FORMAT) as package:
        for path in sorted(item for item in build.rglob("*") if item.is_file()):
            member = tarfile.TarInfo(f"{FOLDER}/{path.relative_to(build).as_posix()}")
            data = path.read_bytes()
            member.size, member.mode = len(data), 0o644
            package.addfile(member, io.BytesIO(data))
    archive = gzip.compress(raw.getvalue(), compresslevel=9, mtime=0)
    return f"{FOLDER}-{described['version']}.tar.gz", archive


def main() -> int:
    """Write the archive and print, or check, what pins it."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build", type=Path, default=ROOT / "tools" / FOLDER / "dist")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--check", action="store_true", help="fail unless this is the pin")
    args = parser.parse_args()
    name, archive = pack(args.build)
    digest = hashlib.sha256(archive).hexdigest()
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / name).write_bytes(archive)
    version = name.removeprefix(f"{FOLDER}-").removesuffix(".tar.gz")
    print(f'VERSION = "{version}"\nASSET = "{name}"\nSHA256 = "{digest}"\nBYTES = {len(archive):_}')
    if args.check:
        sys.path.insert(0, str(ROOT / "src"))
        from clio_agent.runtime import document_helper_install as pinned  # noqa: PLC0415

        if (name, digest, len(archive)) != (pinned.ASSET, pinned.SHA256, pinned.BYTES):
            print("this build is not the pinned one", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
