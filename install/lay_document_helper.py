"""Put a build of the documents helper into a runtime, as ``documents/document-helper``.

The helper is the same files on every system (its program, fonts and licences), built once
from ``tools/document-helper``: ``npm ci --ignore-scripts`` and ``node build.mjs`` there, or
the ``document-helper`` artifact of ``.github/workflows/document-helper.yml``. The runtime
ships it, so its first document preview downloads nothing.

It has to be the version that ``document_helper_install.py`` pins, and the program its own
description names. That the version is the pinned release is checked where it is built
(``scripts/document_helper_pack.py --check``).

    <runtime>/python/bin/python3.14 -I -B install/lay_document_helper.py \\
        --runtime <runtime> --helper tools/document-helper/dist
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path

from clio_agent.runtime.document_helper_install import FOLDER, PROGRAM, VERSION


def lay(runtime: Path, helper: Path) -> Path:
    """Copy the build at ``helper`` into ``runtime`` and return its folder there."""
    if not (helper / PROGRAM).is_file():
        raise SystemExit(
            f"{helper} holds no build of the documents helper. Build it with "
            "`npm ci --ignore-scripts` and `node build.mjs` in tools/document-helper, or name "
            "a build in CLIO_BUNDLED_DOCUMENT_HELPER."
        )
    built = json.loads((helper / "document-helper.json").read_text(encoding="utf-8"))
    if built["version"] != VERSION:
        raise SystemExit(f"{helper} is version {built['version']}; CLIO pins {VERSION}")
    if hashlib.sha256((helper / PROGRAM).read_bytes()).hexdigest() != built["sha256"]:
        raise SystemExit(f"{helper / PROGRAM} is not the program its description names")
    for part in ("fonts/pack.json", "licenses/LICENSES.txt"):
        if not (helper / part).is_file():
            raise SystemExit(f"{helper} lacks {part}")
    target = runtime / "documents" / FOLDER
    shutil.rmtree(target, ignore_errors=True)
    shutil.copytree(helper, target)
    return target


def main() -> int:
    """Lay the helper out and say what was laid."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--runtime", type=Path, required=True)
    parser.add_argument("--helper", type=Path, required=True)
    args = parser.parse_args()
    target = lay(args.runtime.resolve(), args.helper.resolve())
    size = sum(item.stat().st_size for item in target.rglob("*") if item.is_file())
    print(f"[lay-document-helper] {VERSION}: {size / 2**20:.1f} MB in {target}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
