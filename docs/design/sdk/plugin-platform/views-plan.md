# Plugin views plan: tabs and file viewers

A plugin should be able to add a tab like the Science log, or a viewer for a file type like the 3D view, and it should look and behave like part of CLIO. The person should see whose view it is, and the view should not be able to act for them.

It is finished when CLIO's own Science log, 3D viewer and HDF5 viewer are plugins built with nothing a third party lacks, and a person can get a viewer for a new file type by asking for one.

This is one of three plans that make one change:

- `plugin-views-plan.md` (this one): tabs and file viewers.
- `plugin-files-plan.md`: how a plugin is written, loaded, trusted and shared.
- `plugin-hooks-plan.md`: what a hook or command can do, `PluginHost`, the worker process, the plugin card and the words the interface uses.

Where the rework in `plans/rework/` has already built a module, the server side of this goes in its `surfaces` module.

## What exists

Read at clio-agent `b967f953e`, gact-tui `cea6f770a` and clio-agent-marketplace `4d9003f`.

- A plugin can declare `tabs` and one `navigation` page. Each shows an A2UI resource from an MCP server, built from components CLIO already has (`gact/plugin_tabs.py`, `plugin-tab-view.tsx`). `clio-relay`'s Compute page is the one in use.
- An MCP App brings its own page, in a sandboxed frame on a separate origin (`gact/mcp_app_sandbox.py`). It is opened by a tool call. Without a configured sandbox host, a browser on another machine is refused with `sandbox_host_unconfigured`.
- File viewers are fixed in the app (`cad-file-format.ts`, `resource-viewers.tsx`), and so is the Science log tab (`kind: 'science-log'` in `workbench-shared.ts`).
- The agent can look at a file view, read its state, and receive comments on a region of it (`gact/file_views.py`).
- `builder`'s `references/view.md` tells people that no plugin can add a widget.

## Declaring a view

```python
class Crystals(Plugin):
    """Shows crystal structures and their bond lengths."""

    tabs = [Tab("structures", title="Structures", icon="gem", page="views/structures.html")]
    viewers = [
        Viewer("crystal", title="Crystal", files=["*.cif"], page="views/crystal.html", edits=True)
    ]
    data = [structures]
    network = ["api.materialsproject.org"]
```

- A plugin with a page is a folder: `crystals/plugin.py` with `views/` beside it. Its shared package carries the same declarations in `plugin.json`, as `tabs`, `viewers` and `network` of `ai.iowarp.clio`.
- A tab or the navigation page names a `resource`, as today, or a `page`: a built HTML file inside the plugin.
- A viewer names the file patterns it opens. `companions` lists patterns of files beside it that it needs, such as `*.bin` for a glTF.
- Tabs come from the plugins a conversation carries. Viewers come from every installed and trusted plugin, so a file opens the same way with or without a conversation. A project's plugin adds its viewers only in that workspace. A personal plugin set to "Only when I pick it" stays under **Open with** and never becomes the default by itself.
- The plugin card lists each view: "**Adds** a Structures tab, and a viewer for `.cif` files", "**Can see** the files you open in its viewer", "**Can change** a file when you press Save".

## How a page runs

A page runs in a frame with an opaque origin: `sandbox="allow-scripts"`, without `allow-same-origin`. It has no cookies, no browser storage and no access to CLIO's window. It needs no separate host, so it works in the desktop app, in a browser on another machine and on a phone.

A new read-only route serves the page and its assets from the installed version of the plugin, at an address made for that opening of the view. Its content policy allows scripts and WebAssembly from the plugin and connections to the plugin's `network` hosts. CLIO holds the frame in a document of its own whose `frame-src` names only that address. Without it, a page that is refused every request can still carry data out by navigating itself; with it, Chromium blocks that too. Whether WebKit does is not known: the containment case in Acceptance decides it, and an engine that does not is given another barrier or the view is refused there with a reason. A link the page asks to open shows its address and waits for the person's click.

CLIO draws the frame around the page: title, the plugin's name, Reload, Close and the controls below. The page cannot draw outside it.

### What a page can ask for

The page and CLIO talk over the MCP Apps message format, with these requests. An MCP App keeps its own host and is not changed by this.

| Request | What it gives |
| --- | --- |
| `clio/data` | The result of one of the plugin's data functions, once or followed as it changes. Text or bytes, and it can be cancelled. |
| `clio/file/read` | The open file and its companions, by byte range. The service sends the bytes, so a file on a remote agent works the same. |
| `clio/file/propose` | Edited versions of one or more files, with one sentence saying what changed |
| `tools/call` | The plugin's own tools, through the same behaviors and permissions as the agent's calls, with progress |
| `clio/controls` | The buttons, modes, menu actions and facts the page wants in CLIO's frame. CLIO draws them and reports clicks. |
| `clio/state` | What is on screen, as readable lines, sent when it changes |
| `clio/selection` | What the person has selected, offered as **Add to message** |
| `clio/memory` | View settings to restore after a reload |
| `clio/open` | Open a file, artifact, call, run, task, folder, question or conversation in CLIO |
| `clio/draft` | Put text in the message box. Only the person sends it. |

CLIO sends the page its theme and language, `clio/focus` with the entry to show when something links to it, and `clio/look` when it needs a picture, which the page answers after drawing.

What a page tells the agent through `clio/state`, `clio/selection` or an edit's sentence reaches it marked as coming from the plugin.

### Data functions

```python
@view_data("study")
async def study(request, host: PluginHost):
    """The study's entries, checks and running work."""
    return await read_study(host, request["study_id"])
```

A data function runs in the server for CLIO's own plugins, and for any other in the plugin's read-only worker, which belongs to the workspace when there is no conversation, as the hooks plan says. Its `PluginHost` is read-only: records, calls, tasks and artifacts, and the open file for a viewer. It cannot start work or change anything. It is not a tool, so it is not shown to the model, does not ask for permission, and is not in the call ledger. `scope` on records can be the conversation, its tree or the workspace; without a conversation it is the workspace.

A page that follows a data function receives a new result when a record, call or task the function read has changed.

### Looking like CLIO

`clio-view-kit` is a package served to pages by the same route. It carries the theme and CLIO's own buttons, tables, menus, tabs, empty and error states, the A2UI renderer, and a small client for the requests above. It is extracted from the app's components and used by them, so the two cannot drift.

## Viewers

- A viewer opens inside `FileViewerShell`, which keeps download, file information, copy and fullscreen.
- When several fit a file, **Open with** lists them. CLIO's default stays until the person picks another, and CLIO remembers the choice for that file type.
- When the plugin is off or removed, the file opens with the next viewer that fits, or as text.
- The agent looks at it, reads its state and receives region comments through the existing file view routes.

**Editing.** A page proposes, and CLIO's own **Save** button in the frame saves. Each save is one new version of every file in the proposal, and the earlier versions stay. The agent is told before its next step which files the person changed, which CLIO states itself, followed by the page's sentence. When a file changed underneath, the person chooses which to keep, or keeps both.

## CLIO's own views

These leave the app. Their code there is deleted, and so are the routes and tab kinds only they used.

### Science log: `science-log`

A tab over a data function that returns the study, its checks and its running work, across the conversations of the study. Entries link to their calls, files and conversations with `clio/open`. A waiting question opens CLIO's own card. The report is written by the plugin's tool, with progress. Study views are drawn with the kit's A2UI renderer.

A session export includes a page together with the last data it received, so the offline review shows the study without a server. That works for any plugin's tab.

### 3D viewer: `cad`

The scene, measuring, section, parts and export code (`cad-*.tsx`, about 3,500 lines) becomes the page. `mesh-viewport-*` moves to `clio-view-kit`, because CLIO's A2UI mesh component also uses it.

It gains editing:

- **Dimensions.** `cad` gains a `cad_build` tool that runs a CadQuery script with given values and writes the model. The viewer finds the script a model came from through artifact provenance and lists its named constants. Changing one builds the part and shows it beside the old one. Saving keeps the script and the model together.
- **Parts.** Parts can be moved, rotated, hidden and removed. For a mesh, the page writes the result. For a STEP, `cad_build` applies the same change and writes a STEP.

### HDF5 viewer: `hdf5`

The h5web page from `packages/hdf5-viewer` moves with its reads: the `meta`, `attr`, `data`, `stats` and `paths` calls of `routes/workspace_h5grove.py` become one data function that returns bytes and is bound to the open file, with the same bounds and link checks. The private protocol between that page and the app is deleted.

## Making one by asking

"Make me a viewer for these files" and `/capture` write a page as they write any other part. The builder uses `clio-view-kit`, opens the viewer on the person's own file, looks at it with `look_at_view`, and changes it with them until they are happy.

The passage in `references/view.md` that says no plugin can add a widget is replaced by how to add one, and the plugin is written in the form of the files plan. `references/app.md` keeps its rule: a view of data another system owns is an MCP App of that system.

## Acceptance

Each runs live on a desktop build, and on a phone and a second computer's browser where a view is shown.

1. **Parity.** The Science log, 3D and HDF5 plugins do everything the built-in versions do, on the files and studies in their existing end-to-end tests, connected to a local and to a remote agent.
2. **Edit.** On a bracket made with CadQuery, the person changes a wall from 2 mm to 3 mm in the viewer and saves. The script and the STEP have new versions, the old ones open, and the agent's next answer uses 3 mm.
3. **By asking.** A person who gives CLIO two `.cif` files and says "make me a viewer for these, I want to turn it and see the bond lengths" gets one, with no file, code or term shown to them outside **Technical details**. A new `.cif` file opens in it.
4. **Two viewers.** A second plugin with a viewer for `.step` appears under **Open with** and does not take over until it is picked.
5. **Contained.** On each engine a view runs in (WebView2 on Windows, WKWebView on macOS, WebKitGTK on Linux, and Chromium, Firefox and Safari for a browser on another computer or a phone), a hostile page tries to read another file, reach an undeclared host by request, image, link, navigation and WebRTC, read CLIO's storage, draw over the frame, send a message, and save without a click. Each fails, and the person sees nothing change.
6. **Large.** A 20 GB HDF5 file on a remote agent opens and slices without loading the file.
7. **Off.** Turning a plugin off closes its tabs, and its files open in the next viewer.
