"""Keeps the state of the code at each turn, and offers it when you fork.

A port of pi's ``git-checkpoint``:
https://github.com/badlogic/pi-mono/blob/5af5d4a/packages/coding-agent/examples/extensions/git-checkpoint.ts

pi keeps a state with ``git stash create``. CLIO's sandbox lets no plugin write in your ``.git``,
so this port keeps the states in a repository of its own, in the plugin's folder.
"""

from pathlib import Path

from clio import Capability, On, Plugin, PluginHost, hook
from clio.hooks import TurnKept

RESTORE = "Yes, restore the code to that point"
KEEP = "No, keep the current code"


async def git(host: PluginHost, *arguments: str) -> str:
    """Runs Git on the conversation's folder, with the plugin's repository."""
    kept = await host.paths.data()
    repository = kept / f"{host.session.workspace_id}.git"
    argv = ["git", f"--git-dir={repository}", f"--work-tree={host.session.folder}", *arguments]
    index = {"GIT_INDEX_FILE": str(kept / f"{host.session.id}.index")}
    done = await host.processes.run(argv, cwd=host.session.folder, env=index)
    if not done.ok:
        raise RuntimeError(f"git {arguments[0]} failed: {done.stderr or done.exit_code}")
    return done.stdout.strip()


@hook(On.turn_start, title="Keep the code", may=[])
async def keep(ev, host: PluginHost):
    """Keeps the files as they are when a turn starts, in a repository of the plugin's own."""
    if not (Path(host.session.folder) / ".git").exists():
        return
    await git(host, "init", "--quiet")
    await git(host, "add", "--all")
    state = {"message": ev.message_id, "tree": await git(host, "write-tree")}
    await host.records.append("checkpoint", state)


@hook(On.session_fork, title="Offer the code of that turn", may=[])
async def offer(ev, host: PluginHost):
    """Asks whether to put the files back as they were at the point you go back to."""
    kept = await host.records.query("checkpoint", where={"message": ev.message_id})
    if kept and ev.keeps is TurnKept.whole:
        # What that turn did stays: the state after it is the one the next turn began with.
        kept = await host.records.query("checkpoint", after=kept.records[-1].id, limit=1)
    if not kept:
        return
    answer = await host.questions.ask(
        "Restore the files as they were at that point?", options=[RESTORE, KEEP]
    )
    if answer.choice == RESTORE:
        await git(host, "add", "--all")  # what was made since is known too, and goes
        tree = kept.records[-1].body["tree"]
        await git(host, "restore", f"--source={tree}", "--staged", "--worktree", "--", ".")


class GitCheckpoint(Plugin):
    """Offers to put your files back as they were when you fork or rewind a conversation."""

    hooks = [keep, offer]
    capabilities = [
        Capability.paths,
        Capability.processes,
        Capability.questions,
        Capability.records,
        Capability.session,
    ]
