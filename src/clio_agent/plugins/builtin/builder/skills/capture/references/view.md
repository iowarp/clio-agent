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

Load the one example closest to it whole, and change it: `examples/table-viewer` for a file,
`examples/notes-tab` for a list the agent keeps, `examples/live-plot` for a chart that grows,
`examples/tracker-tab` for a service with a key.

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
| `(await view.data('name', {args})).value` | A data function's result, once. Bytes come as `.bytes`. `{ signal, progress }` as the third argument stops it, and hears `({ message })` while the plugin's packages are installed for the first use |
| `view.follow('name', {args}, ({ value }) => {...}, (error) => {...})` | The result now, and again when a record, call, task, artifact or file the function read has changed |
| `const { isError, content, structuredContent } = await view.callTool('name', {args})` | Runs a tool of the plugin: see below |
| `await view.readAll()`, `await view.read(start, length)` | The open file: an `ArrayBuffer`; `{bytes, size, version}`. `{target: {kind: 'companion', name}}` for one beside it |
| `view.controls({ buttons, modes, menu, facts, exports, contents })` | The page's controls, drawn by CLIO, the whole set each time. Each button has a label: two or three plain words that say what it does ("Mark peaks"). Two or more buttons are a labelled row above the page. A single one is an icon in the frame's toolbar, named on hover, and folds into More when the bar is narrow, so give a lone button an icon that says what it does. A button is `{id, label, icon}`, with `pressed` or `disabled`; modes, menu, facts and exports are in the frame's bar; a fact `{text}`; an export `{id, label}`. `unsaved: true` while the person has edits that are not saved: CLIO says so, and asks before the tab is closed |
| `view.selection({ label, locator, text })` | What the person picked, offered as **Add to message** |
| `view.state(['line', ...])` | What is on screen, in lines. The agent reads them with the person's next message, and when it looks |
| `view.remember(value)` | Comes back as `view.context.memory` after a reload. With `{ everywhere: true }` it is for every file on this device, such as a color map, and comes back as `view.context.settings` |
| `view.draft(text)`, `view.link(url)`, `view.open({ kind: 'file', path })` | A text in the message box, which the person sends; an address, after their click; something in CLIO |
| `await view.propose([{ bytes }], '3 cells changed')` | Offers the edited file to the person's Save: see below |
| `await view.unsupported('why')` | This file cannot be shown: the next viewer opens it |

Handlers of `connect`, all optional: `control({ id, value })`, `focus(locator)`,
`fileChanged()`, `export(id)` giving `{name, mimeType, bytes}`, `contents()` giving text for
Copy, `context()` after a change of theme, of `enlarged` or of `allowed`. `view.context` has `locale` and `theme`; `view.file`
the name and size.

## A data function

```text
@view_data("points")
async def points(request: dict, host: PluginHost):
    """What it gives, in a few words."""
```

`request` is the `args` of the page. It returns plain data, `bytes`, or
`ViewBytes(png, "image/png")` from `clio`. It reads and never changes anything, and is no tool, so
the agent does not see it. It may keep files in `await host.paths.scratch()`. For the agent to put something in a view, give the plugin a tool that
writes a record and a function that reads it.

In a viewer, `await host.file.read()` is the open file, for a format that Python reads better
than the page does. A page takes 64 MiB at once. Of a large file, give the part the page asks for:
open `await host.file.path()` with a library that reads parts (h5py), and return
`ViewBytes(rows, "application/octet-stream", start=offset, size=total)`.

A file that names another (HDF5 links, a list of frames): `await host.file.linked("../raw/dark.h5")`
is the path of the other one. CLIO asks the person first when it is outside the workspace.

## CLIO's own parts

Plain HTML is enough for most pages. Three more scripts of the kit, still with no build step:

| Import from | Link | Gives |
| --- | --- | --- |
| `./@clio/view-kit-react.js` | `@clio/view-kit-react.css` | React itself (`createElement`, `createRoot`, `useState`...) and CLIO's parts: `Button`, `IconButton`, `Slider`, `Checkbox`, `Select`, `DropdownMenu`, `Tabs`, `Tooltip`, `Badge`, `DenseGrid` (a table that draws only the rows in view), `StateView` (empty, loading, failed) |
| `./@clio/view-kit-mesh.js` | the same | three.js and CLIO's 3D viewport: `parseMeshArtifact(bytes)` reads GLB, OBJ, STL, PLY, FBX, 3MF, VTK, VTP and DRC, `MeshViewportScene` draws it and turns with a drag |
| `./@clio/view-kit-a2ui.js` | `@clio/view-kit-a2ui.css`, in place of the other two | `A2uiView`: an A2UI surface as in a conversation, with its charts, tables, maps, diagrams and 3D views |

Link one of the stylesheets, in place of `view-kit.css`. Put the parts in one `ViewKitProvider`.

```text
import { A2uiView } from './@clio/view-kit-a2ui.js';
import { ViewKitProvider, createElement as h, createRoot } from './@clio/view-kit-react.js';
const root = createRoot(document.getElementById('page'));
view.follow('study', {}, ({ value }) => {
  root.render(h(ViewKitProvider, null, h(A2uiView, { view, messages: value })));
  view.ready();
});
```

- The data function returns the list of A2UI messages, as `create_a2ui_surface` takes them:
  `createSurface` with the catalog `https://iowarp.ai/a2ui/catalogs/clio-workspace/v1`, then
  `updateComponents` and `updateDataModel`. Give the whole list each time: what the person typed stays.
- Put the rows in the components (`data`, `rows`). A `dataUri` reads an artifact's file in the page:
  CSV, text, pictures and meshes. Grids, Parquet and grouped tables are for the data function. A map draws the land's outlines, no streets.
- An action whose event has the name of a tool of the plugin runs it, with the event's `context` as
  arguments. Any other is put in the message box as a draft.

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
request in the message box, and the person sends it.

## An editor

Give the viewer `edits=True`. The page offers the whole edited file, CLIO shows what would change above
the page, and the person's **Save** writes it. Nothing else of a page writes a file.

```text
import { ProposalState, connect } from './@clio/view-kit.js';

async function save() {
  const bytes = new TextEncoder().encode(text()).buffer;
  const { state, message } = await view.propose([{ bytes }], '3 cells changed');
  if (state === ProposalState.saved) { changed = false; await load(); }
  else reading.textContent = message || 'Not saved.';
}
```

- Call it from a button ("Save the table") when the person is done, never on each keystroke. The sentence
  says what changed: the person reads it beside Save, and the agent before its next step.
- Keep the edits in the page until `saved`. `discarded` is the person's no. When `fileChanged` runs while
  there are edits, do not load the file again: `propose` then has the person choose a version.
- Say `unsaved: true` in `view.controls` from the first edit until it is saved or undone.
- `view.offers('clio/file/propose')` is false for a read-only file: leave the button out. A file that cannot
  be saved is thrown, with the reason as the message.
- A file beside the open one: `{ target: { kind: 'companion', name: 'run.meta' }, bytes }`, when
  `companions` names it. Files offered together are saved together.
- Write the format as you read it: the same separators, line ends and order, so that only the edit differs.
- When Python writes the format, use a data function that returns the new file as `bytes`, and offer those.

## A tab that talks and listens

Sound and video just work: `new Audio(url).play()`, a `<video autoplay>`, an `AudioContext`. Nothing is
listed for them. For the rest, list what the page uses in `capabilities` on the class; what is left out
is asked about when the page first needs it.

| `Capability` | In the page |
| --- | --- |
| `answer`, `thinking` | `view.followAnswer(({ id, text, added, ended }) => {...}, { thinking: true })`: the agent's answer as it writes it. `added` is what is new, to speak. Another `id` is a new answer; with `revised`, start again from `text` |
| `send_messages` | What the person says is sent as their message. Without it, it waits in the message box |
| `live_connections` | `RTCPeerConnection`, also inside a library. The service's web hosts still go in `network` |
| `microphone`, `camera` | `navigator.mediaDevices.getUserMedia({ audio: true })` or `view.media('microphone')`. Only for a service that has to hear the person itself |

```text
import { connect, talkButton } from './@clio/view-kit.js';
document.body.append(talkButton(view, {        // CLIO listens, with its own dictation
  start: () => face.stopSpeaking(),
  heard: (outcome) => {},                      // sent, drafted, nothing or discarded
  failed: (message) => { status.textContent = message; },
}));
await view.enlarge(true);                      // over the conversation; false goes back
```

- To talk with CLIO, use `talkButton` or `view.listen()`, not the microphone: CLIO shows that it listens,
  and the page never has the words. They come back as the agent's answer.
- The voice waits for whole sentences of `added`, and stops when the person talks.
- An answer that was `ended` when the page opened is an old one: show it, do not read it aloud.
- A key of the service stays in the vault: a `SignIn` on the class, and a `@view_data` function that
  makes the short session token with `host.web`. It sends `GET`; a `POST` is asked about. CLIO asks
  for a key that is not there above the page, and the page's `view.data` waits: show that you wait,
  then the result, or the error's message. Never write where to give a key (`references/access.md`).
- The Linux desktop app has no live connections. Check `'RTCPeerConnection' in window`, and say it.
- `try_plugin_page` has no microphone and no answer: it shows the page as it is before both.

## A chart

Draw it as SVG, in a viewer too; no library is needed. Take its colours from CSS, so that both looks
work, and say the value under the pointer in a line of text beside it.

```text
const EDGE = { left: 56, right: 12, top: 10, bottom: 22 };
const svg = (tag, attributes, text = '') => {
  const node = document.createElementNS('http://www.w3.org/2000/svg', tag);
  for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
  node.textContent = text;
  return node;
};
const range = (values) => values.reduce(([a, b], v) => [Math.min(a, v), Math.max(b, v)], [Infinity, -Infinity]);

function draw(points) {                          // [[x, y], ...]; reading is an <output>, plot a <div>
  const [width, height] = [Math.max(240, plot.clientWidth), 260];
  const [[x0, x1], [y0, y1]] = [0, 1].map((at) => range(points.map((point) => point[at])));
  const left = (x) => EDGE.left + ((x - x0) / (x1 - x0 || 1)) * (width - EDGE.left - EDGE.right);
  const top = (y) => height - EDGE.bottom - ((y - y0) / (y1 - y0 || 1)) * (height - EDGE.top - EDGE.bottom);
  const chart = svg('svg', { viewBox: `0 0 ${width} ${height}`, role: 'img', 'aria-label': 'Intensity' });
  const dot = svg('circle', { class: 'dot', r: 4 });
  chart.append(
    svg('text', { x: EDGE.left - 6, y: top(y1) + 4, 'text-anchor': 'end' }, y1),
    svg('text', { x: EDGE.left - 6, y: top(y0) + 4, 'text-anchor': 'end' }, y0),
    svg('text', { x: EDGE.left, y: height - 6 }, x0),
    svg('text', { x: width - EDGE.right, y: height - 6, 'text-anchor': 'end' }, x1),
    svg('polyline', { class: 'line', points: points.map(([x, y]) => `${left(x)},${top(y)}`).join(' ') }),
    dot,
  );
  chart.onpointermove = ({ offsetX }) => {       // the nearest point
    const [x, y] = points.reduce((a, b) => (Math.abs(left(b[0]) - offsetX) < Math.abs(left(a[0]) - offsetX) ? b : a));
    dot.setAttribute('cx', left(x));
    dot.setAttribute('cy', top(y));
    reading.textContent = `${y} at ${x}`;
  };
  plot.replaceChildren(chart);
}
new ResizeObserver(() => draw(points)).observe(plot);
```

```text
svg { display: block; width: 100%; }
svg text { fill: var(--color-text-secondary); font-size: 12px; }
.line { fill: none; stroke: #1f6fb2; stroke-width: 1.5; }      a dark one: :root[data-theme='dark'] .line
.dot { fill: var(--color-text-primary); }
```

Name the axes with their units. A log scale, a second curve or a zoom comes on top of this.

## Trying it

Before the person is asked: `try_plugin_page`, as "Write, try, ask" of the skill says. After their yes:
`look_at_view` with the name of a file or of the tab. Both show it to you alone, in the background, so
nothing the person has open changes. Never open their files to look at them.

A tab is there once the person accepted it and this turn ended. A viewer is there at once: the types
in `opens` of the result open with it, and a file that is open already changes to it. For another
type of its files it is under **Open with…** in the file's **Open options**. When they have it on
screen, `look_at_view` shows you what they see, with what they picked and turned.
