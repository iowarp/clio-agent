---
title: "Write a connector entry and a following plugin"
description: "The connector entry format, the plugin field that ties a plugin to a connector, and the CLIO-specific parts of an MCP App."
source: https://clio.iowarp.ai/docs/sdk/connectors/
---

# Write a connector entry and a following plugin

The connector entry format, the plugin field that ties a plugin to a connector, and the CLIO-specific parts of an MCP App.

> **Note: Development build**
>
> Connectors and the app features on this page are in the development build. v0.9.6.6
> does not have them. See [Features and versions](docs/versions.md).

A [connector](docs/connectors.md) is data: one entry in a YAML file and, optionally, a
logo. Adding one needs no Python or TypeScript. A plugin can follow a connector, to give
the agent skills for its tools. This page covers both, and then what an MCP App server
author can use in CLIO beyond the MCP Apps standard.

Under the hood, CLIO carries every connector into a conversation as an Agent Plugin:
the plugin that follows it, or else a plugin with no content that only binds its
connection (below). People never see that plugin; they add the connector.

## Where entries live

```text
catalogs/connectors/
  connector.schema.json the JSON Schema every file is checked against
  burette.yaml
  cua.yaml
  burette.svg
  earthdata.yaml
  geo.yaml
  home-assistant.yaml
  paraview.yaml
  paraview.svg
  pdf.yaml
  pdf.svg
  spice.yaml
```

CLIO ships the entries in `catalogs/connectors/` of its repository. Each file is a
list of entries, and each logo sits beside its file.

To try an entry without changing CLIO, put it in a folder of your own and name that
folder in `connectors.catalog_dirs`, or in `CLIO_CONNECTOR_CATALOG_DIRS` (several
folders separated like `PATH`). A later folder cannot replace an entry an earlier
folder already defines. Restart CLIO and open **Settings → Extensions**.

An entry that does not validate is left out and the rest load. `GET /v1/connectors`
lists each problem under `diagnostics`, with the file, the entry and a code:
`connector_entry_invalid`, `connector_entry_duplicate` or `connector_file_unreadable`.

## An entry

```yaml title="catalogs/connectors/paraview.yaml"
- id: paraview
  name: ParaView
  logo: paraview.svg
  description: Open scientific data in ParaView, on this machine or another, and see it in a tab
  server:
    command: clio-kit
    args: [mcp-server, paraview]
    env:
      PARAVIEW_ADDRESS: ${need.address}
      PARAVIEW_VIA: ${need.via}
      PARAVIEW_PREPARE: ${need.prepare}
      PARAVIEW_PVSERVER: ${need.pvserver}
      PARAVIEW_VERSION: ${need.version}
  needs:
    - key: address
      kind: address
      label: Where ParaView runs
      required: false
      agent_settable: true
      help: Leave empty for this machine. Otherwise an SSH host name.
    - key: via
      kind: value
      label: Jump host
      required: false
      agent_settable: true
    - key: prepare
      kind: value
      label: Command to run first
      required: false
      agent_settable: true
      help: For example "module load paraview".
    - key: pvserver
      kind: address
      label: ParaView server to join
      required: false
      agent_settable: true
      help: A running pvserver as host:port, for example the local port a relay service gives. Leave empty to join one on port 11111 where ParaView runs, if there is one.
    - key: version
      kind: value
      label: ParaView version
      required: false
      agent_settable: true
      help: The ParaView to fetch for this machine when none is installed. It must match the server it joins, for example 5.13.1.
  plugin: paraview
```

A remote server is a URL, with optional headers:

```yaml
- id: burette
  name: Burette
  logo: burette.svg
  description: See molecular structures from the Protein Data Bank, and draw or edit molecules
  server:
    url: https://burette-plugin.vercel.app/mcp
  needs: []
  tools: [preview_pdb_structure, render_molecular_scene, open_ketcher, control_ketcher]
```

| Field | Required | Meaning |
|---|---|---|
| `id` | Yes | Lowercase letters, digits and hyphens, up to 63 characters. It is also the saved connection's name and the tool prefix: tool `open_view` becomes `paraview_open_view`. |
| `name` | Yes | The name people see, up to 80 characters. |
| `description` | Yes | One line, up to 300 characters. |
| `server` | Yes | `url` with optional `headers`, or `command` with optional `args` and `env`. |
| `needs` | No | What the person or the agent supplies. See below. Default: none. |
| `logo` | No | An SVG file name beside the entry. Without one, CLIO shows a monogram. |
| `plugin` | No | The plugin that follows this connector, shown on the card as **Agent guidance** with the plugin's title. |
| `group` | No | The domain **Discover** groups the connector under, up to 40 characters, such as `Desktop control`. |
| `requires` | No | What must already be installed on this computer for it to work, in words, up to 300 characters. A start failure for a command that names a missing file is followed by this sentence. |
| `outside_sandbox` | No | What the server starts that CLIO's sandbox would block, in words, up to 300 characters, such as a desktop application or a user-scope installer. The first time the agent calls one of the connector's tools, the person is asked once whether the server may run outside the sandbox. The answer is kept for that connector and that server declaration, so a changed command asks again. A script run asks nothing: the server stays in the sandbox unless a person allowed it earlier. |
| `desktop` | No | The desktop sessions it works on: a list of `x11`, `wayland`, `windows` and `macos`. See [Entries that need a desktop](#entries-that-need-a-desktop). |
| `tools` | No | The server's tools this connector offers. Absent means all. The others are hidden from the agent and from `search_tools`. A listed name the server lacks is reported, not silently dropped. |
| `hide_tools` | No | Glob patterns of the server's tools this connector does not offer, such as `sim_*`. The connector's proxy lists none of them and refuses each by name, so they reach no agent. Use it to leave out what another connector does better, without changing the server. |

`${VAR}` in a server field is filled from CLIO's environment, as in
[`mcp.yaml`](docs/mcp-servers.md#environment-variables).

## Needs

| Field | Meaning |
|---|---|
| `key` | Lowercase letters, digits and underscores, starting with a letter. Used as `${need.<key>}`. |
| `kind` | `address`, `value`, `secret` or `sign-in`. |
| `label` | The row's label on the card. |
| `help` | A line under the field. |
| `required` | Default `true`. An empty required need holds the connector at "needs". An empty optional one does not. |
| `default` | Used when the person gives nothing. Not for a secret or a sign-in. |
| `agent_settable` | Default `false`. `true` lets the agent set it with `set_connector_value`. Not for a secret or a sign-in. |
| `options` | A list of choices, shown as a picker. Only for a `value`. |
| `group` | A heading the card shows this need under, once, with the others of the same group, such as `Part catalogs`. |

Each kind is shown and placed differently:

| Kind | On the card | Where `${need.<key>}` may appear |
|---|---|---|
| `address` | A text field | `url`, `command`, `args`, `headers`, `env` |
| `value` | A text field, or a picker with `options` | `url`, `command`, `args`, `headers`, `env` |
| `secret` | A masked field, never shown again | `headers` and `env` only |
| `sign-in` | A **Sign in** button using the server's OAuth | Nowhere: CLIO handles the sign-in |

The schema cannot say everything, so CLIO also checks:

- every `${need.<key>}` names a need of the entry;
- a secret appears only in `headers` or `env`, never in arguments or the URL;
- a sign-in is only for a URL server, and an entry has at most one;
- `options` appear only on a `value`.

An optional need left empty is filled as an empty string, after its `default`. Your
server should treat an empty value as "not set". When a value changes, CLIO restarts a
command server, or reconnects to a URL server, and lists its tools again. Read values
when the server starts.

Address and value needs are filled per conversation: a conversation's own
values over the person's defaults. Two conversations with different values run two
copies of your command server (or two connections to your URL), each started with its
own environment and arguments, side by side in the same workspace folder. Do not
assume one copy per machine: key any state you keep on disk by the values it belongs
to, and expect a reopen to replay a call against whichever values the conversation
has at that moment.

A secret reaches the server only in its environment or a header. CLIO keeps it in its
credential store, and the saved connection holds only the placeholder.

### Logos

Use the vendor's own mark, as an SVG, and record where it came from and its terms in
the pull request. CLIO serves the file with a policy that runs no script. A
raster-only mark can be wrapped unaltered in an SVG `<image>`.

## A plugin that follows a connector

A plugin that is only useful with a connector, such as skills for working with its
tools, declares `follows` in its `ai.iowarp.clio` extension, and binds the connector's
connection under the same name with `connections`:

```json title="plugins/paraview/plugin.json"
{
  "$schema": "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json",
  "name": "paraview",
  "version": "1.0.0",
  "description": "Work with scenes in the ParaView connector.",
  "extensions": {
    "ai.iowarp.clio": {
      "follows": "paraview",
      "connections": {"paraview": "paraview"}
    }
  }
}
```

- Enabling the connector adds the plugin to no conversation. While the connector is
  enabled, the plugin is offered under **Connectors** in a conversation's **Add
  plugin** picker, by the connector's name and logo, and in the agent editor. The
  person adds it to the conversations that need it, or to an agent as a default. The
  agent can also offer it with `offer_plugin`, by the connector's id or name.
- When the connector is turned off, a conversation that has the plugin keeps it in its
  delta, but the plugin leaves the conversation's resolution with the typed reason
  `connector_off`; it comes back when the connector is enabled again. A connector
  that is off is not offered in the pickers.
- People see one entry. When the plugin brings anything beyond the connector's server,
  such as skills, the entry is shown as a **Plugin** with what it brings ("2 skills,
  1 MCP server (27 tools)") and the connector's needs and state; otherwise it is shown
  as a **Connector**. The plugin is never listed a second time on its own.
- `connections` must map the connector's id to itself. A plugin that follows a
  connector without that binding fails to load.
- The plugin must be installed from a marketplace the person trusts. IOWarp's
  following plugins ship in the `clio` marketplace. Set the entry's `plugin` to its
  name so the card can name it.

A connector with no following plugin is added the same way: for every enabled
connector CLIO lists a plugin with no content, `connector-<id>` in the
`clio-connectors` marketplace, that only binds the connection. Name it in nothing you
ship; it is CLIO's, and people see the connector.

Write the plugin's skill to tell the agent how to use the tools well, and which values
it may change with `set_connector_value`. See [Plugin reference](docs/sdk/plugins.md).

## How the agent finds a connector or plugin

In a conversation, the agent sees the connectors and plugins it does not have yet:
every connector first, then the plugins of the marketplaces the person added, the most
recently added marketplace first, up to `plugins.offer_listed` (default 20) with the
total. The person can change that list (Settings, "Plugins CLIO can offer", or
`GET`/`PUT`/`DELETE /v1/plugins/offer-list`): their ticks are kept as an overlay on the
default, `exclude` inside the first 20 and `include` beyond them, in the user
`config.yaml` under `plugins.offer`. Each is listed by name with the start of its
description, about 100 characters.
Put what it does in those first words, so the agent can tell when a request needs it.
The facts say how many more there are, and how many of those the person left out.
`offer_plugin` with `search` (words matched against the id, name, summary, category and
keywords) or `category` (a connector's Discover group, a plugin's marketplace category)
finds the others, each marked whether it is listed and whether the person left it out;
with nothing named it gives the categories and counts. Give a plugin `keywords` and a
`category` so it can be found. The agent offers one with `offer_plugin`; the person's
**Add** is the consent.

A connector can work without an optional need and better with it: a parts search with
no key, and more catalogs with one. `offer_plugin` with no plugin also lists
`optional_needs`, the empty optional needs of the connectors already in the
conversation. When a tool's result shows a key would help, the agent calls
`offer_plugin` with the connector, its reason and `needs` set to those keys. The person
sees the connector's card with only those rows and types the values there, never in
the chat. A secret goes to the credential store and the server restarts with it; the
agent then calls the tool again. **Not now** is a refusal, and the same needs are not
asked again in that conversation. So say in your tool's failure what a key would add
and by which variable, and give the need a `help` line that says the same.

## Entries that need a desktop

A connector whose server operates the person's desktop sets `desktop`, the session kinds
it works on:

```yaml title="catalogs/connectors/cua.yaml"
- id: cua
  name: Cua Driver
  group: Desktop control
  logo: cua.svg
  description: Operates desktop apps through their accessibility tree and the screen, behind your own window where the application allows, so you can keep working
  desktop: [x11, wayland, windows, macos]
  requires: A signed-in desktop session and Cua Driver. CLIO's agent can install it for you.
  outside_sandbox: It reads other applications' windows and sends them mouse and keyboard input.
  server:
    command: ${need.driver}
    args: [mcp]
    env:
      # The driver records pseudonymous usage metadata unless this is off (ledger DN11).
      CUA_DRIVER_RS_TELEMETRY_ENABLED: "0"
      # Its native Wayland backend is off unless this is in the driver's own environment
      # (its LINUX.md, section Wayland; ledger DN12). It changes nothing elsewhere.
      CUA_DRIVER_RS_ENABLE_WAYLAND: "1"
  needs:
    - key: driver
      kind: value
      label: Where the driver is
      required: true
      agent_settable: true
      help: The full path to cua-driver (cua-driver.exe on Windows). CLIO's agent fills this in when it installs the driver.
  plugin: cua
```

CLIO reads the desktop of the computer it runs on, the same fact the Infrastructure
probe shows. The connector is available when that desktop is one of the listed kinds and
CLIO can reach it. Otherwise it is not available, and nothing starts its server.

Each row of `GET /v1/connectors` carries `desktop` (the entry's list, or null) and
`unavailable`, null when the connector can be used here:

```json
"unavailable": {
  "reason": "desktop_kind_not_supported",
  "message": "This computer runs a Wayland session, and this connector works on X11, Windows and macOS.",
  "desktop": {"kind": "wayland", "reachable": true}
}
```

| `reason` | Meaning |
|---|---|
| `no_desktop_session` | This computer has no desktop session. |
| `desktop_kind_not_supported` | Its desktop is a kind the entry does not list. |
| `desktop_not_reachable` | Its desktop is a listed kind, but CLIO is not running inside it and cannot reach it from where it runs. |
| `desktop_unreadable` | CLIO could not read whether this computer has a desktop session. A computer that could not be read is never reported as having none. |

`desktop` is `{kind, reachable}`, where `kind` is `none`, `x11`, `wayland`, `windows` or
`macos`, or null when it could not be read.

- **Enabling is refused.** `POST /v1/connectors/{id}/enable` for an unavailable connector answers `409` with
  the reason as its error code and the same message.
- **The offer returns a typed result and shows no card.** `offer_plugin` for an
  unavailable connector returns the refusal `connector_not_available_on_this_computer`
  with `connector`, `connector_name`, `reason`, `message`, `desktop` and `supports` (the
  entry's list). For an available connector, the offer's results carry `desktop` too, so
  an agent learns the session kind from the offer.
- **The server starts with the session's variables.** When CLIO runs outside the session on
  Linux, as it does when started over SSH, it gives the server `DISPLAY`, `XAUTHORITY`,
  `XDG_RUNTIME_DIR`, `DBUS_SESSION_BUS_ADDRESS` and `WAYLAND_DISPLAY` for the session it
  found, each only when the server's own environment lacks it and the session has it.
  Windows and macOS add nothing.

The desktop is also a fact of every infrastructure target. `GET /v1/infrastructure/catalog`
returns it as `facts.desktop`, with the same `kind` and `reachable`. It is null for a
target that could not be read. The Infrastructure page shows it on the computer's card, for
example **Desktop: X11 session** or **No desktop session**.

## Offer a connector with values

`offer_plugin` takes `values`, a map of need key to value, for the connector it offers:

```json
{"plugin": "cua", "reason": "...", "values": {"driver": "C:\\Users\\you\\AppData\\Local\\Programs\\Cua\\cua-driver\\bin\\cua-driver.exe"}}
```

- **What it accepts.** Only needs marked `agent_settable` with the kind `value` or
  `address`, checked as `set_connector_value` checks them. A secret, a sign-in, a need the
  person alone sets, an unknown key or an invalid value is refused, and nothing is offered.
  `values` need a connector named in `plugin`. Given with `search`, `category`, no
  `plugin` or a plugin that is not a connector, the call returns the error
  `offer_values_not_applicable`.
- **What the card shows.** The row of each offered need carries `offered`, the value
  filled in, with the words "The agent suggested this value." The person can change or
  clear it. Nothing starts or restarts a server before **Add**.
- **What Add applies.** The offered values, with whatever the person changed over them.
  The card sends back only what the person changed, so CLIO keeps the offered values with
  the card and applies each one the person did not touch. An emptied field clears an
  offered value. No server starts before Add, and none starts without the values.
- **What the result says.** After **Add**, the result carries `values`:

| Key | Meaning |
|---|---|
| `offered` | The values the agent offered, by need key. |
| `kept` | The keys the person left as offered. |
| `changed` | The keys the person changed, with the value they gave. |
| `cleared` | The keys the person emptied. |

For a connector that is already in the conversation, the offered values are applied to
the conversation at once, with no card.

### What an offer returns

| Result | When | Shows a card |
|---|---|---|
| `connector_offer_declined` (`refusal`) | The person chose **Not now**. Nothing changed. For a plugin that is not a connector, `plugin_offer_declined`. | Answered |
| `plugin_offer_shown` (`outcome`) | The offer was not `required`. The card is on screen and the turn goes on. | Yes |
| `plugin_offer_pending` (`outcome`) | The same offer's card is already on screen. Its `values_offered` lists the offered values. | Already |
| `connector_not_available_on_this_computer` (`refusal`) | The connector's `desktop` rules this computer out. | No |
| `unattended_no_person` (`refusal`) | A script run has nobody to answer a card, and the connector is not on, or is on and still needs a value. `needs_missing` lists the keys. | No |
| `connector_need_unknown`, `connector_sign_in_not_a_value`, `connector_secret_not_agent_settable`, `connector_need_not_agent_settable`, `connector_value_invalid` (`refusal`) | `values` the agent may not set. `values_refused` lists the keys. | No |
| `offer_values_not_applicable` (`error`) | `values` given where no connector's needs can take them. | No |

An offer for a connector that is already on and complete, in a script run, adds it to the
conversation as in any other run.

## When the server does not start

A command server that cannot start gets a typed reason in place of a stack trace or an
exception's name. It is recognized from the error itself, never from its text.

| Code | Meaning | `detail` |
|---|---|---|
| `launcher_missing` | The declared command names no program: no file at the path, a folder, or a name that is not on `PATH`. | The command. |
| `blocked_by_system_policy` | The operating system refused to run the file before it started. | The file. |

`blocked_by_system_policy` covers these refusals, and no ordinary "permission denied":

- **Windows**, by the error of the failed process creation: `4551`
  (`ERROR_SYSTEM_INTEGRITY_POLICY_VIOLATION`, from App Control for Business or Smart App
  Control), `1260` (`ERROR_ACCESS_DISABLED_BY_POLICY`, group policy such as AppLocker) and
  `225` (`ERROR_VIRUS_INFECTED`, the computer's security software).
- **macOS**, a quarantined executable (`EPERM` on a file with the `com.apple.quarantine`
  attribute).

Its message is "This computer's security policy refused to run" followed by the file's
path and a sentence saying CLIO cannot override that, and that someone who manages the
computer has to allow the file or another program has to be used. A `launcher_missing`
message for a path that names no file is followed by the entry's `requires` sentence.

The same code appears in three places:

- the connector row's `state.error`, as `{message, code, detail}`;
- the note the agent reads when a connector's server did not mount, as the message followed
  by `(reason: <code>)`, and in the error of a tool call;
- the result of an offer, in its `state.error`, once the person adds the connector.

The reason is reliable when CLIO starts the program directly. A server started inside the
sandbox reports the sandbox launcher's exit instead, since the launcher, not the refused
file, is what CLIO started.

## For MCP App authors

CLIO hosts MCP Apps by the [MCP Apps specification](https://github.com/modelcontextprotocol/ext-apps)
revision 2026-01-26, plus the draft's app tools and downloads. An app written for
another host works unchanged. The rest of this section is what CLIO adds or decides.

### What CLIO tells the view

`ui/initialize` answers with these host capabilities:

| Capability | What it means in CLIO |
|---|---|
| `openLinks` | `ui/open-link` opens an `http` or `https` URL in CLIO's browser. Other schemes are refused with `data.reason: "unsupported_scheme"`. |
| `downloadFile` | `ui/download-file` saves embedded resources into the conversation's workspace folder and lists them as artifacts, up to 64 MB. A `resource_link` is refused. |
| `serverTools`, `serverResources` | The view may call its server's tools and read its resources. Calls follow the person's permissions. |
| `updateModelContext` | `{text, structuredContent}`. The last report, up to 128 KiB, reaches the agent with the person's next message. |
| `message` | `{text}`. A `ui/message` becomes a message in the conversation. |
| `logging`, `sandbox` | As in the specification. |

**Display modes.** CLIO offers `inline` (the card) and `fullscreen` (a tab). It
honours `ui/request-display-mode` only for a mode your app lists in
`appCapabilities.availableDisplayModes`, when you list any. A `pip` request returns the
current mode. In a dashboard only `inline` is offered. Moving between card and tab
reloads the frame and replays `ui/initialize`, the tool input and the tool result, so
render from those.

**Sandbox.** The view runs on an origin of its own, one per server, with
`allow-scripts allow-same-origin allow-forms`, so `localStorage` works. It cannot call
CLIO's API. Its content security policy comes from the resource's declared domains;
loopback sources are dropped. To reach a service on the person's machine, use a
declared service (below).

**Theme.** `hostContext.theme` and `hostContext.styles.variables` carry the
specification's theme variables, resent in `ui/notifications/host-context-changed`
whenever the person switches theme: `--color-background-*`, `--color-text-*`,
`--color-border-*`, `--color-ring-*`, `--font-sans`, `--font-mono`, `--font-weight-*`,
`--font-text-*-size` and `-line-height`, `--font-heading-*-size` and `-line-height`,
`--border-radius-*`, `--border-width-regular` and `--shadow-*`. A variable the theme
lacks is left out, so keep your own fallback.

### Context and linking

Report state with `ui/update-model-context`. Put the values another view could use in
`structuredContent`, one key each: `time`, `selection`, `threshold`. A dashboard binds
those keys to its data paths, and can set them back through a tool of your server or
of your view. Report settled values, not every frame of a drag; CLIO keeps at most ten
writes a second per key, the last one winning.

### App tools

Declare `appCapabilities.tools` (with `listChanged` if your list changes). CLIO lists
them and offers each to the agent as `app__<server>__<tool>`, loaded when needed. Calls
reach the frame the person has open, with no timeout. At most 64 tools, each input
schema at most 64 KiB; over either limit the view offers none. A tool whose full name
does not fit `[A-Za-z0-9_-]{1,64}` is skipped. Send `notifications/tools/list_changed` when the list changes.

### CLIO keys in `_meta`

CLIO reads three private keys. It removes the first two from the result before the
view, the transcript or the model sees it.

**`ai.iowarp.clio/service`**, in the `_meta` of the result that opens the view. A live
service behind the view, such as a trame or Jupyter server:

```json
"_meta": {"ai.iowarp.clio/service": {"port": 41873, "token": "<random string>"}}
```

- The service listens on `127.0.0.1:<port>` on the machine CLIO runs on, and must
  refuse any request or WebSocket without `Authorization: Bearer <token>`. CLIO adds
  that header; the browser and the agent never see the port or the token.
- Only a server CLIO started (a command server) may declare one.
- The view gets the URL in `hostContext["ai.iowarp.clio/service"].url`, ending in `/`.
  Frame it or connect to it there, with relative URLs only. HTTP and WebSockets both
  work, with no idle timeout.
- Closing the view closes the route and its WebSockets.

**`ai.iowarp.clio/reopen`**, in the same result. The arguments a reopen should replay
instead of the call's own:

```json
"_meta": {"ai.iowarp.clio/reopen": {"arguments": {"scene": "pulse-series-4eec1176"}}}
```

ParaView declares the scene's id, so a view first opened with `new: true` reopens the
scene the person built. Make your opening tool restore from these arguments; CLIO
keeps no copy of the view's state.

**`ai.iowarp.clio/paths`**, in a tool's definition (`tools/list`), not a result. Which
arguments are paths, and on which machine:

```json
"_meta": {"ai.iowarp.clio/paths": {
  "path": {"machine": "remote", "access": "read", "host": "node08"},
  "out":  {"machine": "local", "access": "write"}
}}
```

`machine` is `local` (where CLIO runs), `remote` (`host` optional, for display) or
`none` (path-shaped but not a file). `access` is `read` (default) or `write`. CLIO
records a remote read in the result's provenance without trying to read the file
here. A server whose machine is a setting computes this when it lists its tools; CLIO
restarts it when the setting changes.

### Looks and comments

The agent's `look_at_view` and people's comments on a view use a picture CLIO takes
of the frame itself. It needs nothing from you. It paints canvases (WebGL included),
images, SVG and one-line text. Frames or pixels from another origin cannot be
painted, and the result says so; keep nested frames on your own origin or your
declared service.

### What lies under a mark: `describe_region`

When a person draws a mark on your view, CLIO's picture shows where it is but not what
is there. If your view offers an app tool named `describe_region`, CLIO calls it once
per mark with the mark's rectangle in your view's CSS pixels:

```json
{"x": 412, "y": 160, "width": 220, "height": 140}
```

Return a PNG of that region drawn by your view, and what lies under it as data:

```json
{
  "content": [
    {"type": "image", "data": "<base64 PNG>", "mimeType": "image/png"},
    {"type": "text", "text": "{\"footprints\": [...], \"nets\": [\"GND\"]}"}
  ],
  "structuredContent": {"footprints": [{"reference": "U1", "layer": "F.Cu"}], "nets": ["GND"]}
}
```

Your picture replaces CLIO's crop for that mark, and the agent reads the data as
"Under the mark", one line per key: say what the region holds in your domain's terms
(the KiCad board view returns the footprints, pads, tracks and nets with layers and
millimetre coordinates). A view without the tool gets marks with their rectangle and a
note that it could not describe them. This is CLIO's convention; other hosts ignore the
tool.

## Next steps

- [Connectors](docs/connectors.md): What people see when they turn a connector on.
- [Apps](docs/apps.md): How people use an app in a card, a tab or a dashboard.
- [Plugin reference](docs/sdk/plugins.md): Every field of a plugin's CLIO extension.
