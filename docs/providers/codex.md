# Codex provider

Use a ChatGPT plan (`codex`) as a CLIO language-model provider. The `codex`
provider has ONE transport, **direct**: CLIO sends the Responses API request
(`POST https://api.openai.com/v1/responses` with `stream=true` and `store=false`)
from its own process over stateless HTTP SSE. No Codex SDK, no WebSocket, and no
Codex CLI process or `$CODEX_HOME/auth.json` file is involved.

Codex models sit on the provider catalog row like any other provider's:
there is no `transports` list and no per-model `transport` tag, and a Codex
selection carries no `variant`.

## Architecture

`src/clio_agent/providers/codex/direct_engine.py` and `sse_wire.py` form a DSPy 3.4
engine: `CodexSSEWire` (subclassing `AsyncOpenAILM`) builds and validates the
stateless Responses SSE payload (`validate_codex_payload` in `wire_validation.py`),
attaching strictly `Authorization: Bearer <token>` and `Content-Type: application/json`.

- **Auth** (`oauth.py`, `login_flow.py`, `clio_agent.vault`): CLIO signs in via
  ChatGPT plan OAuth (`auth.openai.com/api/accounts/{authorize,oauth/token,oauth/revoke}`)
  using `client_id=dynamic_agent_client` on first registration and reusing the
  returned `issued_client_id` on renewals, with two sign-in methods racing to the
  same PKCE code exchange -- a `127.0.0.1` loopback browser callback and a
  paste-URL fallback for remote/headless sessions. Single-use rotating refresh
  tokens live in the CLIO token vault (`get_vault().get("codex", min_life=timedelta(minutes=5))`)
  with atomic cross-process claim locking, and `get_vault().rejected(cred)` marks
  the credential on an HTTP 401.
- **Transport:** stateless HTTP SSE over `POST https://api.openai.com/v1/responses`
  with `store: false`, `stream: true`, `instructions` (system messages hoisted),
  and `input` as a list. Unsupported API-key-only parameters (`max_output_tokens`,
  `temperature`, `top_p`, `previous_response_id`, `prompt_cache_key`, etc.),
  `role: "system"` items inside `input`, and non-supported built-in tools are
  rejected before any wire call by `validate_codex_payload`.
- **Model list** (live): `codex/model_list.py` queries
  `GET https://api.openai.com/v1/models` with the vault bearer token and keeps
  entries where `visibility == "list"` (falling back to IDs when `visibility` is
  omitted). The result is cached in the model-catalog overlay
  (TTL `providers.model_catalog_ttl_s`, last-good kept on a failed ask, typed
  staleness).
- **PDF input:** PDF attachments are delivered as Responses `input_file` parts
  so Codex rows carry `pdf` with evidence source `codex_direct_input_file`.

CLIO remains the only agent loop and the only owner of tool execution --
the Responses endpoint is used purely as an inference endpoint, the same as any
other LM provider.

## Sign in

Sign in from any CLIO surface; both call the generic
`POST /v1/providers/codex/auth` (`start`/`complete`/`status`/`logout`) endpoint
and store the ChatGPT plan credential in the token vault:

- **Model picker.** Open the picker, hover/click the Codex row to open its
  submenu, and follow the inline sign-in section (browser link or paste). The
  submenu switches to Codex's model list as soon as sign-in completes, without
  leaving the picker.
- **Settings -> Providers.** The full sign-in panel, for setting up Codex
  without first choosing a model.

Binding Codex (`PUT /v1/providers/lm`) without a vault sign-in answers a typed
`401 codex_auth_required`.

## Configure

```sh
export CLIO_LM_PROVIDER=codex
export CLIO_LM_MODEL=gpt-5.6-sol
```

**Removed:** the Codex SDK transport, WebSocket delta transport, and
`lm.codex_variant` / `lm.codex_transport`. Leftover `lm.codex_variant` or
`lm.codex_transport` keys in a config file or `CLIO_CODEX_VARIANT` /
`CLIO_CODEX_TRANSPORT` in the environment raise a typed configuration error
(`config_key_removed`) naming every place they are set -- delete them.

## Streaming and reasoning truth

The Responses API exposes assistant text deltas, provider reasoning deltas
(when the model reports them), and a `reasoning_output_tokens` usage count.
The transcript labels these separately from CLIO's own hidden-reasoning
bridge -- a provider-reported reasoning delta is never invented text.

## Failure behavior

Every failure is typed, never a bare exception: an exhausted plan window is
`CodexPlanLimitError` (terminal, never retried, a plain-language message for
the user); a refused sign-in marks the vault credential rejected and raises a
typed auth error; a terminal in-stream failure (an `error` or `response.failed`
frame) for a transient overload (`server_is_overloaded`, `slow_down`, or a 5xx
frame) is a retryable `CodexTransientStreamError`, and a stream that closes before
the response completed a `CodexStreamDroppedError` (`stream_errors.py`), keyed off
the backend's code and status, never its prose. Codes that are final (context
window, quota, usage not included, invalid prompt, sign-in, any other 4xx) are not
retried.

A retryable failure is repeated with the count of `limits.lm_transient_retries` and
a backoff. Each failed try is a log line, an `lm.stream.retry` audit row and one
notice in the conversation that counts the tries ("GPT-6.2 Sol was overloaded; the
3rd try answered."). When a reply breaks off after its first words of thinking, the
agent loop asks again ([interrupted model streams](../design/model-stream-recovery.md)).
Once answer text was shown nothing is repeated: the turn ends with `provider_error`,
as it does when the tries are spent (`reason: model_server_failed`).

## Related source

- `src/clio_agent/providers/codex/` -- ChatGPT plan OAuth (`oauth.py`,
  `login_flow.py`), Responses SSE wire & payload validator (`sse_wire.py`,
  `wire_validation.py`), the engine (`direct_engine.py`), in-stream failure
  classification (`stream_errors.py`), stream-audit rows (`audit.py`), and the
  live model list (`model_list.py`)
- `src/clio_agent/vault/` -- token vault (`chatgpt_plan` sign-in, single-use
  renewal, site delegation, and optional `chatgpt.com/api/accounts/sessions`
  session minting)
- `src/clio_agent/providers/model_discovery/codex.py` -- discovery rows from
  the live model list
- `src/clio_agent/gact/routes/codex_readiness.py` -- the bind readiness gate
- `src/clio_agent/gact/provider_catalog.py` -- the provider catalog row
- `src/clio_agent/gact/routes/provider_auth.py` -- the generic sign-in API
- `src/clio_agent/providers/catalog.py` -- the catalog entry
