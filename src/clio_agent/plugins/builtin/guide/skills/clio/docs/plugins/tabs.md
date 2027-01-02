---
title: "Add a tab"
description: "A page of your own beside the conversation, or in the left bar. The HTML page, the function that gives it data, and the view kit that connects it to CLIO."
source: https://clio.iowarp.ai/docs/plugins/tabs/
---

# Add a tab

A page of your own beside the conversation, or in the left bar. The HTML page, the function that gives it data, and the view kit that connects it to CLIO.

A tab is an HTML page with a script, shown beside the conversation. It has no framework and no build step. CLIO's view kit gives it CLIO's look, light and dark, and a connection to your plugin's data.

This page builds a tab that lists the notes of a conversation and adds new ones. It has three files:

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

The agent writes through the tool, and so does the page when you press **Add**. The page reads through the function, and the record is what they share.

## The page

```html title="notes-tab/views/notes.html"
    <link rel="stylesheet" href="@clio/view-kit.css" />
    <script type="module" src="notes.js"></script>
    <style>
      main { padding: var(--space-4); }
      li { cursor: pointer; }
      .new { display: flex; gap: var(--space-2); }
      .new input { flex: 1; min-width: 0; }
    </style>
  </head>
  <body>
    <main>
      <div class="new">
        <input id="text" aria-label="A new note" placeholder="A new note" />
        <button id="add" type="button">Add</button>
      </div>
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

const [status, list, text, add] = ['status', 'notes', 'text', 'add'].map((id) =>
  document.getElementById(id),
);
const view = await connect();
// A new conversation has no message yet, and its tab calls no tools.
if (!view.offers('tools/call')) document.querySelector('.new').remove();

/** The button runs the plugin's tool, as the agent's calls run: CLIO may ask the person first. */
async function keep() {
  const note = text.value.trim();
  if (!note) return;
  add.disabled = true;
  try {
    const { isError, content } = await view.callTool('take_note', { text: note });
    if (isError) status.textContent = content[0].text;
    else text.value = '';
  } catch (error) {
    status.textContent = error.message; // such as that the person said no
  }
  add.disabled = false;
}
add.onclick = keep;
text.onkeydown = ({ key }) => key === 'Enter' && keep();

function row(note) {
  const line = Object.assign(document.createElement('li'), { textContent: note });
  line.onclick = () => view.selection({ label: 'Note', text: note }); // offered as Add to message
  return line;
}

// The function's value now, and again each time a note is added, by the agent or here.
view.follow(
  'notes',
  {},
  ({ value }) => {
    status.textContent = value.length ? '' : 'No notes yet.';
    list.replaceChildren(...value.map(row));
    view.state([`${value.length} notes are listed`, ...value.slice(-5)]); // for the agent
    view.ready();
  },
  (error) => {
    status.textContent = error.message;
    view.ready();
  },
);
```

1. `connect` comes first, once. It applies the theme and gives you `view`. It takes the functions CLIO calls, such as `control` for a click on a button of the frame.
2. `view.callTool` runs the plugin's tool. See [A button that does something](#a-button-that-does-something).
3. `view.follow` calls your function with the data now, and again when something the function read has changed: a record, a call, a task, an artifact or the open file. The last argument hears why it failed.
4. `view.state` says in a few lines what the page shows. The agent reads them with your next message.
5. `view.ready()` says that the page has drawn. Until then the tab shows that it is loading, so call it when there is nothing to show and when something failed, too.

## What the view kit can do

| Call | What it does |
|---|---|
| `view.data('name', args, { signal, progress })` | The function's result, once. `value` holds data, `bytes` holds bytes. The first use of a plugin with `requirements` installs them, and `progress` hears `({ message })` while it does |
| `view.follow('name', args, changed, failed)` | The result now, and again when something the function read has changed |
| `view.callTool('name', args)` | Runs a tool of your plugin and gives its result |
| `view.controls({...})` | The page's controls, drawn by CLIO: `modes`, `menu`, `facts` and `exports` in the frame's bar, and `buttons`. Two or more `buttons` are a labelled row above the page. A single one is an icon in the frame's toolbar, named on hover, and it folds into More when the bar is narrow, so give a lone button an icon that says what it does. Give the whole set each time. With `unsaved: true` CLIO says that the person's edits are not saved, and asks before the tab is closed |
| `view.selection({label, locator, text})` | What the person picked. CLIO offers it as **Add to message** |
| `view.state(['line', ...])` | What the page shows, in lines, for the agent |
| `view.draft(text)` | Puts a text in the message box. The person sends it |
| `view.remember(value)` | Keeps a choice, such as a sort order. It is in `view.context.memory` after a reload |
| `view.remember(value, { everywhere: true })` | Keeps a setting, such as a color map, for every file and conversation on this device. It is in `view.context.settings` the next time the view opens |
| `view.link(url)` | Opens an address after the person's click |
| `view.open({kind: 'file', path})` | Opens a file in CLIO. `{kind: 'conversation', id, call}` opens a conversation where it made a call |

`themeValue('--color-text-primary')`, imported beside `connect`, gives a color as text, for a canvas or a chart library. `connect({context: draw})` calls `draw` again when the theme changes.

## CLIO's own parts

Plain HTML is enough for most pages. For more, a page can import what CLIO draws itself with. It still needs no build step.

| Script | What it gives |
|---|---|
| `@clio/view-kit-react.js` | React, and CLIO's buttons, menus, sliders, tabs, tooltips, tables and empty and error states |
| `@clio/view-kit-mesh.js` | three.js, and CLIO's 3D viewport with readers for GLB, OBJ, STL, PLY, FBX, 3MF, VTK, VTP and DRC files |
| `@clio/view-kit-a2ui.js` | `A2uiView`, which draws an [A2UI](https://a2ui.org) surface as CLIO draws one in a conversation: charts, tables, maps, diagrams and 3D views |
| `@clio/view-kit-markdown.js` | `DocumentMarkdown`, which draws a Markdown text as CLIO shows a file: formulas, diagrams, tables, task lists, footnotes and coloured code |

A page links one stylesheet in place of `@clio/view-kit.css`: `@clio/view-kit-react.css` for the first two, `@clio/view-kit-a2ui.css` for a page with surfaces, `@clio/view-kit-markdown.css` for one with Markdown documents. What a surface does not use, such as the map, is not loaded.

There is one React in a page, the kit's. With a build step, point `react`, `react/jsx-runtime`, `react-dom` and `react-dom/client` at `@clio/view-kit-react.js`, and `three` at `@clio/view-kit-mesh.js`.

### An A2UI surface

A data function returns the surface's messages, and the page draws them:

```text

const view = await connect();
const root = createRoot(document.getElementById('page'));
view.follow('dives', {}, ({ value }) => {
  const surface = createElement(A2uiView, { view, messages: value });
  root.render(createElement(ViewKitProvider, null, surface));
  view.ready();
});
```

- Return the whole list of messages each time. The surface changes where they differ, and what you typed in it stays.
- A button's action runs the plugin's tool of the same name, with the action's `context` as its arguments. An action with another name becomes a draft in the message box.
- Give a chart or a table its rows in the message. A `dataUri` that names an artifact is read in the page: CSV, text, pictures and meshes. For Parquet, a grid or a table to group, let the data function do it.
- A map in a page draws the outlines of the land, without streets.
- The page's surfaces have no **Download**. Offer the formats with `view.controls({ exports })`.

## A button that does something

A data function only reads. What a page changes, it changes with a tool of the plugin:

```js
    const { isError, content } = await view.callTool('take_note', { text: note });
```

- The call goes where the agent's calls go. The same rules and behaviors apply, and where the tool asks, the question says which page asked. `take_note` has `permission=Action.allow`, so it runs without one.
- The call is in the conversation, as one you made on this page.
- `structuredContent` is what a tool that returns a `dict` gave, and `content[0].text` is its text. A tool that failed has `isError`. When you or a rule refuse the call, `callTool` throws, with the reason as the message.
- A new conversation has no message yet, and its tab calls no tools: `view.offers('tools/call')` is `false` there. It can already follow the answer, of which there is none yet, and have CLIO listen: what the person says there becomes the first message. A tab whose class lists `session`, `calls` or `tasks` starts with the first message, and says so.
- A page calls the tools of its own plugin. It can call the conversation's other tools only when the class lists `Capability.tools`, which the card shows.

For something the agent has to think about, `view.draft('Summarize the open issues')` writes the request in the message box, and the agent does it when you send it.

## Links that open the tab

A tab can have link schemes of its own. A link with one opens the tab at the place it names,
from a message, a file or another tab:

```py
from clio import Tab

notes = Tab("notes", title="Notes", icon="list", page="views/notes.html", links=["note"])
```

`[the second note](note://n-2)` in a message then opens Notes, and the page gets `n-2`: as
`view.context.locator` when it loads, and in the `focus` handler when it is already open. A
scheme is lowercase letters, digits and `-`. Those with a meaning of their own, such as `https`
or `artifact`, are refused.

## Rows for charts and tables

A chart, table or map of the agent's can read rows your plugin gives, as they are now:

```py
from clio import PluginHost, Tab, view_data

@view_data("all_notes")
async def all_notes(request: dict, host: PluginHost) -> list[dict]:
    """The rows behind an address, such as notes://open."""

    return [{"text": note.body["text"]} for note in await host.records.query("note")]

notes = Tab("notes", title="Notes", icon="list", page="views/notes.html", sources={"notes": all_notes})
```

The agent writes `"dataUri": "notes://open"` in a component. The function gets the address
as `request["uri"]` and gives a list of rows. It is asked each time, and a view reads again when your plugin writes a
record.

## In an exported conversation

An export keeps the tab as you left it: the page draws once more, out of sight, and the export has what it read until `view.ready()`. Tools are off there, so `view.offers('tools/call')` is `false`, for that drawing and in the export. Before `view.ready()`, read there what your page otherwise reads after a click.

Someone may read the export without scripts, or as JSON. A data function named `export` gives both. It returns a dictionary with either or both of:

| Key | Where it goes |
|---|---|
| `text` | Markdown. A section of the exported document, under the plugin's title. HTML in it stays text |
| `data` | Any JSON. In the JSON export, under `plugins`, by the plugin's id |

It returns `None` when it has nothing for this conversation. A plugin without `data` there has the [records](docs/plugins/tools.md#use-clio-from-a-tool) it wrote in the conversation in the JSON export. When the function fails, the rest is exported, and `recording.issues` says why.

## The agent sees the tab

While the tab is on screen, the agent reads the lines of `view.state` with your next message, and with them what you selected. It can also look at the tab, and then gets a picture of it. When the tab is not on screen it looks in the background, and nothing you have open changes. So "what do you think of the tab?" works, and so does "make the third column wider".

## Images and large data

A data function returns bytes with their type as `ViewBytes(png, "image/png")`, from `clio`. A page takes 64 MB at once. For more, let the page ask for a part, and return `ViewBytes(rows, "application/octet-stream", start=offset, size=total)`: the page has `bytes`, `mimeType`, `start` and `size`.

## Sound, video and voice

A page can play sound and video and show a video on the whole screen, and your class lists nothing for it. A browser can refuse to start sound until the person has pressed something inside the page. WebKit, the engine of Safari, always refuses until then. So call `play()`, catch the refusal, and show a button that calls it again. An `AudioContext` stays `suspended` instead: call its `resume()` from that button. A muted video can start by itself.

Your class lists the rest in `capabilities`, and the card shows it. When a page needs one that is not listed, CLIO asks the person at that moment, once.

| `Capability` | What the page can do |
|---|---|
| `answer`, `thinking` | Read the agent's answer, or its visible thinking, as it is written, with `view.followAnswer(changed, { thinking: true })`. `changed` gets `text`, and in `added` only what is new, to speak it |
| `send_messages` | Send what the person says to CLIO as their message. Without it, the words wait in the message box |
| `save_changes` | In a viewer: save what the person changes without them pressing Save. Without it, CLIO asks |
| `live_connections` | Open live audio and video connections (WebRTC), such as to a service with a talking face. No browser can limit where these go, and the card says so |
| `microphone`, `camera` | Get the person's microphone or camera from `view.media('microphone')`, or from a library that calls `getUserMedia` |

To let the person talk instead of type, use `talkButton(view)`, imported beside `connect`, or `view.listen()`. CLIO listens with its own dictation, shows that it does, and puts the words in the message box. The page never hears the person, so it needs no microphone for this.

`view.enlarge(true)` covers the conversation with the tab. The person goes back with the same button as always, or with Escape.

Above the page, CLIO says in words that the view may use the microphone or the camera, and that it sends what is said. Each has a switch.

The Linux desktop app cannot open live connections, because its browser engine has none. Open CLIO in a browser there.

## What a tab cannot do

A browser's own `alert`, forms, downloads, cookies and `localStorage` do not work in a tab. Use the calls above.

## A page in the left bar

`navigation=True` shows the page in the left bar, for something that is not about one conversation. A plugin has one.

```py
from clio import Tab

library = Tab("library", title="Sample library", icon="layers", page="views/library.html", navigation=True)
```

Its data function reads across the workspace: `await host.records.query("sample", scope=RecordScope.workspace)`, with `RecordScope` from `clio.host`. Its tools run as in a tab. `view.draft` has no message box to write to there, and no agent reads its state.

## Larger examples

- [`live-plot`](https://github.com/iowarp/clio-agent/tree/develop/src/clio_agent/plugins/builtin/builder/skills/capture/examples/live-plot): charts that grow while the agent works, with colors for both themes and a CSV export.
- [`task-board`](https://github.com/iowarp/clio-agent/tree/develop/src/clio_agent/plugins/builtin/builder/skills/capture/examples/task-board): [records several agents share](docs/plugins/tools.md#records-that-several-agents-share), shown as they are written.
- [`tracker-tab`](https://github.com/iowarp/clio-agent/tree/develop/src/clio_agent/plugins/builtin/builder/skills/capture/examples/tracker-tab): a service that needs a key.
- [`quake-list`](https://github.com/iowarp/clio-agent/tree/develop/examples/plugins/quake-list): a page that reads a public service.
