"""What CLIO asks of Windows to close its own processes to the commands it runs."""

from __future__ import annotations

import os
from collections.abc import Sequence

import pytest

from clio_agent.runtime import windows_own_memory as own

PERSON, SESSION = "S-1-5-21-1-2-3-1001", "S-1-5-5-0-4711"
BEFORE = f"D:(A;;0x1fffff;;;{PERSON})(A;;0x1fffff;;;SY)(A;;0x121411;;;{SESSION})"


class Asked:
    """Windows' side: it keeps the lists it is given, or refuses one process."""

    def __init__(self, refuses: int = 0) -> None:
        self.kept: dict[int, str] = {}
        self.starts, self.refuses = BEFORE, refuses

    def sids(self) -> tuple[str, str]:
        return PERSON, SESSION

    def close(self, pid: int, sddl: str) -> None:
        if pid == self.refuses:
            raise OSError(f"closing process {pid}: Access is denied.")
        self.kept[pid] = sddl

    def close_what_starts(self, sddl: str) -> None:
        self.starts = sddl

    def lists(self, pids: Sequence[int]) -> list[str]:
        return [*(self.kept.get(pid, BEFORE) for pid in pids), self.starts]


def test_clios_processes_and_what_they_start_are_the_persons_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(own, "_launchers", lambda: (40, 41))
    windows = Asked()
    found = own.close_own_memory(windows)
    assert found.state is own.OwnMemory.closed
    assert set(windows.kept) == {os.getpid(), 40, 41}
    for sddl in (*windows.kept.values(), windows.starts):
        assert PERSON in sddl and "SY" in sddl and SESSION not in sddl
    assert not own.is_open({own.KEY: found.to_dict()})

    signed_in = own.open_as_signed_in(windows)
    assert signed_in.state is own.OwnMemory.open
    assert windows.kept[os.getpid()] == BEFORE.replace("D:", "D:P")

    refused = own.close_own_memory(Asked(refuses=41))
    assert refused.state is own.OwnMemory.open and "41" in refused.detail
    assert own.is_open({own.KEY: refused.to_dict()})
