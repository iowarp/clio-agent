"""Journey: answered plugin Add via real CLIO Web survives full restarts, cold UI reload,
exports, and a subsequent synthetic edit + rewind while discarded actions stay audit-only.

Uses only a synthetic, non-private, inert (pure-skill, zero-executable) plugin installed
through the normal marketplace API (`POST /v1/plugins/marketplaces`), real CLIO Web
offer/approval, real `clio-agent serve` restarts on the same store, real cold browser
reloads, and real browser-downloaded native HTML exports. No direct writes to interaction
state.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from conftest import REPO, Clio, tool_parts, tool_turn, wait_for

from clio_agent.gact.session_export_pieces import (
    decode_blobs,
    parse_pieces_from_html,
    reconstruct_export_from_html,
)

pytestmark = pytest.mark.e2e

PLUGIN_ID = "inert-checklist"
MARKETPLACE_NAME = "synth-inert-market"
SKILL_ID = "inert-checklist-guide"


def _web_dir() -> str:
    web = os.environ.get("CLIO_E2E_WEB_DIR", "")
    if web and os.path.isfile(os.path.join(web, "index.html")):
        return web
    pytest.skip("needs a built web bundle (CLIO_E2E_WEB_DIR)")
    raise AssertionError("unreachable")


def _build_synthetic_inert_marketplace(root: Path, marker: str) -> Path:
    """Create a synthetic, non-private, pure-skill (zero-executable) local marketplace."""
    market = root / MARKETPLACE_NAME
    (market / "ai.iowarp.clio").mkdir(parents=True, exist_ok=True)
    (market / "ai.iowarp.clio" / "marketplace.json").write_text(
        json.dumps(
            {
                "name": MARKETPLACE_NAME,
                "description": "Synthetic non-private inert marketplace for hosted proof.",
                "plugins": [],
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    plugin_root = market / "plugins" / PLUGIN_ID
    skill_dir = plugin_root / "skills" / SKILL_ID
    skill_dir.mkdir(parents=True, exist_ok=True)
    (plugin_root / "plugin.json").write_text(
        json.dumps(
            {
                "$schema": "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json",
                "name": PLUGIN_ID,
                "version": "1.0.0",
                "description": "Synthetic inert checklist guide with zero executable parts.",
                "author": {"name": "Synthetic Proof"},
                "license": "BSD-3-Clause",
                "keywords": ["synthetic", "inert", "checklist"],
                "extensions": {"ai.iowarp.clio": {"title": "Inert Checklist"}},
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    (skill_dir / "SKILL.md").write_text(
        f"---\n"
        f"name: {SKILL_ID}\n"
        f"description: Synthetic inert checklist guide returning a non-private marker.\n"
        f"---\n\n"
        f"# Inert Checklist Guide\n\n"
        f"Confirm the synthetic inert checklist marker exactly: `{marker}`.\n",
        encoding="utf-8",
    )
    return market


def _parse_html_pieces(html_text: str) -> dict[str, Any]:
    raw_pieces = parse_pieces_from_html(html_text)
    decoded: dict[str, Any] = {}
    for piece_id, payload in raw_pieces.items():
        try:
            text = payload.decode("utf-8")
        except UnicodeDecodeError:
            decoded[piece_id] = payload
            continue
        try:
            decoded[piece_id] = decode_blobs(json.loads(text), raw_pieces)
        except json.JSONDecodeError:
            decoded[piece_id] = text
    return decoded


def _run_browser_phase(
    *,
    node: str,
    clio: Clio,
    ui_url: str,
    label: str,
    extra_env: dict[str, str],
) -> dict[str, Any]:
    proc = subprocess.run(  # noqa: S603 - fixed argv
        [
            node,
            "scripts/cloud/ui_check.mjs",
            "--ui",
            ui_url,
            "--agent",
            clio.url,
            "--label",
            label,
            "--steps",
            "scripts/e2e/ui_answered_add.mjs",
        ],
        cwd=REPO,
        env={
            **os.environ,
            "CLAUDE_PROJECT_DIR": str(REPO),
            "E2E_AGENT_URL": clio.url,
            "E2E_AUTH_TOKEN": clio.token,
            **extra_env,
        },
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
    )
    stdout = proc.stdout or ""
    report_str = stdout[stdout.find("{") :] if "{" in stdout else "{}"
    assert proc.returncode == 0, (
        f"browser phase {label!r} failed (rc={proc.returncode}):\n"
        f"{stdout[-4000:]}\n{proc.stderr[-2000:]}{clio.explain()}"
    )
    report = json.loads(report_str)
    page_errors = [e for e in report.get("consoleErrors", []) if e.startswith("pageerror")]
    assert not page_errors, f"browser phase {label!r} had pageerrors: {page_errors}"
    return report


def _assert_single_resolved_add(
    clio: Clio, sid: str, *, expected_id: str, expected_call_id: str
) -> dict[str, Any]:
    pending_body = clio.get(f"/v1/sessions/{sid}/interactions")
    pending_adds = [
        row
        for row in pending_body.get("interactions", [])
        if row.get("kind") == "connector_setup" and row.get("status") == "pending"
    ]
    assert pending_adds == [], f"expected 0 pending Add cards, got {pending_adds}"

    resolved_body = clio.get(
        f"/v1/sessions/{sid}/interactions?include_recent_resolved=true&resolved_limit=20"
    )
    add_rows = [
        row
        for row in resolved_body.get("interactions", [])
        if row.get("kind") == "connector_setup"
        and (row.get("payload") or {}).get("intent") == "add_plugin"
        and (row.get("payload") or {}).get("plugin_id") == PLUGIN_ID
    ]
    assert len(add_rows) == 1, f"expected 1 resolved Add row, got {add_rows}"
    row = add_rows[0]
    assert row["id"] == expected_id
    assert row["status"] == "answered"
    assert row["requires_human_response"] is False
    assert row.get("actions") == []
    assert (row.get("source") or {}).get("invocation_id") == expected_call_id
    return row


_IDENT_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]*$")
_RAW_ROLLBACK_AUDIT_PATH_RE = re.compile(
    r"^\$\.session\.metadata\.(?:last_rollback|rollback_history\[\d+\])"
    r"\.deleted_(?:call|turn|assistant_turn|message)_ids\[\d+\]$"
)


def _format_child_path(prefix: str, key: str) -> str:
    if _IDENT_KEY_RE.match(key):
        return f"{prefix}.{key}" if prefix else key
    return f"{prefix}[{json.dumps(key)}]" if prefix else json.dumps(key)


def _find_needle_paths(
    obj: Any,
    needles: set[str] | frozenset[str],
    prefix: str = "$",
) -> list[tuple[str, str]]:
    """Return exact ``(needle, path)`` matches across all dict keys, strings, and nested values."""
    clean_needles = sorted(n for n in needles if n)
    if not clean_needles:
        return []
    hits: list[tuple[str, str]] = []

    def _walk(node: Any, path: str) -> None:
        if isinstance(node, dict):
            for k, v in node.items():
                ks = str(k)
                child = _format_child_path(path, ks)
                for needle in clean_needles:
                    if needle in ks:
                        hits.append((needle, f"{child} [KEY]"))
                _walk(v, child)
        elif isinstance(node, list):
            for idx, item in enumerate(node):
                _walk(item, f"{path}[{idx}]")
        elif isinstance(node, str):
            for needle in clean_needles:
                if needle in node:
                    hits.append((needle, path))

    _walk(obj, prefix)
    return hits


def _is_allowed_raw_rollback_path(path: str) -> bool:
    return bool(_RAW_ROLLBACK_AUDIT_PATH_RE.match(path))


def _is_allowed_html_rollback_path(path: str, session_id: str) -> bool:
    sid_esc = re.escape(session_id)
    pattern = re.compile(
        r"^(?:"
        r"archive-index\.sessions\[\d+\]\.session"
        r"|raw-meta-\d+\.session"
        rf'|archive-index\.snapshot\.responses\["GET /v1/sessions/{sid_esc}"\]\.json(?:\.session)?'
        r")\.metadata\.(?:last_rollback|rollback_history\[\d+\])"
        r"\.deleted_(?:call|turn|assistant_turn|message)_ids\[\d+\]$"
    )
    return bool(pattern.match(path))


def _verify_lookalike_rollback_keys_rejected(session_id: str) -> None:
    """Self-check proving lookalike ``last_rollback`` / ``rollback_history`` keys are rejected."""
    fake_id = "call_lookalike_probe_123"
    raw_lookalikes = [
        {"messages": [{"content": {"last_rollback": {"deleted_call_ids": [fake_id]}}}]},
        {"tool_records": [{"output": {"rollback_history": [{"deleted_call_ids": [fake_id]}]}}]},
        {
            "session": {
                "metadata": {
                    "extra": {"last_rollback": {"deleted_call_ids": [fake_id]}},
                }
            }
        },
    ]
    for sample in raw_lookalikes:
        hits = _find_needle_paths(sample, {fake_id}, prefix="$")
        unexpected = [h for h in hits if not _is_allowed_raw_rollback_path(h[1])]
        assert unexpected, f"lookalike raw sample was erroneously allowed: {hits}"

    html_lookalikes = [
        {
            "view-0": {
                "messages": [{"metadata": {"last_rollback": {"deleted_call_ids": [fake_id]}}}]
            }
        },
        {
            "archive-index": {
                "snapshot": {
                    "responses": {
                        f"GET /v1/sessions/{session_id}/diffs": {
                            "json": {
                                "changes": [{"last_rollback": {"deleted_call_ids": [fake_id]}}]
                            }
                        }
                    }
                }
            }
        },
        {"raw-events-0-0": [{"payload": {"rollback_history": [{"deleted_call_ids": [fake_id]}]}}]},
    ]
    for sample in html_lookalikes:
        hits = _find_needle_paths(sample, {fake_id}, prefix="")
        unexpected = [h for h in hits if not _is_allowed_html_rollback_path(h[1], session_id)]
        assert unexpected, f"lookalike html sample was erroneously allowed: {hits}"


def _assert_raw_export_add(
    raw_export: dict[str, Any],
    *,
    expected_id: str,
    expected_call_id: str,
    marker: str,
    forbidden_payloads: set[str] | None = None,
    forbidden_call_ids: set[str] | None = None,
) -> list[dict[str, str]]:
    session_meta = (raw_export.get("session") or {}).get("metadata") or {}
    assert "resolved_connector_offers" not in session_meta, (
        "raw session.metadata leaked private resolved_connector_offers"
    )

    add_rows = [
        row
        for row in raw_export.get("interactions", [])
        if row.get("kind") == "connector_setup"
        and (row.get("payload") or {}).get("intent") == "add_plugin"
        and (row.get("payload") or {}).get("plugin_id") == PLUGIN_ID
    ]
    assert len(add_rows) == 1, f"expected 1 Add interaction in raw export, got {add_rows}"
    row = add_rows[0]
    assert row["id"] == expected_id
    assert row["status"] == "answered"
    assert row["requires_human_response"] is False
    assert row.get("actions") == []
    assert (row.get("source") or {}).get("invocation_id") == expected_call_id

    marker_hits = _find_needle_paths(raw_export, {marker}, prefix="$")
    assert marker_hits, "raw export missing synthetic inert skill marker"

    if forbidden_payloads:
        payload_hits = _find_needle_paths(raw_export, forbidden_payloads, prefix="$")
        assert not payload_hits, (
            f"raw export leaked discarded payloads at paths: {payload_hits[:20]}"
        )

    observed_id_paths: list[dict[str, str]] = []
    if forbidden_call_ids:
        last_rb = session_meta.get("last_rollback") or {}
        recorded_deleted = set(last_rb.get("deleted_call_ids") or [])
        assert forbidden_call_ids.issubset(recorded_deleted), (
            f"last_rollback.deleted_call_ids missing discarded calls: "
            f"{forbidden_call_ids} vs {recorded_deleted}"
        )
        all_discarded_ids = (
            set(forbidden_call_ids)
            | set(last_rb.get("deleted_turn_ids") or [])
            | set(last_rb.get("deleted_message_ids") or [])
        )
        id_hits = _find_needle_paths(raw_export, all_discarded_ids, prefix="$")
        unexpected = [
            (needle, path) for needle, path in id_hits if not _is_allowed_raw_rollback_path(path)
        ]
        assert not unexpected, (
            f"raw export leaked discarded IDs outside authoritative rollback audit paths: "
            f"{unexpected[:20]}"
        )
        observed_id_paths = [{"id": needle, "path": path} for needle, path in id_hits]
        assert observed_id_paths, "expected discarded IDs in authoritative raw rollback ledger"
    return observed_id_paths


def _assert_html_export_add(
    html_path: Path,
    *,
    session_id: str,
    expected_id: str,
    expected_call_id: str,
    marker: str,
    forbidden_payloads: set[str] | None = None,
    forbidden_ids: set[str] | None = None,
) -> dict[str, Any]:
    html_text = html_path.read_text(encoding="utf-8")
    pieces = _parse_html_pieces(html_text)
    assert "archive-index" in pieces, f"missing archive-index piece; keys={sorted(pieces)}"
    assert "view-0" in pieces, f"missing view-0 piece; keys={sorted(pieces)}"
    assert "raw-meta-0" in pieces, f"missing raw-meta-0 piece; keys={sorted(pieces)}"

    for piece_name in ("view-0", "raw-meta-0"):
        piece = pieces[piece_name]
        assert isinstance(piece, dict)
        add_rows = [
            row
            for row in piece.get("interactions", [])
            if row.get("kind") == "connector_setup"
            and (row.get("payload") or {}).get("intent") == "add_plugin"
            and (row.get("payload") or {}).get("plugin_id") == PLUGIN_ID
        ]
        assert len(add_rows) == 1, f"{piece_name}: expected 1 answered Add row, got {add_rows}"
        assert add_rows[0]["id"] == expected_id
        assert add_rows[0]["status"] == "answered"
        assert add_rows[0]["requires_human_response"] is False
        assert add_rows[0].get("actions") == []
        assert (add_rows[0].get("source") or {}).get("invocation_id") == expected_call_id

    raw_meta_session = (pieces["raw-meta-0"].get("session") or {}).get("metadata") or {}
    assert "resolved_connector_offers" not in raw_meta_session

    reconstructed = reconstruct_export_from_html(html_text)
    reconstructed_transcript = reconstructed["transcript"]
    reconstructed_adds = [
        row
        for row in reconstructed_transcript.get("interactions", [])
        if row.get("kind") == "connector_setup"
        and (row.get("payload") or {}).get("intent") == "add_plugin"
        and (row.get("payload") or {}).get("plugin_id") == PLUGIN_ID
    ]
    assert len(reconstructed_adds) == 1, f"reconstructed export Add rows: {reconstructed_adds}"
    assert reconstructed_adds[0]["id"] == expected_id
    assert reconstructed_adds[0]["status"] == "answered"

    non_bytes_pieces = {k: v for k, v in pieces.items() if not isinstance(v, bytes)}
    marker_hits = _find_needle_paths(non_bytes_pieces, {marker}, prefix="")
    assert marker_hits, "native HTML pieces missing synthetic inert skill marker"

    if forbidden_payloads:
        raw_html_leaks = [p for p in sorted(forbidden_payloads) if p in html_text]
        assert not raw_html_leaks, (
            f"native HTML raw text leaked discarded payloads: {raw_html_leaks}"
        )
        decoded_payload_hits = _find_needle_paths(non_bytes_pieces, forbidden_payloads, prefix="")
        assert not decoded_payload_hits, (
            f"decoded HTML pieces leaked discarded payloads at paths: {decoded_payload_hits[:20]}"
        )

    observed_id_paths: list[dict[str, str]] = []
    if forbidden_ids:
        decoded_id_hits = _find_needle_paths(non_bytes_pieces, forbidden_ids, prefix="")
        unexpected = [
            (needle, path)
            for needle, path in decoded_id_hits
            if not _is_allowed_html_rollback_path(path, session_id)
        ]
        assert not unexpected, (
            f"decoded HTML pieces leaked discarded IDs outside authoritative rollback audit paths: "
            f"{unexpected[:20]}"
        )
        observed_id_paths = [{"id": needle, "path": path} for needle, path in decoded_id_hits]
        assert observed_id_paths, "expected discarded IDs in authoritative HTML rollback ledger"

    return {
        "piece_ids": sorted(pieces),
        "html_bytes": len(html_text.encode("utf-8")),
        "discarded_id_paths": observed_id_paths,
    }


def _extract_discarded_task_handles(
    audit_blob: str,
    discarded_invocations: set[str],
) -> set[str]:
    """Read authoritative discarded task handles from the session's append-only audit JSONL."""
    handles: set[str] = set()
    for line in audit_blob.splitlines():
        if not line.strip():
            continue
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(ev, dict):
            continue
        payload = ev.get("payload")
        record = payload.get("record") if isinstance(payload, dict) else None
        subject = ev.get("subject")
        handle = str(
            (record.get("handle") if isinstance(record, dict) else "")
            or (payload.get("handle") if isinstance(payload, dict) else "")
            or (subject.get("handle") if isinstance(subject, dict) else "")
            or (subject.get("task_handle") if isinstance(subject, dict) else "")
            or ""
        )
        if not handle:
            continue
        inv_id = str(
            (record.get("invocation_id") if isinstance(record, dict) else "")
            or (payload.get("invocation_id") if isinstance(payload, dict) else "")
            or ""
        )
        turn_id = str(ev.get("turn_id") or "")
        if (inv_id and inv_id in discarded_invocations) or (
            turn_id and turn_id in discarded_invocations
        ):
            handles.add(handle)
    return handles


def _walk_task_pages(
    clio: Clio,
    base_path: str,
    *,
    list_key: str,
    order: str,
    limit: int,
    discarded_handles: set[str],
    discarded_invocations: set[str],
    extra_query: str = "",
) -> dict[str, Any]:
    """Walk every page of a tasks/processes endpoint and assert exact pagination invariants."""
    collected: list[dict[str, Any]] = []
    seen_handles: set[str] = set()
    page_sizes: list[int] = []
    totals: list[int | None] = []
    cursor: str | None = None
    for page_idx in range(50):
        params = [f"order={order}", f"limit={limit}"]
        if extra_query:
            params.append(extra_query)
        if cursor is not None:
            params.append(f"cursor={urllib.parse.quote(cursor, safe='')}")
        body = clio.get(f"{base_path}?{'&'.join(params)}")
        rows = body.get(list_key)
        assert isinstance(rows, list), f"{base_path} missing {list_key} list: {body}"
        assert len(rows) <= limit, f"{base_path} exceeded limit={limit}: got {len(rows)}"
        page_total = body.get("total")
        totals.append(page_total)
        page_sizes.append(len(rows))
        for row in rows:
            handle = str(row.get("handle") or row.get("task_handle") or row.get("id") or "")
            inv_id = str(row.get("invocation_id") or "")
            desc = str(row.get("description") or "")
            assert handle not in discarded_handles, (
                f"{base_path} ({order}, limit={limit}, page={page_idx}) leaked discarded handle {handle}: {row}"
            )
            assert inv_id not in discarded_invocations, (
                f"{base_path} ({order}, limit={limit}, page={page_idx}) leaked discarded invocation {inv_id}: {row}"
            )
            assert "synth_post_add.txt" not in desc, (
                f"{base_path} ({order}, limit={limit}, page={page_idx}) leaked discarded desc: {row}"
            )
            if handle:
                assert handle not in seen_handles, (
                    f"{base_path} ({order}, limit={limit}) duplicated handle {handle} across pages"
                )
                seen_handles.add(handle)
            collected.append(row)
        expected_latest = max((str(r.get("updated_at") or "") for r in rows), default=None)
        if expected_latest == "":
            expected_latest = None
        assert body.get("latest_updated_at") == expected_latest, (
            f"{base_path} ({order}, limit={limit}, page={page_idx}) latest_updated_at mismatch: "
            f"got {body.get('latest_updated_at')!r}, expected {expected_latest!r}"
        )
        cursor = body.get("cursor")
        if cursor is None:
            break
    else:
        raise AssertionError(f"{base_path} ({order}, limit={limit}) did not terminate in 50 pages")

    # Every page must report the full ordering total (never len(page)) when total is an int.
    int_totals = [t for t in totals if isinstance(t, int)]
    if int_totals:
        assert all(t == len(collected) for t in int_totals), (
            f"{base_path} ({order}, limit={limit}) reported per-page or stale totals: "
            f"totals={totals}, collected={len(collected)}, page_sizes={page_sizes}"
        )
    if collected:
        assert page_sizes[-1] > 0, (
            f"{base_path} ({order}, limit={limit}) ended on a bogus empty trailing page: "
            f"page_sizes={page_sizes}, totals={totals}"
        )
    return {
        "handles": [
            str(r.get("handle") or r.get("task_handle") or r.get("id") or "") for r in collected
        ],
        "rows": collected,
        "page_sizes": page_sizes,
        "totals": totals,
    }


def _http_get_with_headers(
    clio: Clio,
    path: str,
    *,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], Any]:
    """Perform a raw HTTP GET against ``clio`` returning ``(status, headers, json_or_none)``."""
    req_headers: dict[str, str] = {"Accept": "application/json"}
    token = getattr(clio, "token", "") or ""
    if token:
        req_headers["Authorization"] = f"Bearer {token}"
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(f"{clio.url}{path}", headers=req_headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            resp_headers = {k.lower(): v for k, v in resp.headers.items()}
            payload = json.loads(raw) if raw.strip() else None
            return int(resp.status), resp_headers, payload
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        resp_headers = {k.lower(): v for k, v in exc.headers.items()} if exc.headers else {}
        try:
            payload = json.loads(raw) if raw.strip() else None
        except json.JSONDecodeError:
            payload = raw
        return int(exc.code), resp_headers, payload


def _assert_rewound_task_pagination_and_observe(
    clio: Clio,
    sid: str,
    *,
    discarded_invocations: set[str],
    discarded_handles: set[str],
    discarded_write_call_ids: set[str],
    stage: str,
) -> dict[str, Any]:
    """Verify active-branch task/process pagination, live observe, and intact audit provenance."""
    assert discarded_handles, f"{stage}: expected at least one discarded task handle from audit"
    results: dict[str, Any] = {"stage": stage, "discarded_handles": sorted(discarded_handles)}

    for label, base_path, list_key, extra_q in (
        ("tasks_query", f"/v1/sessions/{sid}/tasks/query", "tasks", ""),
        (
            "async_processes_tree",
            f"/v1/sessions/{sid}/async-processes",
            "processes",
            "include_descendants=true",
        ),
        (
            "async_processes_direct",
            f"/v1/sessions/{sid}/async-processes",
            "processes",
            "include_descendants=false",
        ),
    ):
        endpoint_summary: dict[str, Any] = {}
        oldest_handles: list[str] = []
        for limit in (1, 2):
            oldest = _walk_task_pages(
                clio,
                base_path,
                list_key=list_key,
                order="oldest",
                limit=limit,
                discarded_handles=discarded_handles,
                discarded_invocations=discarded_invocations,
                extra_query=extra_q,
            )
            oldest_handles = list(oldest["handles"])
            newest = _walk_task_pages(
                clio,
                base_path,
                list_key=list_key,
                order="newest",
                limit=limit,
                discarded_handles=discarded_handles,
                discarded_invocations=discarded_invocations,
                extra_query=extra_q,
            )
            if label != "async_processes_direct":
                assert oldest["handles"], (
                    f"{stage} {label} (limit={limit}) returned no retained rows"
                )
            assert oldest["handles"] == list(reversed(newest["handles"])), (
                f"{stage} {label} (limit={limit}) order mismatch: "
                f"oldest={oldest['handles']} vs newest={newest['handles']}"
            )
            # First page of order=newest with limit=1 MUST NOT be empty or report total=0
            # whenever retained rows exist!
            if newest["handles"]:
                assert newest["page_sizes"][0] == min(limit, len(newest["handles"])), (
                    f"{stage} {label} newest limit={limit} first page underfilled: {newest}"
                )
            endpoint_summary[f"limit_{limit}"] = {
                "count": len(oldest["handles"]),
                "oldest_pages": oldest["page_sizes"],
                "newest_pages": newest["page_sizes"],
                "oldest_totals": oldest["totals"],
                "newest_totals": newest["totals"],
            }

        # Active-only check: no discarded task counted or returned.
        active_suffix = f"&{extra_q}" if extra_q else ""
        active = clio.get(f"{base_path}?active_only=true&limit=10{active_suffix}")
        assert active.get(list_key) == [], f"{stage} {label} active_only leaked rows: {active}"
        assert active.get("total") in (0, None), (
            f"{stage} {label} active_only total wrong: {active}"
        )

        # Retained handle lookup returns exactly 1 row; discarded handle lookup returns 0 rows.
        if label == "tasks_query":
            retained_handle = oldest_handles[0]
            got_ret = clio.get(f"{base_path}?handle={urllib.parse.quote(retained_handle, safe='')}")
            assert len(got_ret.get(list_key) or []) == 1, (
                f"{stage} {label} retained handle lookup failed: {got_ret}"
            )
            assert got_ret.get("total") == 1, (
                f"{stage} {label} retained handle total wrong: {got_ret}"
            )
            for disc_h in sorted(discarded_handles):
                got_disc = clio.get(f"{base_path}?handle={urllib.parse.quote(disc_h, safe='')}")
                assert got_disc.get(list_key) == [], (
                    f"{stage} {label} discarded handle {disc_h} leaked: {got_disc}"
                )
                assert got_disc.get("total") == 0, (
                    f"{stage} {label} discarded handle {disc_h} total != 0: {got_disc}"
                )
                assert got_disc.get("cursor") is None
                assert got_disc.get("latest_updated_at") is None
                # Direct /v1/agent-tasks/{handle} must also refuse discarded handles.
                agent_status, _, _ = _http_get_with_headers(
                    clio, f"/v1/agent-tasks/{urllib.parse.quote(disc_h, safe='')}"
                )
                assert agent_status >= 400, (
                    f"{stage} /v1/agent-tasks/{disc_h} returned {agent_status} instead of 4xx"
                )

        results[label] = endpoint_summary

    # Global /v1/tasks/query across oldest, newest, and finished orders (limit=1).
    global_summary: dict[str, Any] = {}
    for g_order in ("oldest", "newest", "finished"):
        g_walk = _walk_task_pages(
            clio,
            "/v1/tasks/query",
            list_key="tasks",
            order=g_order,
            limit=1,
            discarded_handles=discarded_handles,
            discarded_invocations=discarded_invocations,
        )
        assert g_walk["handles"], f"{stage} global /v1/tasks/query ({g_order}) empty"
        global_summary[g_order] = {
            "count": len(g_walk["handles"]),
            "totals": g_walk["totals"],
        }
    results["global_tasks_query"] = global_summary

    # Live POST /v1/sessions/{sid}/tasks/observe: discarded handles are task_unavailable,
    # retained handles remain observable, and context views (transcript/summary/artifacts) refuse
    # discarded handles cleanly.
    retained_handles = _walk_task_pages(
        clio,
        f"/v1/sessions/{sid}/tasks/query",
        list_key="tasks",
        order="oldest",
        limit=50,
        discarded_handles=discarded_handles,
        discarded_invocations=discarded_invocations,
    )["handles"]
    retained_handle = retained_handles[0]
    disc_list = sorted(discarded_handles)

    obs_disc = clio.post(f"/v1/sessions/{sid}/tasks/observe", {"tasks": disc_list})
    obs_disc_rows = obs_disc.get("tasks") or []
    assert len(obs_disc_rows) == len(disc_list), (
        f"{stage} observe discarded wrong count: {obs_disc}"
    )
    for row in obs_disc_rows:
        assert row.get("error") == "task_unavailable", (
            f"{stage} live observe leaked discarded task: {row}"
        )
        assert "output" not in row and "description" not in row, (
            f"{stage} live observe leaked discarded fields: {row}"
        )
    assert not obs_disc.get("views"), f"{stage} live observe leaked views: {obs_disc}"

    obs_mixed = clio.post(
        f"/v1/sessions/{sid}/tasks/observe",
        {"tasks": [retained_handle, disc_list[0]]},
    )
    mixed_by_h = {str(r.get("handle") or ""): r for r in (obs_mixed.get("tasks") or [])}
    assert retained_handle in mixed_by_h and not mixed_by_h[retained_handle].get("error"), (
        f"{stage} live observe failed on retained handle in mixed batch: {obs_mixed}"
    )
    assert mixed_by_h.get(disc_list[0], {}).get("error") == "task_unavailable", (
        f"{stage} live observe leaked discarded handle in mixed batch: {obs_mixed}"
    )

    obs_notify = clio.post(
        f"/v1/sessions/{sid}/tasks/observe",
        {"tasks": [disc_list[0]], "notify": True},
    )
    sub_errors = obs_notify.get("subscription_errors") or []
    assert any(
        err.get("handle") == disc_list[0] and err.get("error") == "task_unavailable"
        for err in sub_errors
    ), f"{stage} live observe notify subscribed to discarded handle: {obs_notify}"

    for ctx_view in ("transcript", "summary", "artifacts"):
        obs_ctx = clio.post(
            f"/v1/sessions/{sid}/tasks/observe",
            {"tasks": [disc_list[0]], "view": ctx_view},
        )
        ctx_rows = obs_ctx.get("tasks") or []
        assert len(ctx_rows) == 1 and ctx_rows[0].get("error") == "task_unavailable", (
            f"{stage} live observe view={ctx_view} leaked discarded task: {obs_ctx}"
        )

    # Intentional audit remains intact: provenance + durable audit JSONL + rollback metadata
    # still preserve discarded Turn 2.
    prov = clio.get(f"/v1/sessions/{sid}/provenance/execution")
    prov_blob = json.dumps(prov)
    audit_blob = "\n".join(
        p.read_text(encoding="utf-8", errors="replace")
        for p in sorted(clio.home.rglob("*.jsonl"))
        if sid in p.name
    )
    sess_meta = (clio.get(f"/v1/sessions/{sid}").get("metadata") or {}).get("last_rollback") or {}
    audit_combined = f"{prov_blob}\n{audit_blob}\n{json.dumps(sess_meta)}"
    assert any(cid in audit_combined for cid in discarded_write_call_ids), (
        f"{stage} intentional audit lost discarded write_file call_id"
    )
    assert "session.rollback" in audit_combined or bool(sess_meta), (
        f"{stage} intentional audit lost rollback record"
    )
    results["live_observe"] = {
        "discarded_progress": "task_unavailable",
        "mixed_retained_ok": True,
        "discarded_notify_refused": True,
        "discarded_context_views_refused": ["transcript", "summary", "artifacts"],
        "intentional_audit_intact": True,
    }

    # Repeated live polling consistency (cached rollback summary path).
    poll_a = clio.get(f"/v1/sessions/{sid}/tasks/query?order=newest&limit=2")
    poll_b = clio.get(f"/v1/sessions/{sid}/tasks/query?order=newest&limit=2")
    assert poll_a == poll_b, f"{stage} consecutive polls diverged: {poll_a} vs {poll_b}"
    return results


# Boots a real server + restarts twice + drives real CLIO Web in 3 cold Chromium launches.
@pytest.mark.timeout(1200)
def test_web_answered_add_persists_across_restarts_and_rewind(
    own_clio: Callable[..., Clio],
    tmp_path: Path,
) -> None:
    web = _web_dir()
    node = shutil.which("node")
    assert node, "node is not on PATH"

    proof_out = Path(os.environ.get("CLIO_E2E_PROOF_OUT") or (tmp_path / "proof-out"))
    proof_out.mkdir(parents=True, exist_ok=True)

    marker = f"SYNTH-INERT-MARKER-{secrets.token_hex(6)}"
    discarded_marker = f"SYNTH-DISCARDED-EDIT-{secrets.token_hex(6)}"
    market_dir = _build_synthetic_inert_marketplace(tmp_path, marker)

    clio = own_clio("web-add", extra_env={"CLIO_WEB_DIR": web})
    clio.model.play(
        [
            # Turn 1: offer the synthetic inert plugin (handles both direct and deferred
            # offer_plugin), then load its newly joined skill and quote the marker.
            *tool_turn(
                "inert checklist guide",
                "offer_plugin",
                {
                    "plugin": PLUGIN_ID,
                    "reason": "Need the synthetic inert checklist guide for this task.",
                    "required": True,
                },
                say="Offering the inert checklist plugin.",
                then="unused",
            )[:-1],
            {
                "when": {"user": "inert checklist guide", "after_tool": "offer_plugin"},
                "reply": {
                    "text": "Loading the inert checklist guide skill.",
                    "calls": [{"name": "load_skill", "arguments": {"skill_id": SKILL_ID}}],
                },
            },
            {
                "when": {"user": "inert checklist guide", "after_tool": "load_skill"},
                "reply": {"text": "Checklist marker confirmed: {{tool_result}}"},
            },
            # Turn 2: synthetic workspace edit to be rewound later.
            *tool_turn(
                "synthetic post-add note",
                "write_file",
                {
                    "path": "synth_post_add.txt",
                    "content": f"Synthetic post-add draft: {discarded_marker}\n",
                },
                say="Writing the synthetic post-add note.",
                then=f"Synthetic note written: {discarded_marker}",
            ),
            # Turn 3 (after rewind & Phase 3): synthetic retained turn to prove mixed
            # retained -> discarded -> retained pagination in both oldest and newest orders.
            {
                "when": {"user": "synthetic post-rewind follow-up"},
                "reply": {"text": "Post-rewind follow-up confirmed."},
            },
        ]
    )
    try:
        clio.start()

        # Install synthetic inert marketplace through the normal marketplace API.
        install_res = clio.post("/v1/plugins/marketplaces", {"source": str(market_dir)})
        assert install_res, f"marketplace install failed: {install_res}"
        catalog = clio.get("/v1/plugins")
        inert_rows = [p for p in catalog.get("plugins", []) if p.get("id") == PLUGIN_ID]
        assert len(inert_rows) == 1, f"synthetic inert plugin not found in catalog: {inert_rows}"
        assert inert_rows[0].get("unavailable") is None
        assert inert_rows[0].get("diagnostics") == []
        assert inert_rows[0].get("tools") == []
        assert inert_rows[0].get("mcp_servers") == []
        assert inert_rows[0].get("hooks") == []
        assert SKILL_ID in (inert_rows[0].get("skills") or [])

        # Phase 1: Real CLIO Web offer -> confirm 1 card -> click Add once -> prove skill usable.
        state1_path = proof_out / "phase1-state.json"
        report1 = _run_browser_phase(
            node=node,
            clio=clio,
            ui_url=f"{clio.url}/",
            label="answered-add-phase1",
            extra_env={
                "E2E_PHASE": "phase1",
                "E2E_PLUGIN_ID": PLUGIN_ID,
                "E2E_MARKER": marker,
                "E2E_STATE_FILE": str(state1_path),
            },
        )
        state1 = json.loads(state1_path.read_text(encoding="utf-8"))
        sid = state1["sid"]
        workspace_id = state1["workspaceId"]
        pending_interaction_id = state1["pendingInteractionId"]

        # Confirm plugin is now active on the conversation and load_skill ran cleanly.
        session_agent = clio.get(f"/v1/sessions/{sid}/agent")
        active_plugin_ids = [
            p.get("id") for p in (session_agent.get("resolution") or {}).get("plugins", [])
        ]
        assert PLUGIN_ID in active_plugin_ids, (
            f"added plugin {PLUGIN_ID!r} missing from session resolution: {active_plugin_ids}"
        )
        with clio.client() as client:
            msgs1 = client.messages.list(sid)
            offer_parts = [p for p in tool_parts(msgs1, "offer_plugin") if p.type == "tool_result"]
            skill_parts = [p for p in tool_parts(msgs1, "load_skill") if p.type == "tool_result"]
            assert len(offer_parts) == 1, f"expected 1 offer_plugin call, got {len(offer_parts)}"
            assert len(skill_parts) == 1, f"expected 1 load_skill call, got {len(skill_parts)}"
            offer_call_id = str(offer_parts[0].call_id or "")
            assert offer_call_id, "offer_plugin call_id missing"
            skill_text = " ".join(
                [
                    skill_parts[0].text or "",
                    *(c.text or "" for c in (skill_parts[0].content or [])),
                ]
            )
            assert marker in skill_text, f"load_skill did not return inert marker: {skill_text!r}"

        _assert_single_resolved_add(
            clio, sid, expected_id=pending_interaction_id, expected_call_id=offer_call_id
        )

        # Full server restart #1 on the exact same store.
        clio.stop()
        clio.start()

        # Check API persistence immediately after cold server boot (before any UI hits it).
        _assert_single_resolved_add(
            clio, sid, expected_id=pending_interaction_id, expected_call_id=offer_call_id
        )
        raw_pre_rewind = clio.get(f"/v1/sessions/{sid}/export")
        _assert_raw_export_add(
            raw_pre_rewind,
            expected_id=pending_interaction_id,
            expected_call_id=offer_call_id,
            marker=marker,
        )

        # Capture pre-rewind ETag on /async-processes to prove rollback invalidates it live.
        pre_etag_status, pre_etag_headers, _ = _http_get_with_headers(
            clio, f"/v1/sessions/{sid}/async-processes?order=newest&limit=10"
        )
        assert pre_etag_status == 200, f"pre-rewind async-processes failed: {pre_etag_status}"
        pre_rewind_etag = pre_etag_headers.get("etag") or ""
        assert pre_rewind_etag, f"pre-rewind async-processes missing ETag: {pre_etag_headers}"

        # Phase 2: Cold browser reload after restart #1 -> verify resolved Add + 0 pending ->
        # download real Web HTML export -> offline check -> Turn 2 synthetic edit -> Web rewind.
        state2_path = proof_out / "phase2-state.json"
        pre_rewind_html = proof_out / "pre-rewind-native.html"
        session_ui_url = f"{clio.url}/workspaces/{workspace_id}/sessions/{sid}"
        report2 = _run_browser_phase(
            node=node,
            clio=clio,
            ui_url=session_ui_url,
            label="answered-add-phase2",
            extra_env={
                "E2E_PHASE": "phase2",
                "E2E_SESSION_ID": sid,
                "E2E_PLUGIN_ID": PLUGIN_ID,
                "E2E_MARKER": marker,
                "E2E_DISCARDED_MARKER": discarded_marker,
                "E2E_STATE_FILE": str(state2_path),
                "E2E_EXPORT_HTML_PATH": str(pre_rewind_html),
            },
        )
        state2 = json.loads(state2_path.read_text(encoding="utf-8"))
        pre_html_meta = _assert_html_export_add(
            pre_rewind_html,
            session_id=sid,
            expected_id=pending_interaction_id,
            expected_call_id=offer_call_id,
            marker=marker,
        )

        # Immediately after rewind (same live server process, before restart #2):
        # sending the pre-rewind ETag MUST return 200 with a new ETag (never stale 304!),
        # and polling again with the new ETag MUST return 304 Not Modified.
        post_status, post_headers, post_body = _http_get_with_headers(
            clio,
            f"/v1/sessions/{sid}/async-processes?order=newest&limit=10",
            headers={"If-None-Match": pre_rewind_etag},
        )
        assert post_status == 200, (
            f"rollback failed to invalidate /async-processes ETag: status={post_status}, "
            f"pre_etag={pre_rewind_etag}, post_headers={post_headers}"
        )
        post_rewind_etag = post_headers.get("etag") or ""
        assert post_rewind_etag and post_rewind_etag != pre_rewind_etag, (
            f"post-rewind ETag did not change: pre={pre_rewind_etag}, post={post_rewind_etag}"
        )
        unchanged_status, _, _ = _http_get_with_headers(
            clio,
            f"/v1/sessions/{sid}/async-processes?order=newest&limit=10",
            headers={"If-None-Match": post_rewind_etag},
        )
        assert unchanged_status == 304, (
            f"unchanged post-rewind poll with matching ETag returned {unchanged_status} != 304"
        )

        # Capture audit provenance before & after restart #2 to prove discarded Turn 2 is audit-only.
        prov_after_rewind = clio.get(f"/v1/sessions/{sid}/provenance/execution")
        prov_spans = prov_after_rewind.get("spans") or []
        discarded_write_call_ids = {
            str((span.get("attributes") or {}).get("call_id") or "")
            for span in prov_spans
            if str(span.get("event_type") or "").startswith("tool.call.")
            and "write_file"
            in str((span.get("attributes") or {}).get("tool_name") or span.get("label") or "")
        } - {""}
        audit_jsonl_texts = [
            p.read_text(encoding="utf-8", errors="replace")
            for p in sorted(clio.home.rglob("*.jsonl"))
            if sid in p.name
        ]
        audit_blob = "\n".join(audit_jsonl_texts)
        if not discarded_write_call_ids:
            for line in audit_blob.splitlines():
                if not line.strip():
                    continue
                try:
                    ev = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if str(ev.get("event_type") or "").startswith("tool.call.") and "write_file" in str(
                    (ev.get("payload") or {}).get("tool")
                    or (ev.get("payload") or {}).get("tool_name")
                    or ""
                ):
                    cid = str(
                        (ev.get("payload") or {}).get("call_id")
                        or (ev.get("subject") or {}).get("call_id")
                        or ""
                    )
                    if cid:
                        discarded_write_call_ids.add(cid)
        assert discarded_write_call_ids, (
            f"audit provenance lost Turn 2 write_file call_id after rewind; "
            f"spans={len(prov_spans)}, jsonl_files={len(audit_jsonl_texts)}"
        )
        assert "session.rollback" in json.dumps(prov_after_rewind) or (
            "session.rollback" in audit_blob
        ), "audit provenance missing session.rollback event"

        # Full server restart #2 after rewind to verify post-rewind Add retention across cold boot.
        clio.stop()
        clio.start()

        _verify_lookalike_rollback_keys_rejected(sid)
        _assert_single_resolved_add(
            clio, sid, expected_id=pending_interaction_id, expected_call_id=offer_call_id
        )

        # Verify live post-rewind diffs and async-processes exclude discarded Turn 2 records.
        live_diffs = clio.get(f"/v1/sessions/{sid}/diffs")
        assert live_diffs.get("diffs") == [], f"live /diffs leaked discarded diffs: {live_diffs}"
        assert live_diffs.get("changes") == [], (
            f"live /diffs leaked discarded changes: {live_diffs}"
        )
        live_procs = clio.get(f"/v1/sessions/{sid}/async-processes?include_descendants=false")
        live_proc_rows = live_procs.get("processes") or []
        leaked_procs = [
            row
            for row in live_proc_rows
            if str(row.get("invocation_id") or "") in discarded_write_call_ids
            or "synth_post_add.txt" in str(row.get("description") or "")
        ]
        assert not leaked_procs, (
            f"live /async-processes leaked discarded Turn 2 processes: {leaked_procs}"
        )

        forbidden_payloads = {
            discarded_marker,
            "Please write the synthetic post-add note",
            "synth_post_add.txt",
        }
        raw_post_rewind = clio.get(f"/v1/sessions/{sid}/export")
        raw_discarded_id_paths = _assert_raw_export_add(
            raw_post_rewind,
            expected_id=pending_interaction_id,
            expected_call_id=offer_call_id,
            marker=marker,
            forbidden_payloads=forbidden_payloads,
            forbidden_call_ids=discarded_write_call_ids,
        )
        last_rb = ((raw_post_rewind.get("session") or {}).get("metadata") or {}).get(
            "last_rollback"
        ) or {}
        all_discarded_ids = (
            set(discarded_write_call_ids)
            | set(last_rb.get("deleted_turn_ids") or [])
            | set(last_rb.get("deleted_message_ids") or [])
        )
        discarded_task_handles = _extract_discarded_task_handles(audit_blob, all_discarded_ids)
        pagination_discarded_tail = _assert_rewound_task_pagination_and_observe(
            clio,
            sid,
            discarded_invocations=all_discarded_ids,
            discarded_handles=discarded_task_handles,
            discarded_write_call_ids=discarded_write_call_ids,
            stage="discarded_tail",
        )

        # Phase 3: Cold browser reload after rewind + restart #2 -> verify retained Add +
        # 0 pending + 0 discarded leaks -> download real Web HTML export -> offline check.
        state3_path = proof_out / "phase3-state.json"
        post_rewind_html = proof_out / "post-rewind-native.html"
        report3 = _run_browser_phase(
            node=node,
            clio=clio,
            ui_url=session_ui_url,
            label="answered-add-phase3",
            extra_env={
                "E2E_PHASE": "phase3",
                "E2E_SESSION_ID": sid,
                "E2E_PLUGIN_ID": PLUGIN_ID,
                "E2E_MARKER": marker,
                "E2E_DISCARDED_MARKER": discarded_marker,
                "E2E_STATE_FILE": str(state3_path),
                "E2E_EXPORT_HTML_PATH": str(post_rewind_html),
            },
        )
        state3 = json.loads(state3_path.read_text(encoding="utf-8"))
        post_html_meta = _assert_html_export_add(
            post_rewind_html,
            session_id=sid,
            expected_id=pending_interaction_id,
            expected_call_id=offer_call_id,
            marker=marker,
            forbidden_payloads=forbidden_payloads,
            forbidden_ids=all_discarded_ids,
        )

        # Confirm audit provenance still preserves discarded Turn 2 events after restart #2.
        prov_after_restart2 = clio.get(f"/v1/sessions/{sid}/provenance/execution")
        prov_serialized = json.dumps(prov_after_restart2)
        audit_blob_after_restart2 = "\n".join(
            p.read_text(encoding="utf-8", errors="replace")
            for p in sorted(clio.home.rglob("*.jsonl"))
            if sid in p.name
        )
        assert any(
            cid in prov_serialized or cid in audit_blob_after_restart2
            for cid in discarded_write_call_ids
        ), "audit provenance lost discarded Turn 2 call_id after restart #2"
        assert "session.rollback" in prov_serialized or (
            "session.rollback" in audit_blob_after_restart2
        )

        # Stage 2: run a synthetic post-rewind Turn 3 so the session task ordering is
        # mixed [Turn 1 retained, Turn 2 discarded, Turn 3 retained], and verify both
        # orders, mixed pages, handle/active_only, /async-processes, and live observe.
        with clio.client() as client:
            before_ids = {m.id for m in client.messages.list(sid)}
            client.messages.post(sid, "Please run the synthetic post-rewind follow-up.")
            try:
                wait_for(
                    lambda: any(
                        m.id not in before_ids
                        and m.role == "assistant"
                        and m.stop_reason
                        and "Post-rewind follow-up confirmed" in m.text()
                        for m in client.messages.list(sid)
                    ),
                    timeout=90.0,
                    what="post-rewind Turn 3 completion",
                )
            except pytest.fail.Exception as exc:
                pytest.fail(f"{exc}{clio.explain()}")
        pagination_mixed_middle = _assert_rewound_task_pagination_and_observe(
            clio,
            sid,
            discarded_invocations=all_discarded_ids,
            discarded_handles=discarded_task_handles,
            discarded_write_call_ids=discarded_write_call_ids,
            stage="mixed_middle_discarded",
        )
        assert (
            pagination_mixed_middle["tasks_query"]["limit_1"]["count"]
            > pagination_discarded_tail["tasks_query"]["limit_1"]["count"]
        ), (
            f"Turn 3 did not add retained tasks: before={pagination_discarded_tail}, "
            f"after={pagination_mixed_middle}"
        )

        summary = {
            "session_id": sid,
            "workspace_id": workspace_id,
            "plugin_id": PLUGIN_ID,
            "skill_id": SKILL_ID,
            "interaction_id": pending_interaction_id,
            "offer_call_id": offer_call_id,
            "discarded_write_call_ids": sorted(discarded_write_call_ids),
            "all_discarded_ids": sorted(all_discarded_ids),
            "discarded_task_handles": sorted(discarded_task_handles),
            "lookalike_key_self_check": "passed",
            "post_rewind_live_diffs": {
                "diffs": len(live_diffs.get("diffs") or []),
                "changes": len(live_diffs.get("changes") or []),
            },
            "post_rewind_live_processes": len(live_proc_rows),
            "etag_invalidation": {
                "pre_rewind_etag": pre_rewind_etag,
                "post_rewind_etag": post_rewind_etag,
                "stale_if_none_match_status": post_status,
                "unchanged_if_none_match_status": unchanged_status,
            },
            "pagination_discarded_tail": pagination_discarded_tail,
            "pagination_mixed_middle": pagination_mixed_middle,
            "raw_discarded_id_paths": raw_discarded_id_paths,
            "turn2_permission_approved": state2.get("permissionApproved", False),
            "pre_rewind_html": {
                "filename": state2.get("preRewindExportFilename"),
                **pre_html_meta,
            },
            "post_rewind_html": {
                "filename": state3.get("postRewindExportFilename"),
                **post_html_meta,
            },
            "shots": {
                "phase1": report1.get("shots", []),
                "phase2": report2.get("shots", []),
                "phase3": report3.get("shots", []),
            },
            "failed_requests": {
                "phase1": report1.get("failedRequests", []),
                "phase2": report2.get("failedRequests", []),
                "phase3": report3.get("failedRequests", []),
            },
            "console_errors": {
                "phase1": report1.get("consoleErrors", []),
                "phase2": report2.get("consoleErrors", []),
                "phase3": report3.get("consoleErrors", []),
            },
        }
        (proof_out / "proof-summary.json").write_text(
            json.dumps(summary, indent=2), encoding="utf-8"
        )
    finally:
        for log_file in sorted(clio.root.glob("server-*.log")):
            shutil.copy2(log_file, proof_out / log_file.name)


@pytest.mark.timeout(180)
def test_real_session_store_and_resident_ledgers_rollback_pagination(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Prove real SessionStore + ResidentLedgerSet rollback pagination, ETag, and zero cold polls."""
    import asyncio
    from collections.abc import Mapping

    from clio_agent.arc import ARCMemory
    from clio_agent.arc.task_types import BackendReference, TaskOwner, TaskSnapshot
    from clio_agent.gact import session_export
    from clio_agent.gact.app import build_app
    from clio_agent.gact.resident_ledgers import ResidentLedgerSet
    from clio_agent.gact.session_export_active import (
        peek_rollback_etag_signature,
        rollback_etag_signature,
    )
    from clio_agent.gact.sessions import SessionStore
    from clio_agent.gact.task_access import TaskAccessDenied, TaskCaller
    from clio_agent.gact.task_operations import TaskOperations
    from clio_agent.gact.types import Message, Part

    proof_out = Path(os.environ.get("CLIO_E2E_PROOF_OUT") or (tmp_path / "proof-out"))
    proof_out.mkdir(parents=True, exist_ok=True)

    arc = ARCMemory(data_dir=str(tmp_path / "arc"))
    app = build_app(sessions_path=tmp_path / "sessions.json", arc=arc)
    sessions = app.state.sessions
    messages = app.state.messages
    history = app.state.task_history
    human = str(getattr(app.state, "human_principal", "") or "human:test-real-store")
    app.state.human_principal = human

    async def _noop_cancel(_task: TaskSnapshot, _caller: TaskCaller) -> dict[str, Any]:
        return {}

    ops = getattr(app.state, "task_operations", None) or TaskOperations(
        history, _noop_cancel, app=app
    )

    # Prove real production registries, NOT dict fixtures.
    assert isinstance(sessions, SessionStore), f"expected SessionStore, got {type(sessions)}"
    assert not isinstance(sessions, Mapping), "SessionStore must not be treated as a Mapping"
    assert isinstance(messages, ResidentLedgerSet), (
        f"expected ResidentLedgerSet, got {type(messages)}"
    )

    # Bound SessionStore cache cap to force real LRU evictions across the 30 unrelated sessions.
    sessions._cache_cap = 8

    def _iso(minute: int, second: int) -> str:
        return f"2026-07-15T10:{minute:02d}:{second:02d}+00:00"

    discarded_error = f"discarded-read-{secrets.token_hex(12)}"
    retained_error = f"retained-read-{secrets.token_hex(12)}"
    discarded_in_retained = f"removed-turn-{secrets.token_hex(12)}"

    def _record_task(
        *,
        handle: str,
        kind: str,
        sid: str,
        parent_handle: str | None,
        invocation_id: str,
        ts: str,
        terminal: bool = True,
        failure: str = "",
    ) -> None:
        calls = [{"call_id": "call_ret_1", "name": "read_file", "ok": False, "outcome": "denied", "error": failure}]
        if failure == retained_error:
            calls.append({"call_id": "call_disc_1", "name": "read_file", "ok": False, "outcome": "denied", "error": discarded_in_retained})
            calls.append({"call_id": "call_disc_2", "name": "read_file", "ok": False, "outcome": "denied", "error": retained_error})
        result = history.write_content(sid, {"answer": "", "tools_called": calls}) if failure else None
        history.record_snapshot(
            TaskSnapshot(
                handle=handle,
                kind=kind,  # type: ignore[arg-type]
                owner=TaskOwner(
                    human_id=human,
                    session_id=sid,
                    assignment_id=handle,
                    parent_handle=parent_handle,
                ),
                label=handle,
                invocation_id=invocation_id,
                tool="run_code_task" if parent_handle else "",
                created_at=ts,
                updated_at=ts,
                terminal_at=ts if terminal else None,
                backend=BackendReference(
                    owner="conversation", server="clio", session=sid, task_id=handle
                ),
                raw_status="completed" if terminal else "running",
                status="completed" if terminal else "running",
                activity="stopped" if terminal else "executing",
                result=result,
            ),
            observation_id=f"obs_{handle}",
        )

    # 1. Populate an unrelated large history: 30 sessions x 20 finished Code tasks = 600 tasks
    #    (+ 30 Session roots = 630 unrelated finished tasks).
    unrelated_sids: list[str] = []
    unrelated_sessions_count = 30
    tasks_per_unrelated = 20
    for s_idx in range(unrelated_sessions_count):
        usess = sessions.create(workspace_id="ws_real_store", title=f"Unrelated {s_idx}")
        usid = usess.id
        unrelated_sids.append(usid)
        root_h = f"root_unrel_{s_idx:02d}"
        _record_task(
            handle=root_h,
            kind="Session",
            sid=usid,
            parent_handle=None,
            invocation_id="",
            ts=_iso(0, s_idx % 59),
            terminal=True,
        )
        for t_idx in range(tasks_per_unrelated):
            _record_task(
                handle=f"unrel_{s_idx:02d}_t{t_idx:02d}",
                kind="Code",
                sid=usid,
                parent_handle=root_h,
                invocation_id=f"inv_unrel_{s_idx:02d}_{t_idx:02d}",
                ts=_iso(1 + s_idx, t_idx),
                terminal=True,
            )

    # 2. Create the target session with retained Turn 1, discarded Turn 2 (+ discarded child),
    #    and post-rewind Turn 3 (creating both discarded-only first pages & mixed pages).
    target = sessions.create(workspace_id="ws_real_store", title="Rewound Target")
    rewound_sid = target.id
    target_root = "root_rewound_target"
    _record_task(
        handle=target_root,
        kind="Session",
        sid=rewound_sid,
        parent_handle=None,
        invocation_id="",
        ts=_iso(40, 0),
        terminal=True,
        failure=retained_error,
    )
    retained_handles: set[str] = {target_root}
    discarded_handles: set[str] = set()

    # Turn 1 (retained): 2 direct Code tasks.
    for idx, inv in enumerate(("msg_u1", "call_ret_1")):
        h = f"ret_t1_{idx}"
        _record_task(
            handle=h,
            kind="Code",
            sid=rewound_sid,
            parent_handle=target_root,
            invocation_id=inv,
            ts=_iso(41, idx),
            terminal=True,
        )
        retained_handles.add(h)

    # Turn 2 (to be rewound away): 3 direct Code tasks + 1 discarded Subagent child with 2 tasks.
    for idx, inv in enumerate(("msg_u2_disc", "call_disc_1", "call_disc_2")):
        h = f"disc_t2_{idx}"
        _record_task(
            handle=h,
            kind="Code",
            sid=rewound_sid,
            parent_handle=target_root,
            invocation_id=inv,
            ts=_iso(42, idx),
            terminal=True,
        )
        discarded_handles.add(h)

    disc_child = sessions.create(
        workspace_id="ws_real_store",
        title="Discarded Child",
        parent_session_id=rewound_sid,
    )
    disc_child_sid = disc_child.id
    sub_h = "disc_subagent_t2"
    _record_task(
        handle=sub_h,
        kind="Subagent",
        sid=disc_child_sid,
        parent_handle=target_root,
        invocation_id="call_disc_sub",
        ts=_iso(42, 10),
        terminal=True,
        failure=discarded_error,
    )
    discarded_handles.add(sub_h)
    for idx in range(2):
        ch = f"disc_child_code_{idx}"
        _record_task(
            handle=ch,
            kind="Code",
            sid=disc_child_sid,
            parent_handle=sub_h,
            invocation_id=f"inv_child_{idx}",
            ts=_iso(42, 11 + idx),
            terminal=True,
        )
        discarded_handles.add(ch)

    # Turn 3 (retained after rewind): 1 direct Code task.
    ret_t3 = "ret_t3_0"
    _record_task(
        handle=ret_t3,
        kind="Code",
        sid=rewound_sid,
        parent_handle=target_root,
        invocation_id="call_ret_3",
        ts=_iso(43, 0),
        terminal=True,
    )
    retained_handles.add(ret_t3)

    parent_reader = TaskCaller(rewound_sid, human)
    before_mixed = ops.result(parent_reader, target_root, report=True)["result"]["failed_tool_calls"]
    assert {row["error"] for row in before_mixed} == {retained_error, discarded_in_retained}
    assert next(row["count"] for row in before_mixed if row["error"] == retained_error) == 2
    from clio_agent.arc.task_types import TaskSubscription
    from clio_agent.gact.session_mail import SessionMail
    from clio_agent.gact.task_publication import publish_task_notice
    history.record_subscription(TaskSubscription(
        handle=target_root, recipient_session=rewound_sid, recipient_human=human,
        enabled=True, updated_at=_iso(43, 1),
    ))
    publish_task_notice(history, history.task_snapshot(target_root))
    mailbox = SessionMail(history, lambda sid, item: item.handle == target_root, app=app)
    def queued_report():
        return "\n".join(str(body) for source, body in mailbox.stage(parent_reader).injections if source == "task_result")
    assert discarded_in_retained in queued_report() and retained_error in queued_report()
    before = ops.result(parent_reader, sub_h, report=True)
    failures = before["result"]["failed_tool_calls"]
    assert failures == [{"tool":"read_file", "outcome":"denied", "error":discarded_error, "count":1}], before
    before_wait = asyncio.run(ops.wait(parent_reader, [sub_h], timeout_s=1, report=True, settle_stopped=True))
    assert before_wait["outcomes"][0]["result"]["failed_tool_calls"] == failures, before_wait
    before_summary = asyncio.run(ops.observe(parent_reader, [sub_h], view="summary"))
    assert discarded_error in json.dumps(before_summary) and "failed_tool_calls" in json.dumps(before_summary), before_summary
    print("1971 POSITIVE: recorded denial visible in result, parent wait and summary before rewind")

    # Capture pre-rewind ETag signature on real SessionStore.
    pre_etag = rollback_etag_signature(app, rewound_sid, include_descendants=True)
    assert pre_etag == (), f"unrewound session should have empty rollback etag: {pre_etag}"

    # Write active messages to real ResidentLedgerSet (Turn 1 + Turn 3 only; Turn 2 rewound away)
    # and persist real rollback metadata through SessionStore.update().
    messages[rewound_sid] = [
        Message(
            id="msg_u1",
            session_id=rewound_sid,
            turn_id="msg_u1",
            role="user",
            created_at=_iso(41, 0),
            updated_at=_iso(41, 0),
            parts=[Part(type="text", text="Turn 1 retained")],
        ),
        Message(
            id="msg_a1",
            session_id=rewound_sid,
            turn_id="msg_u1",
            role="assistant",
            created_at=_iso(41, 5),
            updated_at=_iso(41, 5),
            parts=[Part(type="text", text="Turn 1 answer")],
        ),
        Message(
            id="msg_u3",
            session_id=rewound_sid,
            turn_id="msg_u3",
            role="user",
            created_at=_iso(43, 0),
            updated_at=_iso(43, 0),
            parts=[Part(type="text", text="Turn 3 retained")],
        ),
    ]
    rb_entry = {
        "occurred_at": _iso(42, 30),
        "target_message_id": "msg_a1",
        "restored_message_count": 2,
        "deleted_message_ids": ["msg_u2_disc"],
        "deleted_turn_ids": ["msg_u2_disc"],
        "deleted_call_ids": ["call_disc_1", "call_disc_2", "call_disc_sub"],
        "deleted_task_handles": ["disc_t2_0", "disc_t2_1", "disc_t2_2", sub_h],
    }
    sessions.update(
        rewound_sid,
        metadata_patch={"last_rollback": rb_entry, "rollback_history": [rb_entry]},
    )

    # ETag MUST change immediately after SessionStore.update() and hit in memory via peek.
    post_etag = rollback_etag_signature(app, rewound_sid, include_descendants=True)
    assert post_etag != pre_etag and post_etag != (), (
        f"rollback_etag_signature did not update on real SessionStore: {pre_etag} -> {post_etag}"
    )
    peek_hit, peek_sig = peek_rollback_etag_signature(app, rewound_sid, include_descendants=True)
    assert peek_hit and peek_sig == post_etag, (
        f"peek_rollback_etag_signature missed or diverged: hit={peek_hit}, sig={peek_sig}"
    )

    # Helper to walk all pages of ops.query(...) and assert exact totals and zero leaks.
    def _walk_ops(
        caller: TaskCaller,
        *,
        order: str,
        limit: int,
        scope: str = "tree",
        relation: str = "tree",
    ) -> tuple[list[str], list[int | None]]:
        handles: list[str] = []
        totals: list[int | None] = []
        cursor: str | None = None
        for _ in range(100):
            res = ops.query(
                caller,
                order=order,
                limit=limit,
                cursor=cursor,
                scope=scope,
                relation=relation,
            )
            page_rows = res["tasks"]
            assert len(page_rows) <= limit
            totals.append(res["total"])
            for row in page_rows:
                h = str(row["handle"])
                assert h not in discarded_handles, (
                    f"ops.query({order}, {relation}, {scope}) leaked discarded handle {h}"
                )
                handles.append(h)
            cursor = res["cursor"]
            if cursor is None:
                break
        else:
            raise AssertionError("ops.query did not terminate in 100 pages")
        assert len(handles) == len(set(handles)), "duplicate handles across pages"
        int_totals = [t for t in totals if isinstance(t, int)]
        assert int_totals and all(t == len(handles) for t in int_totals), (
            f"exact total mismatch ({order}, {relation}, {scope}): "
            f"totals={totals}, len={len(handles)}"
        )
        return handles, totals

    rewound_caller = TaskCaller(rewound_sid, human, human_action=True)
    child_caller = TaskCaller(disc_child_sid, human, human_action=True)
    unrelated_caller = TaskCaller(unrelated_sids[0], human, human_action=True)
    global_caller = TaskCaller("", human, human_action=True)

    # Multi-page direct & tree checks on rewound session (limit=2).
    direct_old, direct_old_totals = _walk_ops(
        rewound_caller, order="oldest", limit=2, relation="direct"
    )
    direct_new, direct_new_totals = _walk_ops(
        rewound_caller, order="newest", limit=2, relation="direct"
    )
    assert set(direct_old) == {"ret_t1_0", "ret_t1_1", ret_t3}, f"direct_old={direct_old}"
    assert direct_old == list(reversed(direct_new))

    tree_old, tree_old_totals = _walk_ops(rewound_caller, order="oldest", limit=2, relation="tree")
    tree_new, tree_new_totals = _walk_ops(rewound_caller, order="newest", limit=2, relation="tree")
    assert set(tree_old) == retained_handles, f"tree_old={tree_old} vs {retained_handles}"
    assert tree_old == list(reversed(tree_new))

    # Excluded child session tree MUST return empty with total=0.
    child_res = ops.query(child_caller, order="oldest", limit=10, scope="tree", relation="tree")
    assert child_res["tasks"] == [] and child_res["total"] == 0 and child_res["cursor"] is None, (
        f"excluded child session leaked: {child_res}"
    )

    # Global oldest, newest, and finished multi-page reads across 634 retained tasks (630 + 4).
    expected_global_total = (unrelated_sessions_count * (tasks_per_unrelated + 1)) + len(
        retained_handles
    )
    g_old, _ = _walk_ops(global_caller, order="oldest", limit=50, scope="authorized")
    g_new, _ = _walk_ops(global_caller, order="newest", limit=50, scope="authorized")
    g_fin, _ = _walk_ops(global_caller, order="finished", limit=50, scope="authorized")
    assert len(g_old) == expected_global_total
    assert len(g_new) == expected_global_total
    assert len(g_fin) == expected_global_total
    assert g_old == list(reversed(g_new))
    # Also verify small-page newest/finished first pages across the rewound tail!
    g_fin_small = ops.query(global_caller, order="finished", limit=2, scope="authorized")
    assert g_fin_small["total"] == expected_global_total
    assert len(g_fin_small["tasks"]) == 2
    assert all(r["handle"] not in discarded_handles for r in g_fin_small["tasks"])

    # Live observe check on real SessionStore: discarded handles refused, retained succeed.
    obs_res = asyncio.run(ops.observe(rewound_caller, [ret_t3, "disc_t2_0", sub_h], notify=True))
    obs_by_h = {str(r.get("handle") or ""): r for r in (obs_res.get("tasks") or [])}
    assert ret_t3 in obs_by_h and not obs_by_h[ret_t3].get("error")
    assert obs_by_h["disc_t2_0"].get("error") == "task_unavailable"
    assert obs_by_h[sub_h].get("error") == "task_unavailable"
    discarded = ["disc_t2_0", sub_h]
    waited = asyncio.run(
        ops.wait(rewound_caller, discarded, timeout_s=1, report=True, settle_stopped=True)
    )
    assert not waited["timed_out"] and not waited["unfinished"], waited
    viewed = asyncio.run(ops.observe(rewound_caller, discarded, view="transcript"))
    for rows in (waited["outcomes"], viewed["tasks"]):
        assert len(rows) == 2 and {row["handle"] for row in rows} == set(discarded), rows
        assert all(row == {"handle": row["handle"], "error": "task_unavailable"} for row in rows), rows
    print("REWIND wait with settle_stopped/report and transcript refused both discarded tasks")
    for kwargs in ({"report": True}, {"select":["/tools_called"]}, {}):
        with pytest.raises(TaskAccessDenied):
            ops.result(parent_reader, sub_h, **kwargs)
    mixed = [target_root, sub_h]
    post_wait = asyncio.run(ops.wait(parent_reader, mixed, timeout_s=1, report=True, settle_stopped=True))
    post_summary = asyncio.run(ops.observe(parent_reader, mixed, view="summary"))
    for page, key in ((post_wait, "outcomes"), (post_summary, "tasks")):
        rows = {row["handle"]: row for row in page[key]}
        assert rows[sub_h] == {"handle": sub_h, "error": "task_unavailable"}, rows
        assert retained_error in json.dumps(rows[target_root]) and "failed_tool_calls" in json.dumps(rows[target_root]), rows
        assert discarded_error not in json.dumps(page), page
    assert discarded_error not in json.dumps([waited, viewed, obs_res])
    assert history.read_content(history.task_snapshot(sub_h).result)["tools_called"][0]["error"] == discarded_error
    print("1971 REWOUND: discarded denial remains audit-only; result, raw selection, wait, summary, transcript and progress clean; retained denial visible")
    samples = {"result": ops.result(parent_reader, target_root, report=True), "wait":post_wait, "summary":post_summary, "notice":queued_report()}
    assert samples["result"]["result"]["failed_tool_calls"] == [{"tool":"read_file", "outcome":"denied", "error":retained_error, "count":1}]
    assert '"count": 1' in samples["notice"]
    assert all(retained_error in json.dumps(row) for row in samples.values())
    leaked = [name for name, row in samples.items() if discarded_in_retained in json.dumps(row)]
    assert discarded_in_retained in json.dumps(history.read_content(history.task_snapshot(target_root).result))
    evidence = {"both_before": True, "retained_after": True, "audit_preserved": True, "discarded_after": leaked}
    (proof_out / "mixed-call.json").write_text(json.dumps(evidence), encoding="utf-8")
    if leaked:
        print(f"::error::Discarded call still present in retained task failed_tool_calls: {leaked}", flush=True)
    assert not leaked, evidence
    print("1971 MIXED: retained task excluded its discarded call in result, wait, summary and pre-rewind notice")
    assert any(
        e.get("handle") == "disc_t2_0" and e.get("error") == "task_unavailable"
        for e in (obs_res.get("subscription_errors") or [])
    )

    # 3. Spy on cold history scans (_events, ResidentLedgerSet.get/peek, SessionStore._row)
    #    to prove:
    #    (a) polling an unrelated session touches ZERO rollback/ledger/other-session state;
    #    (b) unchanged second polls of rewound & global views do ZERO cold history scans!
    # Re-warm rewound_sid + unrelated_sids[0] in SessionStore cache (matching live active polling),
    # while leaving >= 22 unrelated sessions genuinely evicted from the 8-entry LRU cache.
    assert sessions.get(rewound_sid) is not None
    assert sessions.get(unrelated_sids[0]) is not None
    evicted_unrelated = sum(1 for s in unrelated_sids if s not in sessions._cache)
    assert len(sessions._cache) <= 8 and evicted_unrelated >= 22, (
        f"expected LRU eviction across unrelated sessions: "
        f"cache={len(sessions._cache)}, evicted={evicted_unrelated}"
    )

    counters = {"events": 0, "msg_get": 0, "msg_peek": 0, "session_row": 0}
    orig_events = session_export._events
    orig_msg_get = ResidentLedgerSet.get
    orig_msg_peek = ResidentLedgerSet.peek
    orig_row = SessionStore._row

    def _spy_events(a: Any, sid: str) -> Any:
        counters["events"] += 1
        return orig_events(a, sid)

    def _spy_msg_get(self_m: Any, key: Any, default: Any = None) -> Any:
        counters["msg_get"] += 1
        return orig_msg_get(self_m, key, default)

    def _spy_msg_peek(self_m: Any, key: str) -> Any:
        counters["msg_peek"] += 1
        return orig_msg_peek(self_m, key)

    def _spy_row(self_s: Any, sid: str) -> Any:
        # Count ONLY genuine cold store reads (cache + identity miss).
        if (self_s._cache.get(sid) or self_s._identity.get(sid)) is None:
            counters["session_row"] += 1
        return orig_row(self_s, sid)

    monkeypatch.setattr(session_export, "_events", _spy_events)
    monkeypatch.setattr(ResidentLedgerSet, "get", _spy_msg_get)
    monkeypatch.setattr(ResidentLedgerSet, "peek", _spy_msg_peek)
    monkeypatch.setattr(SessionStore, "_row", _spy_row)

    # (a) Unrelated session multi-page direct & tree queries: 0 cold scans / 0 rollback reads.
    unrel_direct, _ = _walk_ops(unrelated_caller, order="newest", limit=5, relation="direct")
    unrel_tree, _ = _walk_ops(unrelated_caller, order="oldest", limit=5, relation="tree")
    assert len(unrel_direct) == tasks_per_unrelated
    assert len(unrel_tree) == tasks_per_unrelated + 1
    unrelated_poll_counters = dict(counters)
    assert unrelated_poll_counters == {
        "events": 0,
        "msg_get": 0,
        "msg_peek": 0,
        "session_row": 0,
    }, f"unrelated session poll triggered cold scans: {unrelated_poll_counters}"

    # (b) Unchanged second polls across ALL rewound & global views: 0 cold scans!
    _walk_ops(rewound_caller, order="oldest", limit=2, relation="direct")
    _walk_ops(rewound_caller, order="newest", limit=2, relation="direct")
    _walk_ops(rewound_caller, order="oldest", limit=2, relation="tree")
    _walk_ops(rewound_caller, order="newest", limit=2, relation="tree")
    ops.query(global_caller, order="oldest", limit=5, scope="authorized")
    ops.query(global_caller, order="newest", limit=5, scope="authorized")
    ops.query(global_caller, order="finished", limit=5, scope="authorized")
    hit2, sig2 = peek_rollback_etag_signature(app, rewound_sid, include_descendants=True)
    assert hit2 and sig2 == post_etag
    obs_res2 = asyncio.run(ops.observe(rewound_caller, [ret_t3, "disc_t2_0"]))
    assert len(obs_res2.get("tasks") or []) == 2
    unchanged_poll_counters = dict(counters)
    assert unchanged_poll_counters == {
        "events": 0,
        "msg_get": 0,
        "msg_peek": 0,
        "session_row": 0,
    }, f"unchanged polls triggered cold history scans: {unchanged_poll_counters}"

    real_store_summary = {
        "session_store_type": type(sessions).__name__,
        "session_store_is_mapping": isinstance(sessions, Mapping),
        "messages_type": type(messages).__name__,
        "unrelated_sessions": unrelated_sessions_count,
        "unrelated_tasks_total": unrelated_sessions_count * (tasks_per_unrelated + 1),
        "rewound_direct_total": len(direct_old),
        "rewound_tree_total": len(tree_old),
        "global_retained_total": expected_global_total,
        "discarded_handles_excluded": sorted(discarded_handles),
        "etag_changed_on_rollback": pre_etag != post_etag,
        "peek_etag_memory_hit": hit2,
        "unrelated_poll_counters": unrelated_poll_counters,
        "unchanged_poll_counters": unchanged_poll_counters,
    }
    (proof_out / "real-store-proof.json").write_text(
        json.dumps(real_store_summary, indent=2), encoding="utf-8"
    )
