"""Document runtime and bounded preparation tools declared by the default agent."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from clio.runtime import Runtime
from clio_agent.runtime import document_helper, managed_runtimes, trace
from clio_agent.runtime.document_helper_contract import DocumentHelperError
from clio_agent.runtime.document_runtime import (
    DocumentRuntimeError,
    inspect_execution_runtime,
    inspect_python_imports,
    prepare_checked_runtime,
    prepare_document_runtime,
    run_document_action,
)
from clio_agent.tools.execution import get_active_tool_workspace_root
from clio_agent.tools.file_policy import FileAccessPolicy
from clio_agent.tools.result_errors import ToolFailure


def _workspace() -> Path:
    raw = get_active_tool_workspace_root().strip()
    if not raw:
        raise ValueError("Document tools require an active workspace")
    return Path(raw).resolve(strict=True)


def _show_progress(message: str) -> None:
    """Show what a document tool waits for on its row."""
    from clio_agent.gact.agents.tool_progress import report_tool_progress  # noqa: PLC0415

    report_tool_progress(message)


def _packages_not_ready() -> dict[str, Any] | None:
    """Wait for the document packages; the typed answer when they are not ready, else ``None``."""
    return managed_runtimes.wait(Runtime.documents)


def _is_workspace_document(source: Path, root: Path) -> bool:
    """Whether ``source`` is a workspace file, an uploaded input or CLIO's own tool output.

    Attachments are materialized under the workspace's state ``inputs/`` folder, and
    the tools' own outputs (fetched documents, spilled output) under its
    ``tool-output/`` folder. Both sit outside the project root but belong to this
    workspace all the same.
    """
    if source.is_relative_to(root):
        return True
    from clio_agent import paths  # noqa: PLC0415
    from clio_agent.gact.resource_materialization import MANAGED_INPUT_DIRECTORY  # noqa: PLC0415
    from clio_agent.tools.servers.shell_spill_store import SPILL_DIRNAME  # noqa: PLC0415

    try:
        state = paths.workspace_state_dir(root)
        owned = [(state / folder).resolve() for folder in (MANAGED_INPUT_DIRECTORY, SPILL_DIRNAME)]
    except (OSError, paths.HomeDirectoryUnavailable):
        return False
    return any(source.is_relative_to(folder) for folder in owned)


def _session_skill_folders() -> dict[str, str]:
    """The folders of the skills the session's plugins provide (scripts live there)."""

    from clio_agent.gact import context as _ctx  # noqa: PLC0415
    from clio_agent.gact.agents.resolution import (  # noqa: PLC0415
        SessionAgentUnavailable,
        session_resolution,
    )

    app, session_id = _ctx.active_app(), _ctx.active_session_id()
    if app is None or not session_id:
        return {}
    try:
        resolution = session_resolution(app, session_id)
    except SessionAgentUnavailable:
        return {}
    return {row["id"]: str(Path(row["path"]).parent) for row in resolution.skills}


def build_prepare_document_runtime_tool(*, execution: bool = False) -> Any:
    """Build the runtime-preparation tool with execution-host inventory."""
    from clio_agent.gact.agents.tool_instrumentation import native_tool

    def prepare_runtime(required_imports: list[str] | None = None) -> dict[str, Any]:
        """Resolve Clio's executable paths, current packages and workspace.

        Resolve the managed tools when a standalone script needs executable paths
        or an explicit import check. This is not required before every shell call
        or turn. Use a project's own environment for project work.
        Use returned commands for standalone scripts; preserve project-owned
        dependency environments. Execution inspection uses the current Clio
        interpreter and existing tools; it never installs or repairs dependencies.
        Document preparation separately provisions its locked package stack.
        The package list covers the document catalog and is not exhaustive for
        the execution host. Pass required_imports to check the modules your
        standalone script will import before running it. For one-off missing
        modules, use uv run --no-project --with; for lasting Python, npm, or
        browser packages needed across turns, use manage_runtime_package.
        """
        imports = required_imports or []
        if not execution and (busy := _packages_not_ready()) is not None:
            return busy  # typed: the turn was stopped, or their installation failed
        try:
            runtime = (
                inspect_execution_runtime(_workspace())
                if execution
                else prepare_document_runtime(_workspace(), progress=_show_progress)
            )
        except DocumentRuntimeError as exc:
            if execution:
                raise
            from clio_agent.runtime.package_preparation import (
                AGENT_REPAIR_ACTION,
                REPAIR_COMMAND,
            )

            return {
                "status": "failed",
                "error": str(exc),
                "issue": f"Document runtime is broken and could not be prepared: {exc}",
                "repair": AGENT_REPAIR_ACTION,
                "repair_command": REPAIR_COMMAND,
            }
        if execution:
            # Execution discovery probes live packages and tools without
            # launching converters or opening fonts. Document preparation
            # owns that separate, explicitly requested inventory.
            # Keep document-specific fields out of the execution response.
            runtime = {
                key: value
                for key, value in runtime.items()
                if key not in {"font_files", "shell_environment"}
            }
            runtime["document_guidance"] = (
                "Converters and fonts are not checked by execution discovery. "
                "Use prepare_document_runtime for current document capabilities and fonts."
            )
        if not execution:
            runtime["skills"] = _session_skill_folders()
        runtime["dependency_guidance"] = (
            "Package entries report current versions and their verification method. "
            "Imported entries and successful required_imports checks verify actual imports. "
            "For one-off missing task dependencies, use uv run --no-project --python with the "
            "returned interpreter and explicit --with distribution options before python. "
            "For lasting Python, npm, or Chromium packages that should persist across turns "
            "and resyncs, call manage_runtime_package instead of mutating the venv directly."
        )
        if imports:
            checks = inspect_python_imports(Path(runtime["python"]), imports)
            runtime["required_imports"] = checks
            if any(check["status"] != "ready" for check in checks.values()):
                runtime["status"] = "missing_dependencies"
        return runtime

    inventory_description = (
        "Read current package versions and discover modules without importing every package. "
        "This inspection never installs dependencies or creates a document environment. "
        "required_imports performs real import checks. Converter and font probes are omitted: "
        "use prepare_document_runtime for the complete document inventory.\n\n"
        if execution
        else "Import-check the managed document packages and inspect current converters and fonts. "
        "required_imports can check additional modules needed by the task.\n\n"
    )
    return native_tool(
        prepare_runtime,
        name="prepare_execution_runtime" if execution else "prepare_document_runtime",
        domain="workspace",
        title="Get execution environment" if execution else "Prepare document tools",
        desc=inventory_description + (prepare_runtime.__doc__ or ""),
        args={
            "required_imports": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Optional Python module names to verify in the selected interpreter.",
            }
        },
        presentation="runtime_inventory",
    )


def build_prepare_execution_runtime_tool() -> Any:
    """Expose managed execution separately from document authoring guidance."""
    return build_prepare_document_runtime_tool(execution=True)


def _modernized(source: Path, root: Path) -> dict[str, Any]:
    """The answer to ``action="modernize"``: the new file, or why there is none."""
    from clio_agent.gact import context  # noqa: PLC0415
    from clio_agent.gact.documents import modern_copy  # noqa: PLC0415

    try:
        # Of the document packages, the documents helper needs only their Node.js.
        if not document_helper.ready() and (busy := _packages_not_ready()) is not None:
            return busy
        made = modern_copy.copy_for_agent(
            context.active_app(), context.active_session_id() or "", source, root
        )
    except DocumentHelperError as exc:
        return ToolFailure({"status": "failed", "reason": exc.reason.value, "error": str(exc)})
    except modern_copy.ModernCopyError as exc:
        return ToolFailure({"status": "failed", "reason": exc.reason, "error": str(exc)})
    return {"status": "complete", "action": "modernize", **made.to_json()}


def build_prepare_document_tool() -> Any:
    """Build bounded extraction, rendering and spreadsheet-recalculation access."""
    from clio_agent.gact.agents.tool_instrumentation import native_tool

    def prepare_document(
        path: str,
        action: str = "inspect",
        pages: str = "",
        sheet: str = "",
        cell_range: str = "",
        dpi: int = 120,
        width: int = 0,
    ) -> dict[str, Any]:
        """Inspect or render a workspace document, recalculate a copy of a workbook, or make a
        modern copy of an old or OpenDocument file.

        Source files remain unchanged. Read the returned manifest and bounded content
        derivative. Rendering draws Office files, PDF, LaTeX and Markdown as pages: full
        PNG pages and labelled six-page contact sheets. An .html page is pictured
        whole as a screen shows it, from its top to its end, in pieces of 1500 pixels,
        1280 wide or as wide as width says; its printed form is the pdf. Inspect the overviews for consistency and full pages for fine detail
        with view_image or view_pdf; rendering alone does not perform visual review.
        A .tex file is the paper's main one, built with the files beside it; its
        problems come with the pages, or in their place when no PDF was made.
        Long documents require pages such as '1-5,8'. A sheet of a workbook draws the
        pages of that sheet, and a cell_range such as 'A1:D20' that part of it; inspecting
        a large workbook requires both.
        Recalculation checks cached formulas and errors, not business correctness.
        modernize makes a .docx, .xlsx or .pptx beside a file, with its pages, styles and
        objects, and returns the path of that new file. It is how an old .doc, .xls or .ppt is
        changed, which CLIO only reads. An .rtf, .odt, .ods or .odp can be changed as it is,
        and gets such a copy when the person wants to go on in Word, Excel, PowerPoint or the
        editor. not_carried_over lists what of this file is not in the copy; it is empty when
        nothing is missing.
        """
        if action not in {"inspect", "render", "recalculate", "modernize"}:
            raise ValueError("action must be inspect, render, recalculate or modernize")
        if not 72 <= dpi <= 200:
            raise ValueError("dpi must be between 72 and 200")
        root = _workspace()
        requested = Path(path)
        candidate = requested if requested.is_absolute() else root / requested
        source = FileAccessPolicy.from_env().validate_read(
            str(candidate), field="path", loads_whole_file=True
        )
        if not _is_workspace_document(source, root):
            raise ValueError("Document must be inside the active workspace")
        if action == "modernize":
            return _modernized(source, root)
        from clio_agent.gact.documents import agent_render  # noqa: PLC0415 - lazy

        refusal = agent_render.refused_selection(
            source, action, sheet=sheet, cell_range=cell_range, width=width
        )
        if refusal is not None:
            return ToolFailure(refusal)
        drawn = action == "render"
        if (busy := _packages_not_ready()) is not None:
            return busy  # typed: the turn was stopped, or their installation failed
        if drawn and (busy := agent_render.not_ready(source)) is not None:
            return busy
        convert = (
            agent_render.conversion_of(
                source, root, sheet=sheet, cell_range=cell_range, width=width
            )
            if drawn
            else None
        )
        options = [
            "--pages",
            pages,
            "--sheet",
            sheet,
            "--cell-range",
            cell_range,
            "--dpi",
            str(dpi),
        ]
        runtime = prepare_checked_runtime(root, progress=_show_progress)
        try:
            result = run_document_action(
                runtime, action, source, options, cwd=root, convert=convert
            )
        except DocumentRuntimeError as exc:
            if runtime["inventory_scope"] == "documents":  # its packages were all just checked
                raise
            # A package can be damaged where the light check does not look.
            trace.event("PACKAGES", "document packages checked again cause=%s", str(exc)[-300:])
            runtime = prepare_document_runtime(root, progress=_show_progress)
            result = run_document_action(
                runtime, action, source, options, cwd=root, convert=convert
            )
        return ToolFailure(result) if result.get("error") else result

    return native_tool(
        prepare_document,
        name="prepare_document",
        domain="workspace",
        title="Prepare document",
        desc=prepare_document.__doc__,
        args={
            "path": {
                "type": "string",
                "description": "Path to an existing workspace document, an attachment's "
                "working copy, or a file a CLIO tool saved (such as a fetched PDF).",
            },
            "action": {
                "type": "string",
                "enum": ["inspect", "render", "recalculate", "modernize"],
                "default": "inspect",
            },
            "pages": {
                "type": "string",
                "default": "",
                "description": "1-based pages, slides or pieces of an .html page, at most 40; "
                "page_count says how many there are.",
            },
            "sheet": {
                "type": "string",
                "default": "",
                "description": "Workbooks: the sheet to read or draw.",
            },
            "cell_range": {
                "type": "string",
                "default": "",
                "description": ".xlsx and .xlsm: one rectangle of the sheet, such as A1:D20.",
            },
            "dpi": {"type": "integer", "minimum": 72, "maximum": 200, "default": 120},
            "width": {
                "type": "integer",
                "default": 0,
                "description": ".html only: the window's width in pixels; a phone is 390.",
            },
        },
        presentation="document_inspection",
    )
