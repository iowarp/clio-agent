"""Settle a shell spawn that raced the call's cancellation.

Moved whole from :mod:`clio_agent.tools.servers.shell_server` (#714 size ratchet),
which imports it.
"""

from __future__ import annotations

import asyncio


async def _cancel_pending_spawn(spawn: asyncio.Task[asyncio.subprocess.Process]) -> None:
    """Resolve an exact spawn race and physically settle it without replaying the command."""
    from clio_agent.runtime.task_process_tree import TaskProcessTree

    async def cleanup() -> None:
        process = await spawn
        tree = None
        try:
            tree = TaskProcessTree(process.pid)
            tree.terminate()
            await process.wait()
            while tree.active():
                await asyncio.sleep(0.05)
        finally:
            if tree is not None:
                tree.close()
            elif process.returncode is None:
                process.kill()
                await process.wait()

    pending = asyncio.create_task(cleanup())
    while True:
        try:
            await asyncio.shield(pending)
            return
        except asyncio.CancelledError:
            if pending.cancelled():
                raise
