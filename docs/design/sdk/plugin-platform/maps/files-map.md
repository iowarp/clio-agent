Checked at clio-agent `sdk-work` 0a28603f2, gact-tui 122003bc5, marketplace 61d88f5 (same as the submodule). Paths are relative to `/home/user/clio-agent` unless a repo is named; `P/` = `src/clio_agent/plugins/`, `G/` = `src/clio_agent/gact/`. Reading only, plus `python -c "import ..."` probes with bytecode off. No tests or server run.

**Decide first**
- (a) First-party plugins must move to the *package* form, not a top-level `plugin.py` (section 4).
- (b) `import clio` in a worker needs a dedicated importer, because `clio`, `clio_agent` and all dependencies share one site-packages (section 2).
- (c) The branch `sdk-prepare3` (2 commits ahead of `sdk-work`, worktree `/tmp/claude-0/s/916673350983/scratchpad/wt/prepare3`, active while I read) rewrites the runtimes code. Land it before the Runtimes package starts.
- (d) `plans/rework/` is in no branch or history here. Section 6 lists where the plan leans on it.

## 1. Section by section

- **What a class can list.** `src/clio/plugin.py` (104 lines) takes only id/version/requires/model/prefers/kind, with no `__init_subclass__`.
  - `src/clio/definition/` has 6 modules (hooks 95, instructions 47, mcp 75, peers 148, skills 72, subagents 80, tools 91). Their contract is `check/content/record/describe` (`definition/__init__.py:44`), found by `clio/_discovery.py`.
  - They are Agent-shaped: errors are `AgentDefinitionError`, and `check(peers)` writes `agent.plugins`. They need an owner-neutral error and an "applies to Agent/Plugin" marker, or Agent gains every new attribute. `PLANNED` (:55) becomes dead.
  - Missing: `Skill.text`, `Reminder`, `Role`, `Setting`, `Tab`, `Viewer`, `Runtime`, `@command`, `@view_data`, `PluginHost`, `clio.testing`. `@hook` has no `title/may/purposes/timeout/shows`; `@tool` has no `replaces`.
  - `Skill.dir` checks at once and resolves beside the caller (`clio/skill.py:35-50`), as the plan says.
- **One file or folder.** No support. The loader needs `plugin.json` (`P/manifest.py:102`). Plugin Python is imported as a private package rooted at `ai.iowarp.clio/` (`P/loader.py:282`). `PromptFile` is relative to that folder today (`clio/subagent.py:37`), so its meaning changes.
- **Reading with `ast`.** Three partial readers exist: `_static_flows` (`P/loader.py:655`, helpers :511-834), `_parts`/`_decorator` (`P/authored.py:303,312`), and `_calls/_declared_tools/_subagents/_peer` in `scripts/generate_marketplace_module.py:83-222`. The plan names the first two for deletion and only says the third "reads the same way". Fold all three into `PluginClassReader`.
- **Where files go.** The store has one folder, `<store>/local/private-local` (`P/authored.py:72`, `P/local.py:112`). No project scope and no file watcher exist (no `watchfiles`/`awatch`). `source_stamp` (`P/package_files.py:85`) gives cheap change detection. Nothing makes a plugin apply to "all conversations, any agent"; that is a new layer in `P/service.py:545,613`.
- **Accepting.** Trust is per executable digest (`P/store.py:233,814`), with a separate text digest, so ".md applies without asking" already holds. The ask is `G/authored_trust.py:74-172`; the review is `P/authored.py:400`.
  - Missing: a per-power diff, "Keep applying my changes", and accepted snapshots per version with Undo.
  - `permit_plugin` refuses any plugin Clio did not write ("only in Settings", `authored_trust.py:132`). The card in the conversation reverses that.
- **Next message.** A conversation is pinned to a resolution digest (`G/agents/resolution.py:248,347`). `installed_changed` (`G/plugin_authoring.py:97`) refreshes catalogs and publishes an event; it does not re-pin sessions. Re-pinning open conversations is new. Delivery must reuse `G/agents/prompt_basis.py` (`docs/design/sdk/plugin-change-delivery.md`).
- **Packages.** Nothing installs plugin `requirements`. Reuse patterns: `runtime/document_venv.py`, `runtime/document_wheels.py` (hash-pinned uv), `runtime/install_lock.py`.
- **Runtimes.** Exists: `runtime/managed_runtimes.py` (276; table :50-56), `G/agent_runtimes.py` (135), `wait()`. Callers: `G/turn_forward.py:248`, `G/session_warmup.py:84`, `G/server_boot.py:264,717`.
  - Missing: the attribute, the record field, the size for the card.
  - "Finishes by itself after the server stops" is **false on this checkout** (`runtime/own_downloads.py:1`, `G/app.py:599` calls `end_all`). `sdk-prepare3` adds it (`preparation_workers.py`, `prepare_worker.py`).
- **Secrets.** `Secret.env` is in `client/secret.py`. `${NAME}` is filled from `os.environ` in `tools/mcp_config.py:205-219`, and a stdio server inherits the whole server environment (`tools/mcp_environment.py:30`). Closing only the expansion leaves the second path open, and acceptance 15 would still fail. Vault models to copy: `tools/mcp_secrets.py`, `P/person_peers.py:264-295`.
- **From a script.** `clio/script_plugin.py` (260) builds one plugin per agent class. The server refuses anything but `servers` in the extension and accepts one content entry (`P/script_content.py:57-69,97`). "One entry per plugin class" changes the wire and that parser.
- **Export.** `P/local_export.py` (148) exports the whole private marketplace, not one plugin. `validate_plugin_for_marketplace` (`G/marketplace_submit.py:508-1008`) is the check to reuse.
- **Asking for one.** `make_plugin` (`G/plugin_authoring.py:290`) takes a `files` dict with `plugin.json`. `name_taken_by_person` is at `P/authored.py:230`. Builder references are in `P/builtin/builder/skills/capture/references/` (11 files).
- **Commands.** `P/cli.py` (185) has no `new` or `export`.
- **Errors.** Only `plugin_import_failed` exists (`loader.py:503`). Two existing codes overlap the new ones: `plugin_declaration_invalid` (:857) and `plugin_declaration_conflict` (:1204). `Diagnostic` (`P/records.py`) has no file, line or fix field.
- **Classes.** None of the four server modules exist; the names are free.
- **Released plugins.** The plan's list matches `_PYTHON_DIRS` (`loader.py:74`) plus text folders.
- **Deleted.** Four more callers of the import path must move or stay: `flows/runner.py:48`, `G/agents/builders.py:171`, `G/hooks/plugin_hooks.py:161`, `P/kernel_bindings.py:218`, plus `G/external_agents/acp_launch.py:165`. Flow, launcher and host_call keep `import_plugin_module`; delete only the listing use.
- **Reference corrections**
  - The table I found is `PLUGIN_RUNTIMES`, as the plan says.
  - `bring-your-own.mdx` is not at `sdk/`. `plugins-and-marketplaces.mdx` is under `site/src/content/docs/docs/python/`.
  - Submission is `G/marketplace_submit.py`; plugin files are `G/builder/plugin_files.py` (61 lines).
  - The plan's file list omits `G/routes/plugins.py` (756) and `P/marketplace.py` (393), both affected.

## 2. The SDK split

**Measured.** `import clio`, or any submodule such as `clio.versions`, loads 379 modules, 94 of them ours, plus httpx, click, rich, pygments, yaml, zstandard. `clio.flow` loads 910 (dspy). `tests/test_client/test_clio_namespace.py:65` guards only "no server or engine".

Root causes:
- `clio/__init__.py:75` does `from clio_agent.client import *`.
- Any `clio_agent.x` import runs `clio_agent/__init__.py` (overlay activation, dspy proxies).
- `clio_agent/client/__init__.py` is eager.

**Authoring layer (stdlib + pydantic)**

| Module | Cut needed |
| --- | --- |
| `versions`, `hooks`, `tool_schema`, `_paths`, `_discovery`, `url`, `subagent`, `presentation` types | none (`presentation.py:16` imports `P/modes`; keep it in run layer) |
| `model`, `plugin`, `_skill_imports` | none |
| `tools.py:37-39` | `Action`; `check_timeout` (pulls `ToolFailure`); `check_callers/check_permission` (pulls `conf`, yaml) |
| `mcp_server.py:28-29,205` | `named`, `Secret`, `validate_server` |
| `skill.py:72-76` | frontmatter (yaml), `skill_rules` (pure). Without yaml in a worker, `Skill.read` must not run there. |
| `definition/*` | `OWN_EVENTS`, `TOOL_NAME` (`script_declarations`, which itself imports `clio.external` and `conf`); `MCP_SCHEMA` |
| `agent.py`, `settings.py` | imports are clean at definition; running is lazy already. `known_settings()` stays run layer. |
| `external.py:28-29` | `ChangeKind, ServerWord, Status, named`, `Secret` |
| `marketplace/objects.py`, `default.py` | `Secret`. `marketplace/__init__.py` must load `sources` lazily. |
| `workflow.py` | none beyond `agent` |
| new: `commands`, `reminder`, `role`, `setting`, `views`, `runtime`, `host`, `events`, `actions`, `testing` | written clean; `testing` may use the dispatcher's chain only if that is clean too |

**Run layer:** `running`, `run_settings/*`, `run_inputs`, `setup_check`, `data`, `banner`, `deploy`, `workspaces`, `sandbox`, `policy`, `peer_settings`, `peer`, `script_plugin`, `script_functions`, `serve/*`, `marketplace/sources`, `flow` (engine), all of `clio_agent.client`.

**Moves (old location re-exports, so identity holds):**
- `client/names.py` (stdlib only) to `clio/names.py`.
- `Secret` to `clio/secret.py`. It needs `ClioSDKError`, whose module imports httpx (`client/errors.py:28`), so the base exceptions go to `clio/errors.py`.
- `AgentDefinitionError` and new `PluginDefinitionError` to `clio/errors.py`. This alone removes about 20 "import cycle" lazy imports.
- Pure checks (tool name, callers, permission, timeout, skill rules, `validate_server`, schema ids, `NAMESPACE`, `OWN_EVENTS`) to `clio/_rules.py`.

**`clio/__init__.py`** becomes a name-to-module table with PEP 562 `__getattr__`, plus `TYPE_CHECKING` imports for mypy and editors. `gen_sdk_reference.py`, `generate_client_providers.py` and `clio_agent/sdk` (10 files, 129 lines) must follow.

**`Flow`** needs `clio.Flow` as an engine-free base. Today `Flow(dspy.Module)` is one class, `test_flow_is_one_class_under_both_names` holds that, and the loader matches flows by it (`loader.py:511`). Suggested: an engine-free `clio.Flow` in authoring, with the runner supplying the module behaviour. Prove it on `core/flows/workflow.py` (783 lines) and `deep_research.py` (888) before anything depends on it.

**Path.** "The worker finds it on its path" cannot mean adding site-packages. `worker_main` should install a finder that serves only the `clio` package and turns a run-layer import into a typed error.

**Cycles to cut:** `definition` ↔ `script_plugin`; `definition` ↔ `agent`; `external` → `agent` → `definition.peers` → `external`; `settings` ↔ `run_settings`; `mcp_server` ↔ `agent`; `marketplace.sources` ↔ `agent`; `script_declarations` → `clio.external`.

## 3. "What is wrong today"

| Row | Verdict |
| --- | --- |
| Agent lists parts, Plugin states four things | True (`clio/plugin.py:31`). Script peers now travel too (`definition/peers.py:112`). |
| `tools=[...]` on a Plugin does nothing | True. No check; `describe()` drops it (`plugin.py:64`). |
| Tool file with a hook drops the hook | True: `folder == "tools"` / `"hooks"` branches, `loader.py:877-920`. |
| Script plugin installed has no tools, hooks, peers | True. Declarations are read only for `SCRIPT_MARKETPLACE` (`loader.py:1172`), and `peers/*.json` is only read there. |
| Listing a trusted plugin imports it | True but narrower. Import happens at install/trust/update/reread (`store.py:772`) and for built-ins; `installed_records` reads stored data (`store.py:210`). **Worse case not in the table:** `clio-agent plugin check PATH` defaults to `trusted=True` (`P/check.py:149`, called from `cli.py`), so it imports an unaccepted folder. Acceptance 5 fails there today, and CI relies on that import (`ci.yml:137`). |
| Tutorial's first plugin is a project | True (`build-a-plugin.mdx`, 359 lines). |

## 4. Work packages

S/M/L = roughly under 500, 500-1500, over 1500 changed lines.

**Wave 0, one owner, first**
- **F0 Contracts (S).** Section 5, as code with no behaviour: `P/declaration.py`, `P/findings.py`, field additions in `P/records.py`, manifest keys in `P/manifest.py`.
- **F1 SDK split (L).** Owns every existing `src/clio/*.py` plus `client/{names,secret,errors}.py`. Test: extend `test_clio_namespace.py` with a bare venv (pydantic only) importing the plan's example and a flow plugin.
- **F2 Baseline for acceptance 12 (S).** Must be recorded **before** F5 or F10. See the migration part below.

**Wave 1, parallel after F0 and F1**
- **F3 Class and attributes (M/L).** Owns `clio/plugin.py`, `clio/definition/*`, new value modules. The hooks planner owns `clio/hooks.py`, host and actions; the views planner owns `Tab`/`Viewer`; both plug in as modules. Test: contract over the public class.
- **F4 `PluginSource` + `PluginClassReader` (L).** New files, plus `scripts/generate_marketplace_module.py`. Test: a file that writes and connects on import does neither; findings carry the right line. Needs F0 only.
- **F6 Packager and standard CI (M).** `P/packager.py`; pinned schemas. Needs the F0 declaration.
- **F7 Environments (M).** `P/environments.py`. Test: real `uv` against a local wheel index, sdist and URL refused.
- **F8 Runtimes (S).** `managed_runtimes.py`, `agent_runtimes.py`, `clio/runtime.py`, `tests/test_gact/test_browser_prepare.py`, `e2e/test_plugin_downloads.py`. Start after `sdk-prepare3` lands. The table is deleted in F10.
- **F9 Secrets (M).** `P/servers.py`, `tools/mcp_config.py`, `tools/mcp_environment.py`, new `P/plugin_secrets.py`.

**Wave 2**
- **F5 Loader (L).** `P/loader.py`, `P/check.py`, `P/kernel_bindings.py`, `flows/runner.py`. Needs F4 and the hooks plan's worker for non-first-party code. Serialise with the hooks planner on `G/hooks/plugin_hooks.py` and `G/agents/builders.py`.
- **F11 Personal plugins (L).** `P/personal.py`, `P/authored.py`, `P/local.py`, `P/local_export.py`, `P/store.py`, `P/marketplace_updates.py`, `P/service.py`. Includes the `private-local` move (acceptance 13). Test: `e2e/test_store_upgrade.py` pattern with an old home.
- **F12 Next message and trust (L).** `G/authored_trust.py`, `G/plugin_authoring.py`, `G/agents/resolution.py`, `G/routes/{plugins,extensions}.py`, `G/marketplace_submit.py`. Needs F11 and the card record. Test: journey with the scripted model: save, card, accept, next message uses it, edit, Undo.
- **F13 From a script (M).** `clio/script_plugin.py`, `script_functions.py`, `P/script_{content,declarations,agents}.py`, `G/external_agents/script_peers.py`. Needs F3 and F6. Tests: existing `tests/test_client/test_script_content.py`, `e2e/test_script_own_*`.
- **F14 Fence writes (M).** `runtime/sandbox_roots.py`, `sandbox_landlock.py`, permission gate targets. Test: `e2e/test_fence.py` and the conformance sweep. Must coordinate with the hooks plan's worker profile.

**Wave 3**
- **F10 First-party migration (M).** Marketplace repo + `P/builtin/`.
- **F15 CLI, builder references, `spawn_tools.py`, `builder/plugin_files.py` (M).**
- **F16 gact-tui (L).** Section 6. Can start on fixtures after F0.
- **F17 Docs (M).** Then regenerate the guide export and `default.py`.

**Migration facts**
- Marketplace: 89 plugins, 3 packs, none with a `plugin.py`; 27 have Python parts. Files: tools 16 (71 `native_tool`, no `@tool`), hooks 1, subagents 17 in 10 plugins, flow 1, peers 2, launcher 1. 62 need no change; packs stay.
- Built-in: 7 plugins; 4 have identity-only `plugin.py`. Tools 6 files (64 `native_tool`), flows 4, subagents 4, host 1.
- 15 plugins use `connections`/`follows`, others `navigation`, `accounts`, `elicitation`, `setup`, `workflow_state`, `kernel_bindings`: these stay in a merged `plugin.json`.
- **Form.** Other hosts read this git repository directly, so `plugin.json`, `skills/` and `mcp.json` must stay at fixed paths. Use `ai.iowarp.clio/source/plugin.py` with generated files checked by `manifest_out_of_date`. Skills stay unlisted files, or every folder is stored twice. Subagent prompt files move into `source/`, since a path may not leave it; that is the main mechanical edit.
- `science-log`'s hook and `deep-research` import `clio_agent` internals. That works in-server only and should be exempted explicitly.

**Acceptance 12, mechanically.** One script loads each plugin with old and new code and dumps canonical JSON from `PluginRecord.to_dict()`, plus `resolve_agent` for each of the 12 agent files. Compare ordered tools with descriptions, schemas and settings; ordered hooks (`_order_hooks`, `P/resolve.py:359`); prompt text; subagents; flows; peers; catalogs; workflows. Drop `root`, `path`, `module`, `attr` and the executable/text digests, which must change; `resolution_digest` itself therefore cannot be used. Order matters: parts now follow file name then definition order, and a class list can reorder the tools on the wire. Run once at `b967f953e` + `4d9003f` and commit the baseline. Afterwards keep only the final snapshot as a contract test.

## 5. Interfaces to fix first

1. **`PluginDeclaration`**, `P/declaration.py`: frozen parts, each with kind, name, powers, title and file:line; plus hosts, capabilities, requirements, runtimes, secrets. Output of the reader; input of packager, card, trust diff and generator.
2. **`Finding`**: code, message, file, line, fix. Extend `Diagnostic` with defaulted fields so stored rows still load; bump `READER_VERSION` (`store.py:89`, now 3).
3. **Card record.** Hooks plan owns the shape; this plan adds lines. One JSON served at `/v1/plugins/{name}/review` and in the permission payload. TypeScript: `packages/core/src/v3/plugin-review-schemas.ts`.
4. **`definition` module contract**: `ATTRIBUTES`, `APPLIES_TO`, `check(owner, ...)`, `content(owner, sink)`, `describe`, `read(node)` for `ast`. Record it in `clio/definition/__init__.py`.
5. **Extension keys.** Unknown keys are fatal today (`manifest.py:425`), so an older CLIO refuses a new package outright. New keys: `runtimes`, `network`, `requirements`, `capabilities`, `roles`, `settings`, `viewers`. State the rule and raise `min_clio_version` (enforced at `store.py:349`).
6. **Snapshot and accepted-version layout**, and the lock's place in it.
7. **Worker call**: import and list schemas after trust (hooks plan owns the process).
8. **Runtime ids**: `clio.Runtime` enum values mapped to `managed_runtimes.RUNTIMES` keys.

**Agent Plugins standard.** Ids are pinned in `manifest.py:22-23`, but the schema *files* live only in the marketplace repo (`schemas/agent-plugins/1.0.0/*.schema.json`), validated there by `tests/static/test_static.py`. clio-agent validates with hand-written rules.
- Copy both files into clio-agent as package data, with a CI check that the copies match. `jsonschema` is already in `pyproject.toml:92`, but I did not check which dependency group it is in; export needs it at run time.
- The schema has `additionalProperties: false`. CLIO accepts a top-level `category` (`MANIFEST_FIELDS`, `manifest.py:25-37`) that the standard rejects. A generated `category` must go under `extensions.ai.iowarp.clio`. No current first-party manifest has the top-level form.
- Generation must keep `$schema`, the name pattern, `author` as an object, `keywords`, unknown extension namespaces of other hosts, and exactly `{$schema, mcpServers}` in `mcp.json`. Server names cannot contain `_`.

## 6. Risks and unknowns

**Rework dependencies.** Files plan lines 19-21 ("where built, the classes go there", `sdk.md`'s `Plugin` and `annotations`, `plugins.md`'s `ScriptPlugin` and `requirements`). Hooks plan lines 20 and 177 (module location, `native_tool` until removed). Views plan line 13 (`surfaces`). Plan against `read_only=True` and today's modules.

**Conflicts with landed code**
- `P/person_peers.py` (606 lines) generates plugin records from config under marketplace `clio-peers`. That is a second kind of "my plugin". Decide whether My plugins lists them and whether the peer card lines apply.
- `P/named_gone.py` and `P/run_holds.py` (trust held only for a run) must survive new trust records.
- `DEFAULT_MARKETPLACE_COMMIT` (`service.py:78`) is `81e4c0d0`, not the submodule's `61d88f5`; both must move together at F10.
- Reads are **already** confined for the shell profile: `read_rules.fence_read_spec` (:473) blocks CLIO's secrets by default. Landlock cannot deny reads and reports `read_rule_unenforced`. Extend this rather than build new.
- MCP servers get all of `user_config_dir` writable (`sandbox_roots.py:400`), as the plan says. The exact subfolders they need are not established.

**Left open by the plan**
- What Undo restores when the source file differs.
- Whether a project plugin's acceptance is keyed by path or content across clones and worktrees.
- Who watches for a remote agent's workspace.
- Id clash between a project plugin and a marketplace plugin (error, or stand-in as in scripts).
- Tool schemas are unknown until after trust, so the card cannot show arguments.
- Relative path after `source/` for a `PromptFile` shared by class and fragments.
- Upload limits of 128 files / 2 MiB (`P/upload_files.py`) against folders with built pages.
- "Runs without asking" depends on the read-only worker; until it exists, `read_only` must ask.

**Not verifiable on Linux alone.** Fence denial on macOS (Seatbelt/srt) and Windows; the worker's venv with wheels; long paths; watcher behaviour; locked files when a snapshot is replaced; the packaged desktop's `uv`.

**Acceptance cases.** All default to a desktop build with a real model.
- Scripted-model journeys can prove most of 1-6, 8, 13, 14, 15.
- Real model needed: 6 (last clause), 7, 11.
- Desktop build needed: UI halves of 1-4, 8, 13.
- Three systems: 9, 15. Claude Code itself: 10.
- 5, 10 (checks) and 12 are purely mechanical.

**gact-tui** (`/home/user/gact-tui/web/src`)
- Files the plan lists: `components/clio/private-local-library.tsx` (113), `extension-library.tsx` (667), `use-extension-library-actions.ts` (65), `plugin-explorer.tsx` (789), `settings-agents.tsx` (223), `lib/extension-library-entries.ts` (642; `LOCAL_MARKETPLACE` :63).
- Missing from the plan's list: `private-local-details.tsx` (178), `installed-plugin-list.tsx` (78), `plugin-review-dialog.tsx` (338) and `lib/plugin-review.ts` (100), which are today's trust card, `flow-trust-details.tsx` (82), `packages/core/src/v3/plugin-{repository,domain,review-schemas}.ts` (530/739/72), `web/e2e/real-stack.ts:165`, `settings-catalog-fixture.mjs`, and every locale's `messages.po`.
- The review dialog is shared with the hooks plan's card: give it one owner.

**Marketplace repo.** Also touches `scripts/gen_tools_manifest.py`, `tests/static/test_static.py`, `CONTRIBUTING.md`, `ARCHITECTURE.md`, `min_clio_version`, and `testing/plugins/hook-smoke`. The `wtfp` plugin comes from an outside git repository and must keep loading as a released plugin.

### Critical Files for Implementation
- /home/user/clio-agent/src/clio/__init__.py
- /home/user/clio-agent/src/clio/definition/__init__.py
- /home/user/clio-agent/src/clio_agent/plugins/loader.py
- /home/user/clio-agent/src/clio_agent/plugins/store.py
- /home/user/clio-agent/src/clio_agent/plugins/manifest.py
