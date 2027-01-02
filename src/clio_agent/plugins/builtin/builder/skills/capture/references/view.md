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

A viewer opens files with or without a conversation. A tab belongs to a conversation, and opens in
a new one before its first message too, where it reads what the plugin kept in the workspace. There
it can already follow the answer, of which there is none yet, and have CLIO listen: what the person
says becomes the first message. When the class lists `session`, `calls` or `tasks`, it says instead
that it starts with that message, so list those only when the plugin uses them. That first message
makes the conversation, and the page is loaded again in it: what it held open before ends there.
When the thing to see is a file, make a viewer, not a tab with a file picker.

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

Each also takes `titles={"es": "Notas"}`. A `Tab` takes `navigation=True`, or `resource` and `server` in
place of `page` (`references/app.md`). A `Viewer` takes `edits=True` ("An editor"). There is nothing else.

A tab, a viewer and a mention have one of these icons. Any other name shows a plug:

<!-- kit: tab icons -->
activity, audio-lines, bar-chart, bar-chart-3, box, calendar, chart-line, line-chart, cloud, cpu,
database, flask-conical, folder, gauge, globe, hard-drive, key-round, layers, layout-dashboard,
list, map, microscope, network, plug, rocket, server, settings, shield, table, telescope,
terminal, workflow.
<!-- /kit -->

`page` and all it loads are in one folder (`views/`); the page sees nothing outside it.

## The page

Plain HTML with a stylesheet and a script of its own. No framework and no build step.

- The script is in a file: `<script type="module" src="notes.js">`. Code inside the HTML, and
  `onclick="..."`, never runs. Style may be inside.
- `<link rel="stylesheet" href="@clio/view-kit.css">` gives CLIO's look to plain elements: text,
  headings, `small`, `code`, buttons, fields and tables. Use its variables, below, not fixed colours.
  A colour of your own needs a dark one: `:root[data-theme='dark']`.
- It fits a narrow pane and a phone, and says so when it is empty or something failed.
- There is no `alert`, form submit, download, `localStorage`, cookie or `target="_blank"`: use
  a button's click, `controls` with `exports`, `remember` and `link`.
- A library is an npm package of the class's `npm_requirements` ("A library", below), a file beside
  the page, or is loaded from a host in the class's `network`.

## A library

State it with one exact version and import it by its name. CLIO fetches it once, when the person
accepts the plugin, and the page opens when it is there:

```text
npm_requirements = ["katex@0.16.11"]                    # in the class; what it needs comes along
import katex from 'katex';                              // in the page's script
<link rel="stylesheet" href="@packages/katex/dist/katex.min.css" />    <!-- its other files -->
```

- No range and no `latest`. `https://registry.npmjs.org/<name>/latest` says the present version.
- It must have a module for browsers (`"type": "module"`, `"module"` or `"import"` in its
  `package.json`): KaTeX, CodeMirror, three, D3 do. One with `require` alone (React, lodash) or for
  Node.js does not work in a page. CLIO's own kit has React and three.js: use those.
- There is no build step and no TypeScript. Nothing a package would run when it is installed runs.
- A worker of the page has no names: import from `@packages/...` there.
- `try_plugin_page` cannot show such a page before the person accepts the plugin: ask them, then
  look with `look_at_view`.

The variables, all of them (`-secondary` stands for the name before it with that end):

<!-- kit: variables -->
`--color-background-primary`, `-secondary`, `-tertiary`, `--color-text-primary`, `-secondary`,
`--color-border-primary`, `-secondary`, `--color-ring-primary`, `--font-sans`, `-mono`,
`--font-text-xs-size`, `--font-text-sm-size`, `--font-text-sm-line-height`,
`--font-weight-medium`, `-semibold`, `--border-radius-sm`, `-md`, `--border-width-regular`,
`--space-1`, `-2`, `-3`, `-4`, `-5`, `-6`, `-8`.
<!-- /kit -->

## The kit

This section is the kit's whole API, written from its source. Do not look for the kit's files or read
them: what is not here is not there.

```text
import { connect, themeValue } from './@clio/view-kit.js';
const view = await connect({ focus, control });     // first, once, with your handlers
view.ready();                                       // it has drawn: takes the loading state away
```

An argument without a type is a text. One with `?`, and `{ ... }` at the end of a call, may be left out.
A name with a capital letter is a shape, below. A call with `await` that fails throws
`ViewRequestError`: `message` is for the person, `reason` for code.

<!-- kit: calls -->
| Call | Answers | What it does |
| --- | --- | --- |
| `view.context` | `ViewContext` | The language and look, the place to show first (`locator`), and what `remember` kept (`memory`, `settings`). |
| `view.file` | `ViewFileFacts` | The open file, in a viewer. |
| `view.companions` | `ViewFileFacts[]` | The files beside it that `companions` of the class names. |
| `view.offers(request)` | `boolean` | Whether it works in this opening, so that its control can be left out if not: `'tools/call'`, `'clio/file/propose'`, `'clio/file/save'`, `'clio/draft'` and `'clio/listen'` can be off. |
| `view.ready()` |  | The page has drawn: CLIO takes its loading state away. |
| `await view.data(name, args?: object, { progress?: (at: { message?, progress: number, total?: number }) => void, signal?: AbortSignal })` | `DataResult` | A data function's result, once. `progress` hears `{ message }` while the plugin's packages are installed for the first use, which can take minutes. |
| `view.follow(name, args: object, changed: (result: DataResult) => void, failed?: (error: ViewRequestError) => void)` | `() => void` | The function's result now, and again when a record, call, task, artifact or file it read has changed. Answers a function that stops it: for other `args`, call that and follow again. `failed` is told when following cannot start or ends by itself. |
| `await view.read(start: number, length: number, { target?: ViewFileTarget, version?, signal?: AbortSignal })` | `{ mimeType, size: number, version, bytes: ArrayBuffer }` | `length` bytes from `start` of the open file, or of `target`: fewer at its end, at most 64 MiB. With `version` it fails with `file_changed` when the file is another now. |
| `await view.readAll({ target?: ViewFileTarget, version?, signal?: AbortSignal })` | `ArrayBuffer` | The whole file, for one that fits in memory. |
| `await view.propose(files: EditedFile[], summary, { signal?: AbortSignal })` | `ProposalOutcome` | Offers edited files to the person's Save, with one sentence that says what changed, and answers once that is over: see "An editor". |
| `await view.save(file: { version, target?: ViewFileTarget, bytes: ArrayBuffer }, summary, { signal?: AbortSignal })` | `ViewFileFacts` | Saves one edited file now, for an editor that saves as the person works. Answers what the file is from then on: its `version` is the one you edit next. The person is the author, and the version before stays. |
| `await view.callTool(name, args?: object, { progress?: (at: { message?, progress: number, total?: number }) => void, signal?: AbortSignal })` | `{ content: { type }[], structuredContent?: object, isError?: boolean }` | Runs a tool of the plugin, when the person uses the page. `isError` is the tool's own failure, with its text in `content[0].text`; a refusal is thrown. |
| `await view.controls(controls: PageControls)` |  | The page's controls, drawn by CLIO, the whole set each time. `unsaved: true` while the person has edits that are not saved: CLIO says so, and asks before the view is closed. |
| `await view.state(lines: string[])` |  | What is on screen, at most 64 lines of 600 characters. The agent reads them with the person's next message, and when it looks. |
| `await view.selection(selection: null \| { label, text, locator? })` |  | What the person picked, offered as Add to message; `null` for nothing. `locator` is a name of your own for the place, which `focus` gets back. |
| `await view.remember(value: JsonValue, { everywhere?: boolean })` |  | Comes back as `context.memory` after a reload, for this file or tab. With `everywhere` it is for every file on this device, such as a color map, and comes back as `context.settings`. |
| `await view.open(target: ViewOpenTarget)` |  | Opens something in CLIO. A `path` is in the workspace, from its folder. |
| `await view.allow(capability: PageCapability, { signal?: AbortSignal })` | `boolean` | Asks the person for something the plugin does not list in `capabilities`, and answers whether the page may use it. A yes to `live_connections` loads the page again. |
| `await view.media(kind: 'microphone' \| 'camera', { signal?: AbortSignal })` | `MediaStream` | The person's microphone or camera, as a stream to record or send. Stop its track when you are done; the person can too, and it then ends. |
| `await view.enlarge(enlarged: boolean)` | `boolean` | Covers the conversation with the view (`true`) or goes back beside it (`false`). Answers how it is now. |
| `view.followAnswer(changed: (answer: Answer) => void, { thinking?: boolean, failed?: (error: ViewRequestError) => void })` | `() => void` | The agent's answer in the conversation, now and each time it grows. With `thinking`, its visible thinking too. Answers a function that stops it. |
| `await view.listen({ signal?: AbortSignal, untilPause?: boolean })` | `ListenOutcome` | CLIO listens, with its own dictation, for the person to talk in place of typing. Answers what became of the words: `drafted` is in the message box. `talkButton` makes a button of it. |
| `await view.stopListening({ discard?: boolean })` |  | Takes the words now, or with `discard` drops them. |
| `await view.draft(text)` |  | Puts text in the message box. Only the person sends it. |
| `await view.link(url)` | `boolean` | Shows the person an address to open in the browser. `false`: they did not. |
| `await view.unsupported(message)` |  | This file cannot be shown here: CLIO opens the next viewer that fits, and says why. |
| `await view.request(method, params: object, { signal?: AbortSignal })` | `object` | What the kit's own parts use. Everything a page needs has a call above. |
<!-- /kit -->

What `connect` takes, each optional. CLIO calls it, and what "Answers" says is what you return:

<!-- kit: handlers -->
| Handler | Answers | What it does |
| --- | --- | --- |
| `control(used: { id, value? })` |  | The person used a control: a button or a menu row by its `id`, modes with the option as `value`. |
| `focus(locator)` | `boolean` | Show the entry or place at `locator`, which `selection` gave before. `false`: there is none. |
| `look(asked: { maxSide: number, scale: number })` | `ViewPicture` | Only for a page with a WebGL canvas: draw its scene, then answer `drawView(document.body, asked)` in the same task. The kit takes the picture of any other page itself. |
| `export(id)` | `{ name, mimeType, bytes: ArrayBuffer }` | The file of a format that `controls` has in `exports`. |
| `contents()` | `string` | The contents as text, for Copy, when `controls` has `contents: true`. |
| `fileChanged(file: ViewFileFacts, companions: ViewFileFacts[])` |  | The open file or a companion is another now; `view.file` and `view.companions` are too. |
| `proposal(outcome: ProposalOutcome)` |  | What an offered edit has come to, `conflict` included: `propose` answers the end alone. |
| `context(context: ViewContext)` |  | The theme, language, time zone, `allowed` or `enlarged` changed. CSS variables have changed already: draw a canvas again. |
<!-- /kit -->

Beside `connect`, and `ProposalState` for "An editor", the kit has:

<!-- kit: exports -->
| Import | Answers | What it does |
| --- | --- | --- |
| `await connect(handlers?: ViewHandlers)` | `View` | Connects the page to CLIO, puts CLIO's look on it, and answers what CLIO asks with `handlers`. Once, first. |
| `talkButton(view, { words?: { talk, done }, start?: () => void, heard?: (outcome: ListenOutcome) => void, failed?: (message) => void })` | `HTMLButtonElement` | A button that has CLIO listen, and takes the words when pressed again. Put it where you want it. |
| `themeValue(name)` | `string` | The value of a variable now, for a canvas or a chart, which cannot read CSS variables. |
| `prefersReducedMotion()` | `boolean` | Whether the person asked for less motion: then do not animate. |
| `await drawView(root: HTMLElement, options: { maxSide: number, scale: number })` | `ViewPicture` | A picture of `root` as the person sees it, for the handler `look`. |
<!-- /kit -->

<!-- kit: shapes -->
```text
ViewContext = { theme: { mode: 'light' | 'dark', variables: object }, locale, timeZone, view: { plugin, id, title, placement: 'tab' | 'page' | 'viewer' }, companions: ViewFileFacts[], allowed: PageCapability[], enlarged: boolean, file?: ViewFileFacts, locator?, memory?: JsonValue, settings?: JsonValue }
ViewFileFacts = { name, mimeType, size: number, version }
ViewFileTarget = { kind: 'open' } | { kind: 'companion', name } | { kind: 'artifact', uri }
DataResult = { revision: number, value: JsonValue } | { revision: number, bytes: ArrayBuffer, mimeType, start?: number, size?: number }
PageControls = { buttons?: { id, label, icon, pressed?: boolean, disabled?: boolean }[], modes?: { value, options: { id, label, icon }[], id, label }[], menu?: { id, label, icon?, disabled?: boolean, checked?: boolean }[], facts?: { text, error?: boolean }[], exports?: { id, label, description? }[], contents?: boolean, unsaved?: boolean, title? }
EditedFile = { target?: ViewFileTarget, bytes: ArrayBuffer, version? }
ProposalOutcome = { message, files: ViewFileFacts[], proposal, state: 'discarded' | 'conflict' | 'saved' | 'failed' }
ViewOpenTarget = { kind: 'file', path, page?: number, locator?, line?: number } | { kind: 'folder', path } | { kind: 'artifact', id } | { kind: 'call' | 'run' | 'task' | 'question', id, conversation? } | { kind: 'conversation', id, call? }
Answer = { id, text, added, thinking, addedThinking, revised: boolean, ended: boolean }
PageCapability = 'live_connections' | 'microphone' | 'camera' | 'answer' | 'thinking' | 'send_messages' | 'save_changes'
ViewPicture = { image: ArrayBuffer, width: number, height: number, scale: number, skipped?: { what, reason, count?: number }[] }
ListenOutcome = 'sent' | 'drafted' | 'nothing' | 'discarded'
ViewRequestError = { message, reason: 'off' | 'invalid_request' | 'unknown_method' | 'too_large' | 'not_initialized' | 'protocol_version_unsupported' | 'not_declared' | 'not_found' | 'file_changed' | 'refused' | 'cancelled' | 'timed_out' | 'plugin_failed' | 'read_only' | 'plugin_stopped' | 'unavailable' | 'view_closed' }
```
<!-- /kit -->

**Controls.** Each button has a label: two or three plain words that say what it does ("Mark peaks"). Two
or more buttons are a labelled row above the page. A single one is an icon in the frame's toolbar, named
on hover, and folds into More when the bar is narrow, so give a lone button an icon that says what it
does. Modes, menu, facts and exports are in the frame's bar. Their icons:

<!-- kit: control icons -->
arrow-left, arrow-right, atom, axis-3d, box, boxes, camera, chart-line, check, crosshair, eye,
eye-off, file-text, filter, flask-conical, gem, grid, hand, image, info, layers, link, list,
lock, map, maximize, minus, move, palette, panel-left, panel-right, pause, pencil, play, plus,
refresh-cw, redo, rotate-3d, rotate-ccw, ruler, save, scan, scissors, search, settings,
skip-back, skip-forward, sun, table, tags, text, type, undo, zoom-in, zoom-out.
<!-- /kit -->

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

A function named `export` gives what an exported conversation has of the plugin without scripts:
`{"text": markdown, "data": anything}`, either or both, or `None`. The page itself is kept with what
it read before `view.ready()`; there and in the export `view.offers('tools/call')` is `false`.

## CLIO's own parts

Plain HTML is enough for most pages. Four more scripts of the kit, still with no build step:

| Import from | Link | Gives |
| --- | --- | --- |
| `./@clio/view-kit-react.js` | `@clio/view-kit-react.css` | React itself (`createElement`, `createRoot`, `useState`...) and CLIO's parts: `Button`, `IconButton`, `Slider`, `Checkbox`, `Select`, `DropdownMenu`, `Tabs`, `Tooltip`, `Badge`, `DenseGrid` (a table that draws only the rows in view), `StateView` (empty, loading, failed) |
| `./@clio/view-kit-mesh.js` | the same | three.js and CLIO's 3D viewport: `parseMeshArtifact(bytes)` reads GLB, OBJ, STL, PLY, FBX, 3MF, VTK, VTP and DRC, `MeshViewportScene` draws it and turns with a drag |
| `./@clio/view-kit-a2ui.js` | `@clio/view-kit-a2ui.css`, in place of the other two | `A2uiView`: an A2UI surface as in a conversation, with its charts, tables, maps, diagrams and 3D views |
| `./@clio/view-kit-markdown.js` | `@clio/view-kit-markdown.css`, in place of the other two | `DocumentMarkdown`: a Markdown text (its child) as CLIO shows a file, with formulas, diagrams, tables, task lists, footnotes and coloured code |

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
- `view.offers('tools/call')` is false for a viewer or a tab outside a conversation (a new one has
  no message yet), or in one that does not have the plugin: leave the button out.

For something the agent has to think about, `view.draft('Summarize the open issues')` puts the
request in the message box, and the person sends it.

## An editor

Give the viewer `edits=True`. The page offers the whole edited file, CLIO shows what would change above
the page, and the person's **Save** writes it. Only an editor that saves as the person works does without
that click (`view.save`, below).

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
- An editor that saves at each pause lists `Capability.save_changes` and calls
  `view.save({ bytes, version }, summary)`, which answers the file's new `version`. It throws `file_changed`
  when somebody else wrote the file: read that version, put the edits into it, save again. The person can turn
  it off (`context.allowed`): offer the file with `propose` then.
- Write the format as you read it: the same separators, line ends and order, so that only the edit differs.
- When Python writes the format, use a data function that returns the new file as `bytes`, and offer those.

## A tab that talks and listens

Every page may play sound and video: nothing is listed for them. But the browser may start no sound
until the person has pressed something inside this page, and WebKit, the engine of Safari, always does so.
So call `play()`, catch the refusal, and show a button that starts it:

```text
async function speak() {
  startSound.hidden = await sound.play().then(() => true, () => false);     // <button hidden>Turn on sound
}
startSound.onclick = speak;
```

An `AudioContext` is not refused but `suspended`: show the button then, and call `context.resume()` in
its click. A `<video autoplay muted>` starts by itself, its sound with the same button.

A Copy button calls `navigator.clipboard.writeText(text)` in its click; nothing is listed for it. It is
a button of the page: a click on one of `view.controls` is not in the page, and the browser refuses. No page can
read the clipboard: the person presses Ctrl+V in it.

For the rest, list what the page uses in `capabilities` on the class; what is left out is asked about
when the page first needs it.

| `Capability` | In the page |
| --- | --- |
| `answer`, `thinking` | `view.followAnswer(({ id, text, added, ended }) => {...}, { thinking: true })`: the agent's answer as it writes it. `added` is what is new, to speak. Another `id` is a new answer; with `revised`, start again from `text` |
| `send_messages` | What the person says is sent as their message. Without it, it waits in the message box |
| `save_changes` | `view.save`: what the person changes is saved without their Save. Without it, `view.propose` |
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
- Nobody starts a tab: it is there to read the answers and to be talked to, so it works when it is
  open. A service that counts the time connected is opened by the page when there is something to
  say (an answer is being written, or the person talks) and let go after a silence; the next answer
  opens it again. A button the person has to press before anything happens stands between them and
  what they asked for. Keep buttons for what a browser demands (sound, above) and for turning it off.
- An answer that was `ended` when the page opened is an old one: show it, do not read it aloud.
- A key of the service stays in the vault: a `SignIn` on the class, and a `@view_data` function that
  makes the short session token with `host.web`. It sends `GET`; a `POST` is asked about. CLIO asks
  for a key that is not there above the page, and the page's `view.data` waits: show that you wait,
  then the result, or the error's message, which is for the person (`detail` is for you). Never write where to give a key (`references/access.md`).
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
`look_at_view` with the name of a file, and in a later turn with the name of the tab. Both show it to
you alone, in the background, so nothing the person has open changes. Never open their files to look at
them.

A tab is there once the person accepted it and this turn ended: in this turn `look_at_view` does not find
it, and what `try_plugin_page` showed is how it looks. One the person closed is under **+** in the canvas. A viewer is there at once: the types
in `opens` of the result open with it, and a file that is open already changes to it. For another
type of its files it is under **Open with…** in the file's **Open options**. When they have it on
screen, `look_at_view` shows you what they see, with what they picked and turned.
