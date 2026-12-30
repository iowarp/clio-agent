---
title: "Add a tab"
description: "A page of your own beside the conversation, or in the left bar. The HTML page, the function that gives it data, and the view kit that connects it to CLIO."
source: https://clio.iowarp.ai/docs/plugins/tabs/
---

# Add a tab

A page of your own beside the conversation, or in the left bar. The HTML page, the function that gives it data, and the view kit that connects it to CLIO.

A tab is an HTML page with a script, shown beside the conversation. It has no framework and no build step. CLIO's view kit gives it CLIO's look, light and dark, and a connection to your plugin's data.

This page builds a tab that lists the notes of a conversation. It has three files:

| File | What it is |
|---|---|
| `plugin.py` | The class, a tool that keeps a note, and a function that reads the notes |
| `views/notes.html` | The page |
| `views/notes.js` | Its script |

`clio-agent plugin new lab-notes --tab` writes all three for you to change.

## The class

```python title="notes-tab/plugin.py"
@view_data("notes")
async def notes(request: dict, host: PluginHost) -> list[str]:
    """The notes of this conversation, the oldest first."""
    return [record.body["text"] for record in await host.records.query("note")]

class NotesTab(Plugin):
    """Keeps the notes of a conversation and shows them in a tab."""

    title = "Notes"
    tabs = [Tab("notes", title="Notes", icon="list", page="views/notes.html")]
    tools = [take_note]
    data = [notes]
    capabilities = [Capability.records]
```

- `Tab` names the page. Its id, `notes`, is the tab's name in the plugin.
- `@view_data("notes")` is the function the page reads. The agent does not see it.
- `take_note` is a tool of the same plugin that writes a record. [Write a plugin file](docs/plugins/write-a-file.md#what-your-functions-can-use) shows it.

The agent writes through the tool, the page reads through the function, and the record is what they share.

## The page

```html title="notes-tab/views/notes.html"
    <link rel="stylesheet" href="@clio/view-kit.css" />
    <script type="module" src="notes.js"></script>
    <style>
      main { padding: var(--space-4); }
      li { cursor: pointer; }
    </style>
  </head>
  <body>
    <main>
      <p id="status" role="status"></p>
      <ul id="notes"></ul>
    </main>
  </body>
```

- The script is in a file of its own. Code inside the HTML, and an `onclick` in a tag, never runs.
- `@clio/view-kit.css` styles plain elements like the rest of CLIO. Take colors and spacing from its variables, such as `var(--color-text-secondary)` and `var(--space-4)`, so that the page is right in the dark theme too.
- The page sees only the files in its folder, here `views/`.

## The script

```js title="notes-tab/views/notes.js"

const [status, list] = ['status', 'notes'].map((id) => document.getElementById(id));

// The button starts a message, and the agent keeps the note with the plugin's tool.
const view = await connect({ control: () => view.draft('Note down: ') });
view.controls({ buttons: [{ id: 'write', label: 'Write a note', icon: 'pencil' }] });

function row(text) {
  const line = Object.assign(document.createElement('li'), { textContent: text });
  line.onclick = () => view.selection({ label: 'Note', text }); // offered as Add to message
  return line;
}

// The function's value now, and again each time a note is added.
view.follow(
  'notes',
  {},
  ({ value }) => {
    status.textContent = value.length ? '' : 'No notes yet.';
    list.replaceChildren(...value.map(row));
    view.ready();
  },
  (error) => {
    status.textContent = error.message;
    view.ready();
  },
);
```

1. `connect` comes first, once. It applies the theme and gives you `view`. Its argument holds the functions CLIO calls, here `control` for a click on a button of the frame.
2. `view.follow` calls your function with the data now, and again each time the conversation's records, calls, tasks or files change it. The last argument hears why it failed.
3. `view.ready()` says that the page has drawn. Until then the tab shows that it is loading, so call it when there is nothing to show and when something failed, too.

## What the view kit can do

| Call | What it does |
|---|---|
| `view.data('name', args)` | The function's result, once. `value` holds data, `bytes` holds bytes |
| `view.follow('name', args, changed, failed)` | The result now, and each time it changes |
| `view.controls({...})` | The controls in CLIO's frame: `buttons`, `modes`, `menu`, `facts`, `exports`. Give the whole set each time |
| `view.selection({label, locator, text})` | What the person picked. CLIO offers it as **Add to message** |
| `view.draft(text)` | Puts a text in the message box. The person sends it |
| `view.remember(value)` | Keeps a choice, such as a sort order. It is in `view.context.memory` after a reload |
| `view.link(url)` | Opens an address after the person's click |
| `view.open({kind: 'file', path})` | Opens a file in CLIO |

`themeValue('--color-text-primary')`, imported beside `connect`, gives a color as text, for a canvas or a chart library. `connect({context: draw})` calls `draw` again when the theme changes.

A page shows things. It cannot call a tool or start work by itself. For a button that has something done, `view.draft('Summarize the open issues')` writes the request, and the agent does it when the person sends it.

A browser's own `alert`, forms, downloads, cookies and `localStorage` do not work in a tab. Use the calls above.

## A page in the left bar

`navigation=True` shows the page in the left bar, for something that is not about one conversation. A plugin has one.

```py
from clio import Tab

library = Tab("library", title="Sample library", icon="layers", page="views/library.html", navigation=True)
```

Its data function reads across the workspace: `await host.records.query("sample", scope=RecordScope.workspace)`, with `RecordScope` from `clio.host`. `view.draft` has no message box to write to there.

## Larger examples

- [`live-plot`](https://github.com/iowarp/clio-agent/tree/develop/src/clio_agent/plugins/builtin/builder/skills/capture/examples/live-plot): charts that grow while the agent works, with colors for both themes and a CSV export.
- [`tracker-tab`](https://github.com/iowarp/clio-agent/tree/develop/src/clio_agent/plugins/builtin/builder/skills/capture/examples/tracker-tab): a service that needs a key.
- [`quake-list`](https://github.com/iowarp/clio-agent/tree/develop/examples/plugins/quake-list): a page that reads a public service.
