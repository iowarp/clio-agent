"""How a browser call reads in the transcript, nested under its ``run_code`` row.

Each row is the action, a short form of the target (role and name, or the ref) and the
host: "Act on page: click button "Next" on arxiv.org". Expanding shows what came back: a
snapshot collapsed to its line count with the text on expand, a value read, the
screenshot as its artifact (the UI previews image artifacts inline), downloads, and what
changed under the agent (the person acted, a host was blocked). Exact arguments and the
raw result stay in technical details. A failed call keeps its typed reason, which the
observer adds as its own error block.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from typing import Any

from clio_agent.gact.browser import page_presentation
from clio_agent.gact.browser.redact import is_loopback_url, redact_url
from clio_agent.gact.browser.targets import describe

__all__ = ["legacy_browser_presentation", "presenter_for", "starting_for"]

Presenter = Callable[[Mapping[str, Any], Any, Any], dict[str, Any]]
_VALUE_CHARS = 4000


def _row(result: Any, structured: Any) -> Mapping[str, Any]:
    if isinstance(structured, Mapping):
        return structured
    if isinstance(result, Mapping):
        return result
    if isinstance(result, str) and result[:1] == "{":
        try:
            parsed = json.loads(result)
        except ValueError:
            return {}
        return parsed if isinstance(parsed, Mapping) else {}
    return {}


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _host(args: Mapping[str, Any], row: Mapping[str, Any]) -> str:
    page = _mapping(row.get("page"))
    host = str(page.get("host") or "")
    if host:
        return host
    from urllib.parse import urlsplit  # noqa: PLC0415

    return (urlsplit(str(args.get("url") or "")).hostname or "").lower()


def _subject(name: str, args: Mapping[str, Any], row: Mapping[str, Any]) -> str:
    target = describe(args.get("target")) if args.get("target") else ""
    action = str(args.get("action") or args.get("what") or args.get("until") or "")
    head = " ".join(part for part in (action, target) if part)
    host = _host(args, row)
    if name in {"browser_open", "browser_navigate"}:
        raw_url = str(args.get("url") or _mapping(row.get("page")).get("url") or "")
        url = redact_url(raw_url) if raw_url else ""
        if url:
            return f"{action} {url}".strip() if name == "browser_navigate" else url
    base = f"{head} on {host}" if (head and host) else (head or host or str(args.get("page") or ""))
    if name == "browser_screenshot":
        shot = _mapping(row.get("screenshot"))
        raw_width = shot.get("width") if shot.get("width") is not None else args.get("width")
        at = (
            f" at {int(raw_width)} px wide"
            if isinstance(raw_width, (int, float)) and not isinstance(raw_width, bool)
            else ""
        )
        return f"{base}{at}" if base else at.strip()
    return base


def _with_subject(
    subject_text: str, blocks: list[dict[str, Any]]
) -> tuple[str, list[dict[str, Any]]]:
    if not subject_text:
        return "", blocks
    return (
        "subject",
        [{"id": "subject", "type": "text", "label": subject_text, "text": subject_text}, *blocks],
    )


def _notes(row: Mapping[str, Any]) -> list[dict[str, Any]]:
    blocks: list[dict[str, Any]] = []
    if row.get("person_acted"):
        blocks.append(
            {
                "id": "person-acted",
                "type": "text",
                "severity": "info",
                "text": "The person used this page since the agent's previous action on it.",
            }
        )
    blocked = row.get("navigation_blocked")
    if isinstance(blocked, Mapping):
        blocks.append(
            {
                "id": "navigation-blocked",
                "type": "text",
                "severity": "warning",
                "label": "Navigation blocked",
                "text": f"The page tried to load {blocked.get('host')}, which is not allowed "
                f"for this conversation ({blocked.get('reason')}).",
            }
        )
    for index, download in enumerate(row.get("downloads") or ()):
        if not isinstance(download, Mapping):
            continue
        name = str(download.get("name") or "download")
        if download.get("artifact_id"):
            blocks.append(
                {
                    "id": f"download-{index}",
                    "type": "link",
                    "target": "artifact",
                    "uri": str(download["artifact_id"]),
                    "label": f"Downloaded {name}",
                }
            )
        else:
            blocks.append(
                {
                    "id": f"download-{index}",
                    "type": "text",
                    "severity": "error" if download.get("error") else "info",
                    "text": f"Download {name}: {download.get('error') or download.get('path')}",
                }
            )
    return blocks


def _effective_link_url(page: Mapping[str, Any], args: Mapping[str, Any]) -> str:
    raw_current = str(page.get("url") or "")
    raw_launch = str(page.get("launch_url") or "")
    if raw_launch and page_presentation.place(raw_launch) == page_presentation.place(raw_current):
        return redact_url(raw_launch)
    raw_arg = str(args.get("url") or "")
    if raw_current and raw_arg and is_loopback_url(raw_current) and is_loopback_url(raw_arg):
        from urllib.parse import urlsplit, urlunsplit  # noqa: PLC0415

        cur_parts = urlsplit(raw_current)
        arg_parts = urlsplit(raw_arg)
        if (
            not cur_parts.query
            and arg_parts.query
            and ((cur_parts.path or "/") == (arg_parts.path or "/"))
        ):
            merged = urlunsplit(
                (
                    cur_parts.scheme,
                    cur_parts.netloc,
                    cur_parts.path,
                    arg_parts.query,
                    cur_parts.fragment or arg_parts.fragment,
                )
            )
            return redact_url(merged)
    return redact_url(raw_current)


def _page_link(
    row: Mapping[str, Any], args: Mapping[str, Any] | None = None
) -> list[dict[str, Any]]:
    page = _mapping(row.get("page"))
    url = _effective_link_url(page, _mapping(args))
    if not url.startswith(("http://", "https://")):
        return []
    label = str(page.get("title") or url)
    return [{"id": "page", "type": "link", "target": "url", "uri": url, "label": label}]


def _value_text(value: Any) -> str:
    text = value if isinstance(value, str) else json.dumps(value, indent=1, default=str)
    return text[:_VALUE_CHARS] + ("\n…" if len(text) > _VALUE_CHARS else "")


def _body(
    name: str, args: Mapping[str, Any], row: Mapping[str, Any]
) -> tuple[str, list[dict[str, Any]]]:
    page = _mapping(row.get("page"))
    page_id = str(page.get("id") or args.get("page") or "")
    if name == "browser_open":
        links = _page_link(row, args)
        # A page drawn as content has no address row, so the row says how it opened.
        if row.get("presentation") == "app":
            app_blocks: list[dict[str, Any]] = [
                {
                    "id": "presentation",
                    "type": "text",
                    "text": "Opened as an app (address hidden)",
                },
                *links,
            ]
            if not links:
                target_name = page.get("title") or redact_url(str(page.get("url") or "")) or page_id
                app_blocks.append(
                    {
                        "id": "opened",
                        "type": "text",
                        "text": f"Opened {target_name} as an app",
                    }
                )
            return f"Opened {page_id} as an app", app_blocks
        open_blocks = links or [
            {"id": "opened", "type": "text", "text": f"Opened {page.get('title') or page_id}"}
        ]
        return f"Opened {page_id}", open_blocks
    if name == "browser_pages":
        pages = [p for p in row.get("pages") or () if isinstance(p, Mapping)]
        lines = [
            f"{p.get('id')}: {p.get('label') or 'untitled'}, {redact_url(str(p.get('url') or ''))}"
            for p in pages
        ]
        summary = f"{len(pages)} page{'s' if len(pages) != 1 else ''}"
        text = "\n".join(lines) or "No pages are open."
        return summary, [{"id": "pages", "type": "text", "text": text}]
    if name == "browser_close":
        target_name = page.get("title") or page.get("host") or page_id
        return f"Closed {page_id}", [
            {"id": "closed", "type": "text", "text": f"Closed {target_name}"}
        ]
    if name == "browser_navigate":
        status = row.get("status")
        links = _page_link(row, args)
        nav_blocks = links or [
            {
                "id": "navigated",
                "type": "text",
                "text": (
                    f"Loaded {page.get('title') or redact_url(str(page.get('url') or '')) or page_id}"
                ),
            }
        ]
        return (f"HTTP {status}" if status else "Loaded"), nav_blocks
    if name == "browser_snapshot":
        count = int(row.get("lines") or 0)
        block = {
            "id": "snapshot",
            "type": "code",
            "language": "yaml",
            "label": "Page structure",
            "text": str(row.get("snapshot") or ""),
        }
        return f"{count} line{'s' if count != 1 else ''}", [block]
    if name == "browser_read":
        value = row.get("value")
        text = _value_text(value)
        summary = text.splitlines()[0][:80] if text else "Empty"
        return summary, [{"id": "value", "type": "text", "label": "Read", "text": text}]
    if name == "browser_act":
        acted = _subject(name, args, row) or args.get("action") or "action"
        return "Done", [{"id": "acted", "type": "text", "text": f"Completed {acted}"}]
    if name == "browser_wait":
        waited = row.get("until") or args.get("until") or "condition"
        return "Reached", [{"id": "waited", "type": "text", "text": f"Reached {waited}"}]
    if name == "browser_screenshot":
        shot = _mapping(row.get("screenshot"))
        size = int(shot.get("size_bytes") or 0)
        size_kb = max(1, size // 1024) if size > 0 else 0
        raw_width = shot.get("width")
        at = (
            f" at {int(raw_width)} px wide"
            if isinstance(raw_width, (int, float)) and not isinstance(raw_width, bool)
            else ""
        )
        target_name = page.get("title") or page.get("host") or page_id
        blocks: list[dict[str, Any]] = []
        if shot.get("artifact_id"):
            label = (
                f"Screenshot of {target_name}{at} ({size_kb} KB PNG)"
                if size_kb
                else f"Screenshot of {target_name}{at}"
            )
            blocks.append(
                {
                    "id": "screenshot",
                    "type": "link",
                    "target": "artifact",
                    "uri": str(shot["artifact_id"]),
                    "label": label,
                    "media_type": "image/png",
                }
            )
        elif shot.get("path"):
            blocks.append(
                {
                    "id": "screenshot",
                    "type": "text",
                    "label": f"Saved{at}",
                    "text": str(shot["path"]),
                }
            )
        return (f"PNG, {size_kb} KB{at}" if size_kb else f"Screenshot{at}"), blocks
    if name == "browser_evaluate":
        script = {
            "id": "expression",
            "type": "code",
            "language": "javascript",
            "label": "Script",
            "text": str(args.get("expression") or ""),
        }
        value = {
            "id": "value",
            "type": "text",
            "label": "Value",
            "text": _value_text(row.get("value")),
        }
        return "Evaluated", [script, value]
    return "", []


def presenter_for(name: str) -> Presenter:
    """The finished-call presenter of one browser tool."""

    def present(args: Mapping[str, Any], result: Any, structured: Any) -> dict[str, Any]:
        row = _row(result, structured)
        subject_text = _subject(name, args, row)
        if not row:
            subject_id, blocks = _with_subject(subject_text, [])
            return {"subject": subject_id, "summary": "", "blocks": blocks}
        summary, body_blocks = _body(name, args, row)
        subject_id, blocks = _with_subject(subject_text, [*body_blocks, *_notes(row)])
        view: dict[str, Any] = {"subject": subject_id, "summary": summary, "blocks": blocks}
        if isinstance(row.get("navigation_blocked"), Mapping):
            view["status"] = "degraded"
        return view

    present.__name__ = f"present_{name}"
    return present


def starting_for(name: str) -> Callable[[Mapping[str, Any]], dict[str, Any]]:
    """The running row: what the call is doing to what, before it returns."""

    def starting(args: Mapping[str, Any]) -> dict[str, Any]:
        body_blocks: list[dict[str, Any]] = []
        if name == "browser_evaluate" and args.get("expression"):
            body_blocks.append(
                {
                    "id": "expression",
                    "type": "code",
                    "language": "javascript",
                    "label": "Script",
                    "text": str(args["expression"]),
                }
            )
        subject_id, blocks = _with_subject(_subject(name, args, {}), body_blocks)
        return {"subject": subject_id, "summary": "", "blocks": blocks}

    starting.__name__ = f"starting_{name}"
    return starting


def legacy_browser_presentation(
    part: Mapping[str, Any], args: Mapping[str, Any] | None = None
) -> dict[str, Any] | None:
    """Re-project persisted browser tool rows with the current loopback URL rule."""
    name = str(part.get("tool_name") or "")
    if not name.startswith("browser_"):
        return None
    part_type = str(part.get("type") or "")
    raw_input = part.get("input")
    call_args: Mapping[str, Any] = (
        raw_input
        if part_type == "tool_call" and isinstance(raw_input, Mapping)
        else (args if isinstance(args, Mapping) else {})
    )
    if part.get("is_error"):
        existing = part.get("presentation")
        raw_url = str(call_args.get("url") or "")
        if not isinstance(existing, Mapping) or not is_loopback_url(raw_url):
            return None
        old_subject = redact_url(raw_url, include_loopback=True)
        new_subject = redact_url(raw_url, include_loopback=False)
        if old_subject == new_subject:
            return None
        updated_blocks = []
        for block in existing.get("blocks") or []:
            if isinstance(block, Mapping) and block.get("id") == "subject":
                updated_blocks.append(
                    {
                        **block,
                        "text": str(block.get("text") or "").replace(old_subject, new_subject),
                        "label": str(block.get("label") or "").replace(old_subject, new_subject),
                    }
                )
            else:
                updated_blocks.append(block)
        return {**existing, "blocks": updated_blocks}
    if part_type == "tool_call":
        return starting_for(name)(call_args)
    if part_type == "tool_result":
        metadata = _mapping(part.get("metadata"))
        structured = part.get("structured_content") or metadata.get("result")
        raw_result = part.get("content") if part.get("content") is not None else part.get("text")
        if isinstance(raw_result, list):
            raw_result = next(
                (
                    block.get("text")
                    for block in raw_result
                    if isinstance(block, Mapping) and isinstance(block.get("text"), str)
                ),
                None,
            )
        if raw_result is None and structured is None:
            return None
        return presenter_for(name)(call_args, raw_result, structured)
    return None
