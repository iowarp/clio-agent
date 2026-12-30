# Curated per-key notes + section assignment for config.defaults.yaml.
#
# Generator input for scripts/gen_env_reference.py's render_defaults_yaml.
# SECTIONS groups dotted config keys by longest-matching first-component
# prefix; KEY_NOTES carries one operator-facing sentence per key: what it
# controls, its unit, and when to change it.

SECTIONS: list[tuple[str, tuple[str, ...], str]] = [
    (
        "Runtime + paths",
        ("runtime", "paths", "sandbox", "system", "deployment"),
        "Process identity, filesystem locations and the global runtime toggles.",
    ),
    (
        "Language models + providers",
        ("lm", "lm15", "providers"),
        "LM sampling/provider selection and the per-provider transport knobs (Claude Code, Codex).",
    ),
    (
        "Limits, timeouts and retries",
        ("limits",),
        "Per-call byte/character/time bounds and bounded-retry budgets across the tool and LM "
        "paths.",
    ),
    (
        "Agents, workflows and scheduling",
        (
            "agents",
            "agent_tasks",
            "peers",
            "external_agents",
            "plugins",
            "connectors",
            "workflows",
            "goal",
            "plan",
            "delegation",
            "scheduler",
            "variants",
            "fleet",
        ),
        "Installed plugins and agents, child-agent concurrency, goal judging and the cron "
        "scheduler.",
    ),
    (
        "GACT server",
        (
            "gact",
            "a2ui",
            "autocompact",
            "compaction",
            "permissions",
            "hooks",
            "transcript",
            "sessions",
        ),
        "The GACT HTTP/SSE server: ledgers, the transcript file copy, auth, hooks, A2UI payload "
        "bounds and context auto-compaction.",
    ),
    (
        "ARC memory",
        ("arc",),
        "The ARC memory layer: clio-core CTE storage, liveness/retry policy and the in-process "
        "cache.",
    ),
    (
        "Artifacts",
        ("artifacts", "streams"),
        "Artifact minting, the content-addressed store, lineage, exports, artifact-provenance "
        "backends and streams (artifacts whose latest rows live in memory).",
    ),
    (
        "Workspace resources",
        ("resources",),
        "The immutable workspace resource service: the upload byte ceiling and the optional "
        "document-processor used to derive structured views.",
    ),
    (
        "Tools + MCP",
        ("tools", "code", "fs", "hdf5"),
        "File-policy sandboxing, the file tools' read and search bounds, shell and run_code "
        "execution bounds, HDF5 reference summaries and the MCP tool fleet's "
        "discovery/cache/timeouts.",
    ),
    (
        "Browser",
        ("browser",),
        "The in-app browser the agent drives from run_code: backend, profile, host grants, "
        "action and page limits, the sandbox and the live view's frames.",
    ),
    (
        "Comments",
        ("comments",),
        "What a comment session sends the agent: how much of the text under each mark an entry "
        "carries, picked elements' HTML excerpts, text context, and the size of its images.",
    ),
    (
        "Web search",
        ("search",),
        "Which hosted sources answer web and literature search, in which order, with which "
        "approvals, and an optional CLIO search service.",
    ),
    (
        "Provenance, trace and debug",
        ("provenance", "trace", "debug"),
        "Agentic provenance export (Flowcept/JSONL), the semantic trace backend and "
        "debug/diagnostic knobs.",
    ),
    (
        "SPOTTER surveillance",
        ("spotter",),
        "The spotter-ai standing watcher and the clearance barrier a protected session's tool "
        "calls wait on.",
    ),
]

KEY_NOTES: dict[str, str] = {
    "deployment.target": (
        "The infrastructure target this CLIO was started through; a remote deployment's "
        "launcher sets it, and the browser names it when a host does not answer."
    ),
    "browser.backend": (
        "managed (CLIO launches its own Chromium, the default) or cdp (connect to a Chrome you "
        "run with remote debugging and a separate profile, at browser.cdp_url)."
    ),
    "browser.profile": (
        "Name of the browser profile; one profile is one Chromium whose sign-ins every "
        "conversation shares and that survives restarts."
    ),
    "browser.cdp_url": (
        "DevTools endpoint of your own Chrome for the cdp backend, e.g. http://127.0.0.1:9222; "
        "chrome or msedge attaches to the one you run, after you allow remote debugging at "
        "chrome://inspect/#remote-debugging (Chrome 144 or later), with your sign-ins."
    ),
    "browser.channel": (
        "The browser the managed backend runs: chromium (CLIO's own, the default), chrome or "
        "msedge (your installed one, on a profile CLIO keeps; you sign in there once)."
    ),
    "browser.action_timeout_s": (
        "Seconds one browser action may take; time waiting for your answer to a site question "
        "is not counted."
    ),
    "comments.under_mark_chars": (
        "Characters of what lies under one mark that its entry carries; the rest is written "
        "to a session file the entry names."
    ),
    "comments.html_excerpt_chars": "Characters of a picked element's HTML kept on its comment.",
    "comments.context_chars": "Characters of text kept before and after a text selection.",
    "comments.max_image_side": (
        "Longest side, in pixels, of an overview or crop sent to the agent; larger images are "
        "scaled down."
    ),
    "browser.max_pages": "Pages open at once across the server; opening one more is refused.",
    "browser.idle_minutes": (
        "Minutes a page nobody uses or watches stays open, and a browser with no pages, "
        "before it closes."
    ),
    "browser.allow_unsandboxed": (
        "Run Chromium without its own sandbox when the sandbox cannot start (as root, or "
        "without unprivileged user namespaces); off by default, and doctor and the live view "
        "say when it is on."
    ),
    "browser.granted_hosts": (
        "Comma-separated host patterns (*.example.org works) every conversation may load "
        "without asking; a deployment pre-grant."
    ),
    "browser.person_window_s": (
        "Seconds after your input in the live view in which a navigation counts as yours "
        "(granted for the conversation) rather than the page's own."
    ),
    "browser.frame_quality": "JPEG quality, 1 to 100, of the live view's frames.",
    "browser.frame_width": (
        "Width in pixels of the live view's frames; lower it for a slow connection."
    ),
    "browser.prepare_at_start": (
        "Download CLIO's Chromium in the background as soon as an agent with the browser "
        "plugin is loaded: the default agent when CLIO starts, a conversation's agent when it "
        "is created or opened. Turn off to fetch it only at install or when a page is first "
        "opened, which then waits for it."
    ),
    "a2ui.max_message_bytes": (
        "Byte ceiling on one encoded A2UI server-to-client message; raise only for trusted "
        "producers emitting larger surface updates."
    ),
    "a2ui.max_string_chars": (
        "Character ceiling on any single string inside an A2UI payload; raise only for trusted "
        "producers with legitimately long text fields."
    ),
    "agent_tasks.max_concurrent": (
        "Reserved or in-flight child inference at one spawn depth; tools and waits release their "
        "inference permit. This does not cap active sessions or background tasks."
    ),
    "agent_tasks.max_forks_per_task": (
        "Most forks one task or conversation may start; 0 means unlimited. A fork past the "
        "limit is refused with fork_limit_reached and nothing is created."
    ),
    "agent_tasks.obligation_concurrency": (
        "Conversations resumed at once after startup to finish work left open at the last "
        "stop (pending mail, interrupted turns); raise it to drain a backlog faster."
    ),
    "agent_tasks.max_depth": (
        "Maximum nesting level for new subagents (first child is level 1); 0 means unlimited. "
        "Changes apply to new spawns; existing deeper descendants remain visible."
    ),
    "workflows.max_added_steps": (
        "Ceiling on steps a workflow's editors may add to one run; 0 means unlimited. A "
        "workflow may ask for fewer."
    ),
    "workflows.max_edit_rounds": (
        "Ceiling on editing rounds in one workflow run; 0 means unlimited. A workflow may ask "
        "for fewer."
    ),
    "gact.port": (
        "TCP port the CLIO server listens on and the launcher, Desktop and web UI attach to "
        "when none is given; one shared value, so change it here rather than per surface. "
        "Read from the user config.yaml only (a workspace file cannot move it). Precedence: "
        "--port > gact.port > CLIO_PORT > 17800."
    ),
    "gact.mcp_apps.registry_limit": (
        "How many interactive tool views shown in the conversation stay open at once; views "
        "in a tab or a dashboard are not counted."
    ),
    "gact.mcp_apps.registry_ttl_s": (
        "Seconds after which an unused interactive tool view in the conversation closes; "
        "views in a tab or a dashboard never close on a timer."
    ),
    "gact.mcp_apps.sandbox_host": (
        "Host name (or *.pattern for one host per server) that interactive tool views load "
        "from when CLIO is reached over the network; it must reach CLIO and differ from the "
        "name the web UI uses."
    ),
    "gact.mcp_apps.download_max_bytes": (
        "Byte ceiling on one file download an interactive tool view saves into the workspace."
    ),
    "gact.mailbox.max_pending_messages": (
        "Undelivered peer-message ceiling per session; 0 means unlimited. Task results and human "
        "input are exempt, and delivered history is retained."
    ),
    "gact.tasks.health_timeout_s": (
        "Timeout in seconds for task transport discovery/cancellation RPC delivery; accepted execution, result "
        "waits and physical cleanup retain their own semantics. Must be finite and positive."
    ),
    "gact.tasks.shell.url": (
        "Native Shell backend URL. memory:// loses local work on process loss; persistent "
        "backends can redeliver execution and do not promise exactly-once effects."
    ),
    "gact.tasks.storage.url": (
        "Native Download/Indexing backend URL, independent of Shell. memory:// is ephemeral; "
        "persistent backends can redeliver execution."
    ),
    "gact.tasks.shell.queue": (
        "Shell queue identity; empty selects an automatic clio-shell name, with an incarnation "
        "suffix for the memory backend. Keep it separate from storage."
    ),
    "gact.tasks.storage.queue": (
        "Storage queue identity; empty selects an automatic clio-storage name, with an "
        "incarnation suffix for the memory backend. Keep it separate from Shell."
    ),
    "gact.tasks.shell.concurrency": "Native Shell worker concurrency; positive, default 10.",
    "gact.tasks.storage.concurrency": (
        "Native Download/Indexing worker concurrency; positive, default 10, independent of Shell."
    ),
    "gact.tasks.code.url": (
        "Native backend URL for background run_code scripts, independent of Shell and storage. "
        "memory:// is ephemeral: a script does not survive a restart in any case."
    ),
    "gact.tasks.code.queue": (
        "Background run_code queue identity; empty selects an automatic clio-code name. Keep "
        "it separate from Shell and storage."
    ),
    "gact.tasks.code.concurrency": (
        "Worker slots for background run_code scripts; each running script holds one for its "
        "life. Default 10000: nothing bounds how many scripts run, the person stops them."
    ),
    "peers": (
        "External agents by peer ID, from the user's file alone. For an A2A peer a plugin "
        "declares: card, the Agent Card URL, and optional auth.bearer_env, the name of a "
        "CLIO_PEER_ variable, never the credential itself. An entry with a protocol is a peer "
        "of the person's own, which Settings writes; a token entered there is in the vault."
    ),
    "external_agents.allow_script_defined": (
        "Whether a script may define external agents of its own: a program CLIO starts, or an "
        "address it sends text to. Set false, or lock it in a managed policy, to allow only "
        "installed ones and those a person added."
    ),
    "plugins.join_set_up": (
        "Whether a plugin the person has set up (its manifest setup.files hold a value) joins "
        "new conversations by default, unless the person left it out of the plugin list in "
        "Settings or the request removes it."
    ),
    "plugins.offer_listed": (
        "How many plugins and connectors not in a conversation the session facts name, so the "
        "agent can offer one; the total is always given and offer_plugin with no plugin lists "
        "them all."
    ),
    "plugins.store_root": (
        "Folder holding installed marketplaces, plugin snapshots, user agents and pinned session "
        "resolutions; unset uses <config>/plugins. Set it for an isolated or shared store."
    ),
    "plugins.worker_idle_minutes": (
        "Minutes the process a plugin's code runs in waits for its next call before CLIO ends it; "
        "the next call starts another. Raise it for a plugin that is slow to start."
    ),
    "plugins.my_plugins": (
        "Whether the person's own plugin files (my-plugins/ in the configuration folder) are "
        "used. A managed policy can set it false."
    ),
    "plugins.project_plugins": (
        "Whether a project's plugin files (.clio-agent/shared/plugins/ in the workspace) are "
        "used, once the person accepts them. A managed policy can set it false."
    ),
    "plugins.allowed_files": (
        "The ids of the plugin files that may be used, the person's own and a project's alike; "
        "empty allows all. For a managed policy."
    ),
    "connectors.catalog_dirs": (
        "More folders of connector entries, separated like PATH, read after the shipped "
        "catalogs/connectors; a later folder cannot replace an entry. Set it for test fixtures."
    ),
    "connectors.derive_kit": (
        "Every MCP server of the clio-kit CLIO pins is a connector in Discover, derived from "
        "that clio-kit's catalogue. Set false to list only the hand-written catalog entries."
    ),
    "plugins.default_marketplace": (
        "Source of the shipped default marketplace (a folder or git URL); unset uses the bundled "
        "marketplace, else the pinned default URL. Point it at a mirror or an offline copy."
    ),
    "agents.react_extract.after_steps": (
        "Model steps a ReAct loop must exceed before DSPy's extract may fill the outputs it did "
        "not produce (a max_iters ending, or a signature's extra outputs after a direct answer)."
    ),
    "agents.react_extract.enabled": (
        "Runs DSPy's extract after a long ReAct loop to fill outputs the loop did not produce; "
        "never replaces the model's own answer. Set false for the strict one-call-per-step contract."
    ),
    "variants.max_n": (
        "Most tries one BestOfN / Refine run may draft (draft_alternatives, a spawn strategy); "
        "a larger request is capped to it. Each try is a full agent run, so it bounds the cost."
    ),
    "arc.cache_capacity": (
        "Max entries in ARC's in-process LRU cache; raise to cut store re-reads on a low-RAM host, "
        "lower to shrink resident memory."
    ),
    "arc.clio_core.daemon_recycle_enabled": (
        "Opt-in: auto-stops the shared clio-core daemon when RSS-critical with zero live clients; "
        "enable on long-lived hosts to reclaim leaked memory."
    ),
    "arc.clio_core.daemon_rss_critical_bytes": (
        "RSS bytes marking the shared clio-core daemon critical (recycle-eligible if idle); raise "
        "on a box with more RAM headroom."
    ),
    "arc.clio_core.daemon_rss_warn_bytes": (
        "RSS bytes marking the shared clio-core daemon elevated in the doctor report; tune to "
        "match normal daemon growth on this host."
    ),
    "arc.clio_core.log_flood_lines_per_s": (
        "Sustained clio-core daemon log lines/s marking a log flood (a looping error); raise "
        "only if a verbose CTP_LOG_LEVEL legitimately logs faster."
    ),
    "arc.clio_core.log_flood_restart_live": (
        "Opt-in: replace a log-flooding clio-core daemon even while clients use it; they lose "
        "the daemon until they attach again."
    ),
    "arc.clio_core.log_max_bytes": (
        "Cap on the clio-core daemon log (one rotation to .1 keeps a second capped file); "
        "raise to keep more daemon history."
    ),
    "arc.clio_core.blob_calls": (
        "async (default) or sync: sync uses iowarp-core 2.5's synchronous PutBlob/GetBlob/"
        "GetBlobSize for one-blob ops (the only calls that use a shm cache); they carry no "
        "stall bound, so a stuck daemon holds the caller. Applies on restart."
    ),
    "arc.clio_core.liveness_ttl_s": (
        "Seconds a clio-core liveness probe is trusted before re-checking the socket; raise to cut "
        "overhead, lower to catch a dead daemon faster."
    ),
    "arc.clio_core_write_retry.attempts": (
        "Max attempts (incl. the first) for a clio-core blob PutBlob before the write is recorded "
        "lost; raise if refusals under load need more headroom."
    ),
    "arc.clio_core_write_retry.backoff_factor": (
        "Multiplier applied to the write-retry delay after each failed attempt; raise to back off "
        "more aggressively, lower for tighter spacing."
    ),
    "arc.clio_core_write_retry.first_delay_s": (
        "Seconds before the first retry of a refused clio-core blob write; raise to give a "
        "transient pressure/restart condition more time to clear."
    ),
    "arc.core_port": (
        "Overrides the clio-core RPC port the liveness prober and client dial; set when clio-core "
        "is bound to a non-default port."
    ),
    "arc.cte.dir": (
        "Directory clio-core's CTE artifacts (config, file-tier data, logs) are written under; "
        "change to relocate ARC's disk storage."
    ),
    "arc.cte.shm_cache": (
        "off (default) or md_only: composes iowarp-core 2.5's shared-memory cache in "
        "metadata-only mode between the indexer and the core in CLIO's seed (puts are still "
        "acknowledged by the persistent core). Used only with arc.clio_core.blob_calls=sync; "
        "applies from the daemon's next start."
    ),
    "arc.cte.metadata_disk_reserve": (
        "Free space (for example 256MB) below which CLIO refuses clio-core writes, so the "
        "metadata log is never torn by a full disk; writing resumes once space is freed. "
        "0 turns the guard off."
    ),
    "arc.cte.disk_warn_fraction": (
        "Fraction (0-1) of the CTE file-tier capacity that triggers a disk-space warning; lower "
        "for earlier warnings before the tier fills."
    ),
    "arc.cte.auto_expand": (
        "Allow bounded live capacity additions when CLIO's generated file store is full; "
        "disable to retain a fixed capacity. An explicit file_capacity is the seed size, not a "
        "ceiling: that store grows too."
    ),
    "arc.cte.file_capacity": (
        'Capacity (e.g. "20GB") of clio-core\'s disk file tier; unset, a fresh install sizes it '
        "to 10% of the disk's free space (2-50 GB). The file grows in 1 GiB chunks up to that "
        "limit on every OS. A full tier grows unless arc.cte.auto_expand is off; a store CLIO "
        "cannot grow that is under 2 GB is warned at boot with the fix."
    ),
    "arc.cte.ram_capacity": (
        'Hard byte ceiling (e.g. "1GB") for clio-core\'s RAM working arena; raise for more '
        "headroom -- a deliberate desktop cap on DRAM growth."
    ),
    "arc.cte.home_ram_capacity": (
        'RAM arena (e.g. "128MB") of a clio-core daemon CLIO runs for one of several homes; '
        "used when arc.cte.ram_capacity is unset, sized small so several daemons fit at once."
    ),
    "arc.cte.home_segment_size": (
        'Shared-memory segment size (e.g. "64MB") of a per-home clio-core daemon\'s generated '
        "config; raise if a home's daemon runs out of segment space."
    ),
    "arc.events_chunk_segments": (
        "Semantic-event segments held per on-disk chunk of a session's event log before rolling; "
        "raise to cut chunk count, lower to bound re-encode cost."
    ),
    "arc.highway_deferred": (
        "Record highway-only events (tool calls, routing, transforms, model calls) on a writer "
        "thread in groups, before the next model request; false records each on the caller."
    ),
    "arc.liveness.backoff_initial_s": (
        "Seconds of initial backoff before the first retry of a stalled (zombie) clio-core RPC; "
        "raise to give a slow daemon more recovery time."
    ),
    "arc.liveness.backoff_max_s": (
        "Seconds cap on the growing backoff delay between stalled-RPC retries; lower to fail "
        "faster overall, raise to tolerate longer hiccups."
    ),
    "arc.liveness.retries": (
        "Retry attempts after a clio-core RPC stalls (no response) before the store is quarantined "
        "as runtime-lost; raise for a flakier daemon."
    ),
    "arc.liveness.stall_after_s": (
        "Seconds one clio-core RPC may run with no response before it's treated as a stalled "
        "zombie peer; raise for very large blob ops."
    ),
    "arc.lsm_compaction_threshold": (
        "Memtable flushes accumulated before the ARC metrics LSM tree compacts into one file; "
        "raise to compact less often, lower for eager compaction."
    ),
    "arc.lsm_memtable_size": (
        "Max entries in the ARC metrics LSM tree's in-memory memtable before it flushes to disk; "
        "raise to batch more writes, lower to bound memory."
    ),
    "arc.message_part_chunk_segments": (
        "Message-part atoms held per on-disk chunk of a session's transcript atom lane before "
        "rolling; raise to cut chunk count, lower to bound re-encode cost."
    ),
    "arc.search_chunk_atoms": (
        "Atoms per append-only search-companion chunk of an agent scope before a new chunk "
        "opens; raise to cut record count, lower to bound the text re-put per append."
    ),
    "arc.server_conf": (
        "Path to a clio-core server YAML config the port-resolution logic reads; set to point "
        "liveness probing at a non-default config file."
    ),
    "arc.liveness.max_wait_s": (
        "Ceiling (seconds) on waiting for a clio-core answer while the daemon is visibly working "
        "(its CPU or I/O advancing); a daemon making no progress is a stall well before this."
    ),
    "arc.liveness.stop_no_progress_s": (
        "How long (seconds) a stopping clio-core daemon may make no progress (CPU and I/O "
        "flat) before it is killed; keep it inside the desktop supervisor's 30 s window."
    ),
    "arc.liveness.stop_ack_s": (
        "How long (seconds) a clio-core daemon may keep serving its port after clio_run stop "
        "before the request counts as lost and the daemon is sent SIGTERM (POSIX)."
    ),
    "arc.namespace": (
        "clio-core namespace ARC records live under (tags <namespace>/<kind>); empty keeps the "
        "bare tags. Set to keep two deployments on one clio-core apart."
    ),
    "arc.store": (
        'The ARC store: "cte" (clio-core), the only store; any other value is a typed '
        "configuration error."
    ),
    "arc.store_config": (
        'Path to the clio-core CTE config used when arc.store is "cte"; set to point ARC at a '
        "hand-authored multi-tier topology."
    ),
    "arc.ws_chunk_segments": (
        "Working-set atoms held per on-disk chunk of an expert span's content lane before "
        "rolling; an append re-puts only the active chunk, so lower bounds bytes per append."
    ),
    "artifacts.cas_budget_bytes": (
        "Byte budget for the content-addressed artifact store; over it, GC evicts unreachable "
        "blobs oldest-first. Raise to retain more history."
    ),
    "artifacts.cas_max_file_bytes": (
        "Per-file byte ceiling for CAS ingestion; larger files stay workspace-referenced only, not "
        "copied. Raise to CAS-ingest bigger deliverables."
    ),
    "artifacts.dashboard_export_max_bytes": (
        "Largest offline dashboard page (bytes) an export may write, its files included; past "
        "it the export is refused with dashboard_export_too_large, naming the total. 0 means "
        "unlimited. Files are streamed into the page, so this bounds the download a browser "
        "must open, not server memory."
    ),
    "artifacts.export_license": (
        "SPDX license string stamped on an RO-Crate export's root Dataset (default NOASSERTION = "
        "none declared); set to your org's license."
    ),
    "artifacts.hash_max_file_bytes": (
        "Byte ceiling on hashing a designated output at mint time; larger files are stat-pinned "
        "(no sha256) to avoid multi-GB reads on the turn thread."
    ),
    "artifacts.hash_stat_cache": (
        "Whether to trust a blob's stat (size+mtime) instead of re-hashing to confirm a CAS blob "
        "is intact; keep false, Windows mtimes are unreliable."
    ),
    "artifacts.instrument_arg_max_bytes": (
        "Byte ceiling per tool-call arg kept in a TransformRecord's instrument args before elision "
        "to a digest; raise to keep more arg detail."
    ),
    "artifacts.instrument_total_max_bytes": (
        "Whole-instrument byte ceiling on a TransformRecord's combined tool-call args; over it "
        "every arg collapses to one digest instead."
    ),
    "artifacts.lineage_max_nodes": (
        "Node cap on a COMPLETE artifact-lineage closure (export/reproduce, not the interactive "
        "/lineage view); raise for deeper dependency chains."
    ),
    "artifacts.proposals_batch_max": (
        "Max artifact proposals in one create_artifact call; an oversized batch is rejected whole "
        "instead of emitting many events."
    ),
    "artifacts.proposals_per_turn": (
        "Ceiling on new artifact promotions one turn may make via create_artifact; re-designating "
        "identical bytes is free."
    ),
    "artifacts.version_interval_s": (
        "Seconds between two versions of one file registered from a background script; a "
        "registration inside the interval is recorded when it ends, with the file as it is "
        "then (the latest wins, nothing is dropped). 0 records every one. Default 5."
    ),
    "artifacts.table_export_max_rows": (
        "Ceiling on the processed row count a table-export (current-view or full-dataset) "
        "request may reach; past it the export is refused with a typed 413 rather than "
        "ever silently sampling a download."
    ),
    "artifacts.table_export_timeout_s": (
        "Wall-clock budget in seconds for one artifact table-export request, resolution and "
        "streaming together; an overrun answers a typed 504."
    ),
    "artifacts.table_preview_max_rows": (
        "Ceiling on rows returned by one artifact table-preview response; raise for a denser "
        "chart, lower to shrink the JSON payload."
    ),
    "artifacts.table_preview_max_source_bytes": (
        "Largest CSV artifact, in bytes, the table-preview route will read; the file streams twice "
        "so this bounds latency, not memory."
    ),
    "artifacts.table_query_cache_entries": (
        "Results the per-server artifact table-query LRU keeps, keyed on content hash and "
        "canonical query; 0 disables caching."
    ),
    "artifacts.table_query_max_concurrency": (
        "Table-query executions allowed to run at once, sharing the process's worker thread "
        "pool; a request beyond this bound queues rather than starving other requests."
    ),
    "artifacts.table_query_max_rows": (
        "Ceiling on the limit one artifact table-query request may ask for; larger requests "
        "are refused with a typed 400."
    ),
    "artifacts.table_query_max_source_bytes": (
        "Largest CSV/Parquet artifact, in bytes, the table-query route will read; projected "
        "columns load into memory, so this bounds latency and peak memory."
    ),
    "artifacts.table_query_processed_cache_entries": (
        "Processed (pre-page) query results the per-server cache keeps; lets paging through "
        "one large result reuse the same processed table instead of re-reading it per page."
    ),
    "artifacts.table_query_max_wait_s": (
        "Ceiling (seconds) on waiting for an artifact table query whose thread is still "
        "working; reaching it answers a typed 504 table_query_stalled (reason ceiling)."
    ),
    "artifacts.table_query_no_progress_s": (
        "Seconds an artifact table query may go with no answer AND no CPU work on its own "
        "thread before a typed 504 table_query_stalled; a query still working is waited for."
    ),
    "autocompact.pct": (
        "Fraction (0-1) of the model's context window that triggers proactive auto-compaction; "
        "lower to compact earlier, raise to accumulate more."
    ),
    "compaction.keep.working_state": (
        "Keep the latest plan, todos and plan-mode note verbatim through a compaction and "
        "offer them again after a mid-turn one (default true). Off only to measure what that "
        "re-offer is worth: the summary alone then carries the working state."
    ),
    "compaction.keep.head": (
        "Whether a compaction keeps the current user question verbatim after the summary "
        "(mid-turn); turn off to summarize it too."
    ),
    "compaction.keep.last_turns": (
        "Whole earlier turns a compaction keeps verbatim after the summary (0 = none); raise "
        "to keep recent turns exact at the cost of a larger context."
    ),
    "compaction.keep.last_steps": (
        "ReAct steps of the latest turn a compaction keeps verbatim after the summary "
        "(default 1: the output the agent was using; 0 = none); raise to keep more."
    ),
    "compaction.keep.user_chars": (
        "Characters of the person's own messages (requests and steers) a compaction keeps "
        "verbatim, newest first (default 80000, about 20k tokens; 0 = only the open turn's "
        "request)."
    ),
    "compaction.summary_thinking_level": (
        'Reasoning effort a compaction summary runs at (default "low"; "inherit" keeps the '
        "loop's). Only ever lowers the loop's effort, and only to a level the model offers: a "
        "summary at max effort blocked the turn for minutes."
    ),
    "debug.level": (
        'Log verbosity ("off"/"low"/"med"/"high", default "low"); raise to "high" for '
        'per-call firehose logs, drop to "off" for quiet.'
    ),
    "debug.lm_response": (
        "Legacy toggle that force-enables the lm_response trace tag; turn on to log every raw LM "
        "response without raising debug.level."
    ),
    "debug.memprof": (
        "Switches the SIGUSR1 signal from a thread-traceback dump to a tracemalloc heap snapshot; "
        "enable when hunting a memory leak."
    ),
    "debug.memprof_frames": (
        "Stack depth (frames) tracemalloc records per allocation when debug.memprof is on; raise "
        "for finer leak attribution, at more overhead."
    ),
    "debug.memprof_out": (
        "File stem for numbered memprof snapshot dumps; unset (default) writes each SIGUSR1 dump "
        "to stderr instead."
    ),
    "debug.only": (
        "Comma-separated tag whitelist overriding debug.level, emitting only listed trace tags; "
        "use for surgical logging of one code path."
    ),
    "debug.sse_event_log": (
        "Filesystem path to append one JSON line per SSE event sent to any session; set to "
        "audit/replay the exact event sequence served."
    ),
    "debug.sse_wire_tap": (
        "Filesystem path to append the raw bytes written to an SSE connection; set for a "
        "byte-for-byte capture of what a client received."
    ),
    "debug.stream_audit_log": (
        "Filesystem path for JSONL stream-audit records (SSE scheduling, transcript events, "
        "receive times); set to diagnose streaming issues."
    ),
    "gact.auth.bearer_token": (
        "Optional bearer token required on non-loopback GACT API requests; set to protect a server "
        "exposed beyond localhost."
    ),
    "gact.auth.loopback_requires_token": (
        "Require the bearer token from loopback peers too (only when a token is set); default off. "
        "Set when a same-host reverse proxy forwards network requests, as the clio-web image does."
    ),
    "gact.context_references.browse_limit_per_kind": (
        "Rows returned per reference kind when the picker opens with no query typed; raise to "
        "browse more of a large workspace at a glance."
    ),
    "gact.context_references.evidence_sessions": (
        "Most conversations one plan or evidence-source reference search reads (the most "
        "recently active); past it the cut is reported as a typed degradation."
    ),
    "gact.context_references.max_hashable_bytes": (
        "Largest workspace file a context reference pins by sha256 digest (which reads every "
        "byte); a larger file is pinned by its stat revision (mtime + size) instead."
    ),
    "gact.context_references.search_limit": (
        "Total rows one reference search returns for a typed query; raise for very large "
        "workspaces at the cost of a slower picker."
    ),
    "gact.context_references.snapshot_children": (
        "Mapping/list children kept per level of a bounded evidence snapshot (diff, plan, context "
        "frame); raise to preview more of a large record."
    ),
    "gact.context_references.snapshot_string_chars": (
        "Character ceiling for one string inside a bounded evidence snapshot; raise to preview "
        "longer diffs and plans."
    ),
    "gact.context_references.summary_excerpt_chars": (
        "Character ceiling for one excerpt inside a bounded session or agent-run reference "
        "summary; raise for more context per referenced run."
    ),
    "gact.context_references.summary_messages": (
        "How many recent messages a referenced session's bounded summary carries; raise to give "
        "the model more of the referenced conversation."
    ),
    "gact.allowed_hosts": (
        "Comma-separated host names (no ports) a request without a bearer token may address, "
        "besides localhost/127.0.0.1/[::1]; set for a LAN or container deployment reached by "
        "another name."
    ),
    "gact.cors.origins": (
        "Comma-separated browser origins allowed to call the GACT API cross-origin; set when "
        "serving a web UI from a different origin."
    ),
    "gact.interactions.projection_limit": (
        "Maximum rows one pending-interaction projection returns, newest first; the projection is "
        "a full scan of four ledgers, so raise it only when a deep spawn tree genuinely needs more."
    ),
    "gact.ledger_retention.native_delivery_notes.max": (
        "Unsettled native-attachment decline notes buffered before the oldest are dropped; each "
        "is normally consumed by the turn that planned it, so raise only if a deployment leaves "
        "many plans unsettled."
    ),
    "gact.ledger_retention.stream_fallback_notes.max": (
        "Typed non-delivery degradation notes kept per session (a dropped native model input, for "
        "example); raise to keep a longer degradation trail on very long sessions."
    ),
    "gact.ledger_retention.a2ui_messages.max": (
        "Retention bound on one A2UI surface's message log; the oldest non-createSurface message "
        "is evicted first past it."
    ),
    "gact.ledger_retention.context_frames.max": (
        "Max per-session context-frame entries kept in memory before FIFO eviction; raise to "
        "retain more attached-context history."
    ),
    "gact.ledger_retention.file_changes.max": (
        "Max file changes the agent made that each session keeps (oldest first out); an evicted "
        "change stays in the transcript but can no longer be undone."
    ),
    "gact.ledger_retention.subscriber_queue.max": (
        "Events one live stream subscriber may have waiting before the server drops them; "
        "after a drop the client is told and reloads the conversation, so raise it for "
        "slow connections."
    ),
    "gact.ledger_retention.session_recall_audit.max": (
        "Max entries kept in the in-memory session-recall audit ledger before FIFO eviction; raise "
        "for more past-session search audit history."
    ),
    "gact.ledger_retention.permissions.hard": (
        "Absolute ceiling on the in-memory permissions ledger; past this even a still-pending "
        "request is force-evicted oldest-first."
    ),
    "gact.ledger_retention.permissions.max": (
        "Soft cap on the permissions ledger where terminal (resolved) entries evict first, "
        "protecting still-pending approval requests."
    ),
    "gact.ledger_retention.shared_tokens.hard": (
        "Absolute ceiling on the shared-token ledger; past this even a still-pending token is "
        "force-evicted oldest-first."
    ),
    "gact.ledger_retention.shared_tokens.max": (
        "Soft cap on the shared-token ledger where terminal entries evict first, protecting "
        "still-pending shared tokens."
    ),
    "gact.ledger_retention.turn_attempts.hard": (
        "Absolute ceiling on the turn-attempts ledger; past this even a still-pending attempt is "
        "force-evicted oldest-first."
    ),
    "gact.ledger_retention.turn_attempts.max": (
        "Soft cap on the turn-attempts ledger where terminal entries evict first, protecting "
        "still-pending turn attempts."
    ),
    "gact.live_edge_streaming": (
        "Experimental flag enabling live-edge SSE atom sealing (default off); only meaningful with "
        "the S5 atoms regime, leave off normally."
    ),
    "gact.media_cache_bytes": (
        "Bytes of rehydrated tool media (viewed images, PDFs) kept for reuse across context "
        "reads, least recently used first out; lower to bound memory."
    ),
    "gact.resident_ledgers.idle_ttl_s": (
        "Seconds a session nobody views and nothing runs in keeps its transcript and context in "
        "memory before release (re-read from clio-core on next use); lower to free memory."
    ),
    "gact.resident_ledgers.max_bytes": (
        "Byte cap on the transcripts and context held in memory across all sessions; raise on a "
        "host with more RAM to keep more sessions warm."
    ),
    "gact.resident_ledgers.max_sessions": (
        "Max sessions whose transcripts and context stay in memory at once; raise to keep more "
        "sessions warm at the cost of memory."
    ),
    "gact.resident_ledgers.sweep_interval_s": (
        "Seconds between the idle sweeps that release unused sessions from memory."
    ),
    "gact.resident_ledgers.active_session_arc_bytes": (
        "Bytes of context a conversation in use keeps in memory; context it has not read "
        "recently is dropped above this and re-read from clio-core when needed."
    ),
    "gact.recall_index.rebuild_delay_s": (
        "Seconds a conversation's transcript must be quiet before its recall search digest is "
        "rebuilt; until then searches read that conversation's transcript instead."
    ),
    "gact.session_recall.max_sessions": (
        "Most conversations one recall search reads (the most recently active); the response "
        "names the cut when more were eligible."
    ),
    "goal.judge_model": (
        "Legacy goal judge model override on the caller provider; Fleet goals selection takes "
        "precedence, including an explicit null for the fast model; unset, the fast model runs."
    ),
    "fleet.judges": (
        "Independent judge choices keyed by goals, variants and permissions. Each value is "
        "null to run on the fast model (fleet.fast), else the conversation model, or a "
        "provider_id/model_id mapping; the CLIO_FLEET_JUDGES environment value uses JSON. "
        "Settings Models writes this mapping."
    ),
    "fleet.search": (
        "Provider and model for the read-only CLIO Search assistant, as a provider_id/model_id "
        "mapping. Null runs on the fast model (fleet.fast), else the current conversation "
        "model, then service defaults. CLIO_FLEET_SEARCH accepts JSON. Settings Models writes "
        "this choice independently of judges."
    ),
    "fleet.spotter": (
        "Provider and model a SPOTTER watcher runs on when its session names none "
        "(metadata.spotter_model), as a provider_id/model_id mapping. Null runs on the fast "
        "model (fleet.fast), else the watched session's model. CLIO_FLEET_SPOTTER accepts JSON. "
        "Settings Models writes this choice."
    ),
    "fleet.usage_poll_seconds": (
        "How old an account's usage reading may be before reading the fleet asks the provider "
        "again (OpenRouter's key endpoint). Subscriptions report usage on every call instead."
    ),
    "fleet.fast": (
        "The fast model every helper role left unset runs on (judges, the explore subagent, "
        "CLIO Search, SPOTTER, the memory pass), as a provider_id/model_id mapping. Null uses "
        "the caller's account's fast family (Haiku on Claude accounts), else the caller's "
        "model. CLIO_FLEET_FAST accepts JSON. Settings Models writes this choice."
    ),
    "fleet.delegation": (
        "Per account id, whether the agent may run delegated work on it without asking. Unset "
        "accounts follow their billing: subscriptions and free accounts yes, metered and credit "
        "accounts ask once per conversation. CLIO_FLEET_DELEGATION accepts JSON. Settings Models "
        "writes this mapping."
    ),
    "hooks.allow_managed_only": (
        "Lockdown flag dropping every non-managed (user/project) hook source, keeping only "
        "admin-managed hooks; enable for a locked-down deployment."
    ),
    "hooks.mode": (
        "What hooks do on this server: on, watch (they run and nothing is applied) or off. The "
        "quieter of this and a conversation's own setting counts; an administrator's hooks "
        "ignore it."
    ),
    "hooks.config": (
        "Explicit single hook-config file overriding the normal user+project discovery paths; set "
        "for tests or single-file deployments."
    ),
    "hooks.defer_timeout": (
        "Seconds a parked PreToolUse defer waits for an out-of-band resolution before failing safe "
        "to deny; raise to give an approver more time."
    ),
    "hooks.managed_config": (
        "Path to the admin/managed hook config file, highest precedence and opt-in (no default "
        "location); set to enable managed hooks."
    ),
    "hooks.stop_loop_cap": (
        "Hard ceiling on Stop-hook-driven turn re-drives within one stop-sequence; raise to allow "
        "more self-correction loops before settling."
    ),
    "hooks.trust_store": (
        "Override path for the trusted hook-fingerprint store; set to relocate where hook trust "
        "decisions persist."
    ),
    "limits.context_inline_bytes": (
        "Byte cap per attached file inlined into context injection; raise to inline larger "
        "attachments, lower to bound prompt growth."
    ),
    "limits.lm_call_s": (
        "Hard ceiling (seconds) an in-flight LM call is trusted as progress before the watchdog "
        "assumes it's wedged; raise for slow long-output models."
    ),
    "limits.lm_inter_token_idle_s": (
        "When streaming, seconds without a new token before an LM call stops counting as turn "
        "progress for the no-progress watchdog; it fails no call (a silent stream is waited on: "
        "limits.lm_stall_wait_s)."
    ),
    "limits.lm_transient_retries": (
        "Bounded retry count for a transient (non-parse) provider failure before giving up; raise "
        "on a flaky provider connection."
    ),
    "limits.lm_max_concurrent_requests": (
        "Maximum CLIO model calls per endpoint origin and credential in this process, across "
        "sessions, models and agent depths. Zero disables the local cap; provider quotas still apply."
    ),
    "limits.lm_request_queue_s": (
        "Maximum seconds waiting for local model admission or a provider concurrency cooldown. "
        "Cancellation removes queued work without sending a request."
    ),
    "limits.lm_stall_wait_s": (
        "Seconds a Claude Code or GitHub Copilot reply may go silent before it counts as a stall "
        "(each later wait doubles, up to 5 min). A wait is recorded, not shown: the model may be "
        "thinking. "
        "A Copilot runtime that does not answer a ping then fails typed, and a Copilot model "
        "silent past limits.lm_stream_silence_s fails as a retryable timeout."
    ),
    "limits.lm_stream_silence_s": (
        "Seconds a GitHub Copilot model may send no output, though its runtime still answers, "
        "before the call fails as a retryable provider timeout. Only silence counts: a call that "
        "keeps streaming output is never cut off. Keep it below limits.turn_timeout_s so the call "
        "fails before the whole turn."
    ),
    "limits.mcp_content_block_max_bytes": (
        "Byte cap on one MCP content block's decoded binary payload (image/audio/resource) before "
        "it's elided; raise for larger images."
    ),
    "limits.plan_review_chars": (
        "Character bound on saved plan content embedded in an approval record; raise for "
        "unusually large implementation plans, lower to bound review payloads."
    ),
    "limits.shell_default_output_bytes": (
        "Per-stream bytes of shell stdout/stderr returned inline when the caller specifies none; "
        "larger output is spilled in full to .clio/tool-output/ and excerpted. The whole result "
        "is also fitted to the room one result has in the model's context window "
        "(tools.result_share)."
    ),
    "limits.shell_default_timeout_s": (
        "Seconds a shell command may run when the caller passes no timeout; 0 (default) means "
        "no timeout: the command runs until it exits or the turn is cancelled."
    ),
    "limits.shell_foreground_background_after_s": (
        "Seconds a foreground shell command runs before it moves to a background task and the "
        "call returns its handle and the output so far; the command keeps running and nothing "
        "is stopped. 0 never moves it. A positive timeout_s from the caller that is shorter "
        "still kills it first. Default 60."
    ),
    "limits.shell_leftover_background_after_s": (
        "Seconds a foreground shell command whose own process has exited waits for the "
        "programs it started (an application, a server) before the call returns; the command "
        "then becomes a background task that still owns them, so cancel ends them. 0 waits "
        "until they have all exited. Default 3."
    ),
    "limits.shell_max_command_chars": (
        "Max character length of a shell command string the tool accepts; stays under the "
        "Windows 32,767-char command line. Longer scripts: write a file, then run it."
    ),
    "limits.shell_max_output_bytes": (
        "Ceiling on the per-stream inline bytes a caller may request; output past the result "
        "budget is spilled in full to .clio/tool-output/, never dropped."
    ),
    "limits.shell_max_timeout_s": (
        "Optional operator ceiling in seconds on any shell command; 0 (default) means no "
        "ceiling. When set, a call without a timeout runs up to this ceiling."
    ),
    "limits.tool_structured_bytes": (
        "Byte bound on the preview of a tool result's structured content on the wire and in "
        "the transcript row (a script still receives the whole value); larger payloads show "
        "an envelope with reason structured_content_over_wire_cap. The call's "
        "tool.call.completed event in clio-core keeps the whole value."
    ),
    "limits.tool_result_chars": (
        "Character bound on the transcript/evidence-metadata preview of a tool result; raise to "
        "keep more result text visible in the transcript. Not what the model is shown "
        "(tools.result_share)."
    ),
    "limits.transcript_page_chars": (
        "Size bound (characters of projected rows) on one paged GACT 0.3 transcript read "
        "(limit=N): whole "
        "messages join it newest first until it is spent, at least one always does, and older "
        "ones page in by cursor. Larger tool bodies and media are read on demand; nothing is cut."
    ),
    "limits.transient_provider_retry_delays": (
        "Comma-separated backoff delays (seconds) between retries of a transient provider error; "
        "set empty to disable these retries."
    ),
    "limits.turn_timeout_s": (
        "Seconds a turn may run with no progress before it is timed out; raise for long-running "
        "turns, lower to fail stuck turns faster."
    ),
    "limits.view_pdf_max_pages": (
        "Max pages the view_pdf native tool may attach in one call; raise for a provider with a "
        "higher per-request page ceiling, lower to force smaller page ranges."
    ),
    "limits.view_pdf_source_max_bytes": (
        "Pre-parse byte ceiling on a view_pdf SOURCE file, checked before it is read or parsed; "
        "raise to allow reading pages from a larger source document."
    ),
    "lm.api_base": (
        "Overrides the LM provider's default API base URL; set to point at a non-default endpoint "
        "for a provider (custom LM Studio/OpenAI host)."
    ),
    "lm.claude_code_transport": (
        'Selects the Claude Code transport; "sdk" is the only supported value, kept as an '
        "explicit contract check, not a tuning knob."
    ),
    "lm.text_tool_protocol": (
        'How a provider without native tools (Claude Code) writes tool calls: "invoke" '
        "(default: <invoke> calls, the model's own call format, string arguments written "
        'raw) or "json" (a fenced tool_calls JSON list).'
    ),
    "lm.codex_transport": (
        'Selects the Codex transport; "websocket" (default, with delta continuation) or "sse" '
        "to force the stateless HTTP transport."
    ),
    "lm15.sse_limit": (
        "Maximum SSE line size in bytes for CLIO's Codex direct HTTP bridge; defaults to "
        "1 MiB. Positive values above 1 MiB also raise its event ceiling. Does not alter "
        "WebSocket frames or other providers' native transports."
    ),
    "lm.context_sizing_strategy": (
        "Default Fit-to-GPU strategy that sizes a CLIO-managed model server's context (vLLM, "
        "llama.cpp, Ollama) from the model's KV cost and the GPU's free memory; set to a "
        "registered research strategy id to change how contexts are fitted."
    ),
    "lm.context_window": (
        "Override the effective context window (tokens); 0 auto-derives from the "
        "handshake-discovered served window, set >0 to assert a larger window than the provider "
        "serves (e.g. when vLLM's --max-model-len clips the native maximum)."
    ),
    "lm.defer_tiktoken": (
        "Defers litellm's ~40MB cl100k tiktoken vocab load until first real encode; disable if "
        "something depends on eager tiktoken load at boot."
    ),
    "lm.guided_output": (
        "Switches to schema-constrained JSON output instead of the text ChatAdapter; enable "
        "per-model when a reasoning model drops required fields."
    ),
    "lm.lmstudio_flash_attention": (
        "Requests flash attention on LM Studio model loads, cutting KV-cache memory use; disable "
        "only if it itself causes a load failure."
    ),
    "lm.max_tokens": (
        "Overrides the per-reply output token cap (on claude_code, the CLI's "
        "CLAUDE_CODE_MAX_OUTPUT_TOKENS); set it to bound a runaway reply, else the provider "
        "default applies."
    ),
    "lm.accepts_images": (
        "Set false for a text-only model (ALCF's beam answers HTTP 400 'not a multimodal "
        "model'): each image in a request becomes a one-line note instead."
    ),
    "lm.max_request_images": (
        "Caps the images sent in one request to the newest N (older ones become a one-line "
        "note), for a server that limits images per prompt (vLLM --limit-mm-per-prompt; "
        "ALCF's nemotron takes 1); 0 sends them all."
    ),
    "lm.min_p": (
        "Sets the min-p sampling param (via extra_body on llama.cpp/LM Studio); tune for reasoning "
        "models needing fuller sampling than temp-0."
    ),
    "lm.model": (
        "Pins the exact model identifier to use; set when the provider default model isn't the one "
        "you want."
    ),
    "lm.presence_penalty": (
        "Sets the OpenAI-standard presence-penalty sampling parameter; tune for reasoning models "
        "needing fuller sampling than temp-0."
    ),
    "lm.provider": (
        "Selects the LM backend (lm_studio, ollama, openai, anthropic, argonne, codex, "
        "claude_code); change to switch which provider clio talks to."
    ),
    "lm.provider_options": (
        "The selected provider's non-secret options (for example show_diffusion: on); the "
        "model picker writes it, and an option the provider does not offer is refused at boot."
    ),
    "lm.stop_sequences": (
        "||-joined override for the DSPy trajectory-regurgitation stop sequences, sent whenever "
        "the endpoint's effective parameter set accepts `stop`; override if a model's trace "
        "leaks past stop points."
    ),
    "lm.temperature": (
        "Sampling temperature for the main agentic LM calls; unset by default so the "
        "provider/model's own sampling default applies (model-capabilities brief Part 7 item 1) "
        "-- set to force a specific value."
    ),
    "lm.thinking_budget": (
        "Explicit reasoning token-budget override, mapped per-provider (Anthropic/Claude Code "
        "SDK/OpenAI reasoning_effort); set for a fixed allowance."
    ),
    "lm.thinking_level": (
        "Provider-generic reasoning level (off/low/medium/high); set to raise or lower reasoning "
        'effort, or "off" to actively disable it.'
    ),
    "lm.plan_thinking_level": (
        "Reasoning level for turns in plan mode when the message names none; unset uses the "
        "highest level the turn's model offers."
    ),
    "lm.top_k": (
        "Sets the top-k sampling param (via extra_body on llama.cpp/LM Studio); tune for reasoning "
        "models needing fuller sampling than temp-0."
    ),
    "lm.top_p": (
        "Sets the OpenAI-standard top-p sampling parameter; tune for reasoning models needing "
        "fuller sampling than the temp-0 default."
    ),
    "paths.allow_system_temp": (
        "Keeps the platform temp dir (/tmp) in every session's write roots; turn off to confine "
        "temporary files to each session's own scratch folder (paths.scratch_root)."
    ),
    "paths.default_workspace": (
        "Absolute directory a fresh install's default workspace (ws_default) is rooted at, "
        "created if missing; unset uses the server's working directory at first start. It only "
        "seeds: an existing ws_default keeps its root (repoint it with PATCH "
        "/v1/workspaces/ws_default or the Workspaces page)."
    ),
    "paths.machine_name": (
        "Name of this host as a folder segment under paths.scratch_root (default: the hostname); "
        "set when several nodes share the root over NFS and their hostnames collide."
    ),
    "paths.model_catalog": (
        "Overrides the file path for the discovered-model catalog cache; set to relocate it off "
        "the default user-data directory."
    ),
    "paths.model_db": (
        "Overrides the file path for the writable per-model limits DB (context/output limit "
        "cache); set to relocate off the default data dir."
    ),
    "paths.scratch_retention_days": (
        "Days a session's scratch folder is kept after the session's last activity before the "
        "server-start sweep removes it; a deleted session's folder goes at once."
    ),
    "paths.scratch_root": (
        "Root of the per-session scratch folders (<root>/<machine>/<session id>, each the "
        "session's TMPDIR); default Agent state/scratch. Point at fast local disk on HPC."
    ),
    "paths.sessions": (
        "Full override path for the sessions.json registry file; unset defaults to "
        "Agent state/server/sessions.json (existing legacy session stores remain readable)."
    ),
    "paths.web_dir": (
        "Directory of the built web-UI bundle to serve; unset (default) disables web mode and "
        "keeps the server headless/TUI-only."
    ),
    "permissions.ai_review_timeout_s": (
        "Seconds the AI-review permission gate waits for a reviewer LM verdict before failing safe "
        "to human escalation; lower to fail fast."
    ),
    "permissions.ai_review_model": "Optional reviewer model override on the effective caller provider and endpoint.",
    "provenance.agentic.flowcept.campaign_id": (
        "Free-text campaign label attached to every Flowcept provenance record; set to group runs "
        "under one campaign."
    ),
    "provenance.agentic.flowcept.campaign_scope": (
        'Whether a Flowcept campaign spans one session or the whole process ("session" default); '
        "switch for many sessions as one campaign."
    ),
    "provenance.agentic.flowcept.check_safe_stops": (
        "Whether Flowcept validates safe-stop points before treating a workflow as complete; "
        "disable only where the check misfires."
    ),
    "provenance.agentic.flowcept.exclude_events": (
        "Glob patterns of event types Flowcept drops (default excludes noisy per-token deltas and "
        "thinking events); widen to cut export volume."
    ),
    "provenance.agentic.flowcept.include_events": (
        'Glob patterns of event types Flowcept exports (default "*" = everything not excluded); '
        "narrow to scope provenance to specific events."
    ),
    "provenance.agentic.flowcept.privacy": (
        'Flowcept payload privacy level ("metadata" default, no raw content); relax only when '
        "the Flowcept backend is trusted with full content."
    ),
    "provenance.agentic.flowcept.persistence_owner": (
        'Exactly one persistence owner: "client" for a standalone Flowcept client, or '
        '"collector" when a managed collector persists records. Avoid duplicate database writers.'
    ),
    "provenance.agentic.flowcept.workflow_scope": (
        'Whether a Flowcept workflow record spans one session or the process ("session" '
        "default); change to correlate sessions as one workflow."
    ),
    "provenance.agentic.jsonl.path": (
        "Filesystem path for the JSONL provenance log; falls back to trace.path then the workspace "
        "default -- redirects provenance output."
    ),
    "provenance.agentic.providers": (
        'Comma-separated agentic provenance providers to run (default ["jsonl"]); add '
        '"flowcept" for external tooling, or clear to disable.'
    ),
    "provenance.agentic.query_default": (
        "Which provenance provider name /v1/provenance queries answer from by default "
        '("native"); change to make Flowcept the default source.'
    ),
    "provenance.agentic.queue_size": (
        "Max buffered events in the provenance dispatcher's async queue before backpressure; raise "
        "on high event-rate sessions."
    ),
    "provenance.artifacts.cmf.artifact_root": (
        "Filesystem path where the CMF artifact-provenance backend stores artifact data (default "
        "under the app data dir); relocates the store."
    ),
    "provenance.artifacts.cmf.artifact_store": (
        "CMF backend's storage mode for artifact bytes (default 'reference': tracks by path, no "
        "duplication); rarely changed."
    ),
    "provenance.artifacts.cmf.metadata_path": (
        "Filesystem path to the CMF metadata SQLite database (default under the app data dir); set "
        "to relocate or share the store."
    ),
    "provenance.artifacts.cmf.pipeline_name": (
        "Pipeline name CMF records against tracked artifacts (default 'clio-agent'); change to "
        "separate deployments sharing one CMF store."
    ),
    "provenance.artifacts.cmf.publish_timeout_s": (
        "Seconds the CMF backend waits for a publish call to a CMF server to complete; raise if "
        "publishing to a remote server times out."
    ),
    "provenance.artifacts.cmf.python": (
        "Path of a LOCAL interpreter that can import cmflib, for the optional local-worker write "
        "mode; unsupported on Windows. Prefer server_url, which needs no local CMF."
    ),
    "provenance.artifacts.cmf.server_url": (
        "URL of the CMF metadata server to write artifact provenance to. Set this alone for the "
        "supported deployment: it needs no local CMF runtime on any client OS."
    ),
    "provenance.artifacts.cmf.worker_url": (
        "Reserved for a future in-stack CMF write service; setting it is refused today. Use "
        "server_url."
    ),
    "provenance.artifacts.include_events": (
        "Which artifact event types (created, version.added, proposed, ...) reach the selected "
        "provenance provider; narrow to cut writes."
    ),
    "provenance.artifacts.native.storage": (
        "Storage backend for the built-in (non-CMF) artifact-provenance provider; only 'file' is "
        "supported today."
    ),
    "provenance.artifacts.provider": (
        "Which backend records artifact lineage: 'native' (built-in) or 'cmf' (Common Metadata "
        "Framework); switch to integrate with CMF."
    ),
    "provenance.artifacts.queue_size": (
        "Max queued artifact-provenance events awaiting async dispatch; raise if a slow provider "
        "causes drops under bursty activity."
    ),
    "provenance.kvnorm": (
        "Stamp the vLLM response id (chatcmpl-*) onto each lm.call provenance record as the join "
        "key between clio's ai_model_invocation stream and vllm-kvnorm's kv_token_importance "
        "stream; only effective when Flowcept is a configured provenance provider."
    ),
    "provenance.attention": (
        "On vLLM calls, declare one token range per transcript section as "
        "kv_transfer_params.ranges for vllm-attn-connector and record the labelled ranges on "
        "the lm.call; powers the attention view. Only effective with Flowcept configured."
    ),
    "provenance.attention.files_dir": (
        "Local copy of the attention connector's out_dir (same <workflow_id>/<file> layout) "
        "for when CLIO does not run on the GPU node; the attention view reads files there."
    ),
    "provenance.attention.tokenizer": (
        "Local directory or Hugging Face id of the served model's tokenizer + chat template "
        "(files only) for attention ranges; set for air-gapped nodes or custom templates."
    ),
    "providers.claude_code.max_concurrent_processes": (
        "Process-wide cap on concurrently-connected claude CLI subprocesses; a connect beyond it "
        "waits, raise for more concurrent sessions."
    ),
    "providers.claude_code.auth_status_timeout_s": (
        "Seconds the Claude Code `auth status` sign-in check may run before it is abandoned as "
        "inconclusive; raise on hosts where cold CLI startup is slow."
    ),
    "providers.claude_code.max_precede_connects": (
        "Max session-open Claude Code SDK pre-connects (B2) pending at once; 0 disables "
        "session-open pre-connect entirely, raise for more sessions starting at once."
    ),
    "providers.claude_code.stream_idle_ttl_s": (
        "Seconds a session's pooled Claude Code connection is kept between turns, so the next "
        "turn sends only new messages; a connection is never reaped while its turn runs."
    ),
    "providers.copilot.session_idle_ttl_s": (
        "Seconds an idle GitHub Copilot runtime entry is kept before the reaper closes it; an "
        "entry whose session has a running turn is never reaped."
    ),
    "providers.native_image_url_allowlist": (
        "Comma-separated hosts whose http(s) image URLs may be handed to a provider to fetch; "
        "empty (the default) accepts only inline data: URIs, so no attachment leaves CLIO "
        "unbounded and unattributed."
    ),
    "providers.component_updates.index_url": (
        "PyPI JSON API base the provider SDK update check reads "
        "(<index>/<distribution>/json); point at a mirror that serves the same API."
    ),
    "providers.component_updates.ttl_s": (
        "Seconds one provider SDK update check (installed vs latest installable release) is "
        "served before PyPI is asked again; an explicit check always asks again."
    ),
    "providers.model_catalog_ttl_s": (
        "Seconds a discovered provider model catalog is served as fresh before every read marks "
        "it typed-stale (it is still served, never cleared); 0 disables the age check. Lower on "
        "accounts whose served models rotate often."
    ),
    "resources.delivery_ledger_max_records": (
        "Rows of resource-delivery provenance kept in resource_deliveries.json before the oldest "
        "are compacted away; raise to retain a longer attachment audit trail."
    ),
    "resources.derivative_name_max_chars": (
        "Longest derivative id stored under its own filename before it is hashed to a short "
        "digest name; lower on Windows deployments with deep state directories (MAX_PATH)."
    ),
    "resources.document_processor_url": (
        "Base URL of the optional document-processing service used to derive structured views of "
        "uploaded resources; unset leaves resources served as originals."
    ),
    "resources.list_max_records": (
        "Resource rows one workspace listing returns when the call gives no limit; the result's "
        "next_offset pages through the rest."
    ),
    "resources.max_bytes": (
        "Byte ceiling on a single uploaded workspace resource; raise for large scientific inputs, "
        "lower to bound per-workspace disk use."
    ),
    "resources.native_attachment_total_max_bytes": (
        "Aggregate source-byte ceiling across every native image/PDF on ONE model request; "
        "matches Anthropic's ~32 MB per-request limit. Refused before base64 expansion."
    ),
    "resources.native_document_max_bytes": (
        "Source-byte ceiling on one natively delivered PDF; matches Anthropic's ~32 MB per-PDF "
        "limit. Lower to bound per-request memory on constrained hosts."
    ),
    "resources.native_image_max_bytes": (
        "Source-byte ceiling on one natively delivered image; matches Anthropic's ~5 MB "
        "per-image limit. Refused before the file is read and base64-expanded."
    ),
    "resources.processing_event_max_records": (
        "Most recent converter activity events retained and served per resource; raise to keep a "
        "longer conversion history, lower to shrink resource payloads."
    ),
    "resources.processing_event_message_chars": (
        "Character ceiling on one converter event message before it is truncated; raise when a "
        "processor reports long diagnostics you need in full."
    ),
    "resources.processing_event_stage_chars": (
        "Character ceiling on one converter event's stage label; raise only for a processor whose "
        "stage names are unusually long."
    ),
    "resources.processing_poll_interval_s": (
        "Seconds between conversion-status refreshes inside one bounded wait; raise when the "
        "processor's status endpoint is slow or rate-limited, lower for a local processor."
    ),
    "resources.processor_cancel_timeout_s": (
        "Seconds to wait for the document processor to acknowledge a cancellation; raise only if "
        "the service cancels slowly under load."
    ),
    "resources.processor_connect_timeout_s": (
        "Seconds to wait for a TCP connection to the document processor; raise on a slow or "
        "congested link to the service."
    ),
    "resources.processor_pool_timeout_s": (
        "Seconds to wait for a free connection from the document-processor client pool; raise "
        "when many uploads convert concurrently."
    ),
    "resources.processor_read_timeout_s": (
        "Seconds to wait for the document processor's response headers/body on a submit; raise "
        "when the service queues submissions behind long conversions."
    ),
    "resources.processor_status_timeout_s": (
        "Seconds to wait for one document-processor status poll; raise only if status responses "
        "are genuinely slow, since every poll pays it."
    ),
    "resources.processor_write_timeout_s": (
        "Seconds to stream one upload body to the document processor; 0 derives it from "
        "resources.max_bytes at 1 MiB/s (floor 60s) so a raised ceiling is not cut off mid-body."
    ),
    "resources.search_excerpt_chars": (
        "Characters of the excerpt around each resource search hit; a longer line reports its "
        "length and the excerpt's char_offset, so workspace_resource_read reaches the rest."
    ),
    "resources.search_match_limit": (
        "Matches one resource search returns when the call gives no limit; the result's "
        "next_offset pages through the rest."
    ),
    "resources.status_poll_failure_threshold": (
        "Consecutive failed converter status polls tolerated before the resource is marked failed "
        "with converter_status_unavailable; lower to give up on a vanished converter sooner."
    ),
    "resources.text_preview_bytes": (
        "Byte ceiling on a text resource served inline through the preview route; raise to "
        "preview larger documents in a client."
    ),
    "resources.text_read_chars": (
        "Characters one resource text read returns when the call gives no limit; offset and "
        "next_offset reach the rest of the text."
    ),
    "resources.text_scan_bytes": (
        "Text size up to which a resource read scans to the end to report total_chars; larger "
        "texts are still read and searched whole, and report total_chars once a page reaches "
        "the end. Lower to bound per-read CPU."
    ),
    "resources.upload_chunk_bytes": (
        "Largest single resumable-upload chunk the server accepts, enforced while the body "
        "streams; raise for fewer round-trips on fast links, lower to bound per-request memory."
    ),
    "runtime.api_base": (
        "Base URL of a running gact API used by the doctor/status live health probe; empty "
        "(default) skips that probe."
    ),
    "runtime.capture_reasoning": (
        "Whether per-call reasoning/chain-of-thought traces are persisted onto assistant message "
        "metadata; disable to reduce metadata growth."
    ),
    "runtime.environment": (
        'Deployment environment label ("dev" default) threaded into LM config; change to reflect '
        "staging/prod for environment-aware logging."
    ),
    "sandbox.enabled": (
        "Whether tool-execution sandboxing/confinement is applied; disable only for trusted local "
        "dev where sandbox setup gets in the way."
    ),
    "sandbox.forward_tcp": (
        "Raw TCP host:port endpoints (a Slurm controller) that Linux-fenced children reach "
        "through CLIO's proxy, which records them and asks the person; empty forwards nothing."
    ),
    "sandbox.protected_folders": (
        "Folders no plugin's own process reads, besides stored sign-ins, CLIO's folders and the "
        "person's keys and browser profiles, which always are."
    ),
    "sandbox.strict_reads": (
        "Whether fenced commands, scripts, servers and plugins read only the folders they are "
        "permitted, whatever the person's read rules say; lock it in a managed policy."
    ),
    "sandbox.strict_reads_plugins": (
        "Plugins, by id, whose own process reads only its folder, its data and the "
        "conversation's folders; the rest read anything but protected folders."
    ),
    "sandbox.unconfined_plugins": (
        "Whether a plugin may run where nothing can confine its process, once the person allowed "
        "it; turn it off in a managed policy to forbid that."
    ),
    "scheduler.jitter_window_s": (
        "Seconds-wide window a schedule's fire time is deterministically jittered within; raise to "
        "spread schedules sharing one provider quota."
    ),
    "scheduler.max_lifetime_s": (
        'Seconds after creation a recurring schedule with no explicit "until" is auto-retired; '
        "zero (the default) means unlimited; set a positive deployment lifetime explicitly."
    ),
    "scheduler.max_retries": (
        "Consecutive failed fires tolerated before a schedule is disabled with a typed reason; "
        "raise to tolerate more transient failures."
    ),
    "scheduler.min_interval_s": (
        "Floor on how often any recurring schedule may fire; lower only if sub-minute firing is "
        "genuinely needed (60s = cron's finest grain)."
    ),
    "scheduler.timezone": (
        "Default timezone schedules resolve their cron expression's wall-clock fire times in; set "
        "to change the default zone new schedules use."
    ),
    "search.approved": (
        "Sources the person approved sending queries to (web source names, or literature for "
        "every literature source); CLIO asks before the first query to any other source."
    ),
    "search.contact_email": (
        "Optional email sent to Crossref and OpenAlex for their faster polite pools; empty "
        "shares nothing."
    ),
    "search.enabled": (
        "Whether web_search and literature_search answer at all; off makes them report it."
    ),
    "search.literature.disabled": (
        "Literature sources literature_search never asks (openalex, crossref, arxiv, europepmc, "
        "osti, opencitations, datacite, semantic_scholar)."
    ),
    "search.max_results": "Default number of results a search returns (1-50).",
    "search.paid": (
        "Sources whose saved key is on a paid plan; CLIO then sets no daily allowance of its own "
        "for them and lets more requests run at once."
    ),
    "search.request_timeout_s": (
        "Seconds CLIO waits for one search source or page download (2-120); raise on slow or "
        "proxied networks such as HPC login nodes."
    ),
    "search.service.url": (
        "A CLIO search service a site runs (another CLIO's address); when set it answers web "
        "searches first, using its token from the credential store."
    ),
    "search.snippet_chars": (
        "Characters of each result's snippet the model sees (80-4000); the full source answer "
        "is saved to the file named in payload_file."
    ),
    "search.web.auto_switch": (
        "Move to the next web source without asking when one's free allowance runs out."
    ),
    "search.web.disabled": "Web sources web_search never uses.",
    "search.web.order": (
        "Web sources in the order web_search tries them (keenable, exa, firecrawl, you, "
        "parallel); unlisted ones follow in their default order."
    ),
    "sessions.cache_records": (
        "How many conversation-list rows stay in memory; older rows are read from clio-core "
        "when the list pages to them."
    ),
    "sessions.delete_settle_s": (
        "Seconds deleting a conversation waits for the turn and tasks it stopped to settle "
        "before refusing with 409; raise for servers that take long to cancel."
    ),
    "sessions.fast_auto_title": (
        "Run a fast model in parallel to replace the first-line placeholder title when a "
        "conversation's first human message is long; turn off to keep the first-line cut."
    ),
    "spotter.clearance_progress_timeout_s": (
        "No-progress window (seconds) between observable SPOTTER watcher signals before a "
        "protected tool call fails closed; active checks never trip it."
    ),
    "spotter.max_clearance_events": (
        "Retention bound on the per-session SPOTTER clearance-event map; raise only for many "
        "concurrent protected sessions."
    ),
    "spotter.watcher_agent": (
        "Installed agent (marketplace/id) that runs as the SPOTTER standing watcher child "
        "session; change to point spotter-ai at a custom watcher agent."
    ),
    "streams.push_interval_s": (
        "Shortest gap in seconds between two announcements of one stream to the sessions "
        "watching it; writes inside it are announced together with the latest state. "
        "Default 0.1."
    ),
    "system.release_manifest_url": (
        "Release manifest the server reads to report the latest CLIO release to clients; point "
        "at a mirror or a fork's releases feed."
    ),
    "code.background_status_s": (
        "Seconds between a background run_code script's status reports on its task row "
        "(elapsed time, nested calls, memory); a display cadence, not a limit. Default 5."
    ),
    "code.notify_min_interval_s": (
        "Minimum seconds between two wakes of one conversation by its background scripts' "
        "task.notify; notifies inside the window arrive together at its end, never dropped. "
        "Default 30."
    ),
    "code.background_record_window_s": (
        "Seconds one counted record covers for a background run_code script's repeated "
        "successful calls to one tool (errors and calls that asked are recorded on their own). "
        "Default 60."
    ),
    "code.foreground_background_after_s": (
        "Seconds a foreground run_code script runs before it moves to a background task and "
        "the call returns; the script keeps running. 0 never moves it. Default 180."
    ),
    "code.idle_minutes": (
        "Minutes a run_code kernel keeps its variables without a script before it is stopped."
    ),
    "artifacts.index_page_items": (
        "Ids per page of an artifact-index list (a session's transforms, an artifact's "
        "uses); an append rewrites only the last page."
    ),
    "arc.core_threads": (
        "Runtime threads of the clio-core daemon CLIO seeds; more threads give it more I/O "
        "workers, so concurrent writes stop queueing on one. Read when the daemon starts."
    ),
    "arc.liveness.sample_after_s": (
        "How long a pending clio-core call is waited for before the daemon's progress is first "
        "measured; a stall is still decided a whole stall window after that."
    ),
    "tools.defer_builtins": (
        "Whether built-in and plugin Python tools that do not declare defer are deferred "
        "behind search_tools (named in the prompt, schemas loaded on demand); tools.never_defer "
        "stays listed and a plugin keeps a tool listed with defer=False."
    ),
    "tools.deferral": (
        "Whether tools may be deferred behind search_tools; off lists every tool (the "
        "deferral ablation), recorded as tools_deferral_off in the trace."
    ),
    "tools.withheld": (
        "Built-in tools withheld from every agent (comma-separated), recorded as "
        "withheld_by_config; used for ablations such as run_code or the plan and todo tools."
    ),
    "tools.write_ahead": (
        "Which MCP calls record their submission before they are sent: non_read_only "
        "(read-only tools are sent at once and recorded with their result) or all."
    ),
    "tools.shell_poll_interval_ms": (
        "Longest a shell command's end can go unseen: the status-poll ceiling its task "
        "advertises (polls start at 20 ms and double up to it). Replies that change nothing "
        "are recorded at most every 5 s, so a shorter ceiling does not add writes."
    ),
    "tools.defer_share": (
        "Share of the model's context window (0-1) an MCP server's tool schemas may take before "
        "its tools are deferred behind search_tools, when its plugin does not say; the smaller "
        "of this and tools.defer_tokens applies."
    ),
    "tools.callers": (
        "Who may call each tool, by tool name: direct (the model only), code (run_code "
        "scripts only; the schema stays out of the prompt) or both. Overrides the plugin's "
        "declaration; CLIO_TOOLS_CALLERS uses JSON. The plugin tools page writes this mapping."
    ),
    "tools.permissions": (
        "The deployment's default permission per tool name: allow, ask or deny. Sits below "
        "the person's permission rules and above the approval mode, and overrides the "
        "plugin's declared default; CLIO_TOOLS_PERMISSIONS uses JSON."
    ),
    "tools.defer_tokens": (
        "Schema tokens an MCP server's tools may take before they are deferred behind "
        "search_tools, when its plugin does not say; the smaller of this and tools.defer_share "
        "of the context window applies."
    ),
    "tools.call_workers": (
        "Threads one step's tool calls, or one run_code script's calls, run on. CLIO does "
        "not bound or order the calls to one server; each server orders its own work."
    ),
    "tools.never_defer": (
        "Tools never deferred behind search_tools whatever a plugin declares (the core loop); "
        "an entry ending in * names a prefix, such as fs_*."
    ),
    "tools.result_share": (
        "Share of the model's context window (0-1] one tool result may use before it is saved "
        "to a file and the model gets its head. A result past the room left before "
        "compaction is still shown whole: the context before it is compacted first. 0.125 "
        "is 25,000 tokens on a 200k window; also sizes file reads, searches, "
        "shell output, task pages, mail per step and the offered plan."
    ),
    "tools.unknown_window_result_tokens": (
        "Tokens of one tool result the model is shown when its context window is unknown (no "
        "handshake or catalog entry); a longer result is saved to a file with its head."
    ),
    "tools.spilled_sample_chars": (
        "Characters of a tool result shown as a sample when the result is saved to a file "
        "instead of shown; the note says how large it is, where it is, and (for JSON) its "
        "structure, so the agent explores the file for the rest."
    ),
    "tools.script_media_max": (
        "Images or PDFs one run_code script may attach to its result by viewing them "
        "(view_image, view_pdf); they reach the model's next step. Views past this count are "
        "refused with a typed reason. At least 1."
    ),
    "tools.recall_result_chars": (
        "Characters of a recall_context result shown inline (default 16000, about 4,000 "
        "tokens); past it the whole result is saved to the session's tool-output folder and "
        "the agent gets its head and the file to search and read on. A fixed size, not a "
        "share of the window."
    ),
    "tools.full_result": (
        "Native tools whose whole result reaches the model, never cut to the result size with "
        "the rest saved to a file; a skill's procedure is the default."
    ),
    "tools.search_limit": (
        "Tools a search_tools keyword search returns when the call names no limit."
    ),
    "tools.search_max": (
        "The most tools one search_tools keyword search returns, whatever limit the call names."
    ),
    "tools.search_miss_names": (
        "Deferred tool names a search_tools miss lists so the agent can search again by name; "
        "the prompt entry names them all."
    ),
    "tools.instructions_chars": (
        "Characters of each MCP server's own instructions that the prompt carries, for a "
        "listed or a deferred server; a shortened excerpt says so, and search_tools returns "
        "the whole instructions with a deferred server's tools."
    ),
    "tools.instructions_refresh_s": (
        "Seconds a turn waits, before its prompt is built, for each kept-alive MCP server to "
        "say again what it says about itself (server/discover on its open connection), so a "
        "server whose instructions change while it runs is described as it is now; 0 turns "
        "the refresh off."
    ),
    "code.max_script_chars": (
        "Characters of a run_code script that a permission question shows the person."
    ),
    "code.start_timeout_s": (
        "Seconds a run_code kernel has to start, or to take its tools, before it counts as failed."
    ),
    "code.poll_s": (
        "Seconds between checks for cancellation and the time limit while a run_code script runs."
    ),
    "code.index_line_chars": (
        "Longest line of the tools index in run_code's description; a server with more tools "
        "is listed in part with a count of the rest."
    ),
    "code.covering_postures": (
        "Approval modes in which approving a run_code script also covers the non-read tool "
        "calls it makes; in other modes each such call asks."
    ),
    "fs.read_lines": (
        "Most lines one fs_read_file call returns, and its default; a read also stops at the "
        "result size and names the offset to continue from. Read when the fs server starts."
    ),
    "fs.read_line_chars": (
        "Most characters returned per line by fs_read_file. Resume longer lines "
        "with the offset and char_offset in the header."
    ),
    "fs.count_bytes": (
        "File size above which fs_read_file stops counting lines once its range is filled, so "
        "a read of a huge file does not scan all of it."
    ),
    "fs.search_max_bytes": (
        "Largest ripgrep download, and executable in it, CLIO accepts when it installs its "
        "managed ripgrep for the file search tools."
    ),
    "fs.search_timeout_s": (
        "Seconds one file search or glob may run; a slower one returns what it found, marked "
        "partial."
    ),
    "fs.search_line_chars": ("Characters of one matching line a content search returns."),
    "hdf5.summary_attributes": (
        "Attributes an @file.h5::/path reference summary carries, such as NX_class and units."
    ),
    "hdf5.summary_text_chars": (
        "Characters of one text attribute in an HDF5 reference summary; a longer value is cut."
    ),
    "lm.sent_prompt_sessions": (
        "Sessions whose last request to the model is kept in memory for the exact prompt "
        "view; the least recently active is dropped first."
    ),
    "tools.file_policy.allow_symlinks": (
        "Whether tool file reads/writes may traverse symlinks; set true only if a workflow "
        "legitimately relies on symlinked paths."
    ),
    "tools.file_policy.allowed_roots": (
        "Root directories every tool file read/write must resolve inside (default: system "
        "temp dir, plus the session's workspace, or cwd when no workspace is bound); add a "
        "root to grant access."
    ),
    "tools.file_policy.max_file_size_bytes": (
        "Byte-size cap (accepts K/M/G/T suffixes) on a file a tool loads whole into memory "
        "(edits, diff capture, image/PDF/document viewers); streaming readers (fs_read_file "
        "ranges, fs_search) are exempt. Raise to allow larger whole-file loads."
    ),
    "tools.mcp.call_timeout_s": (
        "Runaway backstop seconds for one synchronous MCP tool call before it's abandoned; not the "
        "real per-tool clock -- raise only if tools hit it."
    ),
    "tools.mcp.connect_mode": (
        'MCP protocol-era negotiation mode; "auto" probes modern then falls to legacy. Pin a '
        'version or "legacy" for a misbehaving server.'
    ),
    "tools.mcp.discovery_concurrency": (
        "Max declared MCP namespaces probed concurrently during boot discovery; raise to speed "
        "boot on a large fleet, lower to bound memory."
    ),
    "tools.mcp.discovery_heal_interval_s": (
        "Seconds between background re-probes of MCP namespaces that failed discovery; lower to "
        "recover faster, raise to cut retry noise."
    ),
    "tools.mcp.elicitation.agent_audience.default_unhinted": (
        "Whether an UNHINTED form-mode elicitation goes to the agent. Off: only an explicit "
        "x-clio-agent/audience=agent tag routes to the agent, and an untagged question (a "
        "spend approval, a review) reaches the person while the turn waits. fastmcp drops the "
        "nested _meta on the InputRequiredResult round-trip, so turn on only when your "
        "servers need agent answers over MRTR."
    ),
    "tools.mcp.elicitation.agent_audience.denied_servers": (
        "CSV of declared MCP server names whose agent-audience elicitations always fall back to "
        "the human; the per-server opt-out for agent-driven elicitation (#1309)."
    ),
    "tools.mcp.elicitation.agent_audience.enabled": (
        "Master switch for agent-driven elicitation: a form-mode elicitation carrying the "
        "x-clio-agent/audience=agent hint may be answered by the session's agent (tool-less, "
        "schema-validated); off routes every question to the human as before."
    ),
    "tools.mcp.elicitation.agent_audience.max_depth": (
        "Recursion bound for agent-answer turns: a nested agent-audience elicitation beyond this "
        "depth falls back typed to the human; raise only for deliberately layered server flows."
    ),
    "tools.mcp.elicitation.url_trusted_origins": (
        "CSV allow-list of origins a url-mode elicitation may point to; add one to enable url "
        "elicitation for that server."
    ),
    "tools.mcp.hold_while_waiting_s": (
        "Seconds a session waiting on its user (a question or plan approval) keeps its MCP "
        "servers from the idle reaper, so the answer resumes without starting them again."
    ),
    "tools.mcp.input_required_max_rounds": (
        "Round cap on the modern-era InputRequiredResult retry loop for one tool call; raise for "
        "tools needing many follow-up inputs."
    ),
    "tools.mcp.listing_ttl_h": (
        "Hours a cached MCP tool listing stays valid before a live relist is forced; lower to pick "
        "up upstream tool changes sooner."
    ),
    "tools.mcp.max_wait_s": (
        "Ceiling (seconds) on waiting for an MCP server that is still visibly starting (its own "
        "process tree working): connect, listing, reconnect; also bounds one launcher-cache-lock "
        "holder (plus one no-progress window)."
    ),
    "tools.mcp.mount_retry_delays_s": (
        "Increasing waits (seconds, comma-separated) between an on-demand MCP mount's retry "
        "attempts; list length is the retry budget."
    ),
    "tools.mcp.no_progress_s": (
        "Seconds an MCP connect or listing may go with no answer AND no work in the server's own "
        "process tree before it fails typed; a server still working is waited for up to "
        "tools.mcp.max_wait_s."
    ),
    "tools.mcp.provision_max_wait_s": (
        "Ceiling (seconds) on building one MCP server's environment before it starts (uv sync, "
        "clio-kit --prepare); a build that stops making progress fails sooner, typed."
    ),
    "tools.mcp.provisioned_direct": (
        "Start a provisioned uv run --project MCP server from its built environment instead of "
        "through uv at every spawn; set false to keep the declared uv run."
    ),
    "tools.mcp.install_prebuild": (
        "Build a trusted page plugin's MCP server environments (byte-compiled) in the background "
        "when its marketplace is installed, updated or trusted and when the app first lists its "
        "pages, so opening the page does not wait; set false to build them only when a server "
        "first starts."
    ),
    "tools.mcp.page_prestart_s": (
        "Seconds a page plugin that built cleanly keeps its servers after CLIO starts them in "
        "the background (at install and when the app first lists its pages), so the first open "
        "of the page finds its server running; 0 turns prestarting off."
    ),
    "tools.mcp.probe_timeout_retries": (
        "Retries of the era-negotiation probe after a client-side timeout before giving up; raise "
        "for a slow-starting server."
    ),
    "tools.mcp.response_cache_enabled": (
        "Opts execution-path MCP clients into SEP-2549 server-hinted response caching; off by "
        "default (enabling it wraps the message handler, visible to a caller that type-checks it)."
    ),
    "tools.mcp.session_warmup": (
        "Start a session's MCP servers (its plugins' and any always-load service) in the "
        "background when the session is created or opened or its agent changes, so the first "
        "message does not wait for them; set false to start servers only when a turn needs them."
    ),
    "tools.mcp.spawn_diet": (
        "Enables the learned direct-interpreter spawn shortcut for clio-kit servers (skips ~90MB "
        "wrapper overhead); disable if it misbehaves."
    ),
    "tools.mcp.spawn_diet_ttl_h": (
        "Hours a learned spawn-diet shortcut plan stays valid before the launcher chain is "
        "relearned; lower to pick up upstream env changes sooner."
    ),
    "tools.mcp.workspace_max_resident": (
        "LRU cap on how many per-workspace MCP tool-executor fleets stay resident at once; raise "
        "to keep more workspaces warm."
    ),
    "tools.mcp.workspace_ttl_s": (
        "Idle seconds before an unused per-workspace MCP tool-executor fleet is closed; raise to "
        "keep fleets warm longer between calls."
    ),
    "tools.mcp_cache.max_age_days": (
        "Age ceiling in days for one built MCP uv-spawn environment before boot-time pruning "
        "evicts it; lower to reclaim disk sooner."
    ),
    "tools.mcp_cache.max_bytes": (
        "Total disk-size ceiling for the clio-owned MCP uv spawn cache, enforced at boot; raise on "
        "a machine with disk to spare."
    ),
    "tools.mcp_cache.temp_max_age_days": (
        "Age ceiling in days for stale pytest basetemp trees `clio doctor --gc` removes from the "
        "temp roots; lower to reclaim disk sooner."
    ),
    "tools.mcp_cache.temp_roots": (
        "Extra directories `clio doctor --gc` scans for stale pytest basetemp trees, beyond the "
        "system temp dir."
    ),
    "tools.shell.windows_backend": (
        "Which interpreter the Windows shell tool runs commands through (powershell/bash/cmd); "
        "match it to your commands' shell."
    ),
    "trace.detail_level": (
        "Verbosity of recorded semantic-trace events; raise for deeper post-hoc analysis, lower to "
        "shrink trace volume/storage."
    ),
    "trace.path": (
        "Legacy/shared filesystem path for the semantic trace backend, used as a fallback for "
        "provenance.agentic.jsonl.path when unset."
    ),
    "trace.semantic_config": (
        "JSON config blob (as a string) passed to a custom semantic-trace factory backend; only "
        "relevant with trace.semantic_factory set."
    ),
    "trace.semantic_factory": (
        "Import path of a custom Python factory supplying the semantic-trace backend; set only to "
        "replace the built-in jsonl/flowcept providers."
    ),
    "transcript.file": (
        "Keep the per-session messages/<sid>.json copy of every transcript next to clio-core's "
        "atoms; set false to make clio-core the only transcript store (not allowed in History "
        "mode, where the file is the only durable copy)."
    ),
}
