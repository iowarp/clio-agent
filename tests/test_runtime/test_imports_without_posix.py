"""Every module of CLIO can be imported on a system without the POSIX-only modules (Windows)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

#: Imports every module of the packages in a process where those modules are not there for them.
#: A library may still have them: it has its own way on Windows.
_IMPORTS = """
import builtins, importlib, json, pkgutil, sys

OURS = ("clio", "clio_agent", "clio_coder")
POSIX = {"fcntl", "grp", "pwd", "pty", "resource", "syslog", "termios", "tty"}
plain = builtins.__import__


def without_posix(name, globals=None, locals=None, fromlist=(), level=0):
    asks = str((globals or {}).get("__name__", "")).partition(".")[0]
    if name in POSIX and asks in OURS:
        raise ModuleNotFoundError(f"No module named {name!r}", name=name)
    return plain(name, globals, locals, fromlist, level)


builtins.__import__ = without_posix
tried, failed = 0, {}
for package in map(importlib.import_module, OURS):
    for module in pkgutil.walk_packages(package.__path__, package.__name__ + "."):
        # ``sitecustomize`` is read by the interpreter at its start, never imported by this name.
        if module.name.endswith(("__main__", ".sitecustomize")):
            continue
        tried += 1
        try:
            importlib.import_module(module.name)
        except ModuleNotFoundError as error:
            failed[module.name] = str(error)
print(json.dumps([tried, failed]))
"""


@pytest.mark.timeout(300)  # the whole source is compiled when nothing of it is cached
def test_every_module_is_imported_without_the_posix_only_modules(tmp_path: Path) -> None:
    done = subprocess.run(  # noqa: S603 - fixed argv
        [sys.executable, "-c", _IMPORTS],
        env={**os.environ, "CLIO_AGENT_HOME": str(tmp_path)},
        capture_output=True,
        text=True,
        timeout=280,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    tried, failed = json.loads(done.stdout.splitlines()[-1])
    assert tried > 1000 and failed == {}
