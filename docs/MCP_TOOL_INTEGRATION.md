# MCP Tool Integration

How CLIO Agent integrates scientific tool servers using FastMCP and DSPy.

**Version**: 2.0 | **Updated**: 2026-02-09

---

## Gateway Architecture

All MCP servers are composed into a single gateway using FastMCP `mount()`. Agents connect to the gateway, not individual servers.

```python
from fastmcp import FastMCP

# Create gateway
gateway = FastMCP("clio-gateway")

# Mount scientific tool servers with namespacing
gateway.mount("/hdf5", hdf5_server)      # -> hdf5_list_datasets, hdf5_analyze_dataset, ...
gateway.mount("/parquet", parquet_server)  # -> parquet_analyze_schema, ...
gateway.mount("/slurm", slurm_server)     # -> slurm_submit_job, ...

# Gateway-level tools
@gateway.tool()
def analyze_file(filepath: str, format: str | None = None) -> dict:
    """Auto-detect file format and route to appropriate backend."""
    if format is None:
        format = detect_format(filepath)
    return {"filepath": filepath, "format": format, "backend": f"{format}_server"}

@gateway.tool()
def list_capabilities() -> dict:
    """List all available tools across all servers."""
    # Used by main agent for dynamic tool discovery
    ...
```

## Plugin MCP Servers

Agents get their MCP servers from the plugins they resolve. A plugin declares
its servers in `mcp.json` (Agent Plugins 1.0.0); a Claude Code plugin's
`.mcp.json` is imported the same way. The resolved servers of a session are
mounted as one server set in the workspace fleet, so sessions with the same
servers share the mounted namespaces. Each server's tools are namespaced by the
server name. Stdio servers start in the session workspace, with
`${PLUGIN_ROOT}` and `${PLUGIN_DATA}` expanded and set in their environment.
Two resolved plugins declaring the same server name is a resolution error. See
[PLUGINS_AND_FLOWS.md](PLUGINS_AND_FLOWS.md#mcp-servers).

## Fleet Lifecycle (memory-bounded, #930)

Mounting a server is free: a mount is a lazy proxy, and a namespace's stdio
subprocess spawns only on the **first call** to one of its tools (boot runs a
single transient listing pass to derive the tool catalog, then reaps it).
From there the fleet is managed end to end:

- **Per-workspace fleets, reclaimed.** Each workspace root gets its own
  executor (cwd pinning + `CLIO_KIT_ARTIFACTS` isolation are semantics, not
  overhead). A fleet idle past `CLIO_MCP_WORKSPACE_TTL_S` (default 120s) is
  closed by a background reaper — drain-aware (never mid-call, never during a
  live turn's lease) with a typed `workspace_fleet_reaped` trace reason —
  and `CLIO_MCP_WORKSPACE_MAX_RESIDENT` (default 2) caps residency LRU-style.
  A reaped fleet rebuilds lazily on the next tool call.
- **Spawn diet.** For `clio-kit mcp-server <name>` launchers, the first spawn
  runs the declared command and clio observes the live chain's leaf; later
  spawns run the server's own venv interpreter directly, dropping the
  resident wrapper chain (~90 MB/namespace). Plans are strictly validated and
  expire after `CLIO_MCP_SPAWN_DIET_TTL_H` (default 24h) so upstream server
  updates always reach users; every apply/fallback/drop is a typed
  `mcp_spawn_diet*` trace event. Kill switch: `CLIO_MCP_SPAWN_DIET=0`.
- **Budget-gated.** The 3-session acceptance load must hold the recorded
  budget in `scripts/mcp_mem_budget.json` (`scripts/mcp_mem_attribution.py
  --assert-budget`, wired into the release checklist); a CI test pins the
  recorded values at or under the campaign targets (1.8 GB peak / 1.3 GB
  post-idle).

---

## DSPy Tool Bridge

MCP tools are bridged to DSPy agents natively using `dspy.Tool.from_mcp_tool()`:

```python
from fastmcp import Client
import dspy

async def create_agent_with_tools(gateway):
    async with Client(gateway) as client:
        # Get MCP tool definitions
        mcp_tools = await client.list_tools()

        # Convert to DSPy tools (native bridge, no custom code)
        dspy_tools = [dspy.Tool.from_mcp_tool(t) for t in mcp_tools]

        # Create a ReAct module over the bridged tools.
        agent = dspy.ReAct(
            "question -> answer",
            tools=dspy_tools,
            max_iters=5
        )
        return agent
```

This replaces the 789-line `mcp_connector.py` (custom async/sync bridge, thread pool, event loop management) with ~5 lines of native DSPy/FastMCP code.

---

## Building MCP Servers

Each scientific data format gets a dedicated FastMCP server.

### HDF5 Server Example

```python
from fastmcp import FastMCP
import h5py
import numpy as np

def create_hdf5_server() -> FastMCP:
    mcp = FastMCP("hdf5-analysis")

    @mcp.tool()
    def list_datasets(filepath: str) -> list[str]:
        """List all datasets in an HDF5 file.

        Agent Story: Use when the user mentions an HDF5 file and you need
        to understand its structure before recommending optimizations.
        """
        datasets = []
        with h5py.File(filepath, "r") as f:
            f.visititems(lambda name, obj: datasets.append(name)
                         if isinstance(obj, h5py.Dataset) else None)
        return datasets

    @mcp.tool()
    def analyze_dataset(filepath: str, dataset_name: str) -> dict:
        """Analyze an HDF5 dataset's shape, dtype, compression, and statistics.

        Agent Story: Use after list_datasets to get details about a specific
        dataset. Returns everything needed to recommend optimization.
        """
        with h5py.File(filepath, "r") as f:
            ds = f[dataset_name]
            stats = {
                "shape": list(ds.shape),
                "dtype": str(ds.dtype),
                "size_bytes": ds.nbytes,
                "compression": ds.compression or "none",
                "chunks": ds.chunks,
            }
            if np.issubdtype(ds.dtype, np.number):
                data = ds[:]
                stats.update({"mean": float(np.mean(data)),
                              "std": float(np.std(data))})
            return stats

    @mcp.tool()
    def optimize_chunking(filepath: str, dataset_name: str,
                          access_pattern: str = "sequential") -> dict:
        """Recommend optimal chunk size and compression for a dataset.

        Agent Story: Use when you need to suggest specific chunking
        improvements. Requires knowing the access pattern.
        """
        with h5py.File(filepath, "r") as f:
            ds = f[dataset_name]
            shape = ds.shape
            if access_pattern == "sequential":
                chunks = (min(shape[0], 1000),) + shape[1:]
            elif access_pattern == "random":
                chunks = tuple(min(s, 100) for s in shape)
            else:
                chunks = tuple(min(s, 500) for s in shape)
            return {
                "current_chunks": ds.chunks,
                "suggested_chunks": chunks,
                "current_compression": ds.compression,
                "suggested_compression": "gzip",
                "compression_level": 6,
            }

    @mcp.tool()
    def check_compression(filepath: str) -> dict:
        """Check compression ratio and suggest improvements for all datasets.

        Agent Story: Use for a quick overview of compression across the
        entire file. Good first step before detailed analysis.
        """
        results = {}
        with h5py.File(filepath, "r") as f:
            def check(name, obj):
                if isinstance(obj, h5py.Dataset):
                    results[name] = {
                        "compression": obj.compression or "none",
                        "size_bytes": obj.nbytes,
                    }
            f.visititems(check)
        return results

    return mcp
```

**Note**: 4 tools, not 10. Each tool is high-level and self-contained. Agent stories explain when to use each.

---

## Tool Curation Principles

From industry research (OpenAI data agent, Anthropic's agent guide, Google ADK):

### 1. Max 5-7 Tools Per Agent

Too many tools confuse the LM. Instead of exposing every operation:

```
BAD (12 tools):
  get_shape, get_dtype, get_compression, get_chunks, get_attrs,
  read_slice, write_data, delete_dataset, rename_dataset,
  copy_dataset, compress_dataset, rechunk_dataset

GOOD (4 tools):
  list_datasets, analyze_dataset, optimize_chunking, check_compression
```

### 2. Composite Over Atomic

One tool that does a complete operation is better than many tiny tools:

```python
# BAD: Agent must call 3 tools and combine results
shape = get_shape(filepath, dataset)
dtype = get_dtype(filepath, dataset)
compression = get_compression(filepath, dataset)

# GOOD: One tool returns everything
analysis = analyze_dataset(filepath, dataset)
# Returns: shape, dtype, compression, stats
```

### 3. Agent Story Documentation

Every tool docstring includes an "Agent Story" explaining when/why to use it:

```python
@mcp.tool()
def analyze_dataset(filepath: str, dataset_name: str) -> dict:
    """Analyze an HDF5 dataset's statistics.

    Agent Story: Use after list_datasets to get details about a specific
    dataset. Returns everything needed to recommend optimization.
    Call this BEFORE optimize_chunking to understand current state.
    """
```

### 4. Progressive disclosure (deferred tools)

An agent always knows every tool it has; only some schemas wait until needed
(`gact/agents/deferred_tools.py`). Each tool is either listed (its schema is in the
tool list every step) or deferred. A deferred tool stays callable, and the system
prompt names it under "Tools you load when needed": one line per server or plugin
with its description, then its tool names.

What is deferred:

- an MCP server whose plugin declares `defer` in its `plugin.json` extension
  (`"ai.iowarp.clio": {"servers": {"<name>": {"defer": true, "description": "..."}}}`);
  undeclared, a server is deferred when its schemas exceed the smaller of
  `tools.defer_tokens` (4,000) and `tools.defer_share` (0.05) of the model's context
  window. The prompt line uses the declared `description`, else the server's MCP
  `instructions`, else the plugin's description;
- a native or Python tool whose plugin says nothing, while `tools.defer_builtins` is on
  (the default); `native_tool(name, defer=False)` or `tool(defer=False)` keeps it listed;
- never the core loop, `tools.never_defer`: `search_tools`, `ask_user`, `load_skill`,
  `submit`, `run_code`, `wait_tasks`, the spawn tools, `write_todos`, the plan tools,
  `fs_*`, `shell_*`, `memory_search` and `memory_read`.

`search_tools(query, limit)` returns the schemas of deferred tools: `select:a,b` for
exact names, `+term rest` to require `term` in the name, or keywords (BM25); an exact
name anywhere in a query comes first. `limit` defaults to `tools.search_limit` (5), at
most `tools.search_max` (20). A loaded tool can be called from the next step, and it
joins the tool list when an applied plugin change next rebuilds the prompt; a
compaction keeps the cached tool list. When an agent cannot call `search_tools`,
nothing is deferred and the trace records `tools_deferral_unavailable`;
`tools.deferral: false` lists every tool. Inside `run_code`, deferred tools have stubs
like any other, so a script needs no search first.

A plugin may also limit how its own server is used, in the same `servers.<name>` entry
(`plugins/server_limits.py`): `offered_tools` (only these of the server's tools reach an
agent), `required` (a server that does not start fails the turn before the model is asked
anything, with the reason `required_mcp_server_failed`; otherwise the agent is told it is
missing) and `start_timeout_s` (how long a turn waits for a required server). How long one
call may take is `timeout_s`, in the same entry. The servers a Python script defines
(`McpServer`) are `required` unless the script says `optional=True`.

### 5. Result size and spill

One tool result is shown whole when it fits the room one result has in the calling
model's context window (`tools/result_room.py`): `tools.result_share`
(0.125, about 25,000 tokens on a 200,000-token window) of the window. The room left
before compaction does not cut it: a result past that room is shown whole and the next
step compacts the context before it first (traced `compaction_pending`, then
`compaction_projected`). With an unknown window the room is `tools.unknown_window_result_tokens`
(25,000), traced `tool_result_window_unknown`.

A result that does not fit is saved whole to the session's tool-output folder
(`tools/mcp_result_projection.py`), and the model gets a pointer, not the result: a
note marked `[clio: result_spilled]` with its size in tokens and characters, the file,
how to explore it (a script or a search rather than reading it whole, and the exact
`fs_read_file(path=..., offset=...)` that continues a text file), for a JSON result its
structure (keys, list lengths and item fields, `tools/result_outline.py`), and a short
sample of its first characters (`tools.spilled_sample_chars`, 2,000). The note's wording
is the reminder `clio.reminder.result_spilled` and its pieces. The stored evidence is never cut; the
transcript preview has its own bound (`limits.tool_result_chars`).

Tools that size their own result (`fs_read_file`, `fs_search_text`, the shell) fill the
same room and say how to continue. `tools.full_result` names tools whose whole result is
the point of the call (`load_skill`). `recall_context` uses a fixed size instead,
`tools.recall_result_chars` (16,000 characters), with the same file and note past it.

`fs_read_file` numbers lines from 1. If a line exceeds `fs.read_line_chars` or
cannot fit in one result, the page stops partway through that line, even at EOF.
For example, `continue with offset=3, char_offset=2000` resumes line 3 after
2,000 Unicode characters, not bytes. The skip applies only to that first line.
While `truncated` is true, pass `next_offset` as `offset` and, when present,
`next_char_offset` as `char_offset`. Omit `char_offset` when advancing to a new
line. The numbered text contains no synthetic cut marker.

---

## ARC Caching Integration

Tool results are cached in ARC with configurable TTL:

```python
from fastmcp import FastMCP, Depends

def get_arc():
    return ARCMemory()

@mcp.tool()
def analyze_dataset(filepath: str, dataset_name: str,
                    arc: ARCMemory = Depends(get_arc)) -> dict:
    """Analyze dataset with ARC caching."""
    # Check cache first
    cache_key = f"hdf5:analyze:{filepath}:{dataset_name}"
    cached = arc.get_cached_tool_result("hdf5", "analyze", {
        "filepath": filepath, "dataset_name": dataset_name
    })
    if cached:
        return cached

    # Execute analysis
    result = _do_analysis(filepath, dataset_name)

    # Cache for 1 hour
    arc.cache_tool_result("hdf5", "analyze", {
        "filepath": filepath, "dataset_name": dataset_name
    }, result, ttl_seconds=3600)

    return result
```

The `Depends(get_arc)` parameter is hidden from the LLM tool schema (it sees only `filepath` and `dataset_name`).

---

## Testing MCP Servers

### In-Memory Testing (No Subprocess)

```python
import pytest
from fastmcp import Client

@pytest.mark.asyncio
async def test_hdf5_list_datasets(tmp_path):
    # Create test HDF5 file
    import h5py
    filepath = str(tmp_path / "test.h5")
    with h5py.File(filepath, "w") as f:
        f.create_dataset("temperature", data=[1.0, 2.0, 3.0])
        f.create_dataset("pressure", data=[100, 200, 300])

    # Test server in-memory (no subprocess, no network)
    server = create_hdf5_server()
    async with Client(server) as client:
        result = await client.call_tool("list_datasets", {"filepath": filepath})
        assert "temperature" in result
        assert "pressure" in result

@pytest.mark.asyncio
async def test_hdf5_analyze_dataset(tmp_path):
    filepath = str(tmp_path / "test.h5")
    with h5py.File(filepath, "w") as f:
        f.create_dataset("data", data=np.random.rand(100, 100), compression="gzip")

    server = create_hdf5_server()
    async with Client(server) as client:
        result = await client.call_tool("analyze_dataset", {
            "filepath": filepath,
            "dataset_name": "data"
        })
        assert result["compression"] == "gzip"
        assert result["shape"] == [100, 100]
```

### Gateway Integration Testing

```python
@pytest.mark.asyncio
async def test_gateway_routing(tmp_path):
    # Create gateway with mounted servers
    gateway = create_gateway()

    async with Client(gateway) as client:
        # Test namespaced tool access
        tools = await client.list_tools()
        tool_names = [t.name for t in tools]
        assert "hdf5_list_datasets" in tool_names
        assert "analyze_file" in tool_names  # Gateway-level tool
```

---

## Transforms for Access Control

FastMCP transforms control which tools are exposed:

```python
from fastmcp.transforms import Enabled, Namespace

# Only expose read-only tools to unprivileged users
gateway.mount("/hdf5", hdf5_server, transforms=[
    Enabled(lambda tool: "optimize" not in tool.name)  # Read-only mode
])

# Full access for admin users
gateway.mount("/hdf5-admin", hdf5_server)  # All tools
```

---

## Server Deployment

### Development (In-Process)

```python
# Server runs in same process as agent (fastest for dev)
server = create_hdf5_server()
gateway.mount("/hdf5", server)
```

### Production (Streamable HTTP)

```python
# Server runs as standalone HTTP service
from fastmcp import FastMCP

server = create_hdf5_server()
server.run(transport="http", host="0.0.0.0", port=8001)

# Gateway connects via HTTP
gateway.mount("/hdf5", "http://hdf5-server:8001/mcp")
```

### HPC (stdio via uvx)

```bash
# Server runs via uvx launcher
uvx iowarp-mcps hdf5

# Gateway connects via stdio
gateway.mount("/hdf5", {"command": "uvx", "args": ["iowarp-mcps", "hdf5"]})
```

---

## Related Documentation

- [CLIO_AGENT_ARCHITECTURE.md](CLIO_AGENT_ARCHITECTURE.md) - System architecture
- [PLUGINS_AND_FLOWS.md](PLUGINS_AND_FLOWS.md) - Plugins, `mcp.json` servers, agents and flows
- [ai-docs/FASTMCP/](../ai-docs/FASTMCP/) - FastMCP reference material
- [ai-docs/DSPY/06_ADVANCED_PATTERNS.md](../ai-docs/DSPY/06_ADVANCED_PATTERNS.md) - DSPy tool integration
