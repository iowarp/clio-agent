"""Warm server files for the installer and first Windows start without importing installers."""

from __future__ import annotations

import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from functools import cache
from pathlib import Path

from clio_agent import paths

_PREWARM_SUFFIXES = (".pyd", ".dll", ".so", ".dylib", ".zip", ".exe")
# The files a server start opens, recorded by scripts/record_server_imports.py: one path
# per line, relative to the import-path folder that holds it, with "/" separators.
SERVER_IMPORTS = Path(__file__).with_name("server_imports.txt")


def _server_import_files(import_path: list[str]) -> list[str] | None:
    """The files of ``SERVER_IMPORTS`` found on ``import_path``, or ``None`` without it.

    Each line is looked up in the most specific import-path folder first. A ``.py``
    module brings its compiled ``.pyc`` (the checked-hash bytecode is read with its
    source). Lines that match nothing here (another platform's native libraries, a
    module this install lacks) are skipped.
    """
    try:
        lines = SERVER_IMPORTS.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    entries = [line.strip() for line in lines if line.strip() and not line.startswith("#")]
    if not entries:
        return None
    suffix = f".{sys.implementation.cache_tag}.pyc"
    folders = sorted({p for p in import_path if os.path.isdir(p)}, key=len, reverse=True)

    @cache
    def missing(directory: str) -> bool:
        # Thousands of entries share the same absent package or bytecode folder.
        # Cache only for this pass; a denied parent stat need not deny its files.
        try:
            os.stat(directory)
        except (FileNotFoundError, NotADirectoryError):
            return True
        except (OSError, ValueError):
            return False
        return False

    files: list[str] = []
    for entry in entries:
        parts = entry.split("/")
        for folder in folders:
            if len(parts) > 1 and missing(os.path.join(folder, parts[0])):
                continue
            path = os.path.join(folder, *parts)
            if not os.path.isfile(path):
                continue
            files.append(path)
            if path.endswith(".py"):
                stem = os.path.splitext(parts[-1])[0]
                bytecode = os.path.join(os.path.dirname(path), "__pycache__")
                if not missing(bytecode):
                    compiled = os.path.join(bytecode, stem + suffix)
                    if os.path.isfile(compiled):
                        files.append(compiled)
            break
    return files


def _core_runtime_binaries() -> list[str]:
    """Return ``clio-run`` / ``iowarp_core/bin`` and bundled Copilot binaries to prewarm."""
    import importlib.util  # noqa: PLC0415

    files: list[str] = []
    spec = importlib.util.find_spec("iowarp_core")
    roots: list[str] = []
    if spec and spec.submodule_search_locations:
        roots.extend(os.path.join(loc, "bin") for loc in spec.submodule_search_locations)
    for root in roots:
        if not os.path.isdir(root):
            continue
        for name in os.listdir(root):
            path = os.path.join(root, name)
            if os.path.isfile(path):
                files.append(path)
    copilot_dir = os.path.join(os.path.dirname(sys.prefix), "copilot-runtime")
    if os.path.isdir(copilot_dir):
        for folder, _, names in os.walk(copilot_dir):
            for name in names:
                if name.endswith((".exe", ".node", ".dll", ".so", ".dylib")):
                    files.append(os.path.join(folder, name))
    return files


def _runtime_code_files() -> list[str]:
    """The files a server start opens: ``SERVER_IMPORTS``, or else the whole runtime.

    Opening every module of a fully compiled environment (about 31,000 files for a
    source install laid from its prebuilt dependencies) takes far longer than the
    server's own import set (about 5,000), so the recorded set is used when it ships.
    Without it the runtime's shipped bytecode, each module's source and its native
    libraries are opened. The shipped ``.pyc`` files are checked hash-based, so an
    import opens both the bytecode and its source. The roots are this interpreter's
    import path, outermost first, so a folder inside another (site-packages inside
    Lib) is walked once. Only entries inside the interpreter's own prefixes count:
    ``python -m`` puts the caller's working directory first on the path, and an
    installer run from a home directory must not walk the whole home.
    """
    import_path = [os.path.abspath(p) for p in sys.path if p]
    listed = _server_import_files(import_path)
    if listed is not None:
        return [p for p in import_path if os.path.isfile(p)] + listed + _core_runtime_binaries()
    tag = sys.implementation.cache_tag
    suffix = f".{tag}.pyc"
    prefixes = {
        os.path.normcase(os.path.realpath(p))
        for p in (sys.prefix, sys.base_prefix, sys.exec_prefix, sys.base_exec_prefix)
        if p
    }

    def _inside_runtime(entry: str) -> bool:
        real = os.path.normcase(os.path.realpath(entry))
        return any(real == p or real.startswith(p.rstrip(os.sep) + os.sep) for p in prefixes)

    roots: list[str] = []
    files: list[str] = []
    for entry in sorted({os.path.abspath(p) for p in sys.path if p}, key=len):
        if not _inside_runtime(entry):
            continue
        if os.path.isfile(entry):
            files.append(entry)
        elif os.path.isdir(entry) and not any(entry.startswith(root + os.sep) for root in roots):
            roots.append(entry)
    for root in roots:
        for folder, dirs, names in os.walk(root):
            dirs[:] = [d for d in dirs if d != "node_modules"]
            if os.path.basename(folder) == "__pycache__":
                parent = os.path.dirname(folder)
                for name in names:
                    if name.endswith(suffix):
                        files.append(os.path.join(folder, name))
                        files.append(os.path.join(parent, name[: -len(suffix)] + ".py"))
                continue
            files.extend(os.path.join(folder, n) for n in names if n.endswith(_PREWARM_SUFFIXES))
    return files


def _open_once(path: str) -> bool:
    try:
        with open(path, "rb") as handle:
            handle.read(1)
    except OSError:
        return False
    return True


def prewarm_runtime_if_cold() -> None:
    """Parallel-open server import files on Windows if this runtime wasn't prewarmed yet.

    Standalone installers (``install.ps1``) already call ``prewarm_runtime_files``
    during install and write the marker, so this returns immediately. A Desktop NSIS
    install unpacks the runtime directly without running ``document_install``; doing
    an 8-thread parallel read here turns a 30-42 s single-threaded Defender scan on
    first launch into ~3 s, and never runs again for that runtime.
    """
    if sys.platform != "win32":
        return
    marker = paths.runtime_prewarm_marker_path()
    if marker.is_file():
        return
    prewarm_runtime_files(marker)


def prewarm_runtime_files(marker: Path | None = None) -> dict[str, str | int | float]:
    """Open the runtime's code files once, in parallel, and count unreadable files.

    An on-access scanner (Windows Defender) scans a file the installer just wrote the
    first time anything opens it. The server's first start opened about 5,000 of them
    one import at a time: on Windows its import took 33 s cold and 7 s once they were
    opened. A per-launch check skips this; a file that cannot be opened is only counted.
    """
    started = time.monotonic()
    files = _runtime_code_files()
    with ThreadPoolExecutor(max_workers=8, thread_name_prefix="clio-prewarm") as opening:
        opened = sum(opening.map(_open_once, files))
    if marker is None:
        marker = paths.runtime_prewarm_marker_path()
    try:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text("ok\n", encoding="utf-8")
    except OSError:
        pass
    return {
        "status": "done",
        "files": opened,
        "unreadable": len(files) - opened,
        "seconds": round(time.monotonic() - started, 1),
    }
