"""Start what a plugin brings under strict reads, as CLIO does, and fail when one is refused.

An organization turns strict reads on by policy; a program then reads only what is listed for it.
Each start here is a real one: a plugin's environment with one requirement, made by CLIO on the
Python it runs with, and a Node.js program with a package. Each goes through the fence as a worker,
a server and a hook of the plugin and as the agent's own command do. What a program must not read
is checked as well, since a fence that opens everything starts everything.

    python strict_starts.py FOLDER

It uses only CLIO itself, so the packaged app's Python can run it too.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

_TIMEOUT_S = 120
_WORKER = """
import ssl, subprocess, sys
from pathlib import Path
import idna
assert idna.encode("münchen") == b"xn--mnchen-3ya"
assert Path(idna.__file__).is_relative_to(sys.prefix), (idna.__file__, sys.prefix)
subprocess.run([sys.executable, "-I", "-c", "import idna"], check=True)
if len(sys.argv) > 1:
    import clio
    try:
        Path(sys.argv[1]).read_text()
    except OSError:
        pass
    else:
        raise SystemExit("it read a file that is not listed for it")
print("started")
"""
_PACKAGE = "exports.named = 'started';\n"
_COMMAND = """#!/usr/bin/env node
require('node:crypto').createHash('sha256').update('x').digest('hex');
console.log(require('dep').named);
"""
_MODULE = "import { named } from 'dep';\nimport 'node:tls';\nconsole.log(named);\n"


def _make(plugin: Path) -> None:
    """A plugin's folder with its programs."""
    modules = plugin / "node_modules"
    for name, text in (
        ("worker.py", _WORKER),
        ("main.mjs", _MODULE),
        ("node_modules/dep/index.js", _PACKAGE),
        ("node_modules/dep/package.json", '{"name": "dep", "main": "index.js"}'),
        ("node_modules/tool/cli.js", _COMMAND),
        ("node_modules/tool/package.json", '{"name": "tool", "bin": "cli.js"}'),
    ):
        (plugin / name).parent.mkdir(parents=True, exist_ok=True)
        (plugin / name).write_text(text, encoding="utf-8")
    (modules / "tool" / "cli.js").chmod(0o755)
    (modules / ".bin").mkdir()
    (modules / ".bin" / "tool").symlink_to("../tool/cli.js")


def _said(argv: list[str], how: dict[str, Any], data: Path) -> str:
    """Nothing when ``argv`` started and did its work, or what it said with the denials."""
    from clio_agent.runtime import sandbox
    from clio_agent.runtime.command_environment import command_environ

    try:
        spawn = sandbox.wrap_confined(
            argv[0], argv[1:], write_roots=(data,), cwd=data, pdeathsig=False, **how
        )
    except sandbox.SandboxCompositionError as error:
        return str(error)
    try:
        if not spawn.reads_enforced and "read_profile" in how:
            return "this computer's sandbox does not limit what it reads"
        command = [spawn.command, *spawn.args]
        if sys.platform == "darwin" and command[1:2] == ["sandbox"]:
            command.insert(2, "--log-denials")
        done = subprocess.run(
            command,
            cwd=data,
            env=spawn.launch_env(command_environ(())),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=_TIMEOUT_S,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return type(error).__name__
    finally:
        spawn.release()
    if done.returncode == 0 and "started" in done.stdout.split():
        return ""
    return f"code {done.returncode}\n{done.stdout}\n{done.stderr}".strip()[-4000:]


def check(folder: Path) -> None:
    """Start each program; stop with the ones that were refused.

    Raises:
        SystemExit: One did not start, or read what it must not.
    """
    from clio_agent import paths
    from clio_agent.plugins.environments import PluginEnvironments
    from clio_agent.runtime import sandbox
    from clio_agent.runtime.document_helper_install import installed_node
    from clio_agent.runtime.read_profiles import plugin_worker_profile

    shutil.rmtree(folder, ignore_errors=True)
    data = folder / "data"
    data.mkdir(parents=True)
    private = folder / "private.txt"
    private.write_text("the person's", encoding="utf-8")
    # Where installed plugins are, which every program may read, in a name of its own.
    plugin = paths.plugin_store_dir() / "snapshots" / f"strict starts {os.getpid()}"
    _make(plugin)
    environments = PluginEnvironments()
    lock = environments.lock(["idna==3.10"])
    made = environments.install("qualification/strict-starts", "0" * 64, lock)
    node = installed_node()
    if node is None:
        raise SystemExit("The managed Node.js is not installed.")
    worker = made.command(plugin / "worker.py", str(private))
    bin_path = str(plugin / "node_modules" / ".bin" / "tool")
    kept = os.environ.get("CLIO_SANDBOX_STRICT_READS")
    os.environ["CLIO_SANDBOX_STRICT_READS"] = "1"
    try:
        listed = plugin_worker_profile(
            plugin, made.root, data, folders=(made.authoring, node.parent), plugin_id="strict"
        )
        # A worker has a list of its own; the others read what every program of CLIO's may.
        ways: dict[str, dict[str, Any]] = {
            "worker": {"profile": sandbox.PROFILE_SHELL, "read_profile": listed},
            "server": {"profile": sandbox.PROFILE_FLEET, "of_plugin": True},
            "hook": {"profile": sandbox.PROFILE_SHELL, "of_plugin": True},
            "command": {"profile": sandbox.PROFILE_SHELL},
        }
        python = [str(made.python), "-I", "-B", str(plugin / "worker.py")]
        refused = []
        for way, how in ways.items():
            programs = {
                "Python with a requirement": worker if way == "worker" else python,
                "Node.js, a module": [str(node), str(plugin / "main.mjs")],
                "Node.js, a package's command": [str(node), bin_path],
            }
            for name, argv in programs.items():
                said = _said(argv, how, data)
                print(f"[{'REFUSED' if said else 'ok'}] strict reads, {way}: {name}", flush=True)
                if said:
                    print("    " + said.replace("\n", "\n    "), flush=True)
                    refused.append(f"{way}: {name}")
    finally:
        if kept is None:
            del os.environ["CLIO_SANDBOX_STRICT_READS"]
        else:
            os.environ["CLIO_SANDBOX_STRICT_READS"] = kept
        environments.remove("qualification/strict-starts")
        shutil.rmtree(plugin, ignore_errors=True)
    if refused:
        raise SystemExit(f"Refused under strict reads: {'; '.join(refused)}")


if __name__ == "__main__":
    from clio_agent.runtime import sandbox

    sandbox.install_sandbox()
    check(Path(sys.argv[1]).resolve())
