"""Export boundary for A2UI producer tools: workspace file paths become artifacts.

A surface is rendered by a viewer that may run on another machine than this
service (a desktop or web client connected to a remote CLIO), so a URL-valued
component field (``url`` / ``uri`` / ``dataUri``, or a media field the
validator lists in ``A2UI_MEDIA_URL_FIELDS`` such as ``clio.compare.v1``'s
``before``/``after``) that names a file on the
service's disk can never be fetched as-is. Rendering a workspace file in a UI
is *exporting* it, and CLIO mints artifact identity at the export boundary
(``docs/design/artifacts-research-2026-07.md``: registration, not authorship).

So before a producer tool validates its components, every URL-keyed literal
that is a filesystem path (relative, absolute, a Windows drive path, or a
``file:`` URL) and names an existing file inside the session's workspace is
registered through the SAME harness mint funnel the user-pin channel uses
(content-addressed: re-exporting unchanged bytes dedups onto the existing
version) and replaced by its ``artifact://<artifact-id>`` reference. Every
export is reported back in the tool result (``exported_artifacts``) so the
model sees exactly which path became which artifact -- nothing is rewritten
silently. A path that names no file in the workspace is a typed refusal that
says what a viewer can fetch; a value with any other scheme is left untouched
for the catalog validator to judge.

An external ``https:`` URL is admitted, but viewers never load it (they show
a link naming the host), so each one is reported too (``external_urls`` plus
an ``external_url_notice`` worded by :mod:`clio_agent.gact.a2ui_catalogs.
media_sources`) and the model can switch to a downloaded workspace copy in
one step. An ``http:`` URL is refused with the same recovery, since the
validator would refuse it anyway with a hint about schemas, not media.
"""

from __future__ import annotations

import copy
import hashlib
import os
import re
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit
from urllib.request import url2pathname

from clio_agent import paths
from clio_agent.file_urls import file_url_path
from clio_agent.gact.a2ui_catalogs.media_sources import (
    external_url_notice,
    insecure_url_detail,
)
from clio_agent.gact.a2ui_catalogs.validation import (
    OPEN_URL_FUNCTION,
    field_label,
    is_allowed_a2ui_url,
    is_loopback_link,
    is_url_field,
    media_url_field,
)
from clio_agent.gact.a2ui_producer._refusal import refusal
from clio_agent.platform_paths import path_is_within

if TYPE_CHECKING:
    from fastapi import FastAPI

#: The producer designation stamped on artifacts minted at this boundary.
A2UI_EXPORT_DESIGNATION = "a2ui-export"

_SAFE_SEGMENT_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_SAFE_NAME_CHARS_RE = re.compile(r"[^A-Za-z0-9_-]+")
_SAFE_SUFFIX_RE = re.compile(r"^\.[A-Za-z0-9]{1,16}$")
_COPY_CHUNK_BYTES = 1024 * 1024


def _safe_session_segment(session_id: str) -> str:
    if _SAFE_SEGMENT_RE.fullmatch(session_id):
        return session_id
    return "session-" + hashlib.sha256(session_id.encode("utf-8")).hexdigest()[:24]


def _safe_staged_filename(digest: str, publish_rel: str) -> str:
    raw_name = Path(publish_rel).name
    suffix = Path(raw_name).suffix
    safe_suffix = suffix.lower() if _SAFE_SUFFIX_RE.fullmatch(suffix) else ""
    raw_stem = Path(raw_name).stem if safe_suffix else raw_name
    safe_stem = _SAFE_NAME_CHARS_RE.sub("_", raw_stem).strip("_")[:64] or "export"
    return f"{digest[:16]}-{safe_stem}{safe_suffix}"


def _path_candidate(value: str) -> str | None:
    """Return the filesystem path ``value`` denotes, or ``None`` if it is a URL.

    A value with no scheme, a Windows drive path (``D:\\x`` parses as scheme
    ``d``) or a ``file:`` URL is a path; anything else carries a real scheme
    and is the validator's to judge.
    """

    stripped = value.strip()
    if not stripped:
        return None
    parts = urlsplit(stripped)
    scheme = parts.scheme.lower()
    if scheme == "file":
        local = file_url_path(stripped)
        return str(local) if local is not None else url2pathname(parts.path)
    if not scheme:
        return stripped
    if len(scheme) == 1 and stripped[1:3] in (":\\", ":/"):
        return stripped
    return None


#: The suffix that asks for a live binding: ``data/status.csv@latest``.
_LATEST_SUFFIX = "@latest"


def _live_path(path: str, key: str) -> tuple[str, bool]:
    """``(path, live)``: a ``dataUri`` path ending in ``@latest`` names its file, live.

    Any other property keeps the path as written: only a data source follows a file's
    versions.
    """

    if key.lower() != "datauri" or not path.endswith(_LATEST_SUFFIX):
        return path, False
    return path[: -len(_LATEST_SUFFIX)], True


class _Exporter:
    """Resolve and mint path literals for ONE producer call (memoized per path)."""

    def __init__(self, app: "FastAPI", session_id: str) -> None:
        from clio_agent.gact.artifacts.minting import (  # noqa: PLC0415
            _session_workspace_id,
            _workspace_root,
        )

        self.app = app
        self.session_id = session_id
        self.workspace_id = _session_workspace_id(app, session_id)
        self.root = _workspace_root(app, self.workspace_id)
        self.exported: list[dict[str, Any]] = []
        self.external: list[dict[str, Any]] = []
        self._minted: dict[Path, dict[str, Any]] = {}
        self._publish_rel: dict[Path, str] = {}

    def resolve(self, raw: str, path: str, *, where: str = "") -> Path | dict[str, Any]:
        """Return the contained existing file for ``path``, or a typed refusal.

        ``where`` names the field ``raw`` was given in, so the refusal says which one.
        """

        from clio_agent.gact.artifacts.minting import _contained  # noqa: PLC0415
        from clio_agent.runtime.session_scratch import (  # noqa: PLC0415
            is_in_session_scratch,
            resolve_session_publish_file,
            session_publish_dir,
        )

        publish_root = session_publish_dir(self.session_id, create=False)
        if self.root is not None:
            candidate = Path(path).expanduser()
            ws_candidate = candidate if candidate.is_absolute() else self.root / candidate
            if _contained(ws_candidate, self.root):
                resolved = ws_candidate.resolve(strict=False)
                if resolved.is_file():
                    return resolved
            if candidate.is_absolute():
                published = resolve_session_publish_file(self.session_id, candidate)
                if published is not None and publish_root is not None:
                    self._publish_rel[published] = published.relative_to(publish_root).as_posix()
                    return published
                if is_in_session_scratch(self.session_id, candidate):
                    publish_hint = (
                        f" or in this session's publishable view-output folder ({publish_root})"
                        if publish_root is not None
                        else ""
                    )
                    return refusal(
                        "a2ui_url_unresolved",
                        detail=(
                            f"{where + ': ' if where else ''}"
                            f"{raw!r} is inside this session's private scratch folder, which "
                            "is never exported to viewers. Save generated files meant for a "
                            f"view in this session's workspace ({self.root}){publish_hint}."
                        ),
                    )
            where_root = (
                f"this session's workspace ({self.root}) or its publishable view-output "
                f"folder ({publish_root})"
                if publish_root is not None
                else f"this session's workspace ({self.root})"
            )
        else:
            where_root = "this session's workspace (none is bound, so nothing can be exported)"
        return refusal(
            "a2ui_url_unresolved",
            detail=(
                f"{where + ': ' if where else ''}"
                f"{raw!r} is neither a URL the viewer can fetch nor an existing file "
                f"inside {where_root}. A surface is rendered by a viewer that may run on "
                "another machine, so it cannot read paths on this service's disk: a "
                "file inside the workspace (or the session's publishable output folder) "
                "is exported as an artifact when referenced by its path, and anything "
                "else needs an https: URL or an artifact:, resource: or plugin-asset: "
                "reference."
            ),
        )

    def _stage_publish_file(self, source: Path, publish_rel: str) -> Path:
        """Copy an explicitly published session file into workspace-managed state.

        Never leaves a private scratch path on the minted artifact, survives ephemeral
        scratch deletion and server restarts, and remains servable through the standard
        CAS / workspace-state artifact ladder without writing into the user's workspace.
        """

        from clio_agent.runtime.session_scratch import resolve_session_publish_file  # noqa: PLC0415

        if self.root is None:
            raise ValueError("session workspace root is unresolvable")
        verified = resolve_session_publish_file(self.session_id, source)
        if verified is None:
            raise ValueError("source is no longer inside this session's publishable output folder")
        state_root = paths.workspace_state_dir(self.root).resolve(strict=False)
        export_dir = (state_root / "a2ui-exports" / _safe_session_segment(self.session_id)).resolve(
            strict=False
        )
        if not path_is_within(export_dir, state_root):
            raise ValueError("staged export directory escapes managed workspace state")
        export_dir.mkdir(parents=True, exist_ok=True)
        hasher = hashlib.sha256()
        tmp_path: Path | None = None
        try:
            with (
                verified.open("rb") as src,
                tempfile.NamedTemporaryFile(
                    dir=export_dir, prefix=".tmp-export-", delete=False
                ) as tmp,
            ):
                tmp_path = Path(tmp.name)
                while chunk := src.read(_COPY_CHUNK_BYTES):
                    hasher.update(chunk)
                    tmp.write(chunk)
            digest = hasher.hexdigest()
            target = (export_dir / _safe_staged_filename(digest, publish_rel)).resolve(strict=False)
            if not path_is_within(target, state_root):
                raise ValueError("staged export path escapes managed workspace state")
            if target.is_file():
                tmp_path.unlink(missing_ok=True)
            else:
                os.replace(tmp_path, target)
            tmp_path = None
            return target
        finally:
            if tmp_path is not None:
                tmp_path.unlink(missing_ok=True)

    def mint(
        self, resolved: Path, *, raw: str, component_id: str, prop: str, live: bool = False
    ) -> str | dict[str, Any]:
        """Mint (or dedup onto) the artifact for ``resolved``; return its reference."""

        from clio_agent.gact.artifacts.designation import kind_for_path  # noqa: PLC0415
        from clio_agent.gact.artifacts.minting import (  # noqa: PLC0415
            artifact_name_for_path,
            mint_artifact,
        )
        from clio_agent.gact.artifacts.model_identity import artifact_id_uri  # noqa: PLC0415
        from clio_agent.gact.artifacts.records import Mechanism  # noqa: PLC0415
        from clio_agent.gact.artifacts.storage import ingest_artifact_identity  # noqa: PLC0415

        publish_rel = self._publish_rel.get(resolved)
        cached = self._minted.get(resolved)
        if cached is None:
            try:
                if publish_rel is not None:
                    staged = self._stage_publish_file(resolved, publish_rel)
                    mint_path = staged
                    logical_name = (
                        f"a2ui-publish/{_safe_session_segment(self.session_id)}/{publish_rel}"
                    )
                    producer: dict[str, Any] = {
                        "designation": A2UI_EXPORT_DESIGNATION,
                        "session_id": self.session_id,
                        "source": "session_publish",
                    }
                else:
                    mint_path = resolved
                    logical_name = artifact_name_for_path(resolved)
                    producer = {
                        "designation": A2UI_EXPORT_DESIGNATION,
                        "session_id": self.session_id,
                    }
                ingested = ingest_artifact_identity(self.app, mint_path, workspace_root=self.root)
                version = mint_artifact(
                    self.app,
                    self.session_id,
                    name=logical_name,
                    workspace_id=self.workspace_id,
                    evidence=ingested.evidence,
                    kind=kind_for_path(mint_path),
                    mechanism=Mechanism.HARNESS,
                    producer=producer,
                    custody=ingested.custody,
                    path=str(mint_path),
                    ingested=ingested,
                    not_ingested_size=ingested.not_ingested_size,
                )
            except (OSError, ValueError) as exc:
                return refusal(
                    "a2ui_url_export_failed",
                    detail=f"{raw!r} could not be registered as an artifact: {exc}",
                )
            if version is None:
                return refusal(
                    "a2ui_url_export_failed",
                    detail=f"{raw!r} could not be registered as an artifact",
                )
            cached = {
                "artifact_id": version.artifact_id,
                "uri": artifact_id_uri(version.artifact_id),
                "name": logical_name,
                "version": version.version,
            }
            self._minted[resolved] = cached
        reported_path = f"publish/{publish_rel}" if publish_rel is not None else raw
        entry = {"component_id": component_id, "property": prop, "path": reported_path, **cached}
        if live:
            from urllib.parse import quote  # noqa: PLC0415

            # The view follows the file: a named reference at its latest version, so a
            # later version of the same file reaches it without the view being rebuilt.
            entry["uri"] = f"artifact://{self.workspace_id}/{quote(str(cached['name']))}@latest"
        entry["binding"] = "live" if live else "pinned"
        self.exported.append(entry)
        return str(entry["uri"])

    def walk(
        self,
        value: Any,
        component_id: str,
        *,
        link: bool = False,
        component: str = "",
        field: tuple[str | int, ...] = (),
    ) -> dict[str, Any] | None:
        """Rewrite path literals in ``value`` in place; return a refusal to stop.

        ``link`` marks an ``openUrl`` call's ``args``, whose ``url`` may be a loopback
        ``http:`` page (:func:`is_loopback_link`), kept as written. ``component`` and
        ``field`` locate ``value`` inside its component, so a media field whose name
        says nothing about URLs (``clio.compare.v1``'s ``before``) is found too.
        """

        if isinstance(value, list):
            for index, item in enumerate(value):
                stop = self.walk(item, component_id, component=component, field=(*field, index))
                if stop is not None:
                    return stop
            return None
        if not isinstance(value, dict):
            return None
        open_url = value.get("call") == OPEN_URL_FUNCTION
        for key, item in value.items():
            child = (*field, key)
            if isinstance(item, str) and is_url_field(component, child):
                if link and key == "url" and is_loopback_link(item):
                    continue
                where = field_label(component, component_id, child)
                parts = urlsplit(item.strip())
                scheme = parts.scheme.lower()
                if scheme == "http":
                    return refusal(
                        "a2ui_url_unresolved", detail=f"{where}: {insecure_url_detail(item)}"
                    )
                if is_allowed_a2ui_url(item, media=media_url_field(component, child)):
                    if scheme == "https":
                        self.external.append(
                            {
                                "component_id": component_id,
                                "property": key,
                                "url": item,
                                "host": parts.hostname or "",
                            }
                        )
                    continue
                path = _path_candidate(item)
                if path is None:
                    continue
                path, live = _live_path(path, key)
                resolved = self.resolve(item, path, where=where)
                if isinstance(resolved, dict):
                    return resolved
                reference = self.mint(
                    resolved, raw=item, component_id=component_id, prop=key, live=live
                )
                if isinstance(reference, dict):
                    return reference
                value[key] = reference
            else:
                stop = self.walk(
                    item,
                    component_id,
                    link=open_url and key == "args",
                    component=component,
                    field=child,
                )
                if stop is not None:
                    return stop
        return None


def export_workspace_paths(
    app: "FastAPI", session_id: str, components: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], dict[str, Any]] | dict[str, Any]:
    """Export workspace file paths in URL-keyed props as artifacts (see module doc).

    Args:
        app: The GACT app.
        session_id: The producing session (its workspace bounds what is exported).
        components: The producer call's components; never mutated.

    Returns:
        ``(components, report)`` -- a rewritten deep copy plus the result fields
        to merge into the tool result: ``exported_artifacts`` (one entry per
        exported property ``{component_id, property, path, artifact_id, uri,
        name, version, binding}``; ``binding`` is ``live`` for a ``dataUri`` path
        written with ``@latest``, whose ``uri`` is then the named reference
        ``artifact://<workspace>/<name>@latest``, and ``pinned`` otherwise) and ``external_urls`` / ``external_url_notice`` (one
        entry per admitted external URL ``{component_id, property, url,
        host}``), each present only when non-empty -- or a typed refusal dict.
    """

    rewritten = copy.deepcopy(components)
    exporter = _Exporter(app, session_id)
    for component in rewritten:
        component_id = str(component.get("id") or "") if isinstance(component, dict) else ""
        name = str(component.get("component") or "") if isinstance(component, dict) else ""
        stop = exporter.walk(component, component_id, component=name)
        if stop is not None:
            return stop
    report: dict[str, Any] = {}
    if exporter.exported:
        report["exported_artifacts"] = exporter.exported
    if exporter.external:
        report["external_urls"] = exporter.external
        report["external_url_notice"] = external_url_notice(exporter.external)
    return rewritten, report


__all__ = ["A2UI_EXPORT_DESIGNATION", "export_workspace_paths"]
