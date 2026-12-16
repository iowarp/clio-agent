"""The Landlock shim hides private roots from a fenced child (``fence_mask``)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from clio_agent.runtime import fence_mask, sandbox_landlock


def test_a_fenced_child_cannot_read_a_masked_token_or_unmask_it(tmp_path: Path) -> None:
    support = fence_mask.mask_support()
    if not support.available:
        pytest.skip(f"this host cannot mask: {support.detail}")
    private, work = tmp_path / "obsidian-headless", tmp_path / "work"
    private.mkdir()
    work.mkdir()
    (private / "auth_token").write_text("secret", encoding="utf-8")
    (tmp_path / ".dotfile").write_text("secret", encoding="utf-8")
    script = (
        f"cat {private}/auth_token; cat {tmp_path}/.dotfile; umount {private}; "
        f"cat /proc/{os.getpid()}/root{private}/auth_token; "
        f"echo kept > {work}/out"
    )
    argv = [
        *sandbox_landlock.landlock_shim_prefix([work], mask_paths=[private, tmp_path / ".dotfile"]),
        "sh",
        "-c",
        script,
    ]
    done = subprocess.run(argv, capture_output=True, text=True, timeout=30)
    assert "secret" not in done.stdout
    assert (work / "out").read_text(encoding="utf-8") == "kept\n"
    assert (private / "auth_token").read_text(encoding="utf-8") == "secret"


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the shim is Linux-only")
def test_a_mask_the_kernel_refuses_fails_the_spawn_loud(tmp_path: Path) -> None:
    from clio_agent.runtime import landlock_exec

    loop = tmp_path / "loop"
    loop.symlink_to(loop)
    marker = tmp_path / "ran"
    prefix = sandbox_landlock.landlock_shim_prefix([tmp_path], mask_paths=[loop])
    done = subprocess.run(
        [*prefix, "touch", str(marker)], capture_output=True, text=True, timeout=30
    )
    assert done.returncode == landlock_exec.EXIT_FENCE_FAILED
    assert f"reason={fence_mask.REASON_MASK_UNAVAILABLE}" in done.stderr
    assert not marker.exists()
