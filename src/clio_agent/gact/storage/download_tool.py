"""Agent downloads through the existing approved, storage-owned transfer path."""

from __future__ import annotations

from typing import Any

from clio_agent.gact.agents.tool_instrumentation import native_tool


def build_connected_data_download_tool() -> Any:
    """Declare the native transfer without introducing a storage scheduler."""

    async def download(
        source_id: str,
        paths: list[str] | None = None,
        site: str | None = None,
        destination_path: str | None = None,
    ) -> dict[str, Any]:
        from clio_agent.gact.builtin_boundary import submit_native_tool

        payload: dict[str, Any] = {"source_id": source_id}
        if paths is not None:
            payload["paths"] = paths
        if site is not None:
            payload["site"] = site
        if destination_path is not None:
            payload["destination_path"] = destination_path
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
            "site": {
                "anyOf": [{"type": "string", "minLength": 1}, {"type": "null"}],
                "description": (
                    "Optional relay compute site id (from relay's describe). When set, "
                    "stages approved remote files directly onto that site via relay's "
                    "files(op='fetch') without downloading bytes through this machine."
                ),
            },
            "destination_path": {
                "anyOf": [{"type": "string", "minLength": 1}, {"type": "null"}],
                "description": (
                    "Optional path on the relay site (absolute, ~/..., or relative to "
                    "relay's work directory) when site is set. Defaults to staged/<source_id>."
                ),
            },
        },
        desc=(
            "Download approved source files (omit paths to stage the whole source, or pass "
            "relative paths) and immediately return a durable Download task handle. Pass "
            "site (and optional destination_path) to stage remote Globus or NDP files "
            "directly onto a relay compute site through relay's files(op='fetch') so data "
            "never transits this machine. Multiple datasets can be submitted in parallel; "
            "use observe_tasks/wait_tasks to follow them and cancel_tasks to cancel."
        ),
        presentation="tasks",
        domain="resources",
        title="Download source files",
    )
