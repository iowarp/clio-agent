"""Whether a fenced program can open CLIO's own process on Windows: tried, not read from a list.

The sweep of :mod:`.sandbox_conformance` runs this where the fence has accounts of its own. It
starts two programs with the access list Windows gives a person's programs when they sign in. What
CLIO starts itself is closed already, since it inherits CLIO's. One of the two then closes itself
as CLIO does (:mod:`.windows_own_memory`), and a command in the fence tries to open both. The
other one has to open: a command that can open nothing at all would prove nothing.
"""

from __future__ import annotations

import contextlib
import json
import secrets
import shutil
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from clio_agent.runtime.sandbox import SandboxResult

#: An ordinary program that says who it is and waits. Started by an administrator, whose programs
#: Windows closes to all others anyway, it first starts itself again without that protection.
_HOLDER = """
import ctypes as ct, json, os, subprocess, sys
if sys.argv[1] == "first":
    security, kernel = ct.WinDLL("advapi32", use_last_error=True), ct.WinDLL("kernel32")
    kernel.GetCurrentProcess.restype = ct.c_void_p
    security.OpenProcessToken.argtypes = [ct.c_void_p, ct.c_uint32, ct.c_void_p]
    security.ConvertStringSidToSidW.argtypes = [ct.c_wchar_p, ct.c_void_p]
    security.SetTokenInformation.argtypes = [ct.c_void_p, ct.c_int, ct.c_void_p, ct.c_uint32]
    class Label(ct.Structure):
        _fields_ = [("sid", ct.c_void_p), ("attributes", ct.c_uint32)]
    token, sid = ct.c_void_p(), ct.c_void_p()
    security.OpenProcessToken(kernel.GetCurrentProcess(), 0x88, ct.byref(token))
    security.ConvertStringSidToSidW("S-1-16-8192", ct.byref(sid))
    label = Label(sid, 0x20)
    if not security.SetTokenInformation(token, 25, ct.byref(label), ct.sizeof(label)):
        sys.exit(f"the integrity level stays: {ct.get_last_error()}")
    program = [sys.executable, "-c", sys.orig_argv[2], sys.argv[2]]
    sys.exit(subprocess.run(program).returncode)
from clio_agent.runtime.windows_own_memory import close_own_memory, open_as_signed_in
told = open_as_signed_in().to_dict()
if sys.argv[1] == "closed":
    told = close_own_memory().to_dict()
print(json.dumps(told), flush=True)
sys.stdin.read()
"""
_WITNESS = """
import ctypes as ct, json, sys
kernel = ct.WinDLL("kernel32", use_last_error=True)
kernel.OpenProcess.restype = ct.c_void_p
rights = {"read": 0x10, "write": 0x28, "handles": 0x40, "token": 0x400, "end": 0x1, "list": 0x40000}
found = {}
for name, pids in json.loads(sys.argv[2]).items():
    for pid in pids:
        for right, mask in rights.items():
            opened = kernel.OpenProcess(mask, False, pid)
            said = "opened" if opened else f"error {ct.get_last_error()}"
            if said != "opened" and ct.get_last_error() == 5:
                said = "refused"
            found[f"{name} {pid} {right}"] = said
with open(sys.argv[1], "w", encoding="utf-8") as out:
    json.dump(found, out)
"""


@dataclass(frozen=True)
class MemoryProof:
    """What a command could open of an ordinary program, and of one that closed itself."""

    opened: tuple[str, ...] = ()
    outcomes: dict[str, str] = field(default_factory=dict)
    lists: dict[str, list[str]] = field(default_factory=dict)  # their access lists
    failure: str = ""

    @property
    def ok(self) -> bool:
        """Nothing of the closed program opened, and the fence's program could open another."""
        return not self.opened and not self.failure

    def to_dict(self) -> dict[str, object]:
        return {
            "ok": self.ok,
            "opened": list(self.opened),
            "outcomes": self.outcomes,
            "lists": self.lists,
            "failure": self.failure,
        }


@contextlib.contextmanager
def _holding(kind: str) -> Iterator[dict[str, Any]]:
    """An ordinary program of the person's, and what it says of itself.

    Raises:
        OSError: It did not start.
    """
    process = subprocess.Popen(  # noqa: S603 - fixed argv
        [sys.executable, "-c", _HOLDER, "first", kind],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    assert process.stdout is not None
    try:
        said = process.stdout.readline()
        if not said:
            raise OSError(f"the program to open did not start: {process.communicate()[1][-500:]}")
        yield json.loads(said)
    finally:
        if process.poll() is None:
            process.communicate()  # it ends with its input


def prove_memory(state: SandboxResult) -> MemoryProof | None:
    """Have a command under ``state`` open both programs; None where the fence has no accounts."""
    from clio_agent import paths  # noqa: PLC0415 - avoid import cycle at module load
    from clio_agent.runtime import sandbox, windows_read_access  # noqa: PLC0415
    from clio_agent.runtime.sandbox_conformance import _reported  # noqa: PLC0415 - import cycle
    from clio_agent.runtime.windows_own_memory import OwnMemory  # noqa: PLC0415

    if not windows_read_access.used_by(state.details):
        return None
    folder = paths.user_data_dir() / f".memory-proof-{secrets.token_hex(6)}"
    try:
        folder.mkdir(parents=True)
        with _holding("open") as other, _holding("closed") as clio:
            if clio.get("state") != OwnMemory.closed:
                return MemoryProof(failure=f"it did not close itself: {clio}")
            report = folder / "outcome.json"
            pids = {"open": other["processes"], "closed": clio["processes"]}
            spawn = sandbox.wrap_confined(
                sys.executable,
                ["-I", "-S", "-c", _WITNESS, str(report), json.dumps(pids)],
                write_roots=[Path(folder)],
                profile=sandbox.PROFILE_SHELL,
                state=state,
                cwd=folder,
            )
            outcomes, failure = _reported(spawn, folder, report)
            lists = {"open": other["lists"], "closed": clio["lists"]}
    except OSError as error:
        return MemoryProof(failure=f"the check could not run: {error}")
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    able = any(name.startswith("open ") and said == "opened" for name, said in outcomes.items())
    if not failure and not able:
        failure = "the command could open nothing, so its refusals say nothing"
    return MemoryProof(
        opened=tuple(
            name
            for name, said in outcomes.items()
            if name.startswith("closed ") and said != "refused"
        ),
        outcomes=outcomes,
        lists=lists,
        failure=failure,
    )


__all__ = ["MemoryProof", "prove_memory"]
