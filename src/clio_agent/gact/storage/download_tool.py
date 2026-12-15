"""Agent downloads through the existing approved, storage-owned transfer path."""

from __future__ import annotations

from typing import Any

from clio_agent.gact.agents.tool_instrumentation import native_tool


def build_connected_data_download_tool() -> Any:
    """Declare the native transfer without introducing a storage scheduler."""

    async def download(source_id: str, paths: list[str] | None = None) -> dict[str, Any]:
        from clio_agent.gact.builtin_boundary import submit_native_tool

        payload: dict[str, Any] = {"source_id": source_id}
        if paths is not None:
            payload["paths"] = paths
        return await submit_native_tool("connected_data_download", payload)

    return native_tool(
        download,
        name="connected_data_download",
        args={
            "source_id": {"type": "string"},
            "paths": {
                "anyOf": [
                    {"type": "array", "items": {"type": "string"}, "minItems": 1},
                    {"type": "null"},
                ],
                "description": (
                    "Optional relative paths to download. Omit to download all approved "
                    "files in the source."
                ),
            },
        },
        desc=(
            "Download approved source files (omit paths to stage the whole source, or pass "
            "relative paths) and immediately return a durable Download task handle. Multiple "
            "datasets can be submitted in parallel; use observe_tasks/wait_tasks to follow "
            "them and cancel_tasks to cancel. Completion wakes eligible idle agents and "
            "reports local_path on the host's storage root."
        ),
        presentation="tasks",
        domain="resources",
        title="Download source files",
    )
