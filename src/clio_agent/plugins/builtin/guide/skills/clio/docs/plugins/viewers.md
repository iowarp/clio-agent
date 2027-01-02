---
title: "Add a viewer"
description: "Open a type of file in a page of your own. Which files it opens, how the page reads them, how a change is saved, what the agent sees, and when CLIO opens your viewer by itself."
source: https://clio.iowarp.ai/docs/plugins/viewers/
---

# Add a viewer

Open a type of file in a page of your own. Which files it opens, how the page reads them, how a change is saved, what the agent sees, and when CLIO opens your viewer by itself.

A viewer opens a type of file, with or without a conversation. If what you want to see is a file, write a viewer, not a tab with a file picker.

This page follows a viewer that shows a `.csv` file as a table. `clio-agent plugin new my-table --viewer .csv` writes it for you to change.

## The class

```python title="table-viewer/plugin.py"
class TableViewer(Plugin):
    """Shows a CSV file as a table that can be sorted by any column."""

    viewers = [
        Viewer(
            "table",
            title="Sortable table",
            icon="table",
            files=["*.csv"],
            page="views/table.html",
        )
    ]
```

`files` holds patterns over the file's name, such as `*.cif` or `*_spectrum.txt`. If your format comes in several files, `companions=["*.meta"]` lets the page read those beside the open one.

The [page](https://github.com/iowarp/clio-agent/tree/develop/src/clio_agent/plugins/builtin/builder/skills/capture/examples/table-viewer/views) is built like that of a [tab](docs/plugins/tabs.md#the-page): HTML, a script in a file of its own, and the view kit.

## Read the file

```js title="table-viewer/views/table.js"
async function load() {
  const text = new TextDecoder().decode(await view.readAll());
  try {
    const [names = [], ...table] = parse(text);
    columns = names;
    rows = table.map((cells, index) => ({ cells, number: index + 1 }));
  } catch (error) {
    // CLIO opens the next viewer that fits, and says why.
    await view.unsupported(`This is not a CSV file: ${error.message}.`);
    return;
  }
  draw();
  view.ready();
}
```

- `await view.readAll()` is the whole file. For a large one, `await view.read(start, length)` gives a part, at most 64 MiB at a time, with the file's `size`.
- `view.unsupported(why)` is for a file you cannot show. CLIO then opens the next viewer that fits, so the person still sees the file.
- `view.file` has the file's name and size.

If Python reads your format better than JavaScript does, add a data function that reads the open file, and let the page draw what it returns:

```py
from clio import PluginHost, view_data

@view_data("header")
async def header(request: dict, host: PluginHost) -> dict:
    """The first bytes of the open file, as text."""
    return {"header": (await host.file.read(0, 80)).decode("ascii", "replace")}
```

### Large files, and files that name others

For a format with parts, let Python open the file and give the page only the part it asks for. `await host.file.path()` is a path that a library such as h5py can open, and `ViewBytes(rows, "application/octet-stream", start=offset, size=total)` says which part the bytes are.

Some formats keep their data in other files, as an HDF5 file with links does. `await host.file.linked("../raw/dark.h5")` gives the path of a file that the open one names:

- A file in the workspace, or in the folder of the open file, is given at once.
- For a file elsewhere, CLIO asks the person. The answer holds for that file while CLIO runs. A no is an error with the reason as its message.
- `ask=False` does not ask, so that a list of links raises no questions. Ask when the person opens one.

CLIO's [HDF5 viewer](https://github.com/iowarp/clio-agent-marketplace/tree/main/plugins/hdf5) is built this way, with nothing a plugin of yours lacks. Its page is an existing web application, built with its own framework into one script beside the HTML.

## Answer CLIO

```js title="table-viewer/views/table.js"
const view = await connect({
  fileChanged: () => load(),
  control: ({ id }) => {
    if (id === 'order') sortBy(undefined);
  },
  // Add to message sends the row's number as its locator; a link to it comes back here.
  focus: (locator) => pick(Number(locator.replace('row:', ''))),
});
sort = view.context.memory ?? {};
```

- `fileChanged` runs when the file on disk is another now, for example because the agent wrote it.
- `focus` shows a place in the file again. The place is the `locator` your page gave with a selection.
- `view.context.memory` is what `view.remember(...)` kept.
- In an HDF5 file, a selection whose `locator` is the path of an object (`/entry/data`) goes into the message as `run.h5::/entry/data`, and the agent reads what that object is.

## Save a change

A viewer with `edits=True` can offer an edited file. The person sees what would change above your page, and their **Save** writes it. A page never writes by itself.

```py
Viewer("table", title="Sortable table", files=["*.csv"], page="views/table.html", edits=True)
```

```mjs

async function save() {
  const bytes = new TextEncoder().encode(toCsv(rows)).buffer;
  const { state, message } = await view.propose([{ bytes }], '3 cells changed');
  if (state === ProposalState.saved) await load();
  else status.textContent = message || 'Not saved.';
}
```

Call it when the person is done with an edit, from a button of your page or of `view.controls`. The sentence says what changed, in a few words: the person reads it beside **Save**, and the agent before its next step.

- `bytes` is the whole file. `{ target: { kind: 'companion', name: 'run.meta' }, bytes }` saves a file that `companions` names, which may be a new one. Up to 16 files, 256 MiB together, are saved together or not at all.
- `propose` answers when it is over. `ProposalState.saved` has the `files` with their new versions; `discarded` means that the person did not save, or that you proposed something newer; `failed` that CLIO does not have it any more. Your page still has the edits: keep them until they are saved.
- When the file changed after your page read it, the person chooses which version to keep, or both. The handler `proposal` hears `ProposalState.conflict` at that moment. With both, `files` has the name of the new file, and the open one is as it was. A page that reads the file in a data function says which version it edited: `{ bytes, version }`, with the `version` of `view.file` at the time.
- Set `unsaved: true` in `view.controls` from the first edit until it is saved or undone. The frame then says **Not saved**, and closing the tab asks the person first.
- A version of an artifact is saved as its next version, and the tab goes to that one. An attached file is saved as a new file in the workspace's folder.
- `view.offers('clio/file/propose')` is false when the file is read-only. Leave the button out then.
- An editor that saves as the person works lists `Capability.save_changes` and calls `view.save({ bytes, version }, summary)` at each pause, without the click. It answers the file's new version. When somebody else wrote the file meanwhile, it throws `file_changed` and writes nothing: read the newer file, put the edits into it and save again. The person can turn it off above the view, and `context.allowed` then no longer has `save_changes`: offer the file with `propose`.
- A file CLIO does not write is thrown as `refused`, with the reason as the message.

The earlier version of the file is kept, and the change is the person's in the conversation's list of changes, where it can be undone.

## Tell the agent what you see

With a file open beside the conversation, the agent can look at it with you. It gets a picture of the page, and the lines you give. A file that is not open it looks at by itself, in the background: your page runs there as in the app, but reaches no host. These are the lines:

```js title="table-viewer/views/table.js"
  view.state([
    `${view.file.name}: ${size}`,
    `Columns: ${columns.join(', ')}`.slice(0, 600),
    at < 0 ? 'In the order of the file' : `Sorted by ${sort.column}`,
  ]);
```

A page that draws on a WebGL canvas needs one more function, `look`, to give the picture: draw the scene and call `drawView` from the kit at once, because the browser clears such a canvas after each frame.

## When it opens

CLIO does not replace a viewer you use with one from a plugin. Yours is under **Open with** in the file's **More** menu. Choose it there, with **Always open .csv files with this**, and it opens these files from then on.

If CLIO has no viewer of its own for the type, the file opens as text until you choose yours.
