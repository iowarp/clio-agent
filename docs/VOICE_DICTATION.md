# Voice dictation (browser API)

Browser dictation streams microphone audio directly from the browser to
ElevenLabs Realtime Scribe (`scribe_v2_realtime`). The CLIO server never
receives, stores, or proxies audio.

For browser clients, the CLIO server owns two responsibilities:

1. Storing the ElevenLabs API key in the home vault under
   `provider-key/elevenlabs` (never echoed, cached, or logged).
2. Issuing single-use realtime Scribe tokens on demand from
   `POST https://api.elevenlabs.io/v1/single-use-token/realtime_scribe`.

Implementation: `src/clio_agent/gact/routes/voice.py` (mounted on demand as
the Tier-2 `"voice"` route group in `src/clio_agent/gact/lazy_routes_tier2.py`).
Shared request and response schemas live in `clio_schemas.voice`.

## HTTP API

All four endpoints set `Cache-Control: no-store` and return standard GACT
`ErrorEnvelope` payloads on failure.

| Method & path | Purpose | Request body | Success (`200`) |
| --- | --- | --- | --- |
| `GET /v1/voice` | Check whether an ElevenLabs key is saved | none | `{"has_key": bool}` |
| `PUT /v1/voice/key` | Verify key with ElevenLabs, then save in vault | `{"key": string}` | `{"saved": true, "has_key": true}` |
| `DELETE /v1/voice/key` | Remove saved key from vault (idempotent) | none | `{"removed": bool, "has_key": false}` |
| `POST /v1/voice/token` | Mint a single-use realtime Scribe token | none | `{"token": string}` |

### Key verification and secret hygiene

- `PUT /v1/voice/key` requires a non-empty, non-whitespace-only `key` string
  (`VoiceKeyRequest`). Keys containing invalid HTTP header characters (non-ASCII,
  control characters, or internal newlines/whitespace) are rejected locally with
  `422 voice_key_rejected` before any outbound request, preserving any previously
  saved key.
- Before writing to the vault, the server requests a single-use token from
  ElevenLabs using the `xi-api-key` header with redirects disabled
  (`follow_redirects=False`). The verification token is discarded immediately.
- If ElevenLabs refuses the key, reports exhausted credit, rate-limits the
  request, or cannot be reached, nothing is written to the vault.
- The API key is never returned in any response, never logged, and never echoed
  in validation or upstream error details. Problem-report redaction
  (`src/clio_agent/runtime/report_redaction.py`) covers both saved vault secrets
  and `xi-api-key` headers.

### Error codes

| HTTP status | `error.error` | When |
| --- | --- | --- |
| `401` | `authentication_required` | Missing or invalid GACT bearer token, or different loopback OS user |
| `402` | `voice_quota_exceeded` | ElevenLabs reports credit or quota exhausted |
| `403` | `origin_not_allowed` / `host_not_allowed` | Rejected by `OriginGuardMiddleware` |
| `403` | `voice_key_machine_only` | `PUT` or `DELETE /v1/voice/key` called from a remote, proxy-forwarded, unknown, or other-user peer |
| `404` | `voice_key_missing` | `POST /v1/voice/token` called with no key saved in the vault |
| `409` | `secret_store_policy_blocked` | Secret store policy blocks vault access |
| `422` | `validation_error` | Missing, blank, non-string, or extra fields in `PUT /v1/voice/key` |
| `422` | `voice_key_rejected` | Key has invalid HTTP header characters (rejected locally) or ElevenLabs refused/revoked it (`401`/`403` upstream) |
| `423` | `vault_locked` | Encrypted home vault is locked |
| `429` | `voice_rate_limited` | ElevenLabs rate-limited the token request |
| `502` | `voice_upstream_unreachable` | ElevenLabs could not be reached, timed out, returned `5xx`, or returned an invalid payload |

`voice_key_rejected` uses HTTP `422` rather than `401` so browser clients never
confuse an invalid ElevenLabs key with GACT server `401 authentication_required`.
Other vault failures (`VaultError`) propagate directly through GACT's error
middleware instead of being converted into `has_key: false` or `voice_key_missing`.

## Permissions and caller admission

- All four routes reuse GACT's existing `BearerAuthMiddleware` and
  `OriginGuardMiddleware` for caller authentication and browser-origin checks.
- `PUT /v1/voice/key` and `DELETE /v1/voice/key` are `machine_only` and
  additionally enforce `_require_machine_only`: the request must arrive from a
  loopback peer with no remote `X-Forwarded-For` / `Forwarded` hops
  (`client_locality`) and the server's own OS account on loopback. Unknown or
  non-IP peers are never accepted as local, and remote callers receive `403`
  `voice_key_machine_only` even with a valid bearer token.
- `GET /v1/voice` and `POST /v1/voice/token` are open to all callers admitted
  by GACT middleware, including authenticated remote browsers.

## Legacy capability removal

The unused `CapabilityFlags.voice` flag and the legacy `"voice"` capability gap
referencing `/v1/sessions/{sid}/voice/transcribe` have been removed. Clients
discover browser dictation readiness directly via `GET /v1/voice`.
