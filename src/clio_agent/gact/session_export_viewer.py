"""Self-contained interactive review with a readable script-free fallback."""

from __future__ import annotations

import base64
import gzip
import hashlib
import io
import json
import re
import zipfile
from collections.abc import Iterable
from typing import Any

from clio_agent.gact.session_export_document import CSS, document_body, embedded_evidence, escape
from clio_agent.gact.session_export_projection import (
    archive_transcript_views,
    with_minted_artifacts,
)

_STREAM_CHUNK_BYTES = 1024 * 1024


def _iter_page_parts(
    title: str,
    body_parts: Iterable[str],
    *,
    stylesheet: str = "",
    scripts: tuple[str, ...] = (),
) -> Iterable[str]:
    # Fallback prose rules must not override the native viewer's layered CSS,
    # including dialogs portalled outside its root (for example img height:auto).
    fallback_stylesheet = (
        f"@scope (#archive-document, #archive-status) {{{CSS}}}" if scripts else CSS
    )
    safe_scripts = tuple(re.sub(r"</script", r"<\\/script", s, flags=re.I) for s in scripts)
    hashes = " ".join(
        "'sha256-" + base64.b64encode(hashlib.sha256(s.encode()).digest()).decode() + "'"
        for s in safe_scripts
    )
    script_policy = hashes + " 'unsafe-eval'" if scripts else "'none'"
    # Contained glTF buffers and worker-produced media use fetch(data:/blob:).
    # Permit those embedded bytes while retaining the ban on network requests.
    connect_policy = "blob: data:" if scripts else "'none'"
    policy = (
        f"default-src 'none'; script-src {script_policy}; style-src 'unsafe-inline'; "
        "img-src 'self' blob: data:; media-src 'self' blob: data:; font-src data:; "
        f"worker-src blob:; connect-src {connect_policy}"
    )
    yield (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f'<meta http-equiv="Content-Security-Policy" content="{escape(policy)}">'
        f"<title>{escape(title)} (CLIO archive)</title><style>{fallback_stylesheet}</style>"
    )
    if stylesheet:
        yield "<style>"
        yield stylesheet
        yield "</style>"
    yield "</head><body>"
    yield from body_parts
    for script in safe_scripts:
        yield "<script>"
        yield script
        yield "</script>"
    yield "</body></html>"


def _page(title: str, body: str, *, stylesheet: str = "", scripts: tuple[str, ...] = ()) -> str:
    return "".join(_iter_page_parts(title, (body,), stylesheet=stylesheet, scripts=scripts))


def _gzip_json_bytes(value: Any) -> bytes:
    encoder = json.JSONEncoder(ensure_ascii=False)
    sink = io.BytesIO()
    buf = bytearray()
    with gzip.GzipFile(fileobj=sink, mode="wb", mtime=0) as gz:
        for piece in encoder.iterencode(value):
            buf.extend(piece.encode("utf-8"))
            if len(buf) >= _STREAM_CHUNK_BYTES:
                gz.write(buf)
                buf.clear()
        if buf:
            gz.write(buf)
            buf.clear()
    return sink.getvalue()


def tool_output_payload(
    archive: zipfile.ZipFile, manifest: dict[str, Any]
) -> tuple[dict[str, str], dict[str, dict[str, str]]]:
    """Each saved tool output once: the viewer's text, or the exact bytes when not text.

    ``tool_output_text`` (keyed by source path) is what the offline viewer and the
    script-free document show. A transcript has no sibling files, so
    ``embedded_tool_outputs`` (keyed by archive path) makes every output recoverable
    byte for byte: UTF-8 text by reference to its ``tool_output_text`` entry, anything
    else as base64. Storing both copies of a large result made one session's export
    110 MB, most of it four whole-array reads held twice.
    """
    text: dict[str, str] = {}
    embedded: dict[str, dict[str, str]] = {}
    transcript = manifest["mode"] == "transcript"
    for item in manifest.get("tool_output_files", []):
        raw = archive.read(item["archive_path"])
        try:
            text[item["source_path"]] = raw.decode("utf-8")
        except UnicodeDecodeError:
            if transcript:
                embedded[item["archive_path"]] = {
                    "encoding": "base64",
                    "data": base64.b64encode(raw).decode(),
                }
            continue
        if transcript:
            embedded[item["archive_path"]] = {
                "encoding": "tool_output_text",
                "key": item["source_path"],
            }
    return text, embedded


def write_archive_review(
    archive: zipfile.ZipFile,
    transcript: dict[str, Any],
    manifest: dict[str, Any],
    visual_review: dict[str, Any] | None = None,
) -> None:
    """Write readable conversation/evidence and optional self-contained enhancement."""

    def write_parts(name: str, parts: Iterable[str]) -> None:
        digest = hashlib.sha256()
        size = 0
        buf = bytearray()
        with archive.open(name, "w", force_zip64=True) as target:
            for piece in parts:
                if not piece:
                    continue
                buf.extend(piece.encode("utf-8"))
                if len(buf) >= _STREAM_CHUNK_BYTES:
                    chunk = bytes(buf)
                    buf.clear()
                    digest.update(chunk)
                    size += len(chunk)
                    target.write(chunk)
            if buf:
                chunk = bytes(buf)
                buf.clear()
                digest.update(chunk)
                size += len(chunk)
                target.write(chunk)
        manifest["files"].append(
            {
                "archive_path": name,
                "bytes": size,
                "sha256": digest.hexdigest(),
            }
        )

    title = transcript["session"]["title"]
    snapshot = dict(visual_review["snapshot"]) if visual_review else {}
    output_text, embedded_outputs = tool_output_payload(archive, manifest)
    snapshot["tool_output_text"] = output_text
    if visual_review is None:
        encoder = json.JSONEncoder(ensure_ascii=False)

        def _plain_body() -> Iterable[str]:
            yield document_body(transcript, manifest, snapshot)
            yield embedded_evidence(transcript, manifest, snapshot)
            yield '<script type="application/json" id="clio-export-data">'
            for token in encoder.iterencode(
                {
                    "transcript": transcript,
                    "manifest": manifest,
                    "snapshot": snapshot,
                    "embedded_tool_outputs": embedded_outputs,
                }
            ):
                yield token.replace("<", "\\u003c")
            yield "</script>"

        write_parts("index.html", _iter_page_parts(title, _plain_body()))
        return
    javascript = str(visual_review["javascript"])
    # Keep the native viewer inside the one HTML without embedding its large
    # uncompressed bundle. This is ordinary inline code after decompression;
    # no companion asset requests or new network permissions are introduced.
    packed_viewer = base64.b64encode(gzip.compress(javascript.encode(), mtime=0)).decode()
    loader = (
        "new Response(new Blob([Uint8Array.from(atob("
        + json.dumps(packed_viewer)
        + "),c=>c.charCodeAt(0))]).stream().pipeThrough(new DecompressionStream('gzip')))"
        ".text().then(source=>(0,eval)(source)).catch(error=>{"
        "document.getElementById('archive-status').textContent="
        "'Interactive review could not start; the saved document remains readable. '+error;});"
    )
    del packed_viewer
    stylesheet = str(visual_review["stylesheet"])
    data = {
        "transcript": transcript,
        "transcript_views": with_minted_artifacts(archive_transcript_views(transcript), manifest),
        "manifest": manifest,
        "snapshot": snapshot,
        "embedded_tool_outputs": embedded_outputs,
    }
    compressed = _gzip_json_bytes(data)
    del data
    bootstrap = "window.CLIO_EXPORT_DATA=" + json.dumps(base64.b64encode(compressed).decode()) + ";"
    del compressed

    def _enhanced_body() -> Iterable[str]:
        # Enhancement has a separate mount. Decoder/renderer failures leave the saved
        # document available rather than replacing it with an empty div.
        yield '<div id="archive-status" role="status"></div><div id="archive-document">'
        yield document_body(transcript, manifest, snapshot)
        yield embedded_evidence(transcript, manifest, snapshot)
        yield '</div><div id="root" hidden></div>'

    write_parts(
        "index.html",
        _iter_page_parts(
            title, _enhanced_body(), stylesheet=stylesheet, scripts=(bootstrap, loader)
        ),
    )


def render_archive_review(transcript: dict[str, Any], manifest: dict[str, Any]) -> str:
    """Render a complete human conversation and activity without running CLIO or JS."""
    return _page(transcript["session"]["title"], document_body(transcript, manifest))
