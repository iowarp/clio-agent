"""In-fence environment for a Windows child (stdlib only, run by path).

Codex's native MXC container replaces ``LOCALAPPDATA``, ``TEMP`` and ``TMP`` with a
per-launch ``Packages\\sandbox.{GUID}\\AC`` profile that the fence does not grant and that
is discarded on the next launch, so ``uv`` and other tools fail with *Access is denied*
(os error 5). Setting them before the container starts does not help: MXC derives its
profile from the incoming ``LOCALAPPDATA`` and the bootstrap then breaks (errors 3 and 267).

``LOCALAPPDATA``, ``TEMP`` and ``TMP`` are therefore pointed into the granted workspace cache
folder inside the container, while ``USERPROFILE`` remains on the real user profile so home
configs and sign-ins stay readable. When ``CLIO_FENCE_HOME_STATE`` is set, this shim prepends
the sibling ``_fence_site`` directory to ``PYTHONPATH`` so Python tools get a writable upper
state directory for dot-folder lockfiles and runtime state without shadowing existing host
files or the secret locations passed in ``CLIO_FENCE_HOME_EXCLUDED`` from ``read_rules`` and
``report_redaction``.

CLIO starts the child as ``python -I -S -B fence_container_env.py <json> <line>`` inside the
container. This sets the variables in ``<json>`` and runs ``<line>``, the child's command line
quoted the way ``subprocess`` would quote it unfenced. Stdio is inherited, and the child's
exit code is passed back. The same way, the child's proxy variables name its CLIO channel
instead of Codex's (``sandbox_net.container_proxy_env``).

Under the restricted account whose firewall rules keep it off the network, Codex also tells the
usual tools that there is none. There is: CLIO's proxy, over loopback, which the child's proxy
variables name already. So :func:`_network_through_proxy` takes those settings back.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path


def _inherited(fd: int) -> int | None:
    try:
        os.fstat(fd)
    except OSError:
        return None
    return fd


def _prepend_pythonpath(entry: str) -> None:
    existing = os.environ.get("PYTHONPATH", "")
    parts = [part for part in existing.split(os.pathsep) if part]
    norm_entry = os.path.normcase(os.path.abspath(entry))
    if any(os.path.normcase(os.path.abspath(part)) == norm_entry for part in parts):
        return
    os.environ["PYTHONPATH"] = f"{entry}{os.pathsep}{existing}" if existing else entry


#: What Codex sets for a program without a network, unless the person's environment had it.
_NO_NETWORK = {
    "PIP_NO_INDEX": "1",
    "PIP_DISABLE_PIP_VERSION_CHECK": "1",
    "NPM_CONFIG_OFFLINE": "true",
    "CARGO_NET_OFFLINE": "true",
    "GIT_HTTP_PROXY": "http://127.0.0.1:9",
    "GIT_HTTPS_PROXY": "http://127.0.0.1:9",
    "GIT_SSH_COMMAND": "cmd /c exit 1",
    "GIT_SSH": "cmd /c exit 1",
    "GIT_ALLOW_PROTOCOLS": "",
}


def _network_through_proxy() -> None:
    """Undo what Codex sets so that tools do not try the network, and its stand-ins for ssh."""
    if os.environ.pop("SBX_NONET_ACTIVE", "") != "1":
        return
    for key, value in _NO_NETWORK.items():
        if os.environ.get(key) == value:
            del os.environ[key]
    folders = os.environ.get("PATH", "").split(os.pathsep)
    kept = [folder for folder in folders if Path(folder).name.lower() != ".sbx-denybin"]
    os.environ["PATH"] = os.pathsep.join(kept)
    # Codex puts .BAT and .CMD first, for the stand-ins.
    endings = os.environ.get("PATHEXT", "").split(";")
    os.environ["PATHEXT"] = ";".join(
        sorted(endings, key=lambda ending: ending.upper() not in (".COM", ".EXE"))
    )


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: fence_container_env.py <json env> <command line>", file=sys.stderr)
        return 2
    environment = json.loads(argv[0])
    _network_through_proxy()
    os.environ.update({str(key): str(value) for key, value in environment.items()})
    for folder in {
        os.environ.get("TEMP", ""),
        os.environ.get("TMP", ""),
        os.environ.get("CLIO_FENCE_HOME_STATE", ""),
    } - {""}:
        os.makedirs(folder, exist_ok=True)
    if os.environ.get("CLIO_FENCE_HOME_STATE"):
        _prepend_pythonpath(str(Path(__file__).with_name("_fence_site")))
    child = subprocess.Popen(
        argv[1], stdin=_inherited(0), stdout=_inherited(1), stderr=_inherited(2)
    )
    while True:
        try:
            return child.wait()
        except KeyboardInterrupt:
            continue


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
