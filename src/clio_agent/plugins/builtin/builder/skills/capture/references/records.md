# Records several agents share

`host.records` keeps what the plugin writes, with the conversation that wrote it. Records are
written once, never edited or removed: what is true now is what they add up to. No other plugin
reads them. Load `examples/task-board/plugin.py`, `examples/task-board/views/board.html` and
`examples/task-board/views/board.js`.

In `examples/task-board`, agents fill a board together while the person watches it.

A subagent works in a conversation of its own. So which records a query finds depends on its scope:

| `scope=RecordScope...` | Whose records |
| --- | --- |
| `conversation` | Of this conversation alone. The default of `query` and `tail`: a subagent does not find what its parent wrote, nor the other way round |
| `tree` | Of the conversation at the top and every subagent under it, the same from each of them. **What agents at work together share** |
| `workspace` | Of every conversation of the workspace. The default of `groups` |

`append` always writes in the conversation it runs in, a subagent's in the subagent's.

**A group** is one thing the agents share, such as a board or a study, when there can be more than one:

```text
from clio.host import OWN_GROUP, HostError, HostReason, RecordScope

first = await host.records.append("board", {"title": t}, group=OWN_GROUP)   # starts a group
board = first.id                                                 # the group's id is that record's
await host.records.append("post", {"text": text}, group=board)   # from any agent of the workspace
page = await host.records.query(group=board)                     # all of it; scope is not looked at
boards = await host.records.groups("board", scope=RecordScope.tree)   # .id, .first (its record),
                                                                 # .size, .conversations, .last_at
```

`groups("board")` keeps the groups that a record of that kind started, the oldest first.

A record has `id`, `kind`, `body`, `conversation` (who wrote it), `call`, `created_at` (ISO text)
and `links`. A page is what `query` gives: go through it for its records. When `page.next` is not
empty there are more: ask again with `after=page.next`. More of `query`: `where={"status": "open"}`,
`links_to=record.id`, `limit=20`. `tail(kind, scope=..., limit=5)` has the last ones.

**Two agents at the same moment.** To write something that is right only as long as nobody else
wrote, such as a claim, give `append` the `revision` of the page you decided on. When a record was
added to what that page was about, nothing is written, and it raises `HostError` with the reason
`records_changed`: read again, decide again, write again. `claim_task` of the example
does that.
What does not depend on the others, such as a post, needs no revision.

**The tab follows by itself.** Records the data function read are what `view.follow` follows. A
data function that reads the group, or `scope=RecordScope.tree`, gives the page the new value after
each record any subagent writes; with the default scope the person's tab stays empty while the
subagents work.

**Who has the tools.** A copy of the agent does (`spawn_agents_parallel` with `agent` left out);
another agent only when `plugins` of the spawn adds the plugin. Say so in `instructions` or a skill.
What each of them has to know goes there too, or in one file that every task names: a task text is
written out for each agent, and `spawn_agents_parallel` cannot be called from a script.

`capabilities = [Capability.records]` is enough for all of this. Whose record it is stands in
`record.conversation`; do not list `Capability.session` to find that out.

To try the tools before asking, in `run_python`: `FakeHost` keeps records as CLIO does.

```text
import asyncio, runpy
from clio import Capability
from clio.testing import FakeHost
board = runpy.run_path(f"{folder}/plugin.py")                             # its functions, by name
host = FakeHost(plugin="task-board", capabilities=[Capability.records])   # the conversation
one, two = host.child(), host.child()                                     # two subagents
await board["start_board"]("Scans", ["a", "b"], host)                     # called as functions
print(await asyncio.gather(board["claim_task"]("ann", one), board["claim_task"]("bo", two)))
print(await board["board_now"]({}, host))                                 # what the page gets
```

A tool's mistake is the exception it raises. That is all of `FakeHost` a plugin of records needs.
