# Views: a tab, a page or a viewer

First choose where it shows:

| The person wants | Make |
| --- | --- |
| One answer drawn as a chart, table or map | No plugin: `create_a2ui_surface` |
| The same drawing each time from a file of theirs | A skill that says how (`examples/training-curves`) |
| Something that stays beside a conversation and fills as it goes, or has controls | **A tab** |
| Something of its own, whatever the conversation | **A page in the left bar**: a `Tab` with `navigation=True`, one per plugin |
| To open a kind of file, by looking or by editing | **A viewer** |
| Another system's own screen, served by that system | An MCP App (`references/app.md`) |

A viewer opens files with or without a conversation. A tab belongs to a conversation. When the
thing to see is a file, make a viewer, not a tab with a file picker.

Load the closest example whole and change it:

- `examples/notes-tab/`: a tab, a tool and what they share.
- `examples/live-plot/`: a chart that grows; colours for both themes; a CSV export.
- `examples/table-viewer/`: a viewer; reading the file, selection, remembered settings.
- `examples/tracker-tab/`: a service with a key, a button in CLIO's frame, a model's answer.

## In the class

```text
Tab("notes", title="Notes", icon="list", page="views/notes.html")
Viewer("table", title="Table", icon="table", files=["*.csv"], page="views/table.html",
       companions=["*.meta"], edits=True)     # both optional
```

Icons: arrow-left, arrow-right, atom, axis-3d, box, boxes, camera, chart-line, check,
crosshair, eye, filter, flask-conical, gem, grid, hand, image, info, layers, link, list, lock,
map, maximize, move, palette, pause, pencil, play, plus, refresh-cw, rotate-3d, rotate-ccw,
ruler, scan, search, settings, sun, table, tags, text, undo, zoom-in, zoom-out.

`page` and all it loads are in one folder (`views/`); the page sees nothing outside it.

## The page

Plain HTML with a stylesheet and a script of its own. No framework and no build step.

- The script is in a file: `<script type="module" src="notes.js">`. Code inside the HTML, and
  `onclick="..."`, never runs. Style may be inside.
- `<link rel="stylesheet" href="@clio/view-kit.css">` gives CLIO's look to plain elements. Use
  its variables, not fixed colours: `--color-background-primary`, `-secondary`, `-tertiary`;
  `--color-text-primary`, `-secondary`; `--color-border-primary`; `--space-1` to `-8`;
  `--font-mono`. A colour of your own needs a dark one: `:root[data-theme='dark']`.
- It fits a narrow pane and a phone, and says so when it is empty or something failed.
- There is no `alert`, form submit, download, `localStorage`, cookie or `target="_blank"`: use
  a button's click, `controls` with `exports`, `remember` and `link`.
- A library is a file beside the page, or is loaded from a host in the class's `network`.

## The kit

```text
import { connect, themeValue } from './@clio/view-kit.js';
const view = await connect({ handlers });     // first, once
view.ready();                                 // it has drawn: takes the loading state away
```

| Call | Does |
| --- | --- |
| `(await view.data('name', {args})).value` | A data function's result, once. Bytes come as `.bytes` |
| `view.follow('name', {args}, ({ value }) => {...}, (error) => {...})` | The result now and each time the conversation's records, calls, tasks or artifacts change it |
| `await view.callTool('name', {args})` | One of the plugin's own tools: `.content[0].text`, `.isError`. It asks as any call does, unless the tool has `permission=Action.allow` |
| `await view.readAll()`, `await view.read(start, length)` | The open file: an `ArrayBuffer`; `{bytes, size, version}`. `{target: {kind: 'companion', name}}` for one beside it |
| `await view.propose([{ target: { kind: 'open' }, bytes }], 'What changed')` | Offers an edited file to CLIO's **Save**. The viewer has `edits=True` |
| `view.controls({ buttons, modes, menu, facts, exports, contents })` | The controls in CLIO's frame, the whole set each time. A button is `{id, label, icon}`, with `pressed` or `disabled`; a fact `{text}`; an export `{id, label}` |
| `view.selection({ label, locator, text })` | What the person picked, offered as **Add to message** |
| `view.state(['line', ...])` | A viewer: what is on screen, for the agent when it looks |
| `view.remember(value)` | Comes back as `view.context.memory` after a reload |
| `view.draft(text)`, `view.link(url)`, `view.open({ kind: 'file', path })` | Text in the message box; an address, after a click; something in CLIO |
| `await view.unsupported('why')` | This file cannot be shown: the next viewer opens it |

Handlers of `connect`, all optional: `control({ id, value })`, `focus(locator)`,
`fileChanged()`, `export(id)` giving `{name, mimeType, bytes}`, `contents()` giving text for
Copy, `context()` after a change of theme, `proposal({ state })` after an edit. `view.context`
has `locale` and `theme`; `view.file` the name and size.

## A data function

```text
@view_data("points")
async def points(request: dict, host: PluginHost):
    """What it gives, in a few words."""
```

`request` is the `args` of the page. It returns plain data or `bytes`, reads and never changes
anything, and is no tool, so the agent does not see it. For the agent to put something in a
view, give the plugin a tool that writes a record and a function that reads it. For a page to
change something, have it call that tool. `await host.file.read()` is a viewer's open file, for
a format Python reads better than the page does.

## Trying it

A tab is there once the person accepted it and this turn ended; a viewer is under **Open with**
of its files, and opens them by itself once they pick it for the file type: tell them so. With
their file open in it, `look_at_view` in a later message shows you what they see: correct what is
wrong. You cannot look at a tab: ask the person how it looks.
