# Views: a tab, a page or a viewer

First choose where it shows:

| The person wants | Make |
| --- | --- |
| One answer drawn as a chart, table or map | No plugin: `create_a2ui_surface` |
| The same drawing each time from a file of theirs | A skill that says how (`examples/training-curves`) |
| Something that stays beside a conversation and fills as it goes, or has controls | **A tab** |
| Something of its own, whatever the conversation | **A page in the left bar**: a `Tab` with `navigation=True`, one per plugin |
| To look at a kind of file ("when I open a .scan file I only get text") | **A viewer** |
| Another system's own screen, served by that system | An MCP App (`references/app.md`) |

A viewer opens files with or without a conversation. A tab belongs to a conversation. When the
thing to see is a file, make a viewer, not a tab with a file picker.

A viewer you made opens its files once the person accepted the card, in the place of plain text, and
the card says so: "Opens your .scan files, in place of plain text." Name the types themselves in
`files` (`*.scan`): a narrower pattern, such as `run_*.txt`, is only under **Open with…**. For a type
that has a viewer already (a table, a picture, a PDF, a mesh, a web page, a document, a plugin's) the
card asks, and leaves it as it is unless they tick it. So list only the types they asked about.

Load the closest example whole and change it:

- `examples/notes-tab/`: a tab, a button that runs a tool, and what the agent sees of it.
- `examples/live-plot/`: a chart that grows; colours for both themes; a CSV export.
- `examples/table-viewer/`: a viewer; reading the file, selection, remembered settings.
- `examples/tracker-tab/`: a service with a key, buttons in CLIO's frame, a tool that asks a model.

## In the class

```text
Tab("notes", title="Notes", icon="list", page="views/notes.html")
Viewer("table", title="Table", icon="table", files=["*.csv"], page="views/table.html",
       companions=["*.meta"])      # files beside it that the page reads too; optional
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
| `view.follow('name', {args}, ({ value }) => {...}, (error) => {...})` | The result now, and again when a record, call, task, artifact or file the function read has changed |
| `const { isError, content, structuredContent } = await view.callTool('name', {args})` | Runs a tool of the plugin: see below |
| `await view.readAll()`, `await view.read(start, length)` | The open file: an `ArrayBuffer`; `{bytes, size, version}`. `{target: {kind: 'companion', name}}` for one beside it |
| `view.controls({ buttons, modes, menu, facts, exports, contents })` | The controls in CLIO's frame, the whole set each time. A button is `{id, label, icon}`, with `pressed` or `disabled`; a fact `{text}`; an export `{id, label}` |
| `view.selection({ label, locator, text })` | What the person picked, offered as **Add to message** |
| `view.state(['line', ...])` | What is on screen, in lines. The agent reads them with the person's next message, and when it looks |
| `view.remember(value)` | Comes back as `view.context.memory` after a reload |
| `view.draft(text)`, `view.link(url)`, `view.open({ kind: 'file', path })` | A text in the message box, which the person sends; an address, after their click; something in CLIO |
| `await view.unsupported('why')` | This file cannot be shown: the next viewer opens it |

Handlers of `connect`, all optional: `control({ id, value })`, `focus(locator)`,
`fileChanged()`, `export(id)` giving `{name, mimeType, bytes}`, `contents()` giving text for
Copy, `context()` after a change of theme. `view.context` has `locale` and `theme`; `view.file`
the name and size.

## A data function

```text
@view_data("points")
async def points(request: dict, host: PluginHost):
    """What it gives, in a few words."""
```

`request` is the `args` of the page. It returns plain data, `bytes`, or
`ViewBytes(png, "image/png")` from `clio`. It reads and never changes anything, and is no tool, so
the agent does not see it. For the agent to put something in a view, give the plugin a tool that
writes a record and a function that reads it.

In a viewer, `await host.file.read()` is the open file, for a format that Python reads better
than the page does. A page takes 64 MiB at once. Of a large file, give the part the page asks for:
open `await host.file.path()` with a library that reads parts (h5py), and return
`ViewBytes(rows, "application/octet-stream", start=offset, size=total)`.

## A button that does something

A page changes nothing by itself: it calls one of the plugin's tools.

```text
button.onclick = async () => {
  const { isError, content } = await view.callTool('take_note', { text: input.value });
};
```

- The call goes where the agent's calls go: the same rules, the same question to the person where
  the tool asks, and a row in the conversation that says it was made on this page. A tool with
  `permission=Action.allow` or `read_only=True` runs with no question.
- `structuredContent` is what a tool that returns a dict gave, `content[0].text` its text. A tool
  that failed has `isError`. A refusal is thrown, with the reason as the message.
- Only the plugin's own tools, by the function's name, or `<server>_<tool>` for its MCP server. A
  tool of CLIO or of another plugin needs `Capability.tools` on the class, which its card shows.
- Never call a tool while the page loads or from `follow`: a call is something the person does.
- `view.offers('tools/call')` is false for a viewer outside a conversation, or in one that does not
  have the plugin: leave the button out.

For something the agent has to think about, `view.draft('Summarize the open issues')` puts the
request in the message box, and the person sends it. A page cannot save a file yet: say so when
they ask for an editor.

## Trying it

A tab is there once the person accepted it and this turn ended. A viewer is there at once: the types
in `opens` of the result open with it, and a file that is open already changes to it. For another
type of its files it is under **Open with…** in the file's **Open options**. With it on screen,
`look_at_view` in a later message shows you a tab or a viewer as they see it, with its `view.state`
lines: look, and correct what is wrong, before you ask them how it looks.
