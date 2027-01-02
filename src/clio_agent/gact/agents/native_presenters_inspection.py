"""Readable observations for native tools that return inventories and receipts."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import PureWindowsPath
from typing import Any

from clio_agent.gact.agents.native_presenters_latex import problem_blocks


def _text(key: str, label: str, value: Any) -> dict[str, Any]:
    return {"id": key, "type": "text", "label": label, "text": str(value)}


def _facts(
    key: str, label: str, row: Mapping[str, Any], fields: Mapping[str, str]
) -> dict[str, Any]:
    return _text(
        key,
        label,
        "\n".join(
            f"{name}: {row[field]}"
            for field, name in fields.items()
            if row.get(field) is not None and row[field] != ""
        ),
    )


def _link(key: str, target: str, uri: str, label: str) -> dict[str, Any]:
    return {"id": key, "type": "link", "target": target, "uri": uri, "label": label}


def _issue_location(issue: Mapping[str, Any]) -> str:
    """Name where a workbook issue is, for example ``Sheet1, cell B3``."""
    part, cell = str(issue.get("part") or ""), str(issue.get("cell") or "")
    return ", ".join(filter(None, (part, f"cell {cell}" if cell else ""))) or "Workbook"


def _view(
    summary: str, blocks: list[dict[str, Any]], row: Mapping[str, Any], **header: Any
) -> dict[str, Any]:
    error = row.get("error")
    refused = row.get("ok") is False or row.get("status") == "failed" or bool(error)
    if refused:
        reason = error.get("message", "") if isinstance(error, Mapping) else error
        reason = (
            reason or row.get("detail") or row.get("reason") or "The operation did not complete."
        )
        blocks.append({**_text("failure", "Operation failed", reason), "severity": "error"})
        if row.get("hint"):
            blocks.append(_text("hint", "Next step", row["hint"]))
        header["status"] = "failed"
        summary = "Operation unsuccessful"
    elif not row:
        summary = "Result unavailable"
        blocks.append(
            {
                **_text("missing", "Result", "No structured result was recorded."),
                "severity": "warning",
            }
        )
        header["status"] = "degraded"
    return {"summary": summary, "blocks": blocks, **header}


def runtime_inventory(args: Mapping[str, Any], row: Mapping[str, Any]) -> dict[str, Any]:
    """Expose actual interpreter versions, requested imports and unavailable capabilities."""
    blocks = [
        _facts(
            "runtime",
            "Execution environment",
            row,
            {
                "os": "Operating system",
                "architecture": "Architecture",
                "python_version": "Python",
                "node_version": "Node.js",
            },
        )
    ]
    requested = args.get("required_imports") or []
    if requested:
        blocks.append(_text("requested", "Requested modules", ", ".join(requested)))
    checks = row.get("required_imports") or {}
    missing = []
    for module, check in checks.items():
        if isinstance(check, Mapping):
            state = str(check.get("status") or "unknown")
            if state != "ready":
                missing.append(module)
            blocks.append(
                _text(
                    f"module-{module}",
                    module,
                    ": ".join(
                        filter(None, [state, str(check.get("detail") or check.get("error") or "")])
                    ),
                )
            )
    for field, label in (
        ("python", "Python interpreter"),
        ("node", "Node.js executable"),
        ("output_directory", "Analysis output directory"),
    ):
        if row.get(field):
            blocks.append(_text(field, label, row[field]))
    if row.get("capabilities"):
        blocks.append(
            _text(
                "capabilities",
                "Document capabilities",
                "\n".join(
                    f"{name.replace('_', ' ')}: {state}"
                    for name, state in row["capabilities"].items()
                ),
            )
        )
    packages = row.get("packages") or {}
    if packages:
        blocks.append(
            _text(
                "packages",
                "Managed Python packages",
                "\n".join(
                    f"{name} {package.get('version', '')} ({str(package.get('verification', 'unverified')).replace('_', ' ')})"
                    for name, package in packages.items()
                    if isinstance(package, Mapping)
                ),
            )
        )
    summary = (
        f"{len(missing)} requested {'module' if len(missing) == 1 else 'modules'} unavailable"
        if missing
        else "Execution environment ready"
        if row.get("status") == "ready"
        else str(row.get("status") or "Environment inspected")
    )
    return _view(summary, blocks, row, **({"status": "degraded"} if missing else {}))


#: The sheets or slides a line names before it only counts them; the result has them all.
_NAMED_PLACES = 8


def _loss_line(item: Mapping[str, Any]) -> str:
    """One thing a modern copy lacks, and the sheets or slides it was on."""
    message = str(item.get("message") or item.get("kind") or "")
    places, unit = item.get("places") or [], item.get("unit")
    if not places:
        return message[:1].upper() + message[1:]
    noun = f"{unit}{'' if len(places) == 1 else 's'}"
    named = ", ".join(map(str, places))
    where = f"{noun} {named}" if len(places) <= _NAMED_PLACES else f"on {len(places)} {noun}"
    return f"{message[:1].upper()}{message[1:]} ({where})"


def _modern_copy(args: Mapping[str, Any], row: Mapping[str, Any]) -> dict[str, Any]:
    """The old file, the new one, and what of the old one is not in it."""
    path = str(args.get("path") or "")
    blocks = [_link("document", "file", path, PureWindowsPath(path).name)] if path else []
    made = str(row.get("path") or "")
    lost = [item for item in row.get("not_carried_over") or [] if isinstance(item, Mapping)]
    if made:
        blocks.append(_link("copy", "file", made, PureWindowsPath(made).name))
    if lost:
        text = "\n".join(_loss_line(item) for item in lost)
        blocks.append(_text("not-carried-over", "Not carried over", text))
    elif made:
        blocks.append(_text("not-carried-over", "Not carried over", "Nothing is missing."))
    return _view(
        PureWindowsPath(made).name or "No copy was made",
        blocks,
        row,
        action="Make a modern copy",
        subject="document" if path else None,
    )


#: No more pages than this are shown each by itself: more are read on their overviews.
_SHOWN_ALONE = 2


def _drawn_pages(row: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The pictures a render made: each page of a few, and of more the overviews of six."""
    from clio_agent.gact.agents.native_presenters_workspace_file import (  # noqa: PLC0415
        viewed_file_block,
    )

    images = [item for item in row.get("images") or [] if isinstance(item, Mapping)]
    overviews = [item for item in row.get("contact_sheets") or [] if isinstance(item, Mapping)]
    noun = "Part" if row.get("screen") else "Page"
    blocks = []
    for index, item in enumerate(images if len(images) <= _SHOWN_ALONE else overviews):
        numbers = item.get("pages") or [item.get("page")]
        # The run's folder is in the workspace, from which the app reads a file.
        _, found, inside = str(item.get("path") or "").replace("\\", "/").rpartition("/.tmp/")
        block = viewed_file_block(
            {**item, "path": f".tmp/{inside}" if found else "", "media_type": "image/png"},
            f"drawn-{index}",
        )
        if block is None:
            continue
        first, last = numbers[0], numbers[-1]
        block.pop("pages", None)
        block["label"] = f"{noun} {first}" if first == last else f"{noun}s {first} to {last}"
        blocks.append(block)
    return blocks


def document_inspection(args: Mapping[str, Any], row: Mapping[str, Any]) -> dict[str, Any]:
    """Name the document, requested selection and actual retained derivatives."""
    if args.get("action") == "modernize":
        return _modern_copy(args, row)
    action = {
        "inspect": "Inspect document",
        "render": "Render document",
        "recalculate": "Recalculate workbook",
    }.get(str(args.get("action") or "inspect"), "Prepare document")
    path = str(args.get("path") or "")
    blocks = [_link("document", "file", path, PureWindowsPath(path).name)] if path else []
    selection = _facts(
        "selection",
        "Selection",
        args,
        {
            "pages": "Pages",
            "sheet": "Sheet",
            "cell_range": "Cells",
        },
    )
    if selection["text"] and str(args.get("action") or "inspect") != "render":
        blocks.append(selection)
    problems = [item for item in row.get("problems") or [] if isinstance(item, Mapping)]
    blocks.extend(
        {key: value for key, value in block.items() if value is not None}
        for block in problem_blocks(path, problems)
    )
    blocks.extend(_drawn_pages(row))
    if row.get("images") and row.get("notes"):
        blocks.append(_text("notes", "Notes", "\n".join(map(str, row["notes"]))))
    missing = [item for item in row.get("omitted") or [] if isinstance(item, Mapping)]
    if missing:
        blocks.append(
            _text(
                "omitted",
                "Not on the pages",
                "\n".join(
                    f"{item.get('kind')}: {item.get('reason')}"
                    + (
                        f" ({item.get('unit')} {', '.join(map(str, item['places']))})"
                        if item.get("places")
                        else ""
                    )
                    for item in missing
                ),
            )
        )
    for field, label in (
        ("pdf", "PDF"),
        ("content", "Extracted content"),
        ("manifest", "Preparation manifest"),
    ):
        # A render's pictures are its result; its manifest is in Technical details.
        if field == "manifest" and args.get("action") == "render":
            continue
        if isinstance(row.get(field), str) and row[field]:
            blocks.append(_link(field, "file", row[field], label))
    if row.get("path"):
        blocks.append(_link("recalculated", "file", row["path"], "Recalculated workbook"))
    if row.get("semantic_review"):
        blocks.append(_text("semantic_review", "Formula review", row["semantic_review"]))
    if "formula_count" in row:
        blocks.append(
            _facts(
                "calculation",
                "Workbook checks",
                row,
                {"formula_count": "Formulas", "issue_count": "Issues"},
            )
        )
    if row.get("issues"):
        blocks.append(
            _text(
                "calculation-issues",
                "Calculation issues",
                "\n".join(
                    _issue_location(issue) + f": {str(issue.get('error', '')).replace('_', ' ')}"
                    for issue in row["issues"]
                ),
            )
        )
    if row.get("issues_truncated"):
        blocks.append(
            _text(
                "issues-limit",
                "Additional issues",
                "Only the first 100 calculation issues are included.",
            )
        )
    drawn, total = len(row.get("images") or []), row.get("page_count") or 0
    if row.get("sheet") and not args.get("pages"):
        total = drawn  # all there is of what was asked for
    if problems and row.get("error"):
        row = {**row, "error": "The build made no PDF."}  # its problems are above
    noun = ("picture" if row.get("screen") else "page") + ("" if total == 1 else "s")
    return _view(
        f"{total} {noun}"
        if drawn and drawn == total
        else f"{drawn} of {total} {noun}"
        if drawn
        else "Document preparation completed"
        if row.get("status") == "complete"
        else str(row.get("status") or "Document inspected"),
        blocks,
        row,
        action=action,
        subject="document" if path else None,
    )


def weather_forecast(args: Mapping[str, Any], row: Mapping[str, Any]) -> dict[str, Any]:
    """Show the resolved place, units and returned forecast coverage without a JSON dump."""
    weather = row.get("weather") or {}
    location = str(weather.get("location") or args.get("location") or "Forecast")
    blocks = [_text("location", location, location)]
    blocks.append(
        _facts(
            "current",
            "Current conditions",
            weather,
            {
                "condition": "Conditions",
                "temperature": "Temperature",
                "temperatureUnit": "Temperature unit",
                "windSpeed": "Wind speed",
                "windUnit": "Wind unit",
                "observedAt": "As of",
                "timeZone": "Time zone",
            },
        )
    )
    daily = weather.get("daily") or []
    hourly = weather.get("hourly") or []
    if daily:
        blocks.append(
            _text(
                "coverage",
                "Forecast coverage",
                f"{daily[0].get('date')} to {daily[-1].get('date')}; {len(daily)} days and {len(hourly)} hourly forecast values",
            )
        )
        blocks.append(
            {
                "id": "daily",
                "type": "markdown",
                "label": "Daily forecast",
                "text": "| Date | Conditions | Low | High |\n| --- | --- | --- | --- |\n"
                + "\n".join(
                    f"| {day.get('date', '')} | {day.get('condition', '')} | {day.get('low', '')} | {day.get('high', '')} |"
                    for day in daily
                ),
            }
        )
    if weather.get("source"):
        blocks.append(_text("source", "Source", weather["source"]))
    days = len(daily)
    summary = f"{days} forecast {'day' if days == 1 else 'days'}"
    return _view(summary, blocks, row, subject="location")


def surface_inspection(args: Mapping[str, Any], row: Mapping[str, Any]) -> dict[str, Any]:
    """List the actual saved views or explain an inspected view's readiness and controls."""
    blocks: list[dict[str, Any]] = []
    if isinstance(row.get("surfaces"), list):
        for index, surface in enumerate(row["surfaces"]):
            blocks.append(
                _link(
                    f"surface-{index}",
                    "surface",
                    surface["surface_id"],
                    str(surface.get("title") or surface.get("component") or "Widget"),
                )
            )
        if not blocks:
            blocks.append(_text("empty", "Widgets", "No saved widgets in this conversation."))
        found = len(row["surfaces"])
        return _view(f"{found} {'widget' if found == 1 else 'widgets'} found", blocks, row)
    artifact = row.get("artifact") or {}
    title = artifact.get("title") or next(
        (
            component.get("title")
            for component in row.get("components", [])
            if component.get("title")
        ),
        "Inspected widget",
    )
    identity = str(row.get("artifact_id") or row.get("surface_id") or args.get("surface_id") or "")
    if identity:
        blocks.append(
            _link(
                "widget",
                "artifact" if row.get("artifact_id") else "surface",
                identity,
                str(row.get("title") or title),
            )
        )
    viewers = row.get("viewers") or []
    for index, viewer in enumerate(viewers):
        label = str(
            viewer.get("title")
            or viewer.get("component_id")
            or viewer.get("viewer_id")
            or f"View {index + 1}"
        )
        blocks.append(
            _facts(
                f"viewer-{index}",
                label,
                viewer,
                {"ready": "Ready", "visible": "Visible", "status": "State", "error": "Error"},
            )
        )
    if row.get("selection_notice"):
        blocks.append(_text("selection", "Linked selection", row["selection_notice"]))
    if row.get("controls"):
        blocks.append(
            _text(
                "controls",
                "Interactive controls",
                "\n".join(
                    f"{control.get('component_id', 'Component')} ({control.get('property', 'Control')}) → {control.get('path', '')}"
                    if isinstance(control, Mapping)
                    else str(control)
                    for control in row["controls"]
                ),
            )
        )
    if row.get("definition_too_large"):
        blocks.append(_text("definition-limit", "Definition", row["detail"]))
    if row.get("viewers_omitted"):
        blocks.append(
            _text(
                "viewer-limit",
                "Additional views",
                f"{row['viewers_omitted']} not included in this bounded result",
            )
        )
    return _view(
        f"{sum(bool(viewer.get('ready')) for viewer in viewers)} of {len(viewers)} "
        f"{'view' if len(viewers) == 1 else 'views'} ready"
        if viewers
        else "Widget inspected",
        blocks,
        row,
        subject="widget" if identity else None,
        **(
            {"status": "degraded"}
            if any(not v.get("ready") or v.get("error") for v in viewers)
            else {}
        ),
    )


def surface_capture(args: Mapping[str, Any], row: Mapping[str, Any]) -> dict[str, Any]:
    """Show the image actually captured, preserving its existing verified-file contract."""
    from clio_agent.gact.agents.native_presenters_workspace_file import workspace_file_presentation

    view = workspace_file_presentation(args, row, None)
    blocks = view["blocks"]
    if row.get("artifact_id"):
        blocks.insert(0, _link("capture", "artifact", row["artifact_id"], "Captured widget image"))
    return _view(
        "Rendered widget captured" if row.get("path") else "Capture unavailable", blocks, row
    )


def dashboard_report(args: Mapping[str, Any], row: Mapping[str, Any]) -> dict[str, Any]:
    """Expose the saved dashboard and the authored definition it used."""
    blocks = []
    if row.get("artifact_id"):
        blocks.append(
            _link(
                "report",
                "artifact",
                row["artifact_id"],
                str(row.get("title") or "Dashboard report"),
            )
        )
    definition = str(row.get("definition_path") or args.get("definition_path") or "")
    if definition:
        blocks.append(_link("definition", "file", definition, "Dashboard definition"))
    return _view(
        "Dashboard report saved", blocks, row, subject="report" if row.get("artifact_id") else None
    )


def surface_deletion(args: Mapping[str, Any], row: Mapping[str, Any]) -> dict[str, Any]:
    """Report deletion only when the returned receipt confirms it."""
    identity = str(row.get("surface_id") or args.get("surface_id") or "")
    blocks = [_text("widget", "Widget", identity)] if identity else []
    return _view("Widget deleted" if row.get("deleted") else "Widget was not deleted", blocks, row)


def goal_started(args: Mapping[str, Any], row: Mapping[str, Any]) -> dict[str, Any]:
    """Keep the scientific objective prominent instead of the scheduler's internal limits."""
    condition = str(row.get("condition") or args.get("condition") or "")
    return _view(
        "Goal started" if row.get("goal_id") else "Goal was not started",
        [_text("condition", condition, condition)],
        row,
        subject="condition",
    )


def loop_started(args: Mapping[str, Any], row: Mapping[str, Any]) -> dict[str, Any]:
    """Describe the accepted follow-up work and its next scheduled execution."""
    blocks = [_text("prompt", "Follow-up work", args.get("prompt") or "")]
    blocks.append(
        _facts(
            "schedule",
            "Schedule",
            row,
            {"interval_s": "Interval in seconds", "next_fire_at": "Next iteration"},
        )
    )
    return _view(
        "Loop started" if row.get("loop_id") and not row.get("stopped") else "Loop was not started",
        blocks,
        row,
    )


def goal_wait(args: Mapping[str, Any], row: Mapping[str, Any]) -> dict[str, Any]:
    """Distinguish a parked goal from tasks that have already settled."""
    tasks = row.get("tasks") or []
    blocks = [
        _text(
            "policy",
            "Resume condition",
            "Any requested task settles"
            if row.get("return_when") == "any"
            else "All requested tasks settle",
        ),
        _text("tasks", "Requested tasks", "\n".join(tasks)),
    ]
    if row.get("message"):
        blocks.append(_text("next", "Next step", row["message"]))
    return _view(
        f"Waiting for {len(tasks)} {'task' if len(tasks) == 1 else 'tasks'}"
        if row.get("waiting")
        else "Tasks have settled",
        blocks,
        row,
    )


def source_opened(args: Mapping[str, Any], row: Mapping[str, Any]) -> dict[str, Any]:
    """Expose an actual connected-folder listing or the selected resource receipt."""
    path = str(
        row.get("path")
        or row.get("folder")
        or args.get("path")
        or args.get("folder")
        or "Connected folder"
    )
    blocks = [_text("source-path", path, path)]
    if row.get("handle"):  # range=true: read where it lives, nothing fetched
        size = row.get("size")
        blocks.append(
            _facts(
                "range-handle",
                "Byte-range access",
                {
                    "size": f"{size:,} bytes" if isinstance(size, int) else "unknown",
                    "fetched": "nothing yet; reads move only the ranges they touch",
                    "expires": f"in {int(row.get('expires_in_s') or 0) // 60} min",
                },
                {"size": "File size", "fetched": "Fetched", "expires": "Handle expires"},
            )
        )
        if isinstance(mosaic := row.get("vrt"), Mapping):  # a mosaic: its tiles, linked or not
            blocks.append(
                _text(
                    "mosaic-tiles",
                    "Mosaic tiles",
                    f"{mosaic.get('linked', 0):,} of {mosaic.get('tiles', 0):,} tile files are "
                    "linked; a window reads only tiles that are linked.",
                )
            )
        return _view("Opened by byte range", blocks, row, subject="source")
    if row.get("resource_id"):
        name = str(row.get("name") or PureWindowsPath(path).name)
        blocks.append(_link("resource", "resource", row["resource_id"], name))
        if row.get("sha256"):
            blocks.append(_text("checksum", "SHA-256", row["sha256"]))
        return _view("File available for analysis", blocks, row, subject="resource")
    entries = row.get("entries") or []
    for index, entry in enumerate(entries):
        if entry.get("kind") == "file" and entry.get("size") is None:
            # Google Docs and other exports have no size until they are read.
            entry = {**entry, "size": "unknown until read"}
        blocks.append(
            _facts(
                f"entry-{index}",
                str(entry.get("path") or entry.get("name") or "Entry"),
                entry,
                {"kind": "Type", "size": "Bytes", "media_type": "Format"},
            )
        )
    if not entries:
        blocks.append(_text("empty", "Folder contents", "No entries in this returned page."))
    if row.get("access"):
        blocks.append(_text("access", "Data access", str(row["access"]).replace("_", " ")))
    if "writes_propagate" in row:
        blocks.append(
            _text(
                "propagation",
                "Source changes",
                "Writes update the original source."
                if row["writes_propagate"]
                else "Writes do not update the original source.",
            )
        )
    if row.get("next_offset") is not None:
        blocks.append(
            _text("next-page", "More results", "More files are available on the next page.")
        )
    return _view(
        f"{len(entries)} folder {'entry' if len(entries) == 1 else 'entries'}",
        blocks,
        row,
        subject="source-path",
    )


def source_written(args: Mapping[str, Any], row: Mapping[str, Any]) -> dict[str, Any]:
    """Describe the actual write receipt and whether it updated the original data."""
    path = str(row.get("path") or args.get("path") or "")
    blocks = [_text("source-path", path, path)]
    if row.get("revision"):
        blocks.append(_text("revision", "Saved revision", row["revision"]))
    propagated = row.get("writes_propagate")
    blocks.append(
        _text(
            "destination",
            "Saved to",
            "Original source" if propagated else "Workspace staging; publication is still required",
        )
    )
    if row.get("unified_diff"):
        blocks.append({"id": "diff", "type": "diff", "text": str(row["unified_diff"])})
    return _view(
        "Source updated" if propagated else "Changes staged", blocks, row, subject="source-path"
    )


def runtime_package_change(args: Mapping[str, Any], row: Mapping[str, Any]) -> dict[str, Any]:
    """Present a runtime package install or uninstall result in plain words."""
    action = str(row.get("action") or args.get("action") or "manage")
    ecosystem = str(row.get("ecosystem") or args.get("ecosystem") or "runtime")
    name = str(row.get("name") or args.get("name") or "package")
    verb = "Install" if action == "install" else "Uninstall" if action == "uninstall" else "Manage"
    blocks = [
        _facts(
            "package",
            "Runtime package",
            {
                "action": verb,
                "ecosystem": ecosystem,
                "name": name,
                "version": row.get("version") or args.get("version"),
                "location": row.get("location"),
                "status": row.get("status"),
            },
            {
                "action": "Action",
                "ecosystem": "Ecosystem",
                "name": "Package",
                "version": "Version",
                "location": "Location",
                "status": "Outcome",
            },
        )
    ]
    if row.get("impact"):
        blocks.append(_text("impact", "Impact", row["impact"]))
    if row.get("required_by"):
        blocks.append(_text("required-by", "Required by", ", ".join(row["required_by"])))
    version_text = f" ({row['version']})" if row.get("version") else ""
    summary = (
        f"Installed {ecosystem} package {name}{version_text}"
        if action == "install"
        else f"Removed {ecosystem} package {name}"
    )
    return _view(summary, blocks, row, action=f"{verb} {ecosystem} package", subject="package")


INSPECTION_PRESENTERS: dict[
    str, Callable[[Mapping[str, Any], Mapping[str, Any]], dict[str, Any]]
] = {
    "runtime_inventory": runtime_inventory,
    "runtime_package_change": runtime_package_change,
    "document_inspection": document_inspection,
    "weather_forecast": weather_forecast,
    "surface_inspection": surface_inspection,
    "surface_capture": surface_capture,
    "dashboard_report": dashboard_report,
    "surface_deletion": surface_deletion,
    "goal_started": goal_started,
    "loop_started": loop_started,
    "goal_wait": goal_wait,
    "source_opened": source_opened,
    "source_written": source_written,
}
