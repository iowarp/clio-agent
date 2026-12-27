"""Readable archive documents that remain useful without JavaScript."""

from __future__ import annotations

import html
import json
import re
from types import MethodType
from typing import Any
from urllib.parse import quote, urlsplit

from markdown_it import MarkdownIt
from markdown_it.renderer import RendererHTML

CSS = """
*{box-sizing:border-box}html{scroll-behavior:smooth}body{margin:0;background:#f5f7f8;color:#233238;font:16px/1.65 system-ui,sans-serif}
main{max-width:980px;margin:40px auto;padding:0 24px}header{border-bottom:1px solid #d9e1e4;padding-bottom:24px;margin-bottom:32px}
h1{font-size:36px;line-height:1.2;margin:8px 0}h2{font-size:24px}h3{font-size:17px}p{margin:.6em 0}.eyebrow,.meta{color:#62767f;font-size:13px}.eyebrow{letter-spacing:.12em;text-transform:uppercase}
nav{display:flex;flex-wrap:wrap;gap:20px;margin-top:20px}a{color:#007b83;text-underline-offset:3px}article{background:white;border:1px solid #d9e1e4;border-radius:14px;padding:24px;margin:24px 0}
article.user{background:#eaf4f4;border-color:#c5dedf}.activity{border-left:2px solid #b5d5d6;padding:8px 18px;margin:12px 0}.activity h3{margin:0 0 8px}.step{color:#526d76;font-size:14px;margin:18px 0}.step p{margin:0}
pre{font:13px/1.6 ui-monospace,monospace;white-space:pre-wrap;overflow-wrap:anywhere;padding:16px;background:#f2f5f6;border-radius:8px;overflow:auto;max-height:360px}code{font-family:ui-monospace,monospace;font-size:.88em}
.output{max-height:360px;overflow:auto;padding:0 12px;border:1px solid #e0e8eb;border-radius:8px}dl{margin:0}dt{font-weight:600;font-size:13px;color:#58717a}dd{margin:0 0 10px;overflow-wrap:anywhere}table{border-collapse:collapse;width:100%;font-size:14px}td,th{border:1px solid #d9e1e4;padding:8px;text-align:left}
img{max-width:100%;height:auto}figure{margin:24px 0}figcaption{font-size:14px;color:#58717a}.notice{padding:12px 16px;background:#eaf4f4;border-radius:8px}.files li{overflow-wrap:anywhere}details{margin:16px 0}summary{cursor:pointer}section{scroll-margin-top:20px}
.export-section{margin:32px 0}.science-card{background:white;border:1px solid #d9e1e4;border-radius:14px;padding:20px;margin:16px 0}.science-badge{display:inline-block;padding:2px 8px;border-radius:999px;background:#eaf4f4;color:#233238;font-size:12px;font-weight:600;margin-left:8px}.science-table{background:white;margin:12px 0}
@media(max-width:600px){main{padding:0 14px;margin:24px auto}article{padding:16px}h1{font-size:28px}}
"""


def escape(value: Any) -> str:
    """Escape recorded text for HTML text and quoted attributes."""
    return html.escape(str(value))


def relative_link(path: str) -> str:
    """Encode archive path segments without turning filenames into fragments."""
    return "/".join(quote(segment, safe="") for segment in path.split("/"))


def _output_key(path: str) -> str:
    value = path.removeprefix("\\\\?\\").replace("\\", "/")
    return value.lower() if len(value) > 1 and value[1] == ":" else value


def _ended_on_stall(parts: list[dict[str, Any]]) -> bool:
    """Whether a model-stall notice already says why the reply stopped (its last try)."""
    for part in parts:
        meta = part.get("metadata")
        if part.get("type") != "notice" or part.get("source") != "model_stream_stall":
            continue
        if not isinstance(meta, dict) or meta.get("settled") == "answered":
            continue
        max_tries, tries = meta.get("max_tries"), meta.get("tries")
        tries = max(1, tries) if isinstance(tries, int) else 1
        if meta.get("action") != "resend" and isinstance(max_tries, int) and 0 < max_tries <= tries:
            return True
    return False


def reply_ending(message: dict[str, Any]) -> str:
    """The row saying a reply did not finish, as the app shows it under the reply.

    A reply the person cancelled, or one whose error is already a part of its own, gets
    none. When a stall notice already says the model sent nothing, the row does not
    repeat it.
    """
    info = message.get("error_info")
    if message.get("role") != "assistant" or not isinstance(info, dict):
        return ""
    reason = str(info.get("message") or "").strip()
    parts = [p for p in message.get("parts") or () if isinstance(p, dict)]
    if not reason or any(p.get("type") == "error" for p in parts):
        return ""
    error = str(info.get("error") or "")
    details = info.get("details")
    stopped = (
        error == "cancelled"
        and isinstance(details, dict)
        and details.get("reason") == "server_shutdown"
    )
    if not stopped and (error == "cancelled" or reason.lower() == "turn cancelled by client"):
        return ""
    restarted = error == "server_restart_interrupted"
    title = "This reply was interrupted" if stopped or restarted else "This reply didn’t finish"
    if stopped:
        reason = "The agent service stopped before this reply finished."
    elif restarted:
        reason = "The agent service restarted before this reply finished."
    elif _ended_on_stall(parts):
        reason = "Steps that already finished are kept."
    return (
        f'<p class="notice failure" data-part="reply_ending"><strong>{escape(title)}</strong>'
        f"<br>{escape(reason)}</p>"
    )


class DocumentRenderer:
    """Format saved content, resolving only captured or included file references."""

    def __init__(self, manifest: dict[str, Any], snapshot: dict[str, Any] | None) -> None:
        self.manifest = manifest
        self.snapshot = snapshot or {}
        self.references: dict[str, set[str]] = {}
        self.markdown = MarkdownIt("commonmark", {"html": False}).enable("table")
        renderer = self.markdown.renderer
        assert isinstance(renderer, RendererHTML)
        renderer.rules["image"] = MethodType(DocumentRenderer._image, self)
        renderer.rules["link_open"] = MethodType(DocumentRenderer._link, self)

    def target(self, uri: str, *, image: bool = False) -> str:
        """Map artifact references to captured images or portable artifact files."""
        matches = self.references.get(uri, set())
        if not uri.startswith("artifact://") and len(matches) == 1 and next(iter(matches)) != uri:
            return self.target(next(iter(matches)), image=image)
        if uri.startswith("artifact://"):
            aid = uri.removeprefix("artifact://").split("/")[0]
            if image:
                response = self.snapshot.get("responses", {}).get(
                    f"GET /v1/artifacts/{aid}/bytes", {}
                )
                fetch_via = response.get("error", {}).get("details", {}).get("fetch_via")
                if isinstance(fetch_via, str):
                    response = self.snapshot.get("responses", {}).get(f"GET {fetch_via}", {})
                encoded = response.get("bytes")
                if isinstance(encoded, str):
                    # Only raster images are embedded; recorded SVG/HTML is not executed.
                    media = (
                        "image/png"
                        if encoded.startswith("iVBOR")
                        else (
                            "image/jpeg"
                            if encoded.startswith("/9j/")
                            else ("image/gif" if encoded.startswith("R0lGOD") else "")
                        )
                    )
                    if media:
                        return f"data:{media};base64,{encoded}"
            for item in self.manifest.get("artifacts", []):
                if item["artifact_id"] == aid and item.get("archive_path"):
                    return relative_link(item["archive_path"])
            return ""
        parsed = urlsplit(uri)
        if image and parsed.scheme:
            return ""  # No network image requests from a portable review.
        if parsed.scheme in {"http", "https", "mailto"} and not image:
            return uri
        if not parsed.scheme and uri in {item["archive_path"] for item in self.manifest["files"]}:
            return relative_link(uri)
        return ""

    def _image(self, tokens: Any, index: int, options: Any, env: Any) -> str:
        token = tokens[index]
        target = self.target(token.attrGet("src") or "", image=True)
        caption = escape(token.content or "Recorded image")
        if not target:
            return f"<span>{caption} (image was not captured)</span>"
        return f'<img src="{escape(target)}" alt="{caption}">'

    def previews(self) -> str:
        """Show captured raster results even if the interactive renderer cannot run."""
        figures = []
        responses = self.snapshot.get("responses", {})
        for key in responses:
            if not key.startswith("GET /v1/artifacts/") or not key.endswith("/bytes"):
                continue
            aid = key.split("/")[3]
            target = self.target(f"artifact://{aid}", image=True)
            if not target.startswith("data:image/"):
                continue
            name = next(
                (
                    response["json"].get("name")
                    for response in responses.values()
                    if isinstance(response.get("json"), dict)
                    and response["json"].get("uri") == f"artifact://{aid}"
                ),
                None,
            )
            figures.append(
                f'<figure><img src="{escape(target)}" alt="{escape(name or "Captured result")}"><figcaption>{escape(name or "Captured result")}</figcaption></figure>'
            )
        return (
            '<section id="saved-images"><h2>Captured results</h2>' + "".join(figures) + "</section>"
            if figures
            else ""
        )

    def _link(self, tokens: Any, index: int, options: Any, env: Any) -> str:
        target = self.target(tokens[index].attrGet("href") or "")
        return f'<a href="{escape(target)}">' if target else '<a aria-disabled="true">'

    def text(self, value: str) -> str:
        """Render Markdown while escaping raw HTML and rejecting active links."""
        return self.markdown.render(value)

    def value(self, value: Any) -> str:
        """Format actual inputs and outputs without exposing the record envelope."""
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, dict):
            if value.get("omitted_from_export") is True and isinstance(
                value.get("placeholder"), str
            ):
                return f'<p class="notice">{escape(value["placeholder"])}</p>'
            if value.get("status") == "spilled" and isinstance(value.get("path"), str):
                item = next(
                    (
                        item
                        for item in self.manifest.get("tool_output_files", [])
                        if _output_key(item["source_path"]) == _output_key(value["path"])
                    ),
                    None,
                )
                if item is None:
                    return '<p class="notice">The complete saved output is unavailable. The recorded excerpt is retained.</p>'
                target = relative_link(item["archive_path"])
                text = self.snapshot.get("tool_output_text", {}).get(item["source_path"])
                return (
                    f"<p>Complete saved output ({item['bytes']:,} bytes)</p>"
                    if self.manifest["mode"] == "transcript"
                    else f'<p><a href="{escape(target)}">Open complete saved output</a> ({item["bytes"]:,} bytes)</p>'
                ) + (f"<pre>{escape(text)}</pre>" if text is not None else "")
            if "structuredContent" in value and value.get("content") == []:
                return self.value(value["structuredContent"])
            if value.get("type") == "text" and isinstance(value.get("text"), str):
                return self.text(value["text"])
            if list(value) == ["kwargs"]:
                return self.value(value["kwargs"])
            return (
                "<dl>"
                + "".join(
                    f"<dt>{escape(key.replace('_', ' ').title())}</dt><dd>"
                    + (
                        f"<pre>{escape(item)}</pre>"
                        if key in {"command", "cmd", "code", "stdout", "stderr"}
                        and isinstance(item, str)
                        else self.value(item)
                    )
                    + "</dd>"
                    for key, item in value.items()
                )
                + "</dl>"
            )
        if isinstance(value, list):
            return "<ul>" + "".join(f"<li>{self.value(item)}</li>" for item in value) + "</ul>"
        return escape(json.dumps(value, ensure_ascii=False))


def _format_criterion(fields: dict[str, Any]) -> str:
    parts: list[str] = []
    basis = str(fields.get("basis") or "").strip()
    if basis:
        parts.append(basis)
    criterion = fields.get("criterion")
    if isinstance(criterion, dict):
        field = str(criterion.get("field") or "").strip()
        op = str(criterion.get("operator") or "").strip()
        if "min" in criterion or "max" in criterion:
            bounds = f"{criterion.get('min', '')}..{criterion.get('max', '')}".strip(".")
            spec = f"{field} {op} {bounds}".strip()
        elif "expected" in criterion:
            spec = f"{field} {op} {criterion.get('expected')}".strip()
        else:
            spec = f"{field} {op}".strip()
        if spec:
            parts.append(spec)
    return " — ".join(parts)


def _science_log_counts(entries: list[dict[str, Any]], stops: int) -> str:
    """The Science log header's counts, each with its singular or plural noun."""
    from clio_agent.gact.science_log.experiment_status import run_count  # noqa: PLC0415

    def kind(name: str) -> int:
        return sum(1 for e in entries if e.get("type") == name)

    counts = [
        (kind("hypothesis"), "idea", "ideas"),
        (run_count(entries), "run", "runs"),
        (kind("observation"), "result", "results"),
        (kind("check"), "check", "checks"),
        (kind("conclusion"), "conclusion", "conclusions"),
    ]
    if stops:
        counts.append((stops, "stop", "stops"))
    return ", ".join(f"{n} {one if n == 1 else many}" for n, one, many in counts)


def _science_log_section(science_log: dict[str, Any] | None) -> str:
    """Render the Science log archive section (CQ20) using SL1 plain-language vocabulary."""

    if not isinstance(science_log, dict) or not science_log.get("in_study"):
        return ""
    from clio_agent.gact.science_log import checks as _checks  # noqa: PLC0415
    from clio_agent.gact.science_log.report import (  # noqa: PLC0415
        active_target_ids,
        check_kind_label,
        check_result_label,
        human_entry_labels,
    )

    entries = [e for e in science_log.get("entries") or () if isinstance(e, dict)]
    stops = [s for s in science_log.get("stops") or () if isinstance(s, dict)]
    labels = human_entry_labels(entries)
    by_id = {str(e.get("id") or ""): e for e in entries}
    prose_id_re = re.compile(
        r"(?i)\b(?:(?:question|hypothesis|experiment|observation|evidence|"
        r"conclusion|check|reframe|conflict)\s+)?(e_[0-9a-f]{6,})\b"
    )

    def _clean(raw: Any, *, as_status_reason: bool = False) -> str:
        text_val = str(raw or "").strip()
        if not text_val:
            return ""
        if as_status_reason and text_val in labels:
            return f"Replaced by {labels[text_val]}"
        return prose_id_re.sub(
            lambda m: labels.get(m.group(1).lower(), m.group(0)),
            text_val,
        )

    questions = [e for e in entries if e.get("type") == "question"]
    active_questions = [
        q for q in questions if str(q.get("status") or "") not in {"superseded", "reframed"}
    ]
    title_entry = (
        active_questions[-1] if active_questions else (questions[-1] if questions else None)
    )
    study_title = (
        _clean((title_entry.get("fields") or {}).get("statement") or "Study")
        if title_entry is not None
        else "Study"
    )

    ideas = [e for e in entries if e.get("type") == "hypothesis"]
    results = [e for e in entries if e.get("type") == "observation"]
    checks = [e for e in entries if e.get("type") == "check"]
    conclusions = [e for e in entries if e.get("type") == "conclusion"]
    reframes = [e for e in entries if e.get("type") == "reframe"]

    blocks: list[str] = [
        '<section id="science-log" class="export-section">',
        "<h2>Science log</h2>",
        f"<h3>{escape(study_title)}</h3>",
        f'<p class="meta">{_science_log_counts(entries, len(stops))}</p>',
    ]

    if conclusions:
        blocks.append("<h3>Answer</h3>")
        for conclusion in reversed(conclusions):
            fields = conclusion.get("fields") or {}
            status = str(conclusion.get("status") or "")
            label = labels.get(str(conclusion.get("id") or ""), "Answer")
            badge = (
                f'<span class="science-badge">{escape(status)}</span>'
                if status and status not in {"active", "open", "recorded"}
                else ""
            )
            answer_text = _clean(fields.get("answer"))
            claims = [c for c in fields.get("claims") or () if isinstance(c, dict)]
            unvalidated = [_clean(u) for u in fields.get("unvalidated") or () if _clean(u)]
            derived_raw = conclusion.get("derived")
            derived: dict[str, Any] = derived_raw if isinstance(derived_raw, dict) else {}
            for item in derived.get("open_items") or ():
                if not isinstance(item, dict) or item.get("type") != "experiment":
                    continue
                mname = str(item.get("name") or labels.get(str(item.get("id") or ""), "Method"))
                meta = [str(item.get("status") or "planned")]
                if item.get("detail"):
                    meta.append(str(item["detail"]))
                if item.get("from_branch"):
                    meta.append(f"from {item['from_branch']}")
                mlabel = _clean(item.get("label"))
                note = f"Unclosed method: {mname} ({'; '.join(meta)})" + (
                    f": {mlabel}" if mlabel else ""
                )
                if note not in unvalidated:
                    unvalidated.append(note)
            in_scope_checks = [
                labels.get(str(item.get("id") or ""), "")
                for item in (derived.get("checks") or ())
                if isinstance(item, dict) and item.get("id")
            ]
            in_scope_checks = [c for c in in_scope_checks if c]

            card: list[str] = [f'<div class="science-card"><h4>{escape(label)}{badge}</h4>']
            if answer_text:
                card.append(f"<p><strong>{escape(answer_text)}</strong></p>")
            if claims:
                card.append("<ul>")
                for claim in claims:
                    text = _clean(claim.get("text"))
                    cites = [
                        labels.get(str(cid), "")
                        for cid in claim.get("cites") or ()
                        if labels.get(str(cid), "")
                    ]
                    cite_note = (
                        f' <span class="meta">({escape(", ".join(cites))})</span>' if cites else ""
                    )
                    card.append(f"<li>{escape(text)}{cite_note}</li>")
                card.append("</ul>")
            if in_scope_checks:
                card.append(
                    f'<p class="meta">Checks in scope: {escape(", ".join(in_scope_checks))}</p>'
                )
            if unvalidated:
                card.append("<h5>Not checked</h5><ul>")
                for line in unvalidated:
                    card.append(f"<li>{escape(line)}</li>")
                card.append("</ul>")
            card.append("</div>")
            blocks.append("".join(card))

    blocks.append("<h3>Checks</h3>")
    if checks:
        study_idx = _checks.Study(entries)
        current_targets = active_target_ids(entries)
        standing_targets: dict[str, dict[str, Any]] = {}
        if conclusions:
            active_c = [
                c
                for c in conclusions
                if str(c.get("status") or "") not in {"superseded", "withdrawn"}
            ]
            standing_c = active_c[-1] if active_c else conclusions[-1]
            c_derived_raw = standing_c.get("derived")
            c_derived: dict[str, Any] = (
                c_derived_raw
                if isinstance(c_derived_raw, dict)
                else _checks.conclusion_facts(study_idx, standing_c)
            )
            for item in c_derived.get("targets") or ():
                if isinstance(item, dict) and item.get("check"):
                    standing_targets[str(item["check"])] = item
        rows_html: list[str] = [
            '<table class="science-table"><thead><tr>'
            "<th>Check</th><th>Kind</th><th>Results</th><th>Result</th><th>Basis</th>"
            "</tr></thead><tbody>"
        ]
        for check in checks:
            fields = check.get("fields") or {}
            derived = (
                dict(check["derived"])
                if isinstance(check.get("derived"), dict)
                else _checks.check_facts(study_idx, check)
            )
            statement = _clean(fields.get("statement"))
            kind_text = check_kind_label(check, current_targets=current_targets)
            results_count = int(derived.get("results") or 0)
            result_text = _clean(
                check_result_label(
                    entries,
                    check,
                    derived=derived,
                    standing_targets=standing_targets,
                )
            )
            basis_text = _clean(_format_criterion(fields))
            rows_html.append(
                "<tr>"
                f"<td>{escape(statement)}</td>"
                f"<td>{escape(kind_text)}</td>"
                f"<td>{results_count}</td>"
                f"<td>{escape(result_text)}</td>"
                f"<td>{escape(basis_text)}</td>"
                "</tr>"
            )
        rows_html.append("</tbody></table>")
        blocks.append("".join(rows_html))
    else:
        blocks.append('<p class="meta">No checks were declared in this study.</p>')

    blocks.append("<h3>What was tried</h3>")
    if len(questions) > 1 or reframes:
        blocks.append("<h4>Questions</h4><ul>")
        for q in questions:
            qlabel = labels.get(str(q.get("id") or ""), "Study question")
            stmt = _clean((q.get("fields") or {}).get("statement"))
            status = str(q.get("status") or "")
            status_note = f" ({status})" if status and status not in {"open", "active"} else ""
            blocks.append(
                f"<li><strong>{escape(qlabel)}</strong>{escape(status_note)}: {escape(stmt)}</li>"
            )
        for rf in reframes:
            rationale = _clean((rf.get("fields") or {}).get("rationale"))
            blocks.append(f"<li><strong>Question changed</strong>: {escape(rationale)}</li>")
        blocks.append("</ul>")

    if ideas:
        blocks.append("<h4>Ideas</h4><ul>")
        for idea in ideas:
            ilabel = labels.get(str(idea.get("id") or ""), "Idea")
            idea_claim = _clean((idea.get("fields") or {}).get("claim"))
            status = str(idea.get("status") or "")
            reason = _clean(idea.get("status_reason"), as_status_reason=True)
            status_meta = f" — {status}" + (f": {reason}" if reason else "") if status else ""
            blocks.append(
                f'<li><strong>{escape(ilabel)}</strong>: {escape(idea_claim)}<span class="meta">{escape(status_meta)}</span></li>'
            )
        blocks.append("</ul>")

    if results:
        blocks.append("<h4>Results</h4><ul>")
        for result_entry in results:
            rlabel = labels.get(str(result_entry.get("id") or ""), "Result")
            fields = result_entry.get("fields") or {}
            result = _clean(fields.get("result"))
            outcome = fields.get("outcome")
            verdict = (
                str(outcome.get("value") or "") if isinstance(outcome, dict) else str(outcome or "")
            )
            check_names = [
                labels.get(str(lk.get("to") or ""), "")
                for lk in result_entry.get("links") or ()
                if lk.get("relation") == "check" and str(lk.get("to") or "") in by_id
            ]
            check_names = [c for c in check_names if c]
            tag = f" [{verdict}]" if verdict else ""
            for_check = f" ({', '.join(check_names)})" if check_names else ""
            result_status = str(result_entry.get("status") or "")
            result_reason = _clean(result_entry.get("status_reason"), as_status_reason=True)
            status_meta = (
                f" — {result_status}" + (f": {result_reason}" if result_reason else "")
                if result_status and result_status != "recorded"
                else ""
            )
            blocks.append(
                f"<li><strong>{escape(rlabel)}</strong>{escape(tag)}{escape(for_check)}: "
                f'{escape(result)}<span class="meta">{escape(status_meta)}</span></li>'
            )
        blocks.append("</ul>")

    if stops:
        from clio_agent.gact.science_log.report import _format_actor  # noqa: PLC0415

        blocks.append("<h4>Stops and decisions</h4><ul>")
        for stop in stops:
            kind = str(stop.get("kind") or "stop")
            heading = "Decision" if kind == "decision" else "Stopped here"
            reason = _clean(stop.get("message") or stop.get("reason"))
            by = _format_actor(stop.get("answered_by"))
            by_note = f" (by {by})" if by else ""
            blocks.append(
                f"<li><strong>{escape(heading)}</strong>{escape(by_note)}: {escape(reason)}</li>"
            )
        blocks.append("</ul>")

    blocks.append("</section>")
    return "".join(blocks)


def document_body(
    transcript: dict[str, Any], manifest: dict[str, Any], snapshot: dict[str, Any] | None = None
) -> str:
    """Render every saved message part in place, with complete matched tool results."""
    renderer = DocumentRenderer(manifest, snapshot)
    sections: list[str] = []
    for row in [transcript, *transcript.get("children", [])]:
        tools = {tool["call_id"]: tool for tool in row["tool_records"]}
        parts: list[str] = []
        for message in row["messages"]:
            renderer.references = {}
            for part in message["parts"]:
                if part["type"] == "resource_link" and part.get("name") and part.get("uri"):
                    renderer.references.setdefault(part["name"], set()).add(part["uri"])
            content: list[str] = []
            for part in message["parts"]:
                kind = part["type"]
                if kind == "tool_call":
                    tool = tools.get(part["call_id"], {})
                    name = part.get("tool_title") or part.get("tool_name") or tool.get("tool")
                    content.append(
                        f'<section class="activity" data-part="tool_call"><h3>{escape(name or "Tool")}: request</h3>'
                        + renderer.value(tool.get("input", part.get("input", {})))
                        + "</section>"
                    )
                elif kind == "tool_result":
                    tool = tools.get(part["call_id"], {})
                    output = tool.get("output", part.get("content", []))
                    if tool.get("error"):
                        output = (
                            tool["error"]
                            if not output
                            else {"error": tool["error"], "result": output}
                        )
                    name = part.get("tool_title") or part.get("tool_name") or tool.get("tool")
                    status = tool.get("status", "failed" if part.get("is_error") else "returned")
                    rendered_output = renderer.value(output)
                    if name == "load_skill":
                        rendered_output = (
                            "<details><summary>Show loaded skill instructions</summary>"
                            + rendered_output
                            + "</details>"
                        )
                    content.append(
                        f'<section class="activity" data-part="tool_result"><h3>{escape(name or "Tool")}: {escape(status)}</h3><div class="output">'
                        + rendered_output
                        + "</div></section>"
                    )
                elif kind in {"thinking", "injection"}:
                    content.append(
                        f'<section class="step" data-part="{kind}"><span class="meta">'
                        + ("Recorded step" if kind == "thinking" else "Session instruction")
                        + "</span>"
                        + renderer.text(part.get("text", ""))
                        + "</section>"
                    )
                elif kind == "text":
                    content.append(renderer.text(part.get("text", "")))
                elif kind == "image":
                    target = renderer.target(part.get("url", ""), image=True)
                    if target:
                        content.append(f'<img alt="Recorded image" src="{escape(target)}">')
                elif kind == "resource_link":
                    target = renderer.target(part.get("uri", ""))
                    label = part.get("name") or part.get("uri") or "Recorded file"
                    content.append(
                        f'<p><a href="{escape(target)}">{escape(label)}</a></p>'
                        if target
                        else f"<p>{escape(label)} (source file not included; export with Effects or Full to include it)</p>"
                    )
                elif kind == "a2ui":
                    content.append(
                        '<p class="meta">Saved interactive view. Open the enhanced review to see it.</p>'
                    )
                elif kind == "notice" and isinstance(part.get("text"), str) and part.get("text"):
                    content.append(f'<p class="notice">{escape(part["text"])}</p>')
                else:
                    content.append(
                        f'<p class="meta">Recorded {escape(kind.replace("_", " "))}. The exact record is in Evidence.</p>'
                    )
            if ending := reply_ending(message):
                content.append(ending)
            parts.append(
                f'<article class="{escape(message["role"])}" id="{escape(message["id"])}"><h3>'
                + (
                    "You"
                    if message["role"] == "user"
                    else "CLIO"
                    if message["role"] == "assistant"
                    else escape(message["role"])
                )
                + f'</h3><p class="meta">{escape(message.get("created_at", ""))}</p>'
                + (
                    "".join(content)
                    or '<p class="meta">No visible content was recorded for this message.</p>'
                )
                + "</article>"
            )
        sections.append(
            f'<section id="{escape(row["session"]["id"])}"><h2>{escape(row["session"]["title"])}</h2>'
            + "".join(parts)
            + "</section>"
        )
    science_html = _science_log_section(transcript.get("science_log"))
    science_nav = '<a href="#science-log">Science log</a>' if science_html else ""
    body = (
        '<main><header><p class="eyebrow">CLIO session archive</p>'
        f"<h1>{escape(transcript['session']['title'])}</h1><p>{escape(manifest['mode'].title())} export, "
        f"{len(transcript['messages'])} messages, {len(transcript['tool_records'])} tool records</p>"
        f'<nav><a href="#conversation">Conversation & activity</a>{science_nav}<a href="#saved-images">Captured results</a><a href="#included-files">Files</a>'
        '<a href="#evidence">Evidence & skills</a></nav></header>'
        '<section id="conversation">'
        + "".join(sections)
        + "</section>"
        + science_html
        + renderer.previews()
        + '<section id="included-files"><h2>Included files</h2><p>The archive keeps the full transcript, tool inputs and outputs, traces and loaded skill instructions.</p>'
        '<nav><a href="transcript.json">Raw transcript</a><a href="manifest.json">Complete file inventory and checksums</a><a href="evidence.html">Read tools and skills</a></nav><ul class="files">'
        + "".join(
            f'<li><a href="{escape(relative_link(item["archive_path"]))}">{escape(item["archive_path"])}</a></li>'
            for item in manifest["files"]
            if not item["archive_path"].startswith("workspace/")
        )
        + '</ul><p class="meta">Full workspace files are listed in manifest.json; the enhanced review searches the complete inventory.</p></section></main>'
    )
    if manifest["mode"] == "transcript":
        body = body.split('<section id="included-files">')[0] + "</main>"
        body = body.replace('<a href="#included-files">Files</a>', "")
    return body


def evidence_body(
    transcript: dict[str, Any], manifest: dict[str, Any], snapshot: dict[str, Any] | None = None
) -> str:
    """Keep exact records separate from the human conversation."""
    renderer = DocumentRenderer(manifest, snapshot)
    content = [
        '<main><header><p class="eyebrow">CLIO evidence</p><h1>Recorded work</h1><nav><a href="index.html">Back to conversation</a><a href="#skills">Loaded skills</a><a href="transcript.json">Raw transcript</a><a href="manifest.json">File inventory</a></nav></header>'
    ]
    for row in [transcript, *transcript.get("children", [])]:
        content.append(f"<h2>Tool records for {escape(row['session']['title'])}</h2>")
        for tool in row["tool_records"]:
            content.append(
                f'<article id="{escape(tool["call_id"])}"><h3>{escape(tool.get("tool") or "Historical tool")}: {escape(tool.get("status", "recorded"))}</h3>'
                f'<p class="meta">{escape(tool["call_id"])}</p><h3>Input</h3>'
                + renderer.value(tool.get("input"))
                + '<h3>Output</h3><div class="output">'
                + renderer.value(tool.get("error") or tool.get("output"))
                + "</div><details><summary>Exact record (JSON)</summary><pre>"
                + escape(json.dumps(tool, indent=2, ensure_ascii=False))
                + "</pre></details></article>"
            )
        content.append('<section id="skills"><h2>Loaded skill instructions</h2>')
        for skill in row["loaded_skills"]:
            content.append(
                "<article><h3>"
                + escape(skill.get("skill_id", "Skill"))
                + "</h3>"
                + "<details><summary>Show loaded skill instructions</summary>"
                + renderer.text(skill.get("content", "The original body was not recorded."))
                + "</details>"
                + "</article>"
            )
        content.append("</section><h2>Recording coverage</h2>" + renderer.value(row["recording"]))
    content.append(
        "<h2>Unavailable or excluded files</h2>" + renderer.value(manifest["omissions"]) + "</main>"
    )
    if snapshot and snapshot.get("failures"):
        content.insert(
            -1, "<h2>Uncaptured visual dependencies</h2>" + renderer.value(snapshot["failures"])
        )
    return "".join(content)


def embedded_evidence(
    transcript: dict[str, Any], manifest: dict[str, Any], snapshot: dict[str, Any]
) -> str:
    """Keep skills and exact records inside the same HTML document."""
    content = evidence_body(transcript, manifest, snapshot)
    content = content.replace("<main>", '<main id="evidence">', 1).replace(
        'href="index.html"', 'href="#conversation"'
    )
    if manifest["mode"] == "transcript":
        content = content.replace(
            '<a href="transcript.json">Raw transcript</a><a href="manifest.json">File inventory</a>',
            "",
        )
    return content


_FALLBACK_MAX_MESSAGES = 20
_FALLBACK_MAX_PART_CHARS = 4_000
_FALLBACK_FULL_SCIENCE_LOG_ENTRIES = 40
_FALLBACK_MAX_CONCLUSIONS = 5


def _bounded_science_log_summary(science_log: dict[str, Any]) -> str:
    """Render a compact Science log summary when a study has too many entries for static DOM."""
    from clio_agent.gact.science_log.report import human_entry_labels  # noqa: PLC0415

    entries = [e for e in science_log.get("entries") or () if isinstance(e, dict)]
    stops = [s for s in science_log.get("stops") or () if isinstance(s, dict)]
    labels = human_entry_labels(entries)
    prose_id_re = re.compile(
        r"(?i)\b(?:(?:question|hypothesis|experiment|observation|evidence|"
        r"conclusion|check|reframe|conflict)\s+)?(e_[0-9a-f]{6,})\b"
    )

    def _clean(raw: Any) -> str:
        text_val = str(raw or "").strip()
        if not text_val:
            return ""
        return prose_id_re.sub(
            lambda m: labels.get(m.group(1).lower(), m.group(0)),
            text_val,
        )

    questions = [e for e in entries if e.get("type") == "question"]
    active_questions = [
        q for q in questions if str(q.get("status") or "") not in {"superseded", "reframed"}
    ]
    title_entry = (
        active_questions[-1] if active_questions else (questions[-1] if questions else None)
    )
    study_title = (
        _clean((title_entry.get("fields") or {}).get("statement") or "Study")
        if title_entry is not None
        else "Study"
    )
    conclusions = [e for e in entries if e.get("type") == "conclusion"]

    blocks: list[str] = [
        '<section id="science-log" class="export-section">',
        "<h2>Science log</h2>",
        f"<h3>{escape(study_title)}</h3>",
        f'<p class="meta">{_science_log_counts(entries, len(stops))}</p>',
    ]
    if conclusions:
        blocks.append("<h3>Answer</h3>")
        for conclusion in reversed(conclusions[-_FALLBACK_MAX_CONCLUSIONS:]):
            fields = conclusion.get("fields") or {}
            label = labels.get(str(conclusion.get("id") or ""), "Answer")
            answer_text = _clean(fields.get("answer"))
            if len(answer_text) > _FALLBACK_MAX_PART_CHARS:
                answer_text = answer_text[:_FALLBACK_MAX_PART_CHARS] + "\n\n..."
            blocks.append(
                f'<div class="science-card"><h4>{escape(label)}</h4>'
                + (f"<p><strong>{escape(answer_text)}</strong></p>" if answer_text else "")
                + "</div>"
            )
    blocks.append(
        f'<p class="meta">Complete study log ({len(entries)} entries) is stored in compressed '
        "archive pieces inside this HTML file and opens in the interactive viewer.</p></section>"
    )
    return "".join(blocks)


def enhanced_fallback_body(transcript: dict[str, Any], manifest: dict[str, Any]) -> str:
    """Render a bounded script-free summary for interactive piece-backed HTML exports.

    Keeps small-session root prose readable without JS while preventing giant multi-session
    studies from bloating the static DOM with millions of nodes before the viewer mounts.
    """
    renderer = DocumentRenderer(manifest, None)
    rows = [transcript, *transcript.get("children", [])]
    total_sessions = len(rows)
    total_messages = sum(len(row.get("messages", [])) for row in rows)
    total_tools = sum(len(row.get("tool_records", [])) for row in rows)
    total_skills = sum(len(row.get("loaded_skills", [])) for row in rows)

    session = transcript["session"]
    mode = str(manifest.get("mode", transcript.get("mode", "transcript")))
    exported_at = transcript.get("exported_at")
    meta_parts = [f"Session {session['id']}"]
    if exported_at:
        meta_parts.append(f"Exported {exported_at}")
    meta_parts.append(f"{mode.title()} export")

    root_messages = transcript.get("messages", [])
    articles: list[str] = []
    for message in root_messages[:_FALLBACK_MAX_MESSAGES]:
        prose_blocks: list[str] = []
        for part in message.get("parts", []):
            kind = part.get("type")
            if kind == "notice" and isinstance(part.get("text"), str) and part.get("text"):
                prose_blocks.append(f'<p class="notice">{escape(part["text"])}</p>')
                continue
            if part.get("omitted_from_export") is True and isinstance(part.get("placeholder"), str):
                prose_blocks.append(f'<p class="notice">{escape(part["placeholder"])}</p>')
                continue
            if kind != "text":
                continue
            raw_text = str(part.get("text") or "")
            if not raw_text:
                continue
            if len(raw_text) > _FALLBACK_MAX_PART_CHARS:
                raw_text = raw_text[:_FALLBACK_MAX_PART_CHARS] + "\n\n..."
            prose_blocks.append(renderer.text(raw_text))
        if ending := reply_ending(message):
            prose_blocks.append(ending)
        if not prose_blocks:
            continue
        role = str(message.get("role") or "")
        speaker = "You" if role == "user" else ("CLIO" if role == "assistant" else role)
        articles.append(
            f'<article class="{escape(role)}" id="{escape(message.get("id", ""))}">'
            f"<h3>{escape(speaker)}</h3>"
            f'<p class="meta">{escape(message.get("created_at", ""))}</p>'
            + "".join(prose_blocks)
            + "</article>"
        )
    if len(root_messages) > _FALLBACK_MAX_MESSAGES:
        articles.append(
            f'<p class="meta">Showing the first {_FALLBACK_MAX_MESSAGES} of '
            f"{len(root_messages)} root messages in the static fallback. Open this file in a "
            "browser with JavaScript enabled to inspect the complete archive.</p>"
        )

    children = transcript.get("children") or []
    children_html = (
        f'<section class="export-section"><h2>Child sessions ({len(children)})</h2>'
        "<p>Child session transcripts, tool outputs, and raw trace records are stored in "
        "compressed archive pieces inside this HTML file and open on demand in the "
        "interactive viewer.</p></section>"
        if children
        else ""
    )

    science_log = transcript.get("science_log")
    science_html = ""
    if isinstance(science_log, dict) and science_log.get("in_study"):
        entries = [e for e in science_log.get("entries") or () if isinstance(e, dict)]
        science_html = (
            _science_log_section(science_log)
            if len(entries) <= _FALLBACK_FULL_SCIENCE_LOG_ENTRIES
            else _bounded_science_log_summary(science_log)
        )

    return (
        '<main><header><p class="eyebrow">CLIO session archive</p>'
        f"<h1>{escape(session['title'])}</h1>"
        f'<p class="meta">{escape(", ".join(meta_parts))}</p>'
        f"<p>{total_sessions} session(s), {total_messages} messages, "
        f"{total_tools} tool calls, {total_skills} loaded skills</p></header>"
        '<section id="conversation">'
        + "".join(articles)
        + "</section>"
        + children_html
        + science_html
        + "</main>"
    )
