"""The fence every tool of a run works in: no network, no environment, no other process, and of the
disk only the run's working folder. The API key lives in the parent process alone; the fence has its
own process namespace, so a command in it cannot read the parent's environment either."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NODE = "/opt/node22/bin"
ENGINE = "/tmp/engine"
WORK = "/mnt/work"
CAP = 20_000


def fence(work: Path, engine: bool) -> list[str]:
    """The command line that puts what follows it in the fence. `engine` shows it ooxml-core."""
    parts = ["bwrap", "--unshare-all", "--die-with-parent", "--new-session", "--clearenv"]
    parts += ["--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc"]
    for hidden in ("/tmp", "/home", "/root", "/run", "/mnt"):
        parts += ["--tmpfs", hidden]
    parts += ["--bind", str(work), WORK, "--chdir", WORK]
    if engine:
        parts += ["--ro-bind", str(ROOT / "node"), f"{ENGINE}/node"]
        parts += ["--ro-bind", str(ROOT / "node_modules"), f"{ENGINE}/node_modules"]
    environment = {
        "PATH": f"{NODE}:/usr/local/bin:/usr/bin:/bin",
        "HOME": "/tmp",
        "LANG": "C.UTF-8",
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    for name, value in environment.items():
        parts += ["--setenv", name, value]
    return [*parts, "--"]


def clip(text: str) -> str:
    if len(text) <= CAP:
        return text
    return f"{text[: CAP * 2 // 3]}\n... {len(text) - CAP} characters left out ...\n{text[-CAP // 3 :]}"


def shell(work: Path, command: str) -> dict:
    """Arm B's `run`."""
    try:
        done = subprocess.run(
            [*fence(work, engine=False), "bash", "-c", command],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=60,
            env={"PATH": "/usr/bin:/bin"},
        )
    except subprocess.TimeoutExpired as error:
        seen = (error.stdout or b"").decode(errors="replace")
        return {"error": clip(f"{seen}\nStopped after 60 seconds.")}
    text = clip(done.stdout.decode(errors="replace")) or "(no output)"
    return {"text": text} if done.returncode == 0 else {"error": f"{text}\nExit code {done.returncode}"}


class Engine:
    """node/server.mjs for one run: the project's tools, and those of arm C."""

    def __init__(self, work: Path, format: str) -> None:
        self.log = open(work.parent / "engine.log", "ab")  # noqa: SIM115
        self.process = subprocess.Popen(
            [*fence(work, engine=True), "node", f"{ENGINE}/node/server.mjs", format],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=self.log,
            env={"PATH": "/usr/bin:/bin"},
        )

    def ask(self, action: str, **request: object) -> dict:
        assert self.process.stdin and self.process.stdout
        self.process.stdin.write(json.dumps({"action": action, **request}).encode() + b"\n")
        self.process.stdin.flush()
        line = self.process.stdout.readline()
        if not line:
            raise RuntimeError("The engine ended; see engine.log in the run's folder.")
        return json.loads(line)

    def close(self) -> None:
        if self.process.stdin:
            self.process.stdin.close()
        try:
            self.process.wait(10)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
        self.log.close()
