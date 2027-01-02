"""Say which step of starting the documents helper its sandbox refuses.

Starting it takes a chain of programs: Codex, ``sandbox-exec``, ``env``, CLIO's Python with the
proxy client, Node.js and the helper. When one is refused, the error names the program that was
asked for and not the file that was denied. This runs the chain one link longer each time, under
the profile CLIO composed for that very conversion, and prints what each step says. On a Mac it
has Codex list the denials, which name the operation and the file.

    python helper_chain.py SOURCE OUTPUT_FOLDER

It uses only CLIO itself, so the packaged app's Python can run it too. It prints the profile, which
holds paths and rules, and of the environment the names alone: the proxy's address has a secret.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from functools import partial
from pathlib import Path
from typing import Any, NoReturn

_STEP_TIMEOUT_S = 60
_SHOWN = 3000


class _Explained(Exception):
    """Ends the conversion once its chain was tried."""


def _told(text: str, secrets: list[str]) -> str:
    for secret in secrets:
        text = text.replace(secret, "<proxy>")
    return text.strip()[-_SHOWN:]


def _on_the_way(path: str) -> list[str]:
    """Every folder and link a path leads through, and where it ends."""
    found: list[str] = []
    ahead, here, followed = list(reversed(Path(path).parts[1:])), Path("/"), 0
    while ahead and followed < 40:
        part = ahead.pop()
        here = here.parent if part == ".." else here / part
        if str(here) not in found:
            found.append(str(here))
        if here.is_symlink():
            followed += 1
            target = here.readlink()
            ahead.extend(reversed([name for name in target.parts if name != "/"]))
            here = Path("/") if target.is_absolute() else here.parent
    return found


def _try_chain(
    command: list[str], *, cwd: Path, env: dict[str, str], links_only: bool, **_: Any
) -> NoReturn:
    """In place of running ``command``: run each part of it under the same fence."""
    print(f"sandbox command: {command[: command.index('--')] if '--' in command else command[:1]}")
    if "--" not in command or Path(command[0]).name.split(".")[0] != "codex":
        raise _Explained("This computer's sandbox is not Codex's: there is no chain to try.")
    split = command.index("--")
    prefix, inner = command[: split + 1], command[split + 1 :]
    if sys.platform == "darwin":
        prefix.insert(2, "--log-denials")
    layer = prefix[prefix.index("-p") + 1]
    if not links_only:
        print("profile:")
        print((Path(env["CODEX_HOME"]) / f"{layer}.config.toml").read_text(encoding="utf-8"))

    # `env NAME=VALUE ... PROGRAM ...` on a Mac, the program at once elsewhere.
    at = 0
    if inner[0] == "/usr/bin/env":
        at = next(i for i, part in enumerate(inner) if i and "=" not in part)
    settings = inner[:at]
    secrets = sorted({part.split("=", 1)[1] for part in settings[1:]}, key=len, reverse=True)
    started = inner[at:]
    print(f"set inside: {[part.split('=', 1)[0] for part in settings[1:]]}")
    print(f"then: {started}")
    python = started[0]
    after = len(started) - started[::-1].index("--") if "--" in started else 0
    client, helper = started[:after], started[after:]

    def step(name: str, arguments: list[str]) -> None:
        try:
            done = subprocess.run(
                [*prefix, *arguments],
                cwd=cwd,
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                errors="replace",
                timeout=_STEP_TIMEOUT_S,
            )
            said = _told(f"{done.stdout}\n{done.stderr}", secrets)
            print(
                f"[{'ok' if done.returncode == 0 else f'REFUSED, code {done.returncode}'}] {name}"
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            said = type(error).__name__
            print(f"[NO ANSWER] {name}")
        if said:
            print("    " + said.replace("\n", "\n    "))

    true = shutil.which("true") or "/usr/bin/true"
    look = shutil.which("ls") or "/bin/ls"
    if links_only:
        step(f"start {sys.executable}", ["/usr/bin/env", sys.executable, "-I", "-S", "-c", "pass"])
        raise _Explained("That is how a plugin's worker starts under strict reads.")
    step("nothing but the sandbox", [true])
    step("env", ["/usr/bin/env", true])
    # A folder that is not listed is refused here and harms nothing; a link that is refused does.
    for path in dict.fromkeys([*_on_the_way(sys.executable), *_on_the_way(python)]):
        step(f"look at {path}", [look, "-ld", path])
    # As it was composed, then by its own name and by the file it is: the difference is the links.
    for name in dict.fromkeys([python, sys.executable, os.path.realpath(sys.executable)]):
        step(f"start {name}", ["/usr/bin/env", name, "-I", "-S", "-c", "pass"])
    step("Python with its packages", [python, "-I", "-c", "import socket, subprocess"])
    if client:
        step("Python with the proxy client", [*settings, *client, true])
    step("Node.js", [helper[0], "--version"])
    step("Node.js behind it all", [*settings, *client, helper[0], "--version"])
    step("the helper, without a request", [*settings, *client, *helper])
    raise _Explained("Every step was tried.")


def explain(source: Path, output: Path, *, links_only: bool = False) -> None:
    """Convert ``source`` up to where the helper would start, and try its chain instead.

    With ``links_only`` just one thing is tried: CLIO's Python by the name it has, which in a
    checkout is a link. The helper does not start it that way, a plugin's worker does.
    """
    from clio_agent.runtime import document_helper

    what = "CLIO's Python by its links" if links_only else "why the helper does not start"
    print(f"--- {what}: {source}", flush=True)
    kept = document_helper.complete
    document_helper.complete = partial(_try_chain, links_only=links_only)  # type: ignore[assignment]
    try:
        document_helper.convert(source, output)
    except _Explained as done:
        print(f"--- {done}", flush=True)
    finally:
        document_helper.complete = kept


if __name__ == "__main__":
    from clio_agent.runtime import sandbox

    sandbox.install_sandbox()
    explain(Path(sys.argv[1]), Path(sys.argv[2]))
