"""A stopped installer's folder, and an installer the system still lists after it ended."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import psutil
import pytest

from clio_agent.runtime.install_staging import Staging, remove_unfinished


@pytest.mark.skipif(os.name == "nt", reason="Windows lists no process that has ended")
def test_an_installer_that_ended_unnoticed_keeps_nothing(tmp_path: Path) -> None:
    left = tmp_path / ".staging-left"
    left.mkdir()
    # Nobody asks how it ended, as in a container whose first process collects no children.
    installer = subprocess.Popen(  # noqa: S603 - this interpreter
        [sys.executable, "-c", "input()"], stdin=subprocess.PIPE
    )
    try:
        Staging(left).started(installer.pid)
        assert remove_unfinished(tmp_path) == [] and left.is_dir()
        installer.kill()
        deadline = time.monotonic() + 30
        while psutil.Process(installer.pid).status() != psutil.STATUS_ZOMBIE:
            assert time.monotonic() < deadline
            time.sleep(0.02)
        assert remove_unfinished(tmp_path) == [left] and not left.exists()
    finally:
        installer.kill()
        installer.communicate()
