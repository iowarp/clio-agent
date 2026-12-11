"""Document publication retains editable artifacts and version-bound PDF previews."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from pathlib import Path
from typing import cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from clio_agent.gact import context
from clio_agent.gact.agents.resolution import session_agent_def
from clio_agent.gact.agents.tool_instrumentation import pop_declared_structured_content
from clio_agent.gact.app import build_app
from clio_agent.gact.artifacts.designation_tool import (
    PREVIEW_FAILED_NOTE,
    PREVIEW_NOTE,
    build_create_artifact_tool,
)
from clio_agent.gact.documents import renditions
from clio_agent.gact.documents.profiles import document_format
from clio_agent.runtime.document_stack.process import _windows_dacl_protected
from tests.test_gact.test_document_artifacts import _pin, _workspace_session


@pytest.fixture(autouse=True)
def _consume_declared_structured_content() -> Iterator[None]:
    """Stand in for the tool boundary these tests bypass by calling ``.func`` directly.

    The artifact tool declares its structured result for the boundary to pop. Left
    in the worker's context, it was read as a later test's declaration.
    """
    yield
    pop_declared_structured_content()


pytestmark = pytest.mark.usefixtures("host_agent_executor")


@pytest.mark.parametrize(
    ("default", "first", "last", "preview_index"),
    [(False, True, None, 0), (True, None, False, 0), (None, False, True, 2)],
)
def test_batch_preview_overrides_remain_bound_to_their_source_after_a_rejected_item(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    default: bool | None,
    first: bool | None,
    last: bool | None,
    preview_index: int,
) -> None:
    """Mixed batches can publish one preview while retaining other editable sources."""
    root = tmp_path / "workspace"
    root.mkdir()
    sources = [root / "first.docx", root / "last.docx"]
    for source in sources:
        source.write_bytes(source.name.encode())

    def convert(path: Path, output: Path) -> tuple[Path, str]:
        pdf = output / f"{path.stem}.pdf"
        pdf.write_bytes(b"%PDF-1.7\npreview")
        return pdf, "test-converter"

    monkeypatch.setattr(renditions, "_convert_to_pdf", convert)
    with TestClient(build_app(sessions_path=tmp_path / "sessions.json")) as client:
        _, session_id = _workspace_session(client, root)
        app_token = context.set_app(cast(FastAPI, client.app))
        session_token = context.set_session_id(session_id)
        try:
            result = build_create_artifact_tool(session_agent_def(client.app, session_id)).func(
                artifacts=[
                    {"path": str(sources[0]), "kind": "report", "pdf_preview": first},
                    {"path": str(root / "missing.docx"), "kind": "report"},
                    {"path": str(sources[1]), "kind": "report", "pdf_preview": last},
                ],
                pdf_preview=default,
            )
        finally:
            context.reset(session_token)
            context.reset(app_token)
        assert result["created"] == 2 and result["rejected"] == 1
        assert len(result["pdf_previews"]) == 1
        preview = result["pdf_previews"][0]
        expected = result["artifacts"][preview_index]["artifact_id"]
        assert preview["source_artifact_id"] == expected
        # Whether to publish the PDF is said with the preview, not in the tool description.
        assert preview["note"] == PREVIEW_NOTE
        manifest = client.get(f"/v1/artifacts/{expected}/document").json()
        assert manifest["pdf_rendition_artifact_id"] == preview["artifact_id"]
        assert [source.read_bytes() for source in sources] == [b"first.docx", b"last.docx"]


def test_pdf_preview_is_persisted_reused_and_bound_to_immutable_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "workspace"
    root.mkdir()
    source = root / "report.docx"
    source.write_bytes(b"original document")
    seen: list[bytes] = []

    def convert(path: Path, output: Path) -> tuple[Path, str]:
        assert path.is_relative_to(root / ".tmp")
        assert output.is_relative_to(root / ".tmp")
        assert not _windows_dacl_protected(output)
        seen.append(path.read_bytes())
        pdf = output / "report.pdf"
        pdf.write_bytes(b"%PDF-1.7\n" + path.read_bytes())
        return pdf, "test-converter"

    monkeypatch.setattr(renditions, "_convert_to_pdf", convert)
    with TestClient(build_app(sessions_path=tmp_path / "sessions.json")) as client:
        workspace_id, session_id = _workspace_session(client, root)
        first = _pin(client, session_id, source.name)
        source.write_bytes(b"new document")
        endpoint = f"/v1/artifacts/{first['artifact_id']}/renditions?session_id={session_id}"
        preview = client.post(endpoint, json={"format": "pdf"})
        assert preview.status_code == 200, preview.text
        pdf_id = preview.json()["artifact"]["artifact_id"]
        listing = client.get(
            f"/v1/workspaces/{workspace_id}/files?include_hidden=true&exclude_service_storage=true"
        ).json()
        preview_paths = [row["path"] for row in listing["entries"] if row["path"].endswith(".pdf")]
        # The persisted preview is CLIO document machinery, omitted from the Files listing.
        assert preview_paths == []
        persisted = list((root / "artifacts" / "document-previews").rglob("*.pdf"))
        assert len(persisted) == 1
        assert (
            client.post(endpoint, json={"format": "pdf"}).json()["artifact"]["artifact_id"]
            == pdf_id
        )
        manifest = client.get(f"/v1/artifacts/{first['artifact_id']}/document").json()
        assert manifest["pdf_rendition_artifact_id"] == pdf_id
        assert client.get(f"/v1/artifacts/{pdf_id}/document/content").content.endswith(
            b"original document"
        )
        second = _pin(client, session_id, source.name)
        assert (
            client.get(f"/v1/artifacts/{second['artifact_id']}/document").json()[
                "pdf_rendition_artifact_id"
            ]
            == ""
        )
        second_preview = client.post(
            f"/v1/artifacts/{second['artifact_id']}/renditions?session_id={session_id}",
            json={"format": "pdf"},
        )
        assert second_preview.status_code == 200, second_preview.text
        assert second_preview.json()["artifact"]["artifact_id"] != pdf_id
    assert seen == [b"original document", b"new document"]
    # Only the CLIO-written search and git ignore markers remain in the document scratch.
    assert sorted(p.name for p in (root / ".tmp" / "clio-documents").iterdir()) == [
        ".gitignore",
        ".ignore",
    ]


def test_unavailable_workspace_scratch_keeps_the_accepted_source_artifact(tmp_path: Path) -> None:
    root = tmp_path / "workspace"
    root.mkdir()
    source = root / "report.docx"
    source.write_bytes(b"editable source")
    (root / ".tmp").write_text("occupied by an existing file")
    with TestClient(build_app(sessions_path=tmp_path / "sessions.json")) as client:
        _, session_id = _workspace_session(client, root)
        app_token = context.set_app(cast(FastAPI, client.app))
        session_token = context.set_session_id(session_id)
        try:
            result = build_create_artifact_tool(session_agent_def(client.app, session_id)).func(
                path=str(source), kind="report"
            )
        finally:
            context.reset(session_token)
            context.reset(app_token)
        assert result["created"] == 1
        assert result["pdf_previews"][0]["error"]
        assert result["pdf_previews"][0]["note"] == PREVIEW_FAILED_NOTE
        original_id = result["artifacts"][0]["artifact_id"]
        assert (
            client.get(f"/v1/artifacts/{original_id}/document/content").content
            == source.read_bytes()
        )


def test_retained_pdf_restores_an_agent_addressable_workspace_copy_without_reconversion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "workspace"
    root.mkdir()
    source = root / "report.docx"
    source.write_bytes(b"editable source")
    conversions: list[Path] = []

    def convert(path: Path, output: Path) -> tuple[Path, str]:
        conversions.append(path)
        pdf = output / "report.pdf"
        pdf.write_bytes(b"%PDF-1.7\nretained preview")
        return pdf, "test-converter"

    monkeypatch.setattr(renditions, "_convert_to_pdf", convert)
    with TestClient(build_app(sessions_path=tmp_path / "sessions.json")) as client:
        _, session_id = _workspace_session(client, root)
        app_token = context.set_app(cast(FastAPI, client.app))
        session_token = context.set_session_id(session_id)
        try:
            tool = build_create_artifact_tool(session_agent_def(client.app, session_id)).func
            first = tool(path=str(source), kind="report")["pdf_previews"][0]
            preview_path = Path(first["path"])
            assert preview_path.resolve().is_relative_to(root)
            expected = preview_path.read_bytes()
            preview_path.unlink()
            restored = tool(path=str(source), kind="report")["pdf_previews"][0]
            assert restored["artifact_id"] == first["artifact_id"]
            assert Path(restored["path"]).read_bytes() == expected
        finally:
            context.reset(session_token)
            context.reset(app_token)
    assert len(conversions) == 1


@pytest.mark.parametrize(
    "condition", ["valid", "changed-source", "changed-pdf", "failed", "outside-run", "malformed"]
)
def test_agent_render_is_reused_only_for_its_verified_source_and_pdf(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, condition: str
) -> None:
    """Prepare-document output becomes a retained preview without a second conversion."""
    root = tmp_path / "workspace"
    root.mkdir()
    source = root / "deck.pptx"
    source.write_bytes(b"editable presentation")
    run = root / ".tmp" / "clio-documents" / "output" / "document-agent-render"
    run.mkdir(parents=True)
    pdf = (root if condition == "outside-run" else run) / "deck.pdf"
    pdf.write_bytes(b"%PDF-1.7\nagent-rendered pages")
    manifest = {
        "action": "render",
        "status": "failed" if condition == "failed" else "complete",
        "source_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
        "pdf": str(pdf),
        "pdf_sha256": hashlib.sha256(pdf.read_bytes()).hexdigest(),
    }
    if condition == "changed-source":
        manifest["source_sha256"] = "0" * 64
    if condition == "changed-pdf":
        pdf.write_bytes(b"%PDF-1.7\nchanged after preparation")
    (run / "manifest.json").write_text(
        "malformed json" if condition == "malformed" else json.dumps(manifest), encoding="utf-8"
    )
    conversions: list[Path] = []

    def convert(path: Path, output: Path) -> tuple[Path, str]:
        assert condition != "valid", "A valid prepared PDF must not trigger conversion"
        conversions.append(path)
        fallback = output / "deck.pdf"
        fallback.write_bytes(b"%PDF-1.7\nconverted once")
        return fallback, "test-converter"

    monkeypatch.setattr(renditions, "_convert_to_pdf", convert)
    with TestClient(build_app(sessions_path=tmp_path / "sessions.json")) as client:
        _, session_id = _workspace_session(client, root)
        pinned = _pin(client, session_id, source.name)
        endpoint = f"/v1/artifacts/{pinned['artifact_id']}/renditions?session_id={session_id}"
        response = client.post(endpoint, json={"format": "pdf"})
        assert response.status_code == 200, response.text
        preview = response.json()["artifact"]
        contents = client.get(f"/v1/artifacts/{preview['artifact_id']}/document/content").content
        assert contents == (
            b"%PDF-1.7\nagent-rendered pages"
            if condition == "valid"
            else b"%PDF-1.7\nconverted once"
        )
        assert (
            client.post(endpoint, json={"format": "pdf"}).json()["artifact"]["artifact_id"]
            == (preview["artifact_id"])
        )
        source_manifest = client.get(f"/v1/artifacts/{pinned['artifact_id']}/document").json()
        assert source_manifest["pdf_rendition_artifact_id"] == preview["artifact_id"]
    assert len(conversions) == (0 if condition == "valid" else 1)
    assert source.read_bytes() == b"editable presentation"
    assert (run / "manifest.json").is_file()


@pytest.mark.parametrize("failure", [False, True])
@pytest.mark.parametrize("preview_option", [None, True])
def test_artifact_tool_publishes_optional_pdf_and_preserves_source_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: bool, preview_option: bool | None
) -> None:
    root = tmp_path / "workspace"
    root.mkdir()
    source = root / "budget.xlsx"
    source.write_bytes(b"editable workbook")

    def convert(path: Path, output: Path) -> tuple[Path, str]:
        if failure:
            raise renditions.RenditionUnavailableError("LibreOffice unavailable")
        pdf = output / "budget.pdf"
        pdf.write_bytes(b"%PDF-1.7\npreview")
        return pdf, "test-converter"

    monkeypatch.setattr(renditions, "_convert_to_pdf", convert)
    with TestClient(build_app(sessions_path=tmp_path / "sessions.json")) as client:
        _, session_id = _workspace_session(client, root)
        app = cast(FastAPI, client.app)
        app_token = context.set_app(app)
        session_token = context.set_session_id(session_id)
        try:
            result = build_create_artifact_tool(session_agent_def(client.app, session_id)).func(
                path=str(source), kind="report", pdf_preview=preview_option
            )
        finally:
            context.reset(session_token)
            context.reset(app_token)
        assert result["created"] == 1, result
        from clio_agent.gact.artifacts.registry import get_registry
        from clio_agent.gact.artifacts.wire import mime_for

        original_id = result["artifacts"][0]["artifact_id"]
        found = get_registry(app).get_by_artifact_id(original_id)
        assert found is not None
        record, version = found
        for extension in ("docx", "pptx", "xlsx", "odt", "ods", "odp"):
            name = f"document.{extension}"
            assert mime_for(version, name) == document_format(name).mime_type
        assert (
            client.get(f"/v1/artifacts/{original_id}/document/content").content
            == source.read_bytes()
        )
        preview = result["pdf_previews"][0]
        assert preview["source_artifact_id"] == original_id
        manifest = client.get(f"/v1/artifacts/{original_id}/document").json()
        if failure:
            assert preview["error"] == "LibreOffice unavailable"
            assert manifest["pdf_rendition_artifact_id"] == ""
        else:
            assert Path(preview["path"]).resolve().is_relative_to(root)
            assert Path(preview["path"]).is_file()
            assert manifest["pdf_rendition_artifact_id"] == preview["artifact_id"]
            assert (
                client.get(f"/v1/artifacts/{preview['artifact_id']}/document").json()["profile"]
                == "pdf"
            )


def test_unavailable_preview_details_carry_the_retry_step_and_its_key() -> None:
    from clio_agent.gact.routes.documents import unavailable_error
    from clio_agent.runtime.package_preparation import REPAIR_ACTION, REPAIR_ACTION_KEY

    error = unavailable_error(
        renditions.RenditionUnavailableError(
            "Office preview is unavailable.",
            next_action=REPAIR_ACTION,
            next_action_key=REPAIR_ACTION_KEY,
        )
    )
    details = cast(dict[str, dict[str, dict[str, str]]], error.detail)["error"]["details"]
    assert error.status_code == 501
    assert details["next_action"] == REPAIR_ACTION
    assert details["next_action_key"] == "health.next.documents_select_retry"


def test_bad_soffice_override_without_managed_office_is_unavailable_not_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from clio_agent.runtime import document_office, package_preparation

    source = tmp_path / "brief.docx"
    source.write_bytes(b"docx")
    monkeypatch.setattr(package_preparation, "preparing_result", lambda: None)
    monkeypatch.setattr(document_office, "office_runtime_root", lambda: tmp_path / "no-office")
    monkeypatch.setenv("CLIO_DOCUMENT_SOFFICE", str(tmp_path / "missing-soffice.exe"))

    with pytest.raises(renditions.RenditionUnavailableError) as raised:
        renditions._convert_to_pdf(source, tmp_path)

    assert raised.value.next_action_key == package_preparation.REPAIR_ACTION_KEY
    assert "CLIO_DOCUMENT_SOFFICE is not an executable file" in raised.value.technical
