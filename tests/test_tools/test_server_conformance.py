"""MCP 2026-07-28 conformance pins for CLIO's own FastMCP servers."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import pytest
from fastmcp import Client, FastMCP

from clio_agent.search.records import save_payload
from clio_agent.tools.gateway import build_gateway
from clio_agent.tools.mcp_result_text import result_to_text
from clio_agent.tools.mcp_results import call_tool_result_to_observer
from clio_agent.tools.servers.fs_server import fs_server
from clio_agent.tools.servers.shell_server import shell_server
from clio_agent.tools.tool_presentation import present_mcp_result

PROTOCOL_VERSION = "2026-07-28"
TASKS_EXTENSION = "io.modelcontextprotocol/tasks"

FS_ANNOTATIONS: dict[str, dict[str, bool]] = {
    "list_directory": {"readOnlyHint": True, "openWorldHint": False},
    "search_text": {"readOnlyHint": True, "openWorldHint": False},
    "glob": {"readOnlyHint": True, "openWorldHint": False},
    "read_file": {"readOnlyHint": True, "openWorldHint": False},
    "write_file": {
        "readOnlyHint": False,
        "destructiveHint": True,
        "openWorldHint": False,
    },
    "edit_file": {
        "readOnlyHint": False,
        "destructiveHint": True,
        "openWorldHint": False,
    },
    "git_commit": {
        "readOnlyHint": False,
        "destructiveHint": False,
        "openWorldHint": False,
    },
}
SHELL_ANNOTATIONS: dict[str, dict[str, bool]] = {
    "bash": {
        "readOnlyHint": False,
        "destructiveHint": True,
        "openWorldHint": True,
    }
}
GATEWAY_ANNOTATIONS: dict[str, dict[str, bool]] = {
    **{f"fs_{name}": hints for name, hints in FS_ANNOTATIONS.items()},
    **{f"shell_{name}": hints for name, hints in SHELL_ANNOTATIONS.items()},
    **{
        name: {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": True}
        for name in ("web_search", "web_fetch", "literature_search", "literature_lookup")
    },
}


def _gateway() -> FastMCP:
    """Build a fresh built-ins-only gateway for an isolated client session."""

    return build_gateway({})


SERVER_CASES: tuple[tuple[str, Callable[[], FastMCP], Mapping[str, Mapping[str, bool]]], ...] = (
    ("fs", lambda: fs_server, FS_ANNOTATIONS),
    ("shell", lambda: shell_server, SHELL_ANNOTATIONS),
    ("gateway", _gateway, GATEWAY_ANNOTATIONS),
)


@pytest.mark.asyncio
@pytest.mark.parametrize(("name", "server_factory", "_annotations"), SERVER_CASES)
async def test_servers_negotiate_2026_07_28_and_answer_discover(
    name: str,
    server_factory: Callable[[], FastMCP],
    _annotations: Mapping[str, Mapping[str, bool]],
) -> None:
    """Each server negotiates the modern era and exposes discovery metadata."""

    async with Client(server_factory(), cache=False) as client:
        assert client.protocol_version == PROTOCOL_VERSION, name
        assert client.server_info is not None, name
        assert client.server_info.name, name
        assert client.server_capabilities is not None, name
        assert client.server_capabilities.tools is not None, name


@pytest.mark.asyncio
@pytest.mark.parametrize(("name", "server_factory", "expected_annotations"), SERVER_CASES)
async def test_declared_tools_expose_annotations_and_snake_case_input_schema(
    name: str,
    server_factory: Callable[[], FastMCP],
    expected_annotations: Mapping[str, Mapping[str, bool]],
) -> None:
    """Every declared tool retains annotations and ``input_schema``."""

    async with Client(server_factory(), cache=False) as client:
        tools = {tool.name: tool for tool in await client.list_tools()}

    assert set(tools) == set(expected_annotations), name
    for tool_name, expected_hints in expected_annotations.items():
        tool = tools[tool_name]
        assert tool.input_schema, tool_name
        assert tool.input_schema["type"] == "object", tool_name
        assert tool.annotations is not None, tool_name
        annotations = tool.annotations.model_dump(by_alias=True, exclude_none=True)
        title = annotations.pop("title", None)
        assert isinstance(title, str) and title.strip(), tool_name
        assert annotations == expected_hints, tool_name


@pytest.mark.asyncio
@pytest.mark.parametrize(("name", "server_factory", "_annotations"), SERVER_CASES)
async def test_servers_keep_tasks_off(
    name: str,
    server_factory: Callable[[], FastMCP],
    _annotations: Mapping[str, Mapping[str, bool]],
) -> None:
    """CLIO servers leave durable tasks to the relay and do not advertise them."""

    async with Client(server_factory(), cache=False) as client:
        capabilities = client.server_capabilities
        assert capabilities is not None, name
        assert capabilities.tasks is None, name
        assert TASKS_EXTENSION not in (capabilities.extensions or {}), name
        advertised = capabilities.model_dump(mode="json", by_alias=True, exclude_none=True)
        assert TASKS_EXTENSION not in str(advertised), name


@pytest.mark.asyncio
async def test_structured_tool_results_use_modern_envelopes(tmp_path: Path) -> None:
    """Structured calls expose both content views and complete synchronously."""

    sample = tmp_path / "sample.txt"
    sample.write_text("hello", encoding="utf-8")
    calls: tuple[tuple[FastMCP, str, dict[str, Any]], ...] = (
        (fs_server, "read_file", {"path": str(sample)}),
        (shell_server, "bash", {"command": ""}),
        (_gateway(), "fs_read_file", {"path": str(sample)}),
    )

    for server, tool_name, arguments in calls:
        async with Client(server, cache=False) as client:
            result = await client.call_tool(tool_name, arguments)

        assert result.is_error is False, tool_name
        assert result.content, tool_name
        assert result.structured_content is not None, tool_name
        assert result.data == result.structured_content, tool_name


@pytest.mark.asyncio
async def test_search_payload_path_round_trips_through_gateway(tmp_path: Path) -> None:
    """A deep tool-output path must be usable as returned, without Windows I/O prefixes."""
    directory = (
        tmp_path.resolve() / ("workspace-" * 12) / "tool-output" / ("session-" * 15) / "search"
    )
    path = save_payload("search", "keenable", {"full": "retained excerpt"}, directory=directory)
    assert Path(path).parent == directory

    async with Client(_gateway(), cache=False) as client:
        listing = await client.call_tool("fs_list_directory", {"path": str(directory)})
        assert Path(listing.data["path"]) == directory
        (entry,) = listing.data["entries"]
        assert Path(entry["path"]) == Path(path)
        result = await client.call_tool("fs_read_file", {"path": entry["path"]})

    assert Path(result.data["path"]) == Path(path)
    assert "retained excerpt" in result_to_text(result)


@pytest.mark.asyncio
async def test_gateway_read_resumes_inside_unicode_lines(tmp_path: Path) -> None:
    """The model and the transcript can follow a partial line through the last character."""
    path = tmp_path / "report.txt"
    lines = ["heading", "雪🌊\t" * 1_700, "ordinary", "final " * 850 + "end"]
    path.write_text("\n".join(lines), encoding="utf-8")
    seen = [""] * len(lines)
    args: dict[str, Any] = {"path": str(path), "offset": 1, "limit": 2}
    async with Client(_gateway(), cache=False) as client:
        while True:
            result = await client.call_tool("fs_read_file", args)
            row = result.structured_content
            assert row is not None
            header, *body = result_to_text(result).split("\n")
            view = present_mcp_result("fs_read_file", args, call_tool_result_to_observer(result))
            shown = next(block["text"] for block in view["blocks"] if block["id"] == "file")
            assert shown == "\n".join(line.split("\t", 1)[1] for line in body)
            for line in body:
                number, text = line.split("\t", 1)
                seen[int(number) - 1] += text
            if not row["truncated"]:
                assert row["next_offset"] is None
                break
            offset, skip = row["next_offset"], row.get("next_char_offset", 0)
            assert (offset, skip) > (args["offset"], args.get("char_offset", 0))
            assert f"offset={offset}" in header
            if skip:
                assert f"char_offset={skip}" in header
            args.update(offset=offset, char_offset=skip)

    assert seen == lines


@pytest.mark.asyncio
async def test_legacy_client_round_trips_gateway_tool(tmp_path: Path) -> None:
    """The modern gateway still accepts the legacy initialize handshake."""

    sample = tmp_path / "legacy.txt"
    sample.write_text("legacy", encoding="utf-8")

    async with Client(_gateway(), mode="legacy", cache=False) as client:
        result = await client.call_tool("fs_read_file", {"path": str(sample)})

        assert client.protocol_version == "2025-11-25"
        assert result.data["total_lines"] == 1
        assert result_to_text(result).endswith("1\tlegacy")
        assert result.is_error is False
