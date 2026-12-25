"""Proof-only: refuse guest probes before CreateProcess, including in server children."""

import os
import sys


def reject_guest(event, args):
    if event in {"subprocess.Popen", "_winapi.CreateProcess"}:
        command = args[1]
        if isinstance(command, str):
            command = command.lstrip()
            first = (
                command.split('"', 2)[1] if command.startswith('"') else command.partition(" ")[0]
            )
        else:
            first = command[0] if command else ""
        exe = os.path.basename(os.fsdecode(args[0] or first)).lower()
        if exe in {"wsl", "wsl.exe", "wslhost.exe"}:
            print("Proof guard: guest launch refused", file=sys.stderr, flush=True)
            raise PermissionError("Native Windows SDK proof only")


sys.addaudithook(reject_guest)
