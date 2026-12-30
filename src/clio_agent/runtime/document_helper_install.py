"""Where the documents helper is, and downloading it.

The helper is one Node.js program with its fonts beside it, built in ``tools/document-helper``
and the same file on every system. It is found, in this order:

1. where ``CLIO_DOCUMENT_HELPER`` names it;
2. in a desktop runtime, as ``documents/document-helper``;
3. in a source checkout that built it, as ``tools/document-helper/dist``;
4. in CLIO's cache, where :func:`ensure_program` puts the pinned release.

It runs with the Node.js of the managed document packages, or the one
``CLIO_DOCUMENT_HELPER_NODE`` names. There is no other renderer: without either, a conversion
is refused with ``helper_missing``.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import tarfile
import tempfile
import threading
from collections.abc import Callable
from pathlib import Path

import httpx

from clio_agent import paths
from clio_agent.runtime.document_fonts import pack_folder
from clio_agent.runtime.document_helper_contract import (
    DocumentHelperError,
    DocumentHelperReason,
)

__all__ = [
    "ASSET",
    "BYTES",
    "FOLDER",
    "PROGRAM",
    "SHA256",
    "URL",
    "VERSION",
    "ensure_program",
    "installed_node",
    "installed_program",
]

#: The pinned release of the helper. ``scripts/document_helper_pack.py`` makes the archive from
#: a build and prints these; they change together.
VERSION = "1.0.0"
ASSET = "document-helper-1.0.0.tar.gz"
SHA256 = "17ac615aa750744eac612086e54ad0509fca3aec66647a07dc67415e62de77e9"
BYTES = 8_743_336
URL = f"https://github.com/iowarp/clio-agent/releases/download/document-helper-{VERSION}/{ASSET}"

#: The one folder in the archive, and the program in it.
FOLDER = "document-helper"
PROGRAM = "document-helper.mjs"

_LOCK = threading.RLock()
logger = logging.getLogger(__name__)


def _named(variable: str) -> Path | None:
    """The file an environment variable names.

    Raises:
        DocumentHelperError: It names something else.
    """
    value = os.environ.get(variable, "").strip()
    if not value:
        return None
    path = Path(value).expanduser().absolute()
    if not path.is_file():
        raise DocumentHelperError(
            DocumentHelperReason.HELPER_MISSING, f"{variable} names no file: {path}"
        )
    return path


def _bundled() -> Path | None:
    """The desktop runtime's helper, unpacked with its documents when they ship packed."""
    from clio_agent.runtime.bundled_archives import ensure_bundled_archive  # noqa: PLC0415
    from clio_agent.runtime.execution_environment import bundled_root  # noqa: PLC0415

    runtime = bundled_root()
    if runtime is None:
        return None
    program = runtime / "documents" / FOLDER / PROGRAM
    if program.is_file():
        return program
    try:
        documents = ensure_bundled_archive("documents", runtime=runtime)
    except Exception:  # noqa: BLE001 - recorded in the bundle status; the release is downloaded
        return None
    program = (documents or runtime) / FOLDER / PROGRAM
    return program if program.is_file() else None


def _cached() -> Path:
    return paths.user_cache_dir() / FOLDER / f"{VERSION}-{SHA256[:12]}" / FOLDER / PROGRAM


def installed_program() -> Path | None:
    """The helper on this computer, or ``None`` when it has to be downloaded.

    Raises:
        DocumentHelperError: ``CLIO_DOCUMENT_HELPER`` names no file.
    """
    if (named := _named("CLIO_DOCUMENT_HELPER")) is not None:
        return named
    checkout = Path(__file__).resolve().parents[3] / "tools" / "document-helper" / "dist" / PROGRAM
    for program in (_bundled(), checkout, _cached()):
        if program is not None and (pack_folder(program) / "pack.json").is_file():
            return program
    return None


def installed_node() -> Path | None:
    """The Node.js the helper runs with, or ``None`` until the document packages are installed.

    Raises:
        DocumentHelperError: ``CLIO_DOCUMENT_HELPER_NODE`` names no file.
    """
    if (named := _named("CLIO_DOCUMENT_HELPER_NODE")) is not None:
        return named
    from clio_agent.runtime.document_runtime import managed_node  # noqa: PLC0415
    from clio_agent.runtime.runtime_packages.layout import document_python_env  # noqa: PLC0415

    return managed_node(document_python_env())


def ensure_program(report: Callable[[str], None] | None = None) -> Path:
    """The helper, downloaded and checked against its pin when this computer has none.

    Raises:
        DocumentHelperError: It could not be downloaded, or is not the pinned file.
    """
    from clio_agent.runtime.install_lock import tool_install_lock  # noqa: PLC0415

    if (found := installed_program()) is not None:
        return found
    program = _cached()
    root = program.parents[1]
    with tool_install_lock(root, thread_lock=_LOCK):
        if (found := installed_program()) is not None:
            return found
        if report is not None:
            report("Downloading the document converter...")
        with tempfile.TemporaryDirectory(prefix="unpack-", dir=root) as raw:
            staging = Path(raw)
            try:
                _unpack(_archive(staging), staging)
            except (httpx.HTTPError, OSError, tarfile.TarError, ValueError, KeyError) as exc:
                raise DocumentHelperError(
                    DocumentHelperReason.HELPER_MISSING,
                    f"The document converter could not be installed from {URL}: {exc}",
                ) from exc
            shutil.rmtree(program.parent, ignore_errors=True)  # a copy without its fonts
            os.replace(staging / FOLDER, program.parent)
    return program


def _archive(staging: Path) -> Path:
    """The pinned archive: what the installer downloaded beside the app, else the release's."""
    from clio_agent.runtime.installer_downloads import installer_download  # noqa: PLC0415

    if (found := installer_download(ASSET, SHA256)) is not None:
        return found
    logger.info("tool_install_download tool=document-helper version=%s url=%s", VERSION, URL)
    archive, digest, size = staging / ASSET, hashlib.sha256(), 0
    with (
        httpx.Client(follow_redirects=True, timeout=120) as client,
        client.stream("GET", URL) as response,
        archive.open("wb") as file,
    ):
        response.raise_for_status()
        for chunk in response.iter_bytes():
            size += len(chunk)
            if size > BYTES:
                raise ValueError("the download is larger than the pinned file")
            digest.update(chunk)
            file.write(chunk)
    if digest.hexdigest() != SHA256:
        raise ValueError("the download is not the pinned file")
    return archive


def _unpack(archive: Path, staging: Path) -> None:
    """Unpack the archive and compare the program with the checksum built with it."""
    with tarfile.open(archive, "r:gz") as package:
        package.extractall(staging, filter="data")
    built = json.loads((staging / FOLDER / "document-helper.json").read_text(encoding="utf-8"))
    with (staging / FOLDER / PROGRAM).open("rb") as program:
        if hashlib.file_digest(program, "sha256").hexdigest() != built["sha256"]:
            raise ValueError("the program is not the one its archive describes")


if __name__ == "__main__":
    print(ensure_program())
