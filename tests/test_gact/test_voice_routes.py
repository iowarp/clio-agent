"""Contract tests for browser voice-dictation routes (``/v1/voice``)."""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from clio_agent.gact.auth import configure_bearer_auth
from clio_agent.gact.error_middleware import install_error_envelope, install_typed_error_handlers
from clio_agent.gact.parts import CapabilityFlags
from clio_agent.gact.routes.voice import (
    VOICE_SECRET_KEY,
    VoiceKeyRequest,
    VoiceTokenResponse,
    register_voice_routes,
)
from clio_agent.gact.runtime.capabilities import _CAPABILITY_GAP_DEFINITIONS
from clio_agent.vault import get_vault, reset_vault


def _build_voice_app(
    *,
    monkeypatch: pytest.MonkeyPatch,
    handler: Any,
    bearer_token: str | None = None,
    peer_address: str = "127.0.0.1",
) -> FastAPI:
    if bearer_token is None:
        monkeypatch.delenv("CLIO_GACT_BEARER_TOKEN", raising=False)
    else:
        monkeypatch.setenv("CLIO_GACT_BEARER_TOKEN", bearer_token)
    app = FastAPI()
    install_error_envelope(app)
    install_typed_error_handlers(app)
    configure_bearer_auth(app)
    app.state.peer_address_getter = lambda _scope: peer_address
    transport = httpx.MockTransport(handler)
    register_voice_routes(
        app,
        client_factory=lambda: httpx.AsyncClient(transport=transport, follow_redirects=False),
    )
    return app


def _client(app: FastAPI) -> TestClient:
    return TestClient(app, base_url="http://127.0.0.1:17800")


@pytest.fixture()
def isolated_vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    vault_dir = tmp_path / "vault"
    monkeypatch.setenv("CLIO_HOME_VAULT_DIR", str(vault_dir))
    monkeypatch.setenv("CLIO_SECRET_STORE", "file")
    monkeypatch.delenv("CLIO_VAULT_DIR", raising=False)
    reset_vault()
    yield vault_dir
    reset_vault()


def test_voice_key_lifecycle_and_token_issuance(
    isolated_vault: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    calls: list[httpx.Request] = []
    synthetic_key = "sk_synthetic_voice_test_key_0001"
    issued_tokens = ["tok_verify_only_01", "tok_live_scribe_02"]

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        assert request.method == "POST"
        assert str(request.url) == "https://api.elevenlabs.io/v1/single-use-token/realtime_scribe"
        assert request.headers.get("xi-api-key") == synthetic_key
        return httpx.Response(200, json={"token": issued_tokens.pop(0)})

    app = _build_voice_app(monkeypatch=monkeypatch, handler=handler)
    with caplog.at_level(logging.DEBUG), _client(app) as client:
        status_before = client.get("/v1/voice")
        assert status_before.status_code == 200
        assert status_before.json() == {"has_key": False}
        assert status_before.headers.get("cache-control") == "no-store"

        missing = client.post("/v1/voice/token")
        assert missing.status_code == 404
        assert missing.json()["error"]["error"] == "voice_key_missing"

        saved = client.put("/v1/voice/key", json={"key": f"  {synthetic_key}  "})
        assert saved.status_code == 200
        assert saved.json() == {"saved": True, "has_key": True}
        assert saved.headers.get("cache-control") == "no-store"
        assert synthetic_key not in saved.text
        assert "tok_verify_only_01" not in saved.text
        assert get_vault().secret(VOICE_SECRET_KEY) == synthetic_key

        status_after = client.get("/v1/voice")
        assert status_after.status_code == 200
        assert status_after.json() == {"has_key": True}

        token_resp = client.post("/v1/voice/token")
        assert token_resp.status_code == 200
        assert token_resp.json() == {"token": "tok_live_scribe_02"}
        assert token_resp.headers.get("cache-control") == "no-store"
        assert synthetic_key not in token_resp.text

        deleted = client.delete("/v1/voice/key")
        assert deleted.status_code == 200
        assert deleted.json() == {"removed": True, "has_key": False}
        assert get_vault().secret(VOICE_SECRET_KEY) is None

        deleted_again = client.delete("/v1/voice/key")
        assert deleted_again.status_code == 200
        assert deleted_again.json() == {"removed": False, "has_key": False}

    assert len(calls) == 2
    assert synthetic_key not in caplog.text
    assert "tok_live_scribe_02" not in caplog.text


@pytest.mark.parametrize(
    ("upstream_status", "upstream_body", "expected_http", "expected_code"),
    [
        (401, {"detail": {"status": "invalid_api_key"}}, 422, "voice_key_rejected"),
        (403, {"detail": {"status": "missing_permissions"}}, 422, "voice_key_rejected"),
        (402, {"detail": {"status": "quota_exceeded"}}, 402, "voice_quota_exceeded"),
        (401, {"detail": {"status": "quota_exceeded"}}, 402, "voice_quota_exceeded"),
        (429, {"detail": {"status": "too_many_concurrent_requests"}}, 429, "voice_rate_limited"),
        (503, {"detail": {"status": "service_unavailable"}}, 502, "voice_upstream_unreachable"),
        (200, {"token": ""}, 502, "voice_upstream_unreachable"),
    ],
)
def test_voice_key_save_refuses_without_storing_on_upstream_error(
    isolated_vault: Path,
    monkeypatch: pytest.MonkeyPatch,
    upstream_status: int,
    upstream_body: dict[str, Any],
    expected_http: int,
    expected_code: str,
) -> None:
    secret = "sk_synthetic_rejected_secret_999"

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(upstream_status, json=upstream_body)

    app = _build_voice_app(monkeypatch=monkeypatch, handler=handler)
    with _client(app) as client:
        resp = client.put("/v1/voice/key", json={"key": secret})
        assert resp.status_code == expected_http
        assert resp.json()["error"]["error"] == expected_code
        assert secret not in resp.text
        assert get_vault().secret(VOICE_SECRET_KEY) is None


@pytest.mark.parametrize(
    "bad_key",
    [
        "sk_nonascii_caf\u00e9_secret",
        "sk_newline\nsecret_line2",
        "sk_crlf\r\nX-Injected: secret",
        "sk_nul\x00byte_secret",
        "sk_zero\u200bwidth_secret",
        "sk_space inside_secret",
    ],
)
def test_voice_key_rejects_invalid_header_chars_without_network_or_overwrite(
    isolated_vault: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    bad_key: str,
) -> None:
    prior_key = "sk_prior_valid_synth_key_keep"
    get_vault().set_secret(VOICE_SECRET_KEY, prior_key)

    def handler(_request: httpx.Request) -> httpx.Response:
        raise AssertionError("upstream must not be called for invalid header characters")

    app = _build_voice_app(monkeypatch=monkeypatch, handler=handler)
    with caplog.at_level(logging.DEBUG), _client(app) as client:
        resp = client.put("/v1/voice/key", json={"key": bad_key})
        assert resp.status_code == 422
        assert resp.json()["error"]["error"] == "voice_key_rejected"
        assert resp.headers.get("cache-control") == "no-store"
        assert bad_key not in resp.text
        assert prior_key not in resp.text

    assert get_vault().secret(VOICE_SECRET_KEY) == prior_key
    assert bad_key not in caplog.text
    assert prior_key not in caplog.text


def test_voice_validation_and_secret_redaction(
    isolated_vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        raise AssertionError("upstream must not be called for invalid payloads")

    app = _build_voice_app(monkeypatch=monkeypatch, handler=handler)
    with _client(app) as client:
        blank = client.put("/v1/voice/key", json={"key": "   "})
        assert blank.status_code == 422
        assert blank.json()["error"]["error"] == "validation_error"

        wrong_field = client.put("/v1/voice/key", json={"api_key": "sk_wrong_field_secret"})
        assert wrong_field.status_code == 422
        assert wrong_field.json()["error"]["error"] == "validation_error"
        assert "sk_wrong_field_secret" not in wrong_field.text

        wrong_type = client.put("/v1/voice/key", json={"key": 987654321012345})
        assert wrong_type.status_code == 422
        assert wrong_type.json()["error"]["error"] == "validation_error"
        assert "987654321012345" not in wrong_type.text

        malformed = client.put(
            "/v1/voice/key",
            content='{"key": "sk_malformed_json_secret',
            headers={"Content-Type": "application/json"},
        )
        assert malformed.status_code == 422
        assert malformed.json()["error"]["error"] == "validation_error"
        assert "sk_malformed_json_secret" not in malformed.text

    req = VoiceKeyRequest(key="sk_repr_secret_abc")
    assert "sk_repr_secret_abc" not in repr(req)
    assert "sk_repr_secret_abc" not in str(req)

    tok = VoiceTokenResponse(token="tok_repr_secret_xyz")
    assert "tok_repr_secret_xyz" not in repr(tok)
    assert "tok_repr_secret_xyz" not in str(tok)
    assert json.loads(tok.model_dump_json()) == {"token": "tok_repr_secret_xyz"}


def test_voice_surfaces_vault_errors_distinctly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault_dir = tmp_path / "locked_vault"
    monkeypatch.setenv("CLIO_HOME_VAULT_DIR", str(vault_dir))
    monkeypatch.setenv("CLIO_SECRET_STORE", "encrypted_file")
    monkeypatch.delenv("CLIO_VAULT_PASSPHRASE", raising=False)
    monkeypatch.delenv("CLIO_VAULT_DIR", raising=False)
    reset_vault()
    vault = get_vault()
    vault.unlock("correct horse")
    vault.set_secret(VOICE_SECRET_KEY, "sk_saved")
    vault.lock()
    try:
        app = _build_voice_app(
            monkeypatch=monkeypatch,
            handler=lambda _req: httpx.Response(200, json={"token": "tok"}),
        )
        with _client(app) as client:
            status_resp = client.get("/v1/voice")
            assert status_resp.status_code == 423
            assert status_resp.json()["error"]["error"] == "vault_locked"

            token_resp = client.post("/v1/voice/token")
            assert token_resp.status_code == 423
            assert token_resp.json()["error"]["error"] == "vault_locked"
    finally:
        reset_vault()


def test_voice_caller_admission_enforces_machine_only_on_key_routes(
    isolated_vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"token": "tok_ok"})

    # A caller with the access key on this computer can manage keys and mint tokens.
    auth_headers = {"Authorization": "Bearer gact-secret-bearer"}
    local_app = _build_voice_app(
        monkeypatch=monkeypatch, handler=handler, bearer_token="gact-secret-bearer"
    )
    with _client(local_app) as client:
        assert client.get("/v1/voice").status_code == 401
        client.headers.update(auth_headers)
        assert client.get("/v1/voice").status_code == 200
        assert client.put("/v1/voice/key", json={"key": "sk_local_key"}).status_code == 200
        assert client.post("/v1/voice/token").status_code == 200
        # Forwarded remote header is rejected on machine_only key routes even from loopback.
        forwarded = client.put(
            "/v1/voice/key",
            json={"key": "sk_forwarded"},
            headers={"X-Forwarded-For": "203.0.113.10"},
        )
        assert forwarded.status_code == 403
        assert forwarded.json()["error"]["error"] == "voice_key_machine_only"

    # Remote caller: unauthenticated gets 401 from BearerAuthMiddleware; authenticated
    # bearer caller can read status and mint tokens, but PUT/DELETE key return 403
    # voice_key_machine_only.
    remote_app = _build_voice_app(
        monkeypatch=monkeypatch,
        handler=handler,
        bearer_token="gact-secret-bearer",
        peer_address="203.0.113.10",
    )
    with _client(remote_app) as client:
        assert client.get("/v1/voice").status_code == 401
        assert client.put("/v1/voice/key", json={"key": "sk_remote"}).status_code == 401
        assert client.delete("/v1/voice/key").status_code == 401
        assert client.post("/v1/voice/token").status_code == 401

        assert client.get("/v1/voice", headers=auth_headers).status_code == 200
        assert client.post("/v1/voice/token", headers=auth_headers).status_code == 200
        put_remote = client.put("/v1/voice/key", json={"key": "sk_remote"}, headers=auth_headers)
        assert put_remote.status_code == 403
        assert put_remote.json()["error"]["error"] == "voice_key_machine_only"
        del_remote = client.delete("/v1/voice/key", headers=auth_headers)
        assert del_remote.status_code == 403
        assert del_remote.json()["error"]["error"] == "voice_key_machine_only"

    # Unknown / non-IP peer is never accepted as local on machine_only key routes.
    unknown_peer_app = _build_voice_app(
        monkeypatch=monkeypatch,
        handler=handler,
        bearer_token=None,
        peer_address="testclient",
    )
    with _client(unknown_peer_app) as client:
        put_unknown = client.put("/v1/voice/key", json={"key": "sk_unknown"})
        assert put_unknown.status_code == 403
        assert put_unknown.json()["error"]["error"] == "voice_key_machine_only"
        del_unknown = client.delete("/v1/voice/key")
        assert del_unknown.status_code == 403
        assert del_unknown.json()["error"]["error"] == "voice_key_machine_only"


def test_legacy_voice_capability_and_gap_removed() -> None:
    assert "voice" not in CapabilityFlags.model_fields
    assert "voice" not in _CAPABILITY_GAP_DEFINITIONS
