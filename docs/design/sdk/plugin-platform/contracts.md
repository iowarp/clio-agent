# Contracts

The types the packages of the plugin platform share. Each package appends its own section.

## The plugin: declaration, findings, manifest and card

| Module (`src/clio_agent/plugins/`) | Holds |
| --- | --- |
| `declaration.py` | `PluginDeclaration` and its parts |
| `findings.py` | `Finding`, `FindingCode`, `ManifestError` |
| `manifest_parts.py` | `ManifestParts`, called through `manifest.py` |
| `card.py` | `card`, `difference`, `Card`, `CardDifference`, the lines |

All are frozen Pydantic models with tuples. `model_dump(mode="json")` and `model_validate`
give the same object back; an unknown field is refused. The JSON names are the field names.

### PluginDeclaration

What the files of a plugin state, read without running them. The class reader makes it; the
packager, the card, the trust question and the worker use it.

| Field | Holds |
| --- | --- |
| `id`, `version`, `kind` | Identity. `version` may be empty; `kind` is `plugin` or `pack`. |
| `title`, `description`, `author`, `license`, `homepage`, `keywords`, `category`, `platforms` | Facts, in the author's words |
| `requires`, `members` | Plugin references (`pdf@^1`), normalised |
| `model`, `prefers` | As `clio.model` writes them |
| `instructions`, `catalogs` | The prompt text, and A2UI catalogs |
| `parts` | Every part, in the author's order |
| `network` | Host names its code and pages may reach; empty is none |
| `capabilities`, `runtimes`, `requirements` | `Capability`, `RuntimeId`, PEP 508 text |
| `findings` | What the read found wrong |

- `declaration.of(ToolPart)`: the parts of one kind.
- `declaration.secrets`: the names its servers and peers use. Never a value.
- `declaration.in_server`: flows, peers with a launcher and kernel bindings with a host file.
  They are never confined, so every code change of such a plugin asks.

Every part has `kind`, `name`, `title`, `description`, `powers`, `file`, `line` and `attr`.
`name` is what CLIO knows it by (the id of a tab, a tool's name). `file` is relative to the
plugin's folder. `line` 0 means the whole file. `attr` is the name to look up in `file`
after the import. Only hooks have `powers`.

| Part | Beside that |
| --- | --- |
| `ToolPart` | `native`, `read_only`, `permission`, `callers`, `defer`, `timeout_s`, `replaces` |
| `HookPart` | `point`, `declares_powers`, `tools` (names), `tool_pattern` (a regular expression), `purposes`, `shows`, `fail_closed`, `timeout_s`, `before`, `after`, `command` (of `hooks.json`) |
| `CommandPart` | `aliases`. With `attr` it runs a function. |
| `SkillPart` | `path`, or `text` from `Skill.text` |
| `ReminderPart` | `event`, `text` |
| `RolePart` | `role` (`text` or `classifier`), `prefers` |
| `SettingPart` | `default`: text, a number, true or false |
| `SubagentPart` | The fields of `clio.subagent.Subagent`; `prompt` or `prompt_file` |
| `FlowPart` | `shape` |
| `PeerPart` | `protocol`, `address`, `command`, `launcher`, `secrets` |
| `McpServerPart` | `entry` (as in `mcp.json`, secrets as `${NAME}`), `settings`, `secrets` |
| `TabPart` | `navigation`, `titles`, `icon`, and `page` or `resource` with `server` |
| `ViewerPart` | `titles`, `icon`, `files`, `companions`, `page`, `edits`, `default` |
| `DataPart` | Nothing |
| `KernelBindingPart` | `requires`, `host` |

A reader fills `powers` of a hook written before `may=` with the powers released hooks have,
and sets `declares_powers` to false. A reference, requirement or address that cannot be read
raises `ValueError` when the declaration is made: leave it out and add a finding.

`Point`, `Power`, `Shows`, `Capability`, `RuntimeId`, `RoleKind` and `PeerProtocol` repeat
the names of `clio` with the same values. Whoever adds a value there adds it here.

```python
ToolPart(name="list_runs", read_only=True, file="lab_safety.py", line=11, attr="list_runs")
HookPart(name="confirm_delete", title="Ask before deleting files", point=Point.tool_call,
         powers=(Power.ask,), tools=("shell_bash",), file="lab_safety.py", line=21,
         attr="confirm_delete")
```

Whole examples are in `tests/fixtures/plugin_declaration/`.

Not in a declaration: workflows and prompt fragments (text, covered by the text digest), and
`accounts`, `elicitation`, `setup` and `workflow_state`, which stay manifest keys. The person
grants an account in its own question.

### Finding

`code` (a `FindingCode`), `message`, `file`, `line`, `fix`. The codes are those of "Errors" in
`files-plan.md`, plus `manifest_key_unknown` and `manifest_invalid`.
`finding.diagnostic(plugin, severity)` gives the `Diagnostic` a stored record holds, which now
has `file`, `line` and `fix` too. Rows stored without them still load.

```json
{"code": "plugin_attribute_unknown", "message": "`tolls` is not something a plugin can have.",
 "file": "lab_safety.py", "line": 24, "fix": "Did you mean `tools`?"}
```

### Manifest keys

Under `extensions."ai.iowarp.clio"` of `plugin.json`:

```json
{
  "tabs": [{"id": "structures", "title": "Structures", "icon": "gem", "page": "views/structures.html"}],
  "navigation": {"title": "Library", "page": "views/library.html"},
  "viewers": [{"id": "crystal", "title": "Crystal", "titles": {"es": "Cristal"}, "icon": "gem",
               "files": ["*.cif"], "companions": ["*.cube"], "page": "views/crystal.html", "edits": true, "default": false}],
  "data": ["structures"],
  "network": ["api.materialsproject.org"],
  "capabilities": ["records"],
  "requirements": ["pymatgen>=2026.1"],
  "runtimes": ["tectonic"],
  "roles": {"summary": {"title": "Summary", "description": "Writes the summary", "kind": "text",
                        "prefers": {"role": "small"}}},
  "settings": [{"name": "limit", "title": "Most rows", "description": "", "default": 20}]
}
```

- A tab or the navigation page has a `page`, or a `resource` with an optional `server`; not
  both. Ids are unique across tabs, the page (`page` when it states none) and viewers.
- `page` is an HTML file, relative to the plugin's folder: `ai.iowarp.clio/source/` in an
  exported package, the package's root in one with no `source/`. Only its shape is checked
  here; whether it exists is for the reader of the files.
- `files` and `companions` are patterns over a file's name, ignoring case, with no folder and
  at most 100 characters.
- `default` asks that the viewer opens its files before the person picks one. Any plugin may
  state it; the selection rule under "Views" heeds it only from CLIO's own.
- `network` holds exact host names, with no scheme, port, path or `*`. This computer is
  refused. A page and the plugin's worker share the one list.
- `requirements` refuses a URL or a path.
- `roles` needs `description`. `kind` is `text` when it is left out.

`clio_extension(manifest, plugin)` checks them all. `manifest_parts(ext, plugin)` then gives
a `ManifestParts` with `tabs`, `viewers`, `data`, `roles` and `settings` as the parts above,
and `network`, `capabilities`, `requirements` and `runtimes` as the declaration has them.
`host_semantics` leaves page tabs out of `PluginRecord.host`, because no MCP server mounts
them.

**A key, or a word of a fixed set, that this CLIO does not know is fatal.** What CLIO does
not know it cannot show or enforce. The error is a `ManifestError`; its `finding` says to
update CLIO, and that the author states the first CLIO that knows it as `min_clio_version` in
the marketplace. The loader wraps it in `PluginLoadError`: the finding is on `__cause__`.

### Card

```python
card(declaration, CardSetting(pinned=False, can_confine=True, project=False,
                              download_bytes={RuntimeId.tectonic: 40_000_000}))
difference(old, new, setting)
```

Both are pure. A `Card` has `id`, `version`, `kind`, the author's `title`, `author` and
`description`, `confined`, `lines` and `findings`. The app may say what the plugin can *not*
do ("Goes online nowhere") only when `confined` is true.

A line has a `kind` and values, never a sentence. They come in this order:

| `kind` | Says | Values |
| --- | --- | --- |
| `sees` | Can see | `subject`, `tools`, `tool_patterns` |
| `changes` | Can change, add, answer for or start | `subject`, `power`, `shows`, `tools`, `tool_patterns` |
| `stops` | Can stop (`deny`) or question (`ask`) | `subject`, `power`, `tools`, `tool_patterns` |
| `online` | Goes online | `host`, `server` (its MCP server; empty for its own code) |
| `runs` | Runs without asking | `part`, `name`, `title`, `server`, `can_change` |
| `replaces` | Runs in place of another tool | `tool`, `replaced` |
| `starts` | Starts a program | `part`, `name`, `command` |
| `hands_work` | Hands work to | `name`, `title`, `protocol`, `address`, `host`, `command`, `launcher` |
| `secret` | Uses your secret | `name`, `part`, `holder`, `host` |
| `connection` | Uses your saved connection | `name`, `connection` |
| `installs` | Installs | `package`, `requirement` |
| `downloads` | Downloads | `runtime`, `size_bytes` (null when not known) |
| `requires` | Brings another plugin | `plugin`, `range`, `marketplace`, `member` |
| `uses` | Uses a part of CLIO | `capability` |
| `behavior` | What the author says, and every fact of one hook | `name`, `title`, `description`, `point`, `powers`, ... |
| `view` | Adds a tab, page or viewer | `view`, `name`, `title`, `titles`, `files`, `companions` |
| `adds` | Adds any other part | `part`, `name`, `title` |
| `own_access` | Runs with your own access | `part`, `name`; null and empty for the whole plugin |
| `project` | In this project, from its files | Nothing |

- No `tools` and no `tool_patterns` means every tool.
- `changes` with `power: answer` stands in for what gives the subject: the tool for
  `tool_result`, the model for `reply`, the agent for `turn`. `follow_up` on `turn` starts
  turns, `finish` ends one.
- A hook on `before_model` sees the whole conversation, tool calls and results included.

`CardDifference` has `added`, `removed` and `changed` (`before`, `after`), all of the same
lines. `difference(...).empty` says that nothing the card shows has changed. A moved line of
code is no difference, and neither is the plugin's own title, author, description or version.

`tests/fixtures/plugin_card/` holds three cards and one `CardDifference`
(`changing_hook_difference.json`). The app decodes the same files.
