"""Explicit external-file consumption contracts for artifact provenance."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from clio_agent.tools.file_policy import _is_relative_to
from clio_agent.tools.tool_path_contract import (
    ACCESS_READ,
    MACHINE_LOCAL,
    argument_value,
    declared_args,
)

logger = logging.getLogger(__name__)

ExternalReaderExtractor = Callable[[Mapping[str, Any]], frozenset[str]]


def _static_reader_args(fields: frozenset[str]) -> ExternalReaderExtractor:
    return lambda _args: fields


def _browser_act_reader_args(args: Mapping[str, Any]) -> frozenset[str]:
    if str(args.get("action") or "").strip().lower() == "upload":
        return frozenset({"value"})
    return frozenset()


def _latex_locate_reader_args(args: Mapping[str, Any]) -> frozenset[str]:
    raw_file = args.get("file")
    if isinstance(raw_file, str) and raw_file.strip():
        return frozenset({"entry", "file"})
    return frozenset({"entry"})


# External paths are weaker evidence than contained, hashed workspace inputs.
# Only arguments whose exact tool contract consumes file bytes belong here.
_EXTERNAL_FILE_INPUT_ARGS: dict[str, frozenset[str]] = {
    "fs_read_file": frozenset({"path"}),
    "fs_edit_file": frozenset({"path"}),
    "view_image": frozenset({"path"}),
    "view_pdf": frozenset({"path"}),
    "prepare_document": frozenset({"path"}),
    "latex_build": frozenset({"entry"}),
    "latex_outline": frozenset({"entry"}),
    "latex_locate": frozenset({"entry"}),
    "pandas_load_data": frozenset({"file_path"}),
    "pandas_statistical_summary": frozenset({"file_path"}),
    "pandas_correlation_analysis": frozenset({"file_path"}),
    "pandas_hypothesis_testing": frozenset({"file_path"}),
    "pandas_handle_missing_data": frozenset({"file_path"}),
    "pandas_clean_data": frozenset({"file_path"}),
    "pandas_groupby_operations": frozenset({"file_path"}),
    "pandas_merge_datasets": frozenset({"left_file", "right_file"}),
    "pandas_pivot_table": frozenset({"file_path"}),
    "pandas_time_series_operations": frozenset({"file_path"}),
    "pandas_validate_data": frozenset({"file_path"}),
    "pandas_filter_data": frozenset({"file_path"}),
    "pandas_optimize_memory": frozenset({"file_path"}),
    "pandas_profile_data": frozenset({"file_path"}),
    "pandas_profile_csv": frozenset({"data_path"}),
    "geo_render_feature_map": frozenset({"data_path"}),
    "geo_points_in_polygons": frozenset({"points_path", "polygons_path"}),
    "geo_bounding_box": frozenset({"data_path"}),
    "geo_filter_points_by_radius": frozenset({"data_path"}),
    "plot_line_plot": frozenset({"file_path"}),
    "plot_bar_plot": frozenset({"file_path"}),
    "plot_scatter_plot": frozenset({"file_path"}),
    "plot_histogram_plot": frozenset({"file_path"}),
    "plot_heatmap_plot": frozenset({"file_path"}),
    "plot_data_info": frozenset({"file_path"}),
}

_KNOWN_EXTERNAL_READERS: dict[str, ExternalReaderExtractor] = {
    **{name: _static_reader_args(fields) for name, fields in _EXTERNAL_FILE_INPUT_ARGS.items()},
    "browser_act": _browser_act_reader_args,
    "latex_locate": _latex_locate_reader_args,
}

_NON_CONSUMING_PATH_TOOLS = frozenset(
    {
        "fs_write_file",
        "fs_list_directory",
        "fs_search_text",
        "fs_glob",
        "fs_git_commit",
        "show_in_workbench",
        # Their ``path`` is a JSON Pointer into the widget, not a file.
        "update_a2ui_components",
        "update_a2ui_data_model",
        "connected_data_open",
        "connected_data_write",
        "knowledge_open",
        "knowledge_related",
        "knowledge_create",
        "knowledge_edit",
        "ndp_list_organizations",
        "ndp_search_datasets",
        "ndp_get_dataset_details",
        "ndp_stage_resource",
    }
)
_NON_WRITING_FILE_CONSUMERS = frozenset(
    {
        "fs_read_file",
        "view_image",
        "view_pdf",
        "browser_act",
        "pandas_load_data",
        "pandas_statistical_summary",
        "pandas_correlation_analysis",
        "pandas_hypothesis_testing",
        "pandas_groupby_operations",
        "pandas_pivot_table",
        "pandas_time_series_operations",
        "pandas_validate_data",
        "pandas_optimize_memory",
        "pandas_profile_data",
        "pandas_profile_csv",
        "geo_bounding_box",
        "geo_filter_points_by_radius",
        "plot_data_info",
    }
)
_PATH_SCHEMA_ARG_NAMES = frozenset(
    {
        "path",
        "filepath",
        "file_path",
        "data_path",
        "input_path",
        "source_path",
        "left_file",
        "right_file",
        "points_path",
        "polygons_path",
    }
)


def external_file_input_args(tool_name: str, args: Mapping[str, Any]) -> frozenset[str]:
    """Return file-consuming argument names for an exact tool contract.

    The contract is CLIO's own table for its tools, plus the arguments the called tool's
    server declared as ``local`` ``read`` paths in its definition's ``_meta``
    (:mod:`clio_agent.tools.tool_path_contract`), as they apply to the call with ``args``.
    A path the server declared on another machine, or that this call puts there through
    ``remote_when_set``, is never a local input
    (:mod:`clio_agent.gact.artifacts.declared_path_edges`).
    """

    extractor = _KNOWN_EXTERNAL_READERS.get(tool_name)
    known = (
        extractor(args)
        if extractor is not None
        else _EXTERNAL_FILE_INPUT_ARGS.get(tool_name, frozenset())
    )
    declared = declared_args(tool_name, args, machine=MACHINE_LOCAL, access=ACCESS_READ)
    return known | declared


def declared_consumed_file_paths(tool_name: str, args: Mapping[str, Any]) -> set[str]:
    """Return normalized absolute paths declared as consumed by a tool."""

    paths: set[str] = set()
    for arg_name in external_file_input_args(tool_name, args):
        value = argument_value(args, arg_name)
        values = value if isinstance(value, (list, tuple)) else (value,)
        for raw in values:
            if not isinstance(raw, str) or not raw.strip():
                continue
            candidate = Path(raw)
            if not candidate.is_absolute():
                continue
            try:
                paths.add(str(candidate.expanduser().resolve(strict=False)))
            except (OSError, ValueError):
                continue
    return paths


def is_non_writing_file_consumer(tool_name: str) -> bool:
    """Return whether the consumer contract does not write file outputs."""

    return tool_name in _NON_WRITING_FILE_CONSUMERS


def is_known_non_consuming_path_tool(tool_name: str) -> bool:
    """Return whether path-shaped arguments are known not to consume bytes."""

    return tool_name in _NON_CONSUMING_PATH_TOOLS


def is_path_schema_arg(arg_name: str) -> bool:
    """Return whether an argument name represents a filesystem path."""

    return arg_name in _PATH_SCHEMA_ARG_NAMES


def consumed_input_echo(
    channel: str,
    root: Path | None,
    path: Path,
    tool_name: str,
    label: str,
    raw_path: str,
    consumed_paths: set[str],
) -> bool:
    """Return and record when a declared result only echoes an external input."""

    try:
        normalized = str(path.expanduser().resolve(strict=False))
    except (OSError, ValueError):
        normalized = str(path)
    outside = root is not None and not _is_relative_to(Path(normalized), root)
    detected = (
        channel == "result"
        and outside
        and normalized in consumed_paths
        and is_non_writing_file_consumer(tool_name)
    )
    if detected:
        logger.info(
            "artifact mint skipped reason=consumed_input_echo tool=%s %s=%s path=%s",
            tool_name,
            channel,
            label,
            raw_path,
        )
    return detected
