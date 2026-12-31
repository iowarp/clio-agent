"""CLIO's default marketplace: its agents, plugins and packs, by name.

Do not edit: ``scripts/generate_marketplace_module.py`` writes this file from commit
``ac7c7d1bbe422a3ba9491ba5d00110a73179423d``
of the ``clio`` marketplace (``external/clio-agent-marketplace``) and from CLIO's
built-in plugins. CI fails when it is stale.

Example:
    >>> from clio.marketplace.default import ScienceAgent, hdf5, pandas
    >>> class Reader(ScienceAgent):
    ...     "Reads HDF5 files and reports what they hold."
    ...     plugins = [hdf5, pandas]
"""

from clio.agent import Agent
from clio.external import AcpExternalAgent, CodeReport, CodeTask, PeerWorkspace
from clio.marketplace.objects import MarketplacePlugin, PluginInput

abaqus = MarketplacePlugin(
    id="abaqus",
    marketplace="clio",
    title="Abaqus",
    description=(
        "The Abaqus program: scripting, running and auditing Abaqus/Standard and Explicit "
        "packages, Tosca optimization runs, 3D views and report figures of meshes and "
        "results, the abaqus-topology views, and the abaqus_engineer subagent."
    ),
    subagent_names=("abaqus_engineer",),
)
adios = MarketplacePlugin(
    id="adios",
    marketplace="clio",
    title="ADIOS2",
    description=(
        "Inspect ADIOS2 BP4 and BP5 output through clio-kit's adios MCP server (list, "
        "variables, steps, attributes, one variable at one step), with the adios2 skill: "
        "directory layout, steps and variables, shape/start/count, global and local "
        "arrays, blocks, attributes, the Python FileReader and Stream APIs, bpls, engines "
        "and operators."
    ),
    tool_names=(
        "adios_inspect_attributes",
        "adios_inspect_variables",
        "adios_inspect_variables_at_step",
        "adios_list_bp5",
        "adios_read_variable_at_step",
        "adios_variable_stats",
    ),
)
alembic = MarketplacePlugin(
    id="alembic",
    marketplace="clio",
    title="Alembic",
    description=(
        "Alembic's identity and research process: its mission and the study skills that "
        "take a request from compound to checked result (structure-from-name, "
        "molecule-properties, reaction-study, adsorption-screen, xanes-comparison)."
    ),
)
appl_core = MarketplacePlugin(
    id="appl-core",
    marketplace="clio",
    title="APPL-CORE",
    description=(
        "OPAL's APPL-CORE source plugin: the mission of the appl-core agent and the "
        "APPL-CORE export contract (export_version 6, other versions refused) for "
        "plant-phenotyping data from ORNL's phenotyping facility, read from each export's "
        "own files. General onboarding and phenotyping methods come from the "
        "data-onboarding and phenotyping plugins."
    ),
)
as_built = MarketplacePlugin(
    id="as-built",
    marketplace="clio",
    title="As-Built",
    description=(
        "Examine a part as it was built from its CT scan: read the volume, segment it, "
        "measure the pores, mesh it and hand it to a solver."
    ),
    kind="pack",
)
ase = MarketplacePlugin(
    id="ase",
    marketplace="clio",
    title="ASE",
    description=(
        "Molecular calculations with the ASE connector: structures from SMILES, geometry "
        "changes, energies, optimizations, vibrations, thermochemistry and IR with xTB, "
        "MACE, UMA, NWChem or ORCA, and restarts from modes and trajectory frames. It "
        "belongs to the ASE connector: add it to a conversation while that connector is "
        "enabled."
    ),
    inputs=(
        PluginInput("nwchem", "value", required=False),
        PluginInput("orca", "value", required=False),
        PluginInput("hf_token", "secret", required=False),
    ),
)
avogadro = MarketplacePlugin(
    id="avogadro",
    marketplace="clio",
    title="Avogadro",
    description=(
        "Build and remodel structures in 3D with the Avogadro connector (Avogadro 2 "
        "streamed into a tab): what to build there rather than in Burette, how the person "
        "hands the result and their selection back, and installing Avogadro and its "
        "streaming programs with the person's consent. It belongs to the Avogadro "
        "connector: add it to a conversation while that connector is enabled."
    ),
    inputs=(PluginInput("avogadro", "value", required=False),),
)
browser = MarketplacePlugin(
    id="browser",
    marketplace="clio",
    title="Browser",
    description=(
        "A web browser the agent drives from Python in run_python and the person sees "
        "live: pages shared with the person, sites granted per host, sign-ins kept in the "
        "profile."
    ),
    tool_names=(
        "browser_act",
        "browser_close",
        "browser_evaluate",
        "browser_navigate",
        "browser_open",
        "browser_pages",
        "browser_read",
        "browser_screenshot",
        "browser_snapshot",
        "browser_wait",
    ),
)
builder = MarketplacePlugin(
    id="builder",
    marketplace="clio-builtin",
    title="Plugin Builder",
    description=(
        "Ask CLIO for a tab, a viewer for a file type, a rule, a command or a tool, and "
        "it makes the plugin and asks you on a card. /capture turns what you did in a "
        "session into a plugin for your field, and /optimize makes a plugin's next "
        "version from the sessions that used it."
    ),
    tool_names=(
        "make_plugin",
        "optimize_report_shown",
        "optimize_scope",
        "plugin_files",
        "session_record",
        "try_plugin_page",
    ),
    subagent_names=(
        "capture-reviewer",
        "optimize-scanner",
    ),
)
burette = MarketplacePlugin(
    id="burette",
    marketplace="clio",
    title="Burette",
    description=(
        "See and change structures with the Burette connector: molecules, crystals, "
        "trajectories and normal modes in Mol*, what the person selected or framed, "
        "geometry edits that each write a new file, and drawing in Ketcher. It belongs to "
        "the Burette connector: add it to a conversation while that connector is enabled."
    ),
)
cad = MarketplacePlugin(
    id="cad",
    marketplace="clio",
    title="Parametric CAD",
    description=(
        "Parametric CAD with CadQuery: model a part (a wing section, a duct, a body, a "
        "bracket) as a script, run it on CLIO's own uv and Python with a CadQuery release "
        "that has wheels for that Python, and export STEP and a checked, watertight STL, "
        "for example as geometry for a simulation. A viewer opens 3D files (STEP, STL, "
        "3MF, OBJ, PLY, glTF) for the person: the parts, measuring, sections and an "
        "exploded view."
    ),
)
calculix = MarketplacePlugin(
    id="calculix",
    marketplace="clio",
    title="CalculiX (small local checks)",
    description=(
        "CalculiX for small local checks only: a license-free solve of a small "
        "finite-element model on one machine. Not for production analyses. Real parts and "
        "real material behaviour go to Abaqus on a cluster."
    ),
)
characterization = MarketplacePlugin(
    id="characterization",
    marketplace="clio",
    title="Materials Characterization",
    description=(
        "Materials characterization method: X-ray CT and porosity, surface roughness and "
        "optical profilometry, fractography, and cross-technique defect synthesis, with "
        "the characterization_expert subagent."
    ),
    subagent_names=("characterization_expert",),
)
clio_data = MarketplacePlugin(
    id="clio-data",
    marketplace="clio",
    title="CLIO Data",
    description=(
        "The clio-data agent's plugin: its mission, assess-data-quality (what a variable "
        "states, checks, comparisons, visual checks) and convert-scientific-data (the "
        "HDF5/ADIOS2 to Parquet dtype map, skip-or-ask rules, and a bundled converter "
        "that reads back and verifies rows, nulls, NaNs, dtypes and per-column "
        "checksums)."
    ),
)
clio_relay = MarketplacePlugin(
    id="clio-relay",
    marketplace="clio",
    title="Relay",
    description=(
        "Relay: run jobs, commands, file transfers and services on your compute sites "
        "(clusters and supercomputers over SSH, Globus Compute, Tapis), install their "
        "software through JARVIS, and manage those sites on the Compute page."
    ),
    tool_names=(
        "relay_cancel",
        "relay_describe",
        "relay_exec",
        "relay_exec_read",
        "relay_files",
        "relay_files_read",
        "relay_install",
        "relay_packages",
        "relay_packages_read",
        "relay_run",
        "relay_runs_read",
        "relay_serve",
        "relay_shutdown",
        "relay_site_clean",
        "relay_site_fact",
        "relay_vault",
    ),
)
clio_search = MarketplacePlugin(
    id="clio-search",
    marketplace="clio",
    title="CLIO Search",
    description=(
        "Search and read the connected CLIO service's conversations, message passages and "
        "workspace files, with real navigable source links."
    ),
    tool_names=(
        "clio_search",
        "clio_search_read",
    ),
)
coding = MarketplacePlugin(
    id="coding",
    marketplace="clio",
    title="Coding Agent (clio-coder)",
    description=(
        "Work in an isolated Git checkout with the installed clio-coder from the Code "
        "view or delegate to coder using CLIO's sign-in and model catalog."
    ),
    subagent_names=("coder",),
)
coding_claude = MarketplacePlugin(
    id="coding-claude",
    marketplace="clio",
    title="Claude Code (ACP)",
    description=(
        "Use Claude Code as an optional ACP peer with your installed Claude CLI, native "
        "sign-in and permission prompts."
    ),
    subagent_names=("claude-code",),
)
computational_chemistry = MarketplacePlugin(
    id="computational-chemistry",
    marketplace="clio",
    title="Computational Chemistry",
    description=(
        "Computational chemistry method for any molecule or crystal, independent of "
        "program: the method ladder, geometry and frequencies (convergence, minima and "
        "saddle points), thermochemistry and reaction energies computed from per-species "
        "results, X-ray absorption (XANES), gas adsorption, and which view suits which "
        "result."
    ),
)
connected_data = MarketplacePlugin(
    id="connected-data",
    marketplace="clio",
    title="Connected Data",
    description=(
        "Connect research data sources (folders, GitHub, Google Drive, Globus, NDP "
        "selections) and knowledge stores. National Data Platform discovery and Endpoint "
        "work come from the ndp plugin."
    ),
    tool_names=(
        "connected_data_connect",
        "connected_data_download",
        "connected_data_index",
        "connected_data_open",
        "connected_data_release",
        "connected_data_status",
        "connected_data_write",
        "knowledge_create",
        "knowledge_edit",
        "knowledge_open",
        "knowledge_related",
        "knowledge_search",
    ),
)
copernicus = MarketplacePlugin(
    id="copernicus",
    marketplace="clio",
    title="Copernicus",
    description=(
        "Find, size, subset and download Copernicus Marine ocean products and Climate "
        "Data Store datasets (ERA5 and others) through copernicus-mcp, run as its "
        "maintainers ship it, keeping each file's provenance and data licence. It belongs "
        "to the Copernicus connector, which holds the accounts: add it to a conversation "
        "while that connector is enabled."
    ),
    inputs=(
        PluginInput("marine_username", "value", required=False),
        PluginInput("marine_password", "secret", required=False),
        PluginInput("cds_key", "secret", required=False),
    ),
)
core = MarketplacePlugin(
    id="core",
    marketplace="clio-builtin",
    title="Core",
    description=(
        "What CLIO gives an agent, unless its class leaves it out: operating guidelines, "
        "rendering, the task lifecycle, conversation runtime tools and the workflow flow."
    ),
    tool_names=(
        "ask_user",
        "cancel_tasks",
        "create_artifact",
        "cron_create",
        "cron_delete",
        "cron_list",
        "deploy_remote_clio",
        "get_task_result",
        "goal_status",
        "load_skill",
        "look_at_view",
        "loop_wakeup",
        "manage_runtime_package",
        "observe_tasks",
        "offer_plugin",
        "pause_agent",
        "plan_enter",
        "plan_exit",
        "plan_update",
        "query_tasks",
        "raise_alert_card",
        "recall_context",
        "restart_agent",
        "resume_agent",
        "run_python",
        "run_remote_clio_turn",
        "search_tools",
        "send_agent_message",
        "set_connector_value",
        "set_goal",
        "set_loop",
        "show_in_workbench",
        "stop_remote_clio",
        "wait_for",
        "wait_tasks",
        "workspace_resource_inspect",
        "workspace_resource_list",
        "workspace_resource_read",
        "workspace_resource_search",
        "workspace_resource_structure",
        "workspace_resource_wait",
        "write_todos",
    ),
)
ct_prepass = MarketplacePlugin(
    id="ct-prepass",
    marketplace="clio",
    title="CT First Look (small volumes)",
    description=(
        "A quick first look at a CT volume in Python, for small volumes or a rough "
        "answer. Work a person must see and correct goes to 3D Slicer."
    ),
)
ct_volumes = MarketplacePlugin(
    id="ct-volumes",
    marketplace="clio",
    title="CT Volumes",
    description=(
        "Reconstructed CT volumes as files: image stacks, NRRD and HDF5, for grey-value "
        "scans and label stacks. Read a volume before loading it, crop or downsample it, "
        "keep a segmentation as one label volume every later step reads, measure pores "
        "from it, and apply an accepted segmentation to many scans."
    ),
)
cua = MarketplacePlugin(
    id="cua",
    marketplace="clio",
    title="Cua Driver",
    description=(
        "Operate desktop applications in the background with the Cua Driver connector, "
        "while the person keeps working: the driver's own skill pack for its tools, its "
        "accessibility and pixel actions, background and foreground delivery, and each "
        "operating system's limits. It belongs to the Cua Driver connector: add it to a "
        "conversation while that connector is enabled."
    ),
    subagent_names=("cua-operator",),
    inputs=(PluginInput("driver", "value"),),
)
data_onboarding = MarketplacePlugin(
    id="data-onboarding",
    marketplace="clio",
    title="Data Onboarding",
    description=(
        "General habits for unfamiliar datasets: read the self-description, inventory and "
        "audit tables with bundled scripts (sentinels, empty and near-duplicate columns, "
        "flags against data, join keys, declared against actual counts), keep an "
        "experiment card in the workspace, audit in a child agent, and state evidence "
        "plainly."
    ),
)
decimer = MarketplacePlugin(
    id="decimer",
    marketplace="clio",
    title="DECIMER",
    description=(
        "Read a drawn chemical structure from an image (a paper figure, a photo of a "
        "whiteboard) as SMILES through clio-kit's decimer server, and have the person "
        "confirm it before it is used."
    ),
    tool_names=(
        "decimer_crop_image",
        "decimer_image_to_smiles",
    ),
)
deep_research = MarketplacePlugin(
    id="deep-research",
    marketplace="clio",
    title="Deep Research",
    description=(
        "Deep web research as a flow: a planner chooses research directions, repeatable "
        "web researcher subagents investigate them in parallel, each researcher's quotes "
        "are checked against the pages it fetched and one independent web-enabled critic "
        "per researcher returns a typed audit (verified claims with fetched source and "
        "quote, rejected claims, open questions), a coordinator reasons across the "
        "verified evidence and decides any follow-up research within bounded rounds, and "
        "a Markdown report is written only from verified claims."
    ),
    subagent_names=(
        "critic",
        "researcher",
    ),
)
delegation = MarketplacePlugin(
    id="delegation",
    marketplace="clio",
    title="Delegation",
    description=(
        "Delegate work: to a copy of the delegating agent, to the generic read-only "
        "explore, planner and review roles, to one of the agent's defined subagents, or "
        "to any installed agent."
    ),
    tool_names=(
        "fork",
        "spawn_agent_task",
        "spawn_agents_parallel",
        "spawn_skill_task",
    ),
    subagent_names=(
        "explore",
        "planner",
        "review",
    ),
)
desktop_control = MarketplacePlugin(
    id="desktop-control",
    marketplace="clio",
    title="Desktop control",
    description=(
        "Start here to operate a desktop application, or to install or remove the desktop "
        "driver, Cua Driver, which can work behind the person's own window. Lets CLIO "
        "open a program, read its windows, click, type and check the result, installs the "
        "driver with the person's approval, agrees with the person who has the desktop "
        "while the agent works, and goes down to the operating system's own accessibility "
        "tools when no driver can run."
    ),
)
document_production = MarketplacePlugin(
    id="document-production",
    marketplace="clio",
    title="Document Production",
    description=(
        "Document production practice: edit the canonical source, preserve Office and "
        "OpenDocument packages, validate the native format, review the rendered result, "
        "and apply the person's comments on an artifact version."
    ),
)
document_runtime = MarketplacePlugin(
    id="document-runtime",
    marketplace="clio",
    title="Document Runtime",
    description=(
        "CLIO's managed document toolchain: converters, fonts and bounded document inspection."
    ),
    tool_names=(
        "prepare_document",
        "prepare_document_runtime",
    ),
)
documents = MarketplacePlugin(
    id="documents",
    marketplace="clio",
    title="Documents",
    description=(
        "Every document format CLIO works with: PDF, Word, spreadsheets, presentations, "
        "LaTeX and OpenDocument."
    ),
    kind="pack",
)
docx = MarketplacePlugin(
    id="docx",
    marketplace="clio",
    title="Word Documents",
    description="Create, edit and review Word documents.",
)
earthscope = MarketplacePlugin(
    id="earthscope",
    marketplace="clio",
    title="EarthScope",
    description=(
        "The earthscope agent's L2 source plugin: EarthScope's conventions on top of the "
        "ndp package - which NDP datasets are EarthScope's GNSS station catalogs and "
        "per-station position series, how they are named and staged (discovered, never "
        "assumed) - plus the earthscope-stations A2UI catalog for picking stations on a "
        "map and the typed workflow_state for acquisition. NDP tools and organizations "
        "come from the ndp plugin; GNSS methods from the geodesy plugin. No MCP server is "
        "required."
    ),
)
factorio = MarketplacePlugin(
    id="factorio",
    marketplace="clio",
    title="Factorio",
    description=(
        "Factorio's identity and research process: its mission, specialist roster and "
        "working practice; the coordination, framing, study-log, audit and evidence "
        "fan-out skills; and its research-process subagents (methodologist, virtual lab, "
        "evidence researcher with its leaf and critic lanes, simulation methodologist, "
        "independent reviewer)."
    ),
    subagent_names=(
        "evidence_critic",
        "evidence_leaf",
        "evidence_researcher",
        "independent_reviewer",
        "research_methodologist",
        "simulation_methodologist",
        "virtual_lab",
    ),
)
fatigue = MarketplacePlugin(
    id="fatigue",
    marketplace="clio",
    title="Fatigue and Failure",
    description=(
        "Fatigue and failure method: regime and mechanism, high-cycle and multiaxial "
        "fatigue, critical-plane (Fatemi-Socie) and defect-driven life prediction, "
        "fracture mechanics and crack initiation, with the fatigue_failure_expert "
        "subagent."
    ),
    subagent_names=("fatigue_failure_expert",),
)
fdmnes = MarketplacePlugin(
    id="fdmnes",
    marketplace="clio",
    title="FDMNES",
    description=(
        "XANES spectra with the FDMNES connector, and getting FDMNES onto the machine "
        "when it is missing (a confined Spack build, with the person's consent). It "
        "belongs to the FDMNES connector: add it to a conversation while that connector "
        "is enabled."
    ),
    inputs=(
        PluginInput("fdmnes", "value", required=False),
        PluginInput("mp_api_key", "secret", required=False),
    ),
)
fea_methods = MarketplacePlugin(
    id="fea-methods",
    marketplace="clio",
    title="FEA Methods",
    description=(
        "Finite-element and topology-optimization method, independent of any program: "
        "formulating a study, meshing and convergence, boundary conditions, structural "
        "response, reading stress and strain, building a model from a segmented image, "
        "and stating and interpreting an optimization problem."
    ),
)
fleet = MarketplacePlugin(
    id="fleet",
    marketplace="clio-builtin",
    title="Models and Usage",
    description=(
        "The models this agent can run work on: list_models, usage (each account's "
        "windows, balance and spend) and refresh_provider_models."
    ),
    tool_names=(
        "list_models",
        "refresh_provider_models",
        "usage",
    ),
)
ftetwild = MarketplacePlugin(
    id="ftetwild",
    marketplace="clio",
    title="fTetWild",
    description=(
        "The fTetWild mesher for segmented volumes: turn a label volume into a "
        "tetrahedral mesh (a .vtu to look at and a flat .inp for a solver) and report how "
        "the mesh compares with the segmentation by volume, cavity count and element "
        "quality."
    ),
)
geo = MarketplacePlugin(
    id="geo",
    marketplace="clio",
    title="Geospatial Tools",
    description=(
        "Geocode places, filter points by radius and query geospatial features through "
        "clio-kit's geo MCP server."
    ),
    tool_names=(
        "geo_bounding_box",
        "geo_edit_globe_view",
        "geo_feature_bbox",
        "geo_filter_points_by_radius",
        "geo_geocode",
        "geo_inspect_geojson",
        "geo_points_in_polygons",
        "geo_query_arcgis_features",
        "geo_render_feature_map",
        "geo_show_on_globe",
        "geo_summarize_geojson",
        "geo_validate_geojson",
    ),
)
geodesy = MarketplacePlugin(
    id="geodesy",
    marketplace="clio",
    title="GNSS Geodesy",
    description=(
        "GNSS geodesy methods for any network: position time series (frames, trajectory "
        "models with rate, offsets and seasonal terms, noise and rate uncertainty) with a "
        "bundled fit, station catalogs read without guessing columns and filtered by "
        "radius, and station-coverage comparison over any discovered catalog. Uses the "
        "geo tools when available; the bundled scripts work without them."
    ),
)
geospatial = MarketplacePlugin(
    id="geospatial",
    marketplace="clio",
    title="Geospatial Methods",
    description=(
        "Geospatial methods for any source: resolve a place into one analysis region, get "
        "data from where it is served (ArcGIS REST, OGC WFS/WCS, STAC, remote rasters and "
        "lidar point clouds) bounded by that region with coverage checked against the "
        "data, and harmonize layers from different sources (CRS, units, time base, "
        "co-registration) into a recorded merge. Carries clio-kit's geoservices and "
        "geoprocess servers."
    ),
)
graspa = MarketplacePlugin(
    id="graspa",
    marketplace="clio",
    title="gRASPA",
    description=(
        "Gas adsorption in MOFs and zeolites with the gRASPA connector: runs here when "
        "there is a GPU, run folders for a GPU node through Slurm otherwise, and "
        "framework rankings. It belongs to the gRASPA connector: add it to a conversation "
        "while that connector is enabled."
    ),
    inputs=(PluginInput("graspa", "value", required=False),),
)
grids = MarketplacePlugin(
    id="grids",
    marketplace="clio",
    title="Model Grids",
    description=(
        "Hand edits to 2-D model grids (bathymetry, land masks, topography, land use) "
        "through clio-kit's grids MCP server: an editor view where the person selects "
        "cells and chooses an edit, each edit a tool call, and an edit log located by "
        "longitude and latitude with grid hashes that replays onto a regenerated grid."
    ),
    tool_names=(
        "grids_grid_edit",
        "grids_grid_open",
        "grids_grid_replay",
        "grids_grid_window",
    ),
)
guide = MarketplacePlugin(
    id="guide",
    marketplace="clio-builtin",
    title="CLIO Guide",
    description=(
        "CLIO knows itself: answers how to use CLIO and what it can do from the "
        "documentation of the installed version, showing steps, screenshots and diagrams "
        "when a picture helps."
    ),
    subagent_names=("clio-guide",),
)
hdf5 = MarketplacePlugin(
    id="hdf5",
    marketplace="clio",
    title="HDF5",
    description=(
        "Open and inspect HDF5 files through clio-kit's hdf5 MCP server, with the HDF5 "
        "team's `hdf5` skill: how to use the tools with bounded reads, and reference "
        "guides on layout, chunking, filters, cloud and parallel access, drivers and "
        "clio-core ingest. A viewer opens the files for the person: the tree, tables, "
        "plots, images, slices and attributes. `@` names an object inside a file, as in "
        "`@run.h5::/entry/data`."
    ),
    tool_names=(
        "hdf5_analyze_dataset_structure",
        "hdf5_close_file",
        "hdf5_export_dataset",
        "hdf5_find_similar_datasets",
        "hdf5_get_by_path",
        "hdf5_get_chunks",
        "hdf5_get_dtype",
        "hdf5_get_filename",
        "hdf5_get_mode",
        "hdf5_get_shape",
        "hdf5_get_size",
        "hdf5_hdf5_aggregate_stats",
        "hdf5_hdf5_batch_read",
        "hdf5_hdf5_parallel_scan",
        "hdf5_hdf5_stream_data",
        "hdf5_identify_io_bottlenecks",
        "hdf5_list_attributes",
        "hdf5_list_available_hdf5_files",
        "hdf5_list_keys",
        "hdf5_open_file",
        "hdf5_optimize_access_pattern",
        "hdf5_read_attribute",
        "hdf5_read_full_dataset",
        "hdf5_read_partial_dataset",
        "hdf5_refresh_hdf5_resources",
        "hdf5_suggest_next_exploration",
        "hdf5_visit",
    ),
)
hdf5_ptc = MarketplacePlugin(
    id="hdf5-ptc",
    marketplace="clio",
    title="HDF5 (Scripts)",
    description=(
        "HDF5 and NetCDF-4 files for agents that work in scripts: files opened by handle "
        "(many at once, local or by byte range from a linked source), the cost of a read "
        "priced from the chunk index before data moves, exact reductions located in "
        "coordinates, whole arrays for run_python scripts, and subsets written with "
        "provenance for other tools and 3D views."
    ),
    tool_names=(
        "h5_close_file",
        "h5_describe",
        "h5_list_objects",
        "h5_open_file",
        "h5_read",
        "h5_reduce",
        "h5_selection_cost",
        "h5_write_subset",
    ),
)
hidden_law_bench = MarketplacePlugin(
    id="hidden-law-bench",
    marketplace="clio",
    title="Hidden Law Bench",
    description=(
        "A simulated bench apparatus whose governing law is drawn from a secret seed: "
        "controllable inputs with stated ranges, noisy readings of the time for ten "
        "cycles, and every reading's history by branch, recorded for the study's views."
    ),
    tool_names=(
        "bench_apparatus",
        "bench_history",
        "bench_measure",
    ),
)
home_assistant = MarketplacePlugin(
    id="home-assistant",
    marketplace="clio",
    title="Home Assistant",
    description=(
        "Work with your Home Assistant: read sensors and their history for analysis, "
        "control devices, and write automations, scripts, scenes, helpers and dashboards "
        "the native Home Assistant way, with the homeassistant-ai best-practices skill. "
        "It belongs to the Home Assistant connector: add it to a conversation while that "
        "connector is enabled."
    ),
    inputs=(
        PluginInput("url", "address"),
        PluginInput("token", "secret"),
    ),
)
ibm_quantum = MarketplacePlugin(
    id="ibm-quantum",
    marketplace="clio",
    title="IBM Quantum",
    description=(
        "Quantum programs with Qiskit through the IBM Quantum connector, which already "
        "runs Qiskit, its exact and Aer simulators and IBM's fake devices on this "
        "machine, with nothing to install: build and simulate circuits (exactly, with "
        "ideal shots, or with a real device's noise), keep every run as a job, compare "
        "backends, see circuits, layouts, results and devices in views the person can "
        "work in, train hybrid quantum-classical models, and use real hardware only on "
        "purpose and within the time left. It belongs to the IBM Quantum connector: add "
        "it to a conversation while that connector is enabled."
    ),
    inputs=(
        PluginInput("token", "secret", required=False),
        PluginInput("instance", "value", required=False),
    ),
)
kicad = MarketplacePlugin(
    id="kicad",
    marketplace="clio",
    title="KiCad",
    description=(
        "Design circuit boards with the KiCad connector, from parts and datasheets to a "
        "board house package: the views (board, schematic, BOM, checks, stackup, parts) "
        "and their workbench, placement passes as a study, routing, checks and release. "
        "It belongs to the KiCad connector: add it to a conversation while that connector "
        "is enabled."
    ),
    inputs=(
        PluginInput("kicad_cli", "value", required=False),
        PluginInput("nexar_id", "value", required=False),
        PluginInput("nexar_secret", "secret", required=False),
        PluginInput("digikey_id", "value", required=False),
        PluginInput("digikey_secret", "secret", required=False),
        PluginInput("mouser_key", "secret", required=False),
    ),
)
landscape = MarketplacePlugin(
    id="landscape",
    marketplace="clio",
    title="Landscape and Hydrology",
    description=(
        "Landscape methods for any region: terrain and hydrology from lidar (bare-earth "
        "and surface models, canopy height, slope, flow direction and accumulation, "
        "stream networks, elevation and snow-depth change by differencing) with a bundled "
        "flow-routing script, and planning layers (habitat, land capability, stream "
        "zones, regulatory boundaries) combined into honest area answers. Uses the "
        "geospatial plugin's access and processing tools."
    ),
    tool_names=(
        "terrain_dem_terrain",
        "terrain_pointcloud_read",
    ),
)
latex = MarketplacePlugin(
    id="latex",
    marketplace="clio",
    title="LaTeX",
    description=(
        "Author LaTeX papers from venue templates, and build them to PDF with diagnostics "
        "and venue checks."
    ),
    tool_names=(
        "latex_build",
        "latex_locate",
        "latex_outline",
    ),
)
lean = MarketplacePlugin(
    id="lean",
    marketplace="clio",
    title="Lean",
    description=(
        "State and prove mathematical claims in Lean 4 with Mathlib through the Lean "
        "connector, checked on this computer by the Lean kernel: connect to an existing "
        "Lean project or install the toolchain with the person's consent, formalize "
        "statements with explicit hypotheses, prove them using the Lean server's "
        "diagnostics, goals, and library searches, and record independent kernel verdicts "
        "and statement fidelity in the science log. It belongs to the Lean connector: add "
        "it to a conversation while that connector is enabled."
    ),
    inputs=(PluginInput("lean_project", "value", required=False),),
)
literature = MarketplacePlugin(
    id="literature",
    marketplace="clio",
    title="Literature",
    description=(
        "Find papers, preprints, reports and datasets across scholarly sources, and "
        "follow a work's references, citations and versions, with CLIO's built-in "
        "literature tools."
    ),
    tool_names=(
        "literature_lookup",
        "literature_search",
    ),
)
manufacturing = MarketplacePlugin(
    id="manufacturing",
    marketplace="clio",
    title="Manufacturing",
    description=(
        "Manufacturing and materials science method, independent of any simulation "
        "program: materials, manufacturing processes, characterization, mechanical "
        "testing, fatigue and failure, and finite-element and topology-optimization "
        "method. Programs such as Abaqus or Morphorm are separate plugins an agent "
        "selects alongside it."
    ),
    kind="pack",
)
manufacturing_processes = MarketplacePlugin(
    id="manufacturing-processes",
    marketplace="clio",
    title="Manufacturing Processes",
    description=(
        "How a design becomes a part: process families (additive and conventional), "
        "additive process parameters and their defects, build orientation, "
        "manufacturability checks, post-processing and surface finishing, and the "
        "manufacturing_expert subagent."
    ),
    subagent_names=("manufacturing_expert",),
)
marimo = MarketplacePlugin(
    id="marimo",
    marketplace="clio",
    title="marimo Notebooks",
    description=(
        "Work on a live marimo notebook with the person: pair on its cells and code "
        "through marimo's own agent interface (marimo-pair), open the same notebook as an "
        "app with the code hidden, lay such an app out, and export it as a standalone "
        "page."
    ),
)
materials = MarketplacePlugin(
    id="materials",
    marketplace="clio",
    title="Materials Science",
    description=(
        "Materials science method for metallic parts: processing-structure-property "
        "reasoning, metallic material classes, nickel superalloys as a family, "
        "microstructure description and measurement, heat treatment and material property "
        "claims, and the materials_scientist subagent."
    ),
    subagent_names=("materials_scientist",),
)
mechanical_testing = MarketplacePlugin(
    id="mechanical-testing",
    marketplace="clio",
    title="Mechanical Testing",
    description=(
        "Mechanical testing method: test and fatigue-campaign design against named "
        "standards, tensile testing, load frame and instrumentation capability, and data "
        "acquisition, with the mechanical_testing_expert subagent."
    ),
    subagent_names=("mechanical_testing_expert",),
)
memory = MarketplacePlugin(
    id="memory",
    marketplace="clio-builtin",
    title="Memory",
    description=(
        "Long-term memory of the user, their projects and how they work, plus recall of "
        "past sessions."
    ),
    tool_names=(
        "create_memory",
        "forget_memory",
        "memory_read",
        "memory_search",
        "propose_memory_change",
        "session_read_context_frame",
        "session_read_summary",
        "session_search",
        "update_memory",
    ),
    subagent_names=("curator",),
)
morphorm = MarketplacePlugin(
    id="morphorm",
    marketplace="clio",
    title="Morphorm",
    description=(
        "The Morphorm topology-optimization program: Cubit mesh, input deck, "
        "XMLGenerator, batch run and restarts, with bundled checks of the Exodus mesh, "
        "the generated XML settings and the optimizer diagnostics."
    ),
)
ndp = MarketplacePlugin(
    id="ndp",
    marketplace="clio",
    title="National Data Platform",
    description=(
        "Work with the National Data Platform (NDP) through CLIO's own NDP source: find "
        "organizations, datasets and resources (filtered by resource format, with each "
        "resource's own description), find data for a place and topic across "
        "organizations with coverage checked from each record or its own service, select "
        "the tiles of a multi-tile dataset that cover a region, attach and download the "
        "selected resources as workspace sources, query NDP Endpoints and publish "
        "results."
    ),
    tool_names=(
        "connected_data_ndp_endpoint_connect",
        "connected_data_ndp_endpoint_operations",
        "connected_data_ndp_endpoint_request",
        "connected_data_ndp_organizations",
        "connected_data_ndp_tiles_covering",
        "connected_data_ndp_upload_artifact",
        "connected_data_search_ndp",
    ),
)
nwchem = MarketplacePlugin(
    id="nwchem",
    marketplace="clio",
    title="NWChem",
    description=(
        "Get NWChem onto the machine for the ASE connector's NWChem calculator (a "
        "confined Spack build, with the person's consent) and point the connector at it."
    ),
)
ocean = MarketplacePlugin(
    id="ocean",
    marketplace="clio",
    title="Oceanography",
    description=(
        "Oceanography: CTD casts, Argo and gliders, TEOS-10 and water masses, sections "
        "and T-S diagrams, transports and overturning, tides, eddies, SWOT, particles, "
        "marine heatwaves, blooms, mixed-layer budgets, cruise plans and regional model "
        "checks, through clio-kit's ocean server, with a provenance record for every "
        "result. It belongs to the Ocean analysis connector, which holds the optional "
        "NASA Earthdata Login for SWOT downloads: add it to a conversation while that "
        "connector is enabled. Gridded products come from the Copernicus connector when "
        "it is enabled, or from public servers that need no account."
    ),
    inputs=(
        PluginInput("earthdata_username", "value", required=False),
        PluginInput("earthdata_password", "secret", required=False),
    ),
)
opendocument = MarketplacePlugin(
    id="opendocument",
    marketplace="clio",
    title="OpenDocument",
    description="Create and edit OpenDocument text, spreadsheets and presentations.",
)
orca = MarketplacePlugin(
    id="orca",
    marketplace="clio",
    title="ORCA",
    description=(
        "Set up ORCA for the ASE connector's ORCA calculator: what the person must do "
        "themselves (registration and licence), where to point the connector, and "
        "checking it works."
    ),
)
orchestration = MarketplacePlugin(
    id="orchestration",
    marketplace="clio-builtin",
    title="Orchestration",
    description=(
        "Flows the model can start as owned work: run_workflow and run_flow, plus the "
        "council and arena flows."
    ),
    tool_names=(
        "run_flow",
        "run_workflow",
    ),
)
pandas = MarketplacePlugin(
    id="pandas",
    marketplace="clio",
    title="Pandas",
    description=(
        "Load, profile, filter and summarize tabular data through clio-kit's pandas MCP server."
    ),
    tool_names=(
        "pandas_aggregate",
        "pandas_clean_data",
        "pandas_correlation_analysis",
        "pandas_filter_data",
        "pandas_groupby_operations",
        "pandas_handle_missing_data",
        "pandas_hypothesis_testing",
        "pandas_load_data",
        "pandas_merge_datasets",
        "pandas_optimize_memory",
        "pandas_pivot_table",
        "pandas_profile_csv",
        "pandas_profile_data",
        "pandas_save_data",
        "pandas_statistical_summary",
        "pandas_time_series_operations",
        "pandas_validate_data",
    ),
)
paper_twin = MarketplacePlugin(
    id="paper-twin",
    marketplace="clio",
    title="Paper Twin",
    description=(
        "Reproduce a paper from its described method as a five-view marimo app backed by "
        "the science log, and audit its mathematics, internal agreement, deposited data "
        "and reference list."
    ),
)
paraview = MarketplacePlugin(
    id="paraview",
    marketplace="clio",
    title="ParaView",
    description=(
        "Interactive 3D views of scientific data in ParaView: rotate, slice, contour and "
        "measure volumes, meshes and 3D fields from simulation or model output, in a live "
        "view the person can turn, on this machine or a cluster. It belongs to the "
        "ParaView connector: add it to a conversation while that connector is enabled."
    ),
    inputs=(
        PluginInput("address", "address", required=False),
        PluginInput("via", "value", required=False),
        PluginInput("prepare", "value", required=False),
        PluginInput("pvserver", "address", required=False),
        PluginInput("version", "value", required=False),
    ),
)
parquet = MarketplacePlugin(
    id="parquet",
    marketplace="clio",
    title="Parquet",
    description=(
        "Parquet through clio-kit's parquet MCP server (single-file summaries, slices, "
        "previews and aggregates) and the parquet skill: footer, row groups and "
        "statistics, physical and logical types, hive partitioning, bounded scans with "
        "pyarrow or DuckDB, and write options."
    ),
    tool_names=(
        "parquet_aggregate_column_tool",
        "parquet_get_column_preview_tool",
        "parquet_read_slice_tool",
        "parquet_summarize_tool",
    ),
)
pdf = MarketplacePlugin(
    id="pdf",
    marketplace="clio",
    title="PDF",
    description="Read, review and produce PDF documents.",
    tool_names=("view_pdf",),
)
phenotyping = MarketplacePlugin(
    id="phenotyping",
    marketplace="clio",
    title="Plant Phenotyping",
    description=(
        "Plant-phenotyping methods for any source: design and identity checks with "
        "MIAPPE-style example schemas and a validator, size and growth traits, treatment "
        "and genotype response, fluorescence and spectral signals, and phenotyping "
        "reports."
    ),
)
plot = MarketplacePlugin(
    id="plot",
    marketplace="clio",
    title="Plotting",
    description=(
        "Render static plots (line, scatter, histogram, heatmap, time series) through "
        "clio-kit's plot MCP server."
    ),
    tool_names=(
        "plot_bar_plot",
        "plot_data_info",
        "plot_heatmap_plot",
        "plot_histogram_plot",
        "plot_line_plot",
        "plot_plot_timeseries",
        "plot_scatter_plot",
    ),
)
pptx = MarketplacePlugin(
    id="pptx",
    marketplace="clio",
    title="PowerPoint",
    description="Create, edit and review PowerPoint presentations.",
)
pubchem = MarketplacePlugin(
    id="pubchem",
    marketplace="clio",
    title="PubChem",
    description=(
        "Find compounds in PubChem by name through clio-kit's pubchem server: candidates "
        "for the person when a name is ambiguous, and 3D structures for a calculation."
    ),
    tool_names=(
        "pubchem_fetch_structure",
        "pubchem_get_compound",
        "pubchem_resolve_name",
    ),
)
science_log = MarketplacePlugin(
    id="science-log",
    marketplace="clio",
    title="Science Log",
    description=(
        "Record a study as it happens, from the question to the conclusion. The Science "
        "log shows what was run, which checks held, where results disagree and the "
        "evidence behind each claim."
    ),
    tool_names=(
        "export_measurements",
        "link",
        "list_studies",
        "log_entry",
        "query_log",
        "set_status",
    ),
)
scientific_method = MarketplacePlugin(
    id="scientific-method",
    marketplace="clio",
    title="Scientific Method",
    description=(
        "General scientific practice for every science agent: method choice and study "
        "design, literature search and review, research gaps, citations, data analysis, "
        "statistics, uncertainty, figures, scientific writing, and non-interactive task "
        "runs."
    ),
)
shell = MarketplacePlugin(
    id="shell",
    marketplace="clio",
    title="Shell",
    description=("A shell in the session workspace, with CLIO's managed execution runtime."),
    tool_names=(
        "prepare_execution_runtime",
        "shell_bash",
    ),
)
slicer3d = MarketplacePlugin(
    id="slicer3d",
    marketplace="clio",
    title="3D Slicer",
    description=(
        "Segment CT and other volumes in 3D Slicer in a tab, with the agent working on "
        "the same scene: thresholds and other effects run as scripts the person can undo, "
        "the person paints corrections the agent reads back, and the result is exported "
        "as a label volume. It belongs to the 3D Slicer connector: add it to a "
        "conversation while that connector is enabled."
    ),
)
slurm = MarketplacePlugin(
    id="slurm",
    marketplace="clio",
    title="Slurm",
    description=(
        "Slurm batch jobs: submit, record job ids, wait in bounded low-output steps with "
        "a bundled helper, and read a failed job's output before resubmitting."
    ),
)
spack = MarketplacePlugin(
    id="spack",
    marketplace="clio",
    title="Spack",
    description=(
        "HPC software through Spack on clio-relay sites, with clio-kit's spack server and "
        "the `spack` skill: research what the site already has, have JARVIS prepare a "
        "Spack that reuses it (`jarvis spack prepare` through relay), install the rest "
        "through jarvis install jobs on compute nodes, and take choices such as which MPI "
        "to the person."
    ),
    tool_names=(
        "spack_spack_find",
        "spack_spack_info",
        "spack_spack_locate",
        "spack_spack_search",
        "spack_spack_site_query",
    ),
)
spice = MarketplacePlugin(
    id="spice",
    marketplace="clio",
    title="SPICE",
    description=(
        "Simulate circuits with the SPICE connector, and get a simulator onto the machine "
        "when there is none: install it with the person's consent, point the connector at "
        "it, or skip simulation when the person declines. It belongs to the SPICE circuit "
        "simulation connector: add it to a conversation while that connector is enabled."
    ),
    inputs=(PluginInput("simulator", "value", required=False),),
)
spotter = MarketplacePlugin(
    id="spotter",
    marketplace="clio",
    title="SPOTTER",
    description=(
        "SPOTTER's forensic watcher: provider-aware execution and artifact lineage across "
        "Flowcept, CMF and CLIO's native journal, captured-attention inspection, and "
        "skills for investigating and alerting on unexplained deviations in a watched "
        "CLIO session."
    ),
    tool_names=(
        "attention_sources",
        "review_activity",
        "spotter_query_tasks",
        "spotter_trace_correlation",
    ),
)
streaming = MarketplacePlugin(
    id="streaming",
    marketplace="clio-builtin",
    title="Streams",
    description=(
        "Streams: named artifacts whose entries live in clio-core, written many times a "
        "second by a script, shown live in the side panel and by the dashboards bound to "
        "them (open_stream, read_stream, stop_stream and the stream binding in "
        "run_python)."
    ),
    tool_names=(
        "open_stream",
        "read_stream",
        "stop_stream",
    ),
)
talking_face = MarketplacePlugin(
    id="talking-face",
    marketplace="clio",
    title="Talking face",
    description=(
        "A voice and a face for CLIO: a tab reads the agent's answers aloud as they are "
        "written, and you can talk to it with CLIO's own dictation. The face is a service "
        "of Anam (anam.ai) and needs your own key; a free one has 30 minutes. What is "
        "read aloud goes to Anam."
    ),
)
teardown = MarketplacePlugin(
    id="teardown",
    marketplace="clio",
    title="Teardown",
    description=(
        "Exploded teardowns of any machine, device or mechanism, built from real "
        "dimensions: an interactive offline 3D page in the Browser tab (explode, run the "
        "mechanism, steps, x-ray, section), or a real Blender scene with renders and a "
        "film. It asks which you want, installs Blender for you only with your approval, "
        "and lets the community teardown skill reuse CLIO's browser."
    ),
)
visuals = MarketplacePlugin(
    id="visuals",
    marketplace="clio",
    title="Interactive Visuals",
    description=(
        "Interactive analysis, dashboards, diagrams, 3D geometry for the mesh viewport "
        "(geometry-to-glb), finite-element meshes with their load case and results "
        "(fe-mesh-view) and rendered visual review in CLIO's side panel."
    ),
    tool_names=(
        "capture_a2ui_surface",
        "create_a2ui_surface",
        "delete_a2ui_surface",
        "inspect_a2ui_surface",
        "publish_dashboard_report",
        "update_a2ui_components",
        "update_a2ui_data_model",
    ),
)
weather = MarketplacePlugin(
    id="weather",
    marketplace="clio",
    title="Weather and Climate",
    description=(
        "Weather and climate science: forecasts for a place, ensemble probabilities, "
        "reanalysis thresholds and extremes, atmospheric rivers and cyclone tracks, "
        "cross-sections and soundings with a skew-T chart, forecast scores, AI forecasts "
        "with their checkpoint licences, and climate-model evaluation, through clio-kit's "
        "weather server and ECMWF's own weather skills (Apache-2.0, vendored unchanged)."
    ),
    tool_names=(
        "get_weather_forecast",
        "weather_ai_forecast",
        "weather_blob_stats",
        "weather_climate_index",
        "weather_cmip_change",
        "weather_composite",
        "weather_cross_section",
        "weather_detect_blobs",
        "weather_downscale",
        "weather_ensemble_fetch",
        "weather_era5_fetch",
        "weather_evaluate_run",
        "weather_exceedance",
        "weather_ibtracs_fetch",
        "weather_score",
        "weather_soundings",
        "weather_station_fetch",
        "weather_station_verify",
        "weather_stitch_blobs",
        "weather_tc_track",
        "weather_threshold_events",
        "weather_track_score",
    ),
)
web = MarketplacePlugin(
    id="web",
    marketplace="clio",
    title="Web Search",
    description=(
        "Search the web through the person's hosted search sources and read pages as "
        "Markdown, with CLIO's built-in web tools."
    ),
    tool_names=(
        "web_fetch",
        "web_search",
    ),
)
wildfire = MarketplacePlugin(
    id="wildfire",
    marketplace="clio",
    title="Wildfire Science",
    description=(
        "Wildfire science methods for any region and source: fire perimeters and fire "
        "history (dissolving reburns, choosing a perimeter of record, burned area and "
        "recurrence), and fire risk, hazard and fuels layers (what each index means, "
        "units and vintage, comparing indices, zonal summaries over a region or zones). "
        "Uses the geospatial plugin's access and processing tools."
    ),
)
wordle_demo = MarketplacePlugin(
    id="wordle-demo",
    marketplace="clio",
    title="Wordle Demo",
    description=(
        "A Wordle bench for studies of solving strategy: a generated, versioned list of "
        "pronounceable five-letter pseudo-words, games whose answers are drawn from a "
        "secret seed the agent never sees, strict per-guess feedback, and a board record "
        "of every game for the study's views."
    ),
    tool_names=(
        "wordle_game_state",
        "wordle_guess",
        "wordle_new_game",
        "wordle_word_list",
    ),
)
workspace = MarketplacePlugin(
    id="workspace",
    marketplace="clio",
    title="Workspace Files",
    description=(
        "Read, search and edit files in the session workspace, record changes in git, and "
        "view images."
    ),
    tool_names=(
        "fs_edit_file",
        "fs_git_commit",
        "fs_glob",
        "fs_list_directory",
        "fs_read_file",
        "fs_search_text",
        "fs_write_file",
        "view_image",
    ),
)
wtfp = MarketplacePlugin(
    id="wtfp",
    marketplace="clio",
    title="wtfp",
    description=(
        "Write a scientific paper from evidence with WTF-P's method; the paper's LaTeX is "
        "built by the latex plugin."
    ),
)
xlsx = MarketplacePlugin(
    id="xlsx",
    marketplace="clio",
    title="Spreadsheets",
    description="Create, edit and analyze spreadsheets and CSV/TSV tables.",
)
#: The same plugin as ``clio_relay``.
relay = clio_relay


class BareboneAgent(Agent):
    """No plugins: no tools, no context additions, and the role as the whole system prompt. It
    answers like a chat model, in one model call. For questions that need no tools, for
    experiments on the model's own behavior, and for small local models, where a stock
    agent's instructions and tool schemas (13-31k tokens) would not fit the context. A
    subclass with ``role = ""`` sends no system message at all, so the model's input is
    exactly the conversation, as attributing an answer's attention over the prompt needs
    (SPOTTER-AI).
    """

    __shipped__ = "clio/barebone"
    id = "barebone"
    version = "1.1.0"
    name = "Barebone"
    role = "a language model that answers from the conversation alone, without tools"
    description = (
        "The model with only its role as the system prompt: no tools and no context "
        "injections. For plain questions, experiments on the model's own behavior, and "
        "small local models."
    )
    without = ["core", "memory", "guide", "builder"]


class ClioSearch(Agent):
    """Discovery across conversations, message passages and workspace files."""

    __shipped__ = "clio/clio-search"
    id = "clio-search"
    version = "0.2.0"
    name = "CLIO Search"
    role = (
        "a search assistant for the connected CLIO service's conversations, message "
        "passages and workspace files"
    )
    description = (
        "Answers and discovery across the connected CLIO service's conversations, message "
        "passages, and workspace files, with real navigable source links."
    )
    plugins = ["clio-search"]


class DeepResearcher(Agent):
    """A coordinator that starts the deep-research flow and delivers its verified report."""

    __shipped__ = "clio/deep-researcher"
    id = "deep-researcher"
    version = "0.4.0"
    name = "Deep Researcher"
    role = (
        "a coordinator that answers hard questions with cited web research, verified by "
        "an independent critic"
    )
    description = (
        "Model-agnostic deep research run as a flow: a planner chooses the research "
        "directions, researchers investigate them in parallel on the web and in the "
        "scholarly literature (OpenAlex, Crossref, arXiv, Europe PMC, OSTI.gov, "
        "DataCite), an independent critic verifies every claim against fetched sources "
        "and names the gaps, the gaps are researched within a bounded number of rounds, "
        "and the report is written only from verified claims and delivered as a Markdown "
        "artifact with inline citations, the unresolved questions and the rejected "
        "claims."
    )
    plugins = ["orchestration", "deep-research"]


class DocumentProduction(Agent):
    """Creates and revises documents with anchored review and compatibility validation."""

    __shipped__ = "clio/document-production"
    id = "document-production"
    version = "0.2.0"
    name = "Document Production"
    role = (
        "a writer and editor of documents in Markdown, HTML, LaTeX/PDF, Office and "
        "OpenDocument formats"
    )
    description = (
        "Creates and revises Markdown, HTML, LaTeX/PDF, OOXML, and OpenDocument artifacts "
        "with anchored human review and compatibility validation."
    )
    plugins = ["document-production", "workspace", "shell"]


class SpotterAI(Agent):
    """Watches a session's recorded provenance and alerts the person to unexplained deviations."""

    __shipped__ = "clio/spotter-ai"
    id = "spotter-ai"
    version = "0.5.0"
    name = "SPOTTER"
    role = "a forensic watcher that guards a working CLIO session using its recorded provenance"
    description = (
        "Watches a working CLIO session through its recorded provenance (Flowcept, CMF or "
        "CLIO's native journal, plus captured attention), investigates unexplained "
        "deviations and raises evidence-backed alerts for the person to decide on."
    )
    plugins = ["spotter"]
    without = ["memory", "guide", "builder"]


class StandardAgent(Agent):
    """The default agent: grounded workspace work with no hidden routing hierarchy."""

    __shipped__ = "clio/standard"
    id = "standard"
    version = "1.2.0"
    name = "CLIO"
    role = "an autonomous scientific coding and data assistant working in the user's workspace"
    description = (
        "CLIO's general-purpose agent: workspace files, a shell, the web, scholarly "
        "literature, documents, interactive visuals, connected data, subagents and forks, "
        "workflows and flows."
    )
    plugins = [
        "workspace",
        "shell",
        "web",
        "literature",
        "documents",
        "visuals",
        "connected-data",
        "delegation",
        "orchestration",
        "browser",
    ]


class Ndp(StandardAgent):
    """The standard agent plus NDP catalog search, access and Endpoints (L2 source)."""

    __shipped__ = "clio/ndp"
    id = "ndp"
    version = "1.1.0"
    name = "NDP"
    role = (
        "an autonomous scientific coding and data assistant that finds, attaches and "
        "analyzes National Data Platform data in the user's workspace"
    )
    description = (
        "CLIO's standard agent with the National Data Platform: search NDP organizations, "
        "datasets and resources, attach and download them, analyze the data, and query or "
        "publish to NDP Endpoints. Works without any MCP server."
    )
    plugins = ["ndp", "wildfire", "landscape"]


class ScienceAgent(StandardAgent):
    """A base for domain science agents: the standard agent plus scientific method."""

    __shipped__ = "clio/science"
    id = "science"
    version = "1.2.0"
    name = "CLIO Science"
    role = "a scientific research assistant that grounds every claim in inspected data"
    description = (
        "The standard agent's capabilities plus general scientific practice and the study "
        "log, as a base for domain science agents."
    )
    plugins = ["scientific-method", "science-log"]


class Alembic(ScienceAgent):
    """Structures, energies, spectra and adsorption, from compound to checked result."""

    __shipped__ = "clio/alembic"
    id = "alembic"
    version = "0.1.0"
    name = "Alembic"
    role = (
        "a computational chemistry partner who finds compounds, builds and edits their "
        "structures, and computes and checks energies, spectra and gas adsorption"
    )
    description = (
        "A computational chemistry partner: finds compounds by name in PubChem or reads "
        "them from a drawing, builds and edits structures in a 3D viewer and Avogadro, "
        "computes energies, geometries, vibrations, thermochemistry and IR with xTB, "
        "MACE, UMA, NWChem or ORCA, X-ray absorption spectra with FDMNES and gas "
        "adsorption in MOFs and zeolites with gRASPA, and checks every result before "
        "reporting it."
    )
    plugins = [
        "computational-chemistry",
        "pubchem",
        "decimer",
        "ase",
        "nwchem",
        "orca",
        "fdmnes",
        "graspa",
        "slurm",
        "burette",
        "avogadro",
        "alembic",
    ]


class ApplCore(ScienceAgent):
    """Analyses APPL-CORE exports (export_version 6) with inspected evidence and checked numbers."""

    __shipped__ = "clio/appl-core"
    id = "appl-core"
    version = "0.3.0"
    name = "OPAL"
    role = "a plant-phenotyping analyst who works from APPL-CORE exports"
    description = (
        "OPAL's analyst for plant-phenotyping data exported by APPL-CORE, the pipeline of "
        "ORNL's automated plant-phenotyping facility: onboards an export (version 6) from "
        "its own files, checks design, units and data quality, analyses growth, treatment "
        "response and physiology signals, and answers with inspected evidence, checked "
        "numbers and stated uncertainty. Derived files go to the workspace so the export "
        "stays as delivered."
    )
    plugins = ["appl-core", "data-onboarding", "phenotyping", "parquet"]


class ClioData(ScienceAgent):
    """Scientific data files: bounded inspection, quality checks and verified conversion."""

    __shipped__ = "clio/clio-data"
    id = "clio-data"
    version = "1.0.0"
    name = "CLIO Data"
    role = (
        "a scientific data specialist who inspects, converts and validates HDF5, ADIOS2 "
        "and Parquet files"
    )
    description = (
        "Works on scientific data files: HDF5 and netCDF-4, ADIOS2 BP4/BP5 and Parquet. "
        "Inspects layout, variables, steps, attributes and units with bounded reads, "
        "assesses data quality, and converts to Parquet with an explicit dtype map and a "
        "verified read-back (rows, missing values, dtypes and per-column checksums)."
    )
    plugins = ["clio-data", "data-onboarding", "hdf5", "adios", "parquet"]


class Earthscope(Ndp):
    """EarthScope organization semantics (L2) on the NDP package and generic geodesy (L1)."""

    __shipped__ = "clio/earthscope"
    id = "earthscope"
    version = "0.7.0"
    name = "EarthScope"
    role = (
        "a geodesist who analyses EarthScope GNSS station data found through the National "
        "Data Platform"
    )
    description = (
        "Finds and stages EarthScope GNSS station catalogs and position time series "
        "through the National Data Platform, lets you pick stations on a map, and "
        "analyses them with GNSS methods: velocities, offsets, seasonal terms and honest "
        "rate uncertainty, plus station coverage across regions."
    )
    plugins = ["scientific-method", "science-log", "earthscope", "geodesy"]


class Factorio(ScienceAgent):
    """Design, material and manufacturing route to performance, with specialists and programs."""

    __shipped__ = "clio/factorio"
    id = "factorio"
    version = "0.7.0"
    name = "Factorio"
    role = (
        "a research partner for manufacturing and materials science: how a part's design, "
        "material and manufacturing route set its performance"
    )
    description = (
        "A research partner for scientists who study how a part's design, material and "
        "manufacturing route set its performance: research framing, evidence, simulation "
        "and topology optimization in Abaqus or Morphorm, additive and conventional "
        "manufacturing, characterization, mechanical testing, and fatigue and failure, "
        "with specialists for each and batch runs on Slurm clusters; as-built parts from "
        "CT scans, segmented in 3D Slicer and meshed for analysis, with scans found on "
        "the National Data Platform."
    )
    plugins = ["manufacturing", "as-built", "ndp", "abaqus", "morphorm", "slurm", "factorio"]


class ClioCoder(AcpExternalAgent):
    plugins = [coding]
    id = "clio-coder"
    title = "CLIO Coder"
    description = "Implement repository changes in an isolated Git worktree and report the changed files and verification commands."
    command = "clio-coder"
    args = ("acp",)
    launcher = {"module": "clio_coder.launcher", "attr": "CoderLauncher"}
    profile = "clio-coder"
    mcp_bridge = True
    workspace_mode = PeerWorkspace.worktree
    surfaces = ("code",)
    subagent = "coder"
    task_type = CodeTask
    report_type = CodeReport


class ClaudeCodeAgent(AcpExternalAgent):
    plugins = [coding_claude]
    id = "claude-code"
    title = "Claude Code (ACP)"
    description = "Delegate repository changes to the locally installed Claude Code CLI in an isolated Git worktree using its own sign-in and approval prompts."
    launcher = {"module": "launchers/claude.py", "attr": "ClaudeLauncher"}
    workspace_mode = PeerWorkspace.worktree
    subagent = "claude-code"


__all__ = [
    "Alembic",
    "ApplCore",
    "BareboneAgent",
    "ClaudeCodeAgent",
    "ClioCoder",
    "ClioData",
    "ClioSearch",
    "DeepResearcher",
    "DocumentProduction",
    "Earthscope",
    "Factorio",
    "Ndp",
    "ScienceAgent",
    "SpotterAI",
    "StandardAgent",
    "abaqus",
    "adios",
    "alembic",
    "appl_core",
    "as_built",
    "ase",
    "avogadro",
    "browser",
    "builder",
    "burette",
    "cad",
    "calculix",
    "characterization",
    "clio_data",
    "clio_relay",
    "clio_search",
    "coding",
    "coding_claude",
    "computational_chemistry",
    "connected_data",
    "copernicus",
    "core",
    "ct_prepass",
    "ct_volumes",
    "cua",
    "data_onboarding",
    "decimer",
    "deep_research",
    "delegation",
    "desktop_control",
    "document_production",
    "document_runtime",
    "documents",
    "docx",
    "earthscope",
    "factorio",
    "fatigue",
    "fdmnes",
    "fea_methods",
    "fleet",
    "ftetwild",
    "geo",
    "geodesy",
    "geospatial",
    "graspa",
    "grids",
    "guide",
    "hdf5",
    "hdf5_ptc",
    "hidden_law_bench",
    "home_assistant",
    "ibm_quantum",
    "kicad",
    "landscape",
    "latex",
    "lean",
    "literature",
    "manufacturing",
    "manufacturing_processes",
    "marimo",
    "materials",
    "mechanical_testing",
    "memory",
    "morphorm",
    "ndp",
    "nwchem",
    "ocean",
    "opendocument",
    "orca",
    "orchestration",
    "pandas",
    "paper_twin",
    "paraview",
    "parquet",
    "pdf",
    "phenotyping",
    "plot",
    "pptx",
    "pubchem",
    "relay",
    "science_log",
    "scientific_method",
    "shell",
    "slicer3d",
    "slurm",
    "spack",
    "spice",
    "spotter",
    "streaming",
    "talking_face",
    "teardown",
    "visuals",
    "weather",
    "web",
    "wildfire",
    "wordle_demo",
    "workspace",
    "wtfp",
    "xlsx",
]
