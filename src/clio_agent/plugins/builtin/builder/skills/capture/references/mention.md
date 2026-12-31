# What `@` can name

`@` in the message box points the agent at something. A plugin adds a kind of its own, a group in
that menu, or the places inside a type of file: `@run.h5::/entry/data`.

```text
Mention("sample", title="Samples", icon="flask-conical", find=find_samples, describe=describe_sample)
Mention("sheet", title="Sheets", files=["*.xlsx"], find=find_sheets, describe=describe_sheet)
```

Both functions are `@view_data` functions, listed in `data` too:

| Function | Gets | Gives |
| --- | --- | --- |
| `find` | `{"text": <what was typed>}` | A list, best first: `{"id", "title", "detail", "inside"}`. Only `id` is needed |
| `describe` | `{"id": <what was picked>}` | `{"text", "title", "file"}`: what the agent reads, the name in the message, and the path of a workspace file to give with it. Only `text` is needed |

- With `files`, `host.file` is the file, and the text and the id are a path in it: `/entry/da` lists
  what is in `/entry` and has `da` in its name. `"inside": True` says that more is below a row.
- `find` runs at every pause in typing: read an index, not the data. It has 10 seconds, `describe` 20.
  One that raises shows its message in the menu, so write it for the person.
- `text` is at most 4,000 characters: what the thing is and how to use it, not its content.
- They read and change nothing, and never ask: a host the class does not list is refused.
- What `describe` said is kept with the message, so it stays true to what the person meant.

A kind of its own is there in the conversations that have the plugin. Places in files are there for
those files everywhere. Example: `examples/sample_log.py`.
