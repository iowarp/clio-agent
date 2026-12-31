"""A board of tasks that several agents share and the person watches."""

from typing import Any

from clio import Action, Capability, Plugin, PluginHost, Tab, tool, view_data
from clio.host import OWN_GROUP, HostError, HostReason, Record, RecordScope


async def _board(host: PluginHost) -> str:
    """The newest board of this conversation and its subagents: the id of the record that started it."""
    boards = await host.records.groups("board", scope=RecordScope.tree)
    if not boards:
        raise ValueError("There is no board yet: start_board makes one.")
    return boards[-1].id


async def _read(host: PluginHost, board: str) -> tuple[list[Record], str]:
    """Every record of the board, whoever wrote it, and the revision they stand for."""
    page = await host.records.query(group=board)
    records, revision = list(page), page.revision
    while page.next:
        page = await host.records.query(group=board, after=page.next)
        records.extend(page)
    return records, revision


def _as_it_is(records: list[Record]) -> dict[str, Any]:
    """What the records add up to. Nothing is edited: the last word about a task counts."""
    first = records[0].body
    tasks = {name: {"task": name, "who": "", "done": False} for name in first["tasks"]}
    posts = []
    for record in records[1:]:
        body = record.body
        if record.kind == "claim":
            tasks[body["task"]]["who"] = body["who"]
        else:
            tasks[body["task"]]["done"] |= body["done"]
            posts.append({**body, "who": tasks[body["task"]]["who"]})
    return {"title": first["title"], "tasks": list(tasks.values()), "posts": posts}


@tool(title="Start a task board", permission=Action.allow)
async def start_board(title: str, tasks: list[str], host: PluginHost) -> str:
    """Puts tasks on a new board in the Task board tab. Start the agents that share them after it."""
    if not tasks or len(set(tasks)) != len(tasks):
        raise ValueError("Give one or more tasks, each with a name of its own.")
    # It starts a group: the group's id is the id of this record.
    await host.records.append("board", {"title": title, "tasks": tasks}, group=OWN_GROUP)
    return f"{len(tasks)} tasks are on the board."


@tool(title="Claim a task", permission=Action.allow)
async def claim_task(who: str, host: PluginHost) -> str:
    """Takes the next task of the board that nobody has. who is what the board calls you."""
    board = await _board(host)
    while True:
        records, revision = await _read(host, board)
        free = [row["task"] for row in _as_it_is(records)["tasks"] if not row["who"]]
        if not free:
            return "Every task is taken."
        try:
            # Written only when nobody wrote since the board was read: no task goes to two agents.
            await host.records.append(
                "claim", {"task": free[0], "who": who}, group=board, revision=revision
            )
        except HostError as error:
            if error.reason != HostReason.records_changed:
                raise
            continue  # somebody was faster: read again, and decide again
        return f"{free[0]} is yours."


@tool(title="Post on the board", permission=Action.allow)
async def post(task: str, text: str, host: PluginHost, done: bool = False) -> str:
    """Says on the board what you found about a task. done: it is finished."""
    board = await _board(host)
    records, _ = await _read(host, board)
    if task not in records[0].body["tasks"]:
        raise ValueError(f"The board has no task {task!r}: {', '.join(records[0].body['tasks'])}")
    await host.records.append("post", {"task": task, "text": text, "done": done}, group=board)
    return "Posted."


@tool(read_only=True, title="Read the board")
async def read_board(host: PluginHost) -> dict:
    """The board as it is now: who has which task, what is done, and every post."""
    records, _ = await _read(host, await _board(host))
    return _as_it_is(records)


@view_data("board")
async def board_now(request: dict, host: PluginHost) -> dict | None:
    """The newest board. The tab that follows it hears of every record written to it."""
    boards = await host.records.groups("board", scope=RecordScope.tree)
    return _as_it_is((await _read(host, boards[-1].id))[0]) if boards else None


class TaskBoard(Plugin):
    """Shares a set of tasks between several agents, on a board you watch."""

    instructions = (
        "To share work between agents: start_board, then spawn_agents_parallel with agent left "
        "out, because only a copy of yourself has the board's tools. Tell each one to call "
        "claim_task, post what it finds and read_board for what the others found."
    )
    tabs = [Tab("board", title="Task board", icon="layout-dashboard", page="views/board.html")]
    tools = [start_board, claim_task, post, read_board]
    data = [board_now]
    capabilities = [Capability.records]
