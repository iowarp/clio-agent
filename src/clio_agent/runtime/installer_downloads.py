"""Files the installer already downloaded, or is still downloading, for this app.

``install.sh --desktop`` and ``install.ps1 -Desktop`` fetch what the first start needs while
the app itself downloads, and name the folder in ``CLIO_INSTALL_DOWNLOADS``. A file from
there is used only when its bytes match the pin of the code that asks for it.
"""

from __future__ import annotations

import hashlib
import logging
import os
import time
from pathlib import Path

INSTALLER_DOWNLOADS = "CLIO_INSTALL_DOWNLOADS"
#: Advertised in the release's install plan (``scripts/release_install_plan.py``, which
#: reads this literal from the source): this app waits for a download still in progress, so
#: the installer may prepare before its own downloads finish.
INSTALLER_PLAN_CAPABILITY = "waits-for-partial-downloads"
#: A partial download that stops growing for this long is abandoned; the app fetches it.
_STALL_S = 60.0
#: The longest a download still in progress is waited for.
_BUDGET_S = 600.0

logger = logging.getLogger(__name__)


def await_installer_file(candidate: Path) -> None:
    """Wait while the installer still writes ``NAME.part``.

    The installer renames it to ``NAME`` once its bytes are verified. Returns early when the
    partial file is gone, has stopped growing or takes longer than the budget; the caller
    then fetches the file itself.

    Args:
        candidate: The finished file's path in the installer's folder.
    """
    partial = candidate.with_name(candidate.name + ".part")
    began = time.monotonic()
    size, changed = -1, began
    while not candidate.exists():
        try:
            current = partial.stat().st_size
        except OSError:
            return
        now = time.monotonic()
        if current != size:
            size, changed = current, now
        elif now - changed > _STALL_S:
            logger.warning("installer download %s stalled; fetching it here", candidate.name)
            return
        if now - began > _BUDGET_S:
            logger.warning(
                "installer download %s took over %d seconds; fetching it here",
                candidate.name,
                _BUDGET_S,
            )
            return
        time.sleep(0.25)


def installer_download(name: str, checksum: str) -> Path | None:
    """The installer's concurrent download of this exact file, when it has one.

    A download still in progress is waited for rather than fetched a second time.

    Args:
        name: The file's name in the installer's folder, without a path.
        checksum: The SHA-256 its bytes must have.

    Returns:
        The verified file, or ``None`` when the caller has to fetch it.
    """
    folder = os.environ.get(INSTALLER_DOWNLOADS, "")
    if not folder or Path(name).name != name:
        return None
    candidate = Path(folder) / name
    await_installer_file(candidate)
    try:
        if not candidate.is_file() or candidate.is_symlink():
            return None
        with candidate.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
    except OSError:
        return None
    return candidate if digest == checksum else None
