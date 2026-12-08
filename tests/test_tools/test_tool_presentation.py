from __future__ import annotations

import os
from pathlib import Path

import pytest

from clio_agent.tools.tool_presentation import (
    PREVIOUS_CONTENT_KEY,
    capture_tool_presentation,
    enrich_tool_observer_result,
    present_mcp_result,
    starting_presentation,
)
from tests._fs_results import read_result


@pytest.mark.parametrize(
    "name,action",
    [
        ("fs_read_file", "Read"),
        ("fs_write_file", "Write"),
        ("fs_edit_file", "Edit"),
    ],
)
def test_declared_file_header_excludes_payload(name: str, action: str) -> None:
    original: dict = {
        "structuredContent": {
            "path": "D:/workspace/evidence.txt",
            "content": "private payload",
            "size_bytes": 15,
        }
    }
    if name == "fs_read_file":
        original = read_result("D:/workspace/evidence.txt", "private payload")
    view = present_mcp_result(name, {"path": "D:/workspace/evidence.txt"}, original)
    assert view["action"] == action
    assert view["subject"] == "file-link"
    subject = next(block for block in view["blocks"] if block["id"] == view["subject"])
    assert subject["label"] == "evidence.txt"
    assert subject["uri"] == "D:/workspace/evidence.txt"
    assert "private payload" not in str(subject)
    assert "presentation" not in original
    running = starting_presentation(
        name, {"path": "D:/workspace/evidence.txt", "content": "payload"}
    )
    assert running is not None and running["action"] == action
    assert running["subject"] == "file-link"
    assert [block["type"] for block in running["blocks"]] == ["link"]


def test_declared_search_and_running_shell_headers() -> None:
    view = present_mcp_result(
        "web_search", {"query": "HDF5 SWMR"}, {"structuredContent": {"results": []}}
    )
    assert view["action"] == "Search"
    assert view["blocks"][0]["text"] == "HDF5 SWMR"
    assert view["subject"] == "subject"
    running = starting_presentation("shell_bash", {"command": "echo exact"})
    assert running is not None and running["action"] == "Run"
    assert running["blocks"][0]["command"] == "echo exact"


def test_shell_presentation_uses_the_process_exit_status() -> None:
    succeeded = present_mcp_result(
        "shell_bash",
        {"command": "check"},
        {"structuredContent": {"stdout": "ok", "stderr": "", "exit_code": 0}},
    )
    failed = present_mcp_result(
        "shell_bash",
        {"command": "check"},
        {
            "structuredContent": {
                "stdout": "",
                "stderr": "failed",
                "exit_code": 1,
            }
        },
    )

    assert "status" not in succeeded
    assert succeeded["blocks"][0]["exit_code"] == 0
    assert failed["status"] == "failed"
    assert failed["blocks"][0]["exit_code"] == 1


def test_missing_declared_file_subject_does_not_invent_a_header() -> None:
    assert starting_presentation("fs_read_file", {"offset": 1}) is None
    original = {"ok": True, "text": "readme contents"}
    assert present_mcp_result("fs_read_file", {"offset": 1}, original) == {
        "summary": "",
        "blocks": [],
    }
    assert original == {"ok": True, "text": "readme contents"}


def test_shell_context_and_timeout_outcome_use_recorded_facts() -> None:
    args = {"command": "analyze data.csv", "cwd": "/requested", "timeout_s": 12345}
    result = {
        "structuredContent": {
            "cwd": "/actual",
            "stdout": "",
            "stderr": "",
            "exit_code": 0,
            "timed_out": False,
        }
    }
    view = present_mcp_result("shell_bash", args, result)
    assert view["blocks"][0]["detail"] == "Working directory: /actual"
    assert "12345" not in str(view)
    assert result["structuredContent"]["stdout"] == ""
    result["structuredContent"].update(timed_out=True, exit_code=1, stderr="deadline reached")
    timed_out = present_mcp_result("shell_bash", args, result)
    assert timed_out["status"] == "failed"
    assert timed_out["blocks"][0]["timed_out"] is True
    assert "deadline reached" in str(timed_out)


def test_unknown_mcp_failure_is_read_from_is_error_not_ok_false() -> None:
    """A call fails on its transport's signal only (``result_errors``, owner ruling
    2026-11): an unknown MCP's ``ok: false`` is its own report, shown as its result,
    while the same result with ``isError`` surfaces as FAILED with one semantic-error
    block, never a silently empty presentation."""

    reported = present_mcp_result("third_party", {}, {"structuredContent": {"ok": False}})
    assert "status" not in reported
    assert [block["id"] for block in reported["blocks"]] == ["structured-result"]

    failed = {"structuredContent": {"ok": False}, "isError": True}
    assert present_mcp_result("third_party", {}, failed) == {
        "status": "failed",
        "summary": "",
        "blocks": [
            {
                "id": "semantic-error",
                "type": "text",
                "media_type": "",
                "text": "tool_result_is_error",
                "label": "Request failed",
                "language": "",
                "uri": "",
                "command": "",
                "timed_out": False,
                "status": "",
                "detail": "",
                "items": [],
                "action_label": "",
                "workspace_id": "",
                "path": "",
                "sha256": "",
                "pages": [],
                "severity": "error",
            }
        ],
    }


def test_standard_presentation_marks_typed_tool_errors_failed() -> None:
    reported = {"error": "alert_card_no_parent", "message": "This session has no parent session."}
    # An ``error`` key is the tool's report; only the transport's isError fails the call.
    assert "status" not in present_mcp_result("raise_alert_card", {}, reported)

    view = present_mcp_result("raise_alert_card", {}, {**reported, "isError": True})

    assert view["status"] == "failed"
    assert view["summary"] == ""
    assert view["blocks"] == [
        {
            "id": "semantic-error",
            "type": "text",
            "media_type": "",
            "text": "This session has no parent session.",
            "label": "Request failed",
            "language": "",
            "uri": "",
            "command": "",
            "timed_out": False,
            "status": "",
            "detail": "",
            "items": [],
            "action_label": "",
            "workspace_id": "",
            "path": "",
            "sha256": "",
            "pages": [],
            "severity": "error",
        }
    ]


def test_standard_presentation_marks_content_lane_tool_errors_failed() -> None:
    view = present_mcp_result(
        "raise_alert_card",
        {},
        {
            "content": [
                {
                    "type": "text",
                    "text": (
                        '{"error":"alert_card_no_parent",'
                        '"message":"This session has no parent session."}'
                    ),
                }
            ],
            "isError": True,
        },
    )

    assert view["status"] == "failed"
    assert view["blocks"][0]["label"] == "Request failed"
    assert view["blocks"][0]["text"] == "This session has no parent session."
    assert view["blocks"][0]["severity"] == "error"
    assert "alert_card_no_parent" not in str(view["blocks"])


def test_file_write_diff_is_added_only_to_observer_result(tmp_path) -> None:
    target = tmp_path / "result.txt"
    target.write_text("FIRST", encoding="utf-8")
    os.environ["CLIO_ALLOWED_ROOTS"] = str(tmp_path)
    try:
        args = {"path": str(target), "content": "SECOND"}
        snapshot = capture_tool_presentation("fs_write_file", args)
    finally:
        os.environ.pop("CLIO_ALLOWED_ROOTS", None)

    original = {
        "content": [],
        "structuredContent": {"path": str(target), "written_path": str(target), "ok": True},
    }
    target.write_text("SECOND", encoding="utf-8")
    enriched = enrich_tool_observer_result(original, args, snapshot, name="fs_write_file")

    assert original["structuredContent"].get("unified_diff") is None
    # The pre-write copy rides the observer copy only, for the GACT recorder to take.
    assert enriched[PREVIOUS_CONTENT_KEY].content == "FIRST"
    assert PREVIOUS_CONTENT_KEY not in original
    assert enriched["structuredContent"] == original["structuredContent"]
    assert enriched["presentation"]["blocks"][1]["text"].endswith(
        "-FIRST\n\\ No newline at end of file\n+SECOND\n\\ No newline at end of file\n"
    )


@pytest.mark.parametrize("before,after", [("same", "same\n"), ("same\n", "same")])
def test_file_diff_exposes_trailing_newline_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, before: str, after: str
) -> None:
    target = tmp_path / "newline.txt"
    target.write_text(before, encoding="utf-8", newline="")
    monkeypatch.setenv("CLIO_ALLOWED_ROOTS", str(tmp_path))
    args = {"path": str(target), "content": after}
    snapshot = capture_tool_presentation("fs_write_file", args)
    target.write_text(after, encoding="utf-8", newline="")
    original = {"content": [], "structuredContent": {"path": str(target), "ok": True}}
    diff = enrich_tool_observer_result(original, args, snapshot, name="fs_write_file")[
        "presentation"
    ]["blocks"][1]["text"]
    assert "-same\n" in diff and "+same\n" in diff
    assert diff.count("\\ No newline at end of file") == 1
    assert "presentation" not in original


def test_non_file_tool_has_no_presentation_snapshot() -> None:
    assert capture_tool_presentation("shell_bash", {"command": "echo hi"}) is None


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_diff_preview_uses_one_context_line_not_a_ten_line_quota(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, newline: str
) -> None:
    target = tmp_path / "context.txt"
    before = newline.join(f"line {index}" for index in range(20)) + newline
    target.write_text(before, encoding="utf-8", newline="")
    monkeypatch.setenv("CLIO_ALLOWED_ROOTS", str(tmp_path))
    args = {"path": str(target)}
    snapshot = capture_tool_presentation("fs_edit_file", args)
    target.write_text(
        before.replace(f"line 10{newline}", f"edited{newline}"), encoding="utf-8", newline=""
    )
    view = enrich_tool_observer_result(
        {"structuredContent": {"path": str(target), "ok": True}},
        args,
        snapshot,
        name="fs_edit_file",
    )["presentation"]
    diff = view["blocks"][1]["text"]
    assert len(diff.splitlines()) == 7
    assert f" line 9{newline}-line 10{newline}+edited{newline} line 11{newline}" in diff
    assert view["summary"] == ""
