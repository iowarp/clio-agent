"""The contract between a plugin's page, the app and this server.

The golden files in ``tests/fixtures/plugin_views/`` are decoded here and, copied byte for
byte, by gact-tui (``packages/core/src/v3/plugin-views.test.ts``), so a field one side
renames fails on both. Each file holds valid messages or rows, and broken ones with the
reason they are refused for. After a change, copy the folder to gact-tui's
``packages/core/src/v3/fixtures/plugin-views/``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from clio_agent.gact.views import contract, made_viewers, protocol, selection

ROOT = Path(__file__).resolve().parents[2]
GOLDEN = ROOT / "tests/fixtures/plugin_views"
APP_COPY = ROOT / "external/gact-tui/packages/core/src/v3/fixtures/plugin-views"
KIT = ROOT / "src/clio_agent/gact/views/kit"
KIT_BUILD = ROOT / "external/gact-tui/packages/view-kit/served"

ROWS = {
    "row-tab": contract.PageTabRow,
    "row-viewer": contract.ViewerRow,
    "viewer-list": contract.ViewerList,
    "opening-request": contract.ViewOpeningRequest,
    "opening": contract.ViewOpening,
    "access-requested": contract.ViewAccessRequested,
    "access-settled": contract.ViewAccessSettled,
    "access-answer": contract.ViewAccessAnswer,
    "host-requested": contract.ViewHostRequested,
    "host-settled": contract.ViewHostSettled,
    "host-answer": contract.ViewHostAnswer,
    "proposal-request": contract.ViewProposalRequest,
    "proposal-review": contract.ProposalReview,
    "save-request": contract.SaveRequest,
    "save-outcome": contract.SaveOutcome,
    "reload": contract.ViewReload,
    "view-changed": contract.ViewChanged,
    "tool-progress": contract.ViewToolProgress,
}


def _revive(value: Any) -> Any:
    """Write out the values the files only describe, being too long to hold."""
    if isinstance(value, list):
        return [_revive(item) for item in value]
    if not isinstance(value, dict):
        return value
    if set(value) == {"$repeat"}:
        text, times = value["$repeat"]
        return text * times
    if set(value) == {"$list"}:
        item, times = value["$list"]
        return [item] * times
    return {key: _revive(item) for key, item in value.items()}


def _golden(name: str) -> dict[str, Any]:
    return _revive(json.loads((GOLDEN / f"{name}.json").read_text(encoding="utf-8")))


METHOD_FILES = {
    row["method"]: row
    for row in (_golden(path.stem) for path in sorted(GOLDEN.glob("*.json")))
    if "method" in row
}


def test_the_app_has_a_viewer_for_the_types_the_server_says() -> None:
    assert sorted(made_viewers.APP_FILE_TYPES) == _golden("app-viewers")["file_types"]


def test_every_method_has_a_golden_file() -> None:
    assert set(METHOD_FILES) == set(protocol.VIEW_METHODS)


@pytest.mark.parametrize("method", sorted(METHOD_FILES))
def test_messages_and_results(method: str) -> None:
    file = METHOD_FILES[method]
    sender = protocol.ViewSide(file["from"])
    for message in file["messages"]:
        assert protocol.encode_message(protocol.decode_message(sender, message)) == message
    for result in file.get("results", []):
        assert protocol.encode_result(protocol.decode_result(method, result)) == result
    assert file["refused"]
    for row in file["refused"]:
        with pytest.raises(protocol.ViewProtocolError) as refused:
            if "message" in row:
                protocol.decode_message(sender, row["message"])
            else:
                protocol.decode_result(method, row["result"])
        assert (row["why"], refused.value.reason) == (row["why"], row["reason"])


def test_errors_and_broken_envelopes() -> None:
    file = _golden("envelope")
    assert {row["reason"] for row in file["errors"]} == set(protocol.ViewErrorReason)
    for row in file["errors"]:
        decoded = protocol.decode_message(protocol.ViewSide.clio, row["message"])
        assert decoded.error is not None and decoded.error.reason == row["reason"]
        assert protocol.encode_message(decoded) == row["message"]
    for row in file["refused"]:
        with pytest.raises(protocol.ViewProtocolError) as refused:
            protocol.decode_message(protocol.ViewSide(row["from"]), row["message"])
        assert (row["why"], refused.value.reason) == (row["why"], row["reason"])


@pytest.mark.parametrize("name", sorted(ROWS))
def test_rows(name: str) -> None:
    file = _golden(name)
    for row in file["rows"]:
        assert ROWS[name].decode(row).encode() == row
    for broken in file["refused"]:
        try:
            ROWS[name].decode(broken["row"])
        except protocol.ViewProtocolError:
            continue
        pytest.fail(f"accepted {broken['why']}")


def test_what_an_opening_does_not_offer() -> None:
    for case in _golden("requests-off")["cases"]:
        off = contract.requests_off(
            contract.ViewScope(case["scope"]),
            protocol.ViewPlacement(case["placement"]),
            edits=case["edits"],
            file_writable=case["file_writable"],
            carried=case.get("carried", True),
            fixed=case.get("fixed", False),
            for_export=case.get("for_export", False),
        )
        got = [[row.request, row.reason.value] for row in off]
        assert (case["why"], got) == (case["why"], case["off"])


def test_which_viewer_opens_a_file() -> None:
    table = _golden("viewer-selection")
    for name, key in table["types"].items():
        assert selection.file_type_key(name) == key
    for pattern, name, matches in table["patterns"]:
        assert (pattern, selection.matches_file_pattern(pattern, name)) == (pattern, matches)
    viewers = [contract.ViewerRow.decode(row) for row in table["viewers"]]
    for case in table["cases"]:
        for listed in (viewers, viewers[::-1]):
            got = selection.select_viewer(
                case["file"],
                listed,
                workspace_id=case["workspace_id"],
                clio_viewer=case["clio_viewer"],
                choice=case.get("choice"),
                declined=case.get("declined", ()),
            )
            expected = case["expect"]
            assert (case["why"], got.viewer, got.why, list(got.open_with)) == (
                case["why"],
                expected["viewer"],
                expected["why"],
                expected["open_with"],
            )


def test_the_app_reads_the_same_golden_files() -> None:
    if not APP_COPY.is_dir():
        pytest.skip("the pinned gact-tui is not checked out, or is older than plugin views")
    ours = {path.name: path.read_bytes() for path in GOLDEN.glob("*.json")}
    assert {path.name: path.read_bytes() for path in APP_COPY.glob("*.json")} == ours


def test_the_kit_is_the_apps_build() -> None:
    if not KIT_BUILD.is_dir():
        pytest.skip("the pinned gact-tui is not checked out, or is older than the view kit")
    ours, build = (
        {path.relative_to(kit): path.read_bytes() for path in kit.rglob("*") if path.is_file()}
        for kit in (KIT, KIT_BUILD)
    )
    assert build == ours
